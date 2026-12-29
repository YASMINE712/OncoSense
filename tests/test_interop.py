import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pydicom
import pytest
from fastapi.testclient import TestClient

from interop.app import create_app, passwords
from interop.clients import FHIR, PACS, validate_resource
from interop.config import Settings
from interop.engine import Conflict, Engine
from interop.hl7 import MessageError, SYSTEM, TAG, ack, parse, resources
from interop.store import Store
from interop.synthetic import dicom_bytes, message


class FakeFHIR:
    def __init__(self):
        self.resources = {}
        self.fail = False

    def transaction(self, items):
        if self.fail:
            raise httpx.ConnectError('Unavailable')
        for item in items:
            validate_resource(item)
            self.resources[item['resourceType'] + '/' + item['id']] = item
        return {'resourceType': 'Bundle', 'type': 'transaction-response'}

    def request(self, method, path, **kwargs):
        if method in {'POST', 'PUT'}:
            self.transaction([kwargs['json']])
            return kwargs['json']
        if '/' in path:
            return self.resources[path]
        return {'resourceType': 'Bundle', 'type': 'searchset',
                'entry': [{'resource': r} for r in self.resources.values() if r['resourceType'] == path]}


class FakePACS:
    def studies(self):
        return [self.study('study1')]

    def study(self, key):
        return {'ID': key, 'PatientMainDicomTags': {'PatientID': 'SYN-1001'},
                'MainDicomTags': {'StudyInstanceUID': '1.2.3.4'}}

    def request(self, method, path, **kwargs):
        return httpx.Response(200, content=dicom_bytes())


@pytest.fixture
def setup(tmp_path):
    settings = Settings(database=str(tmp_path / 'test.sqlite3'), secret='unit-test-secret-' * 4)
    fhir = FakeFHIR()
    app = create_app(settings, fhir=fhir, pacs=FakePACS(), worker=False)
    with app.state.store.db() as db:
        for role in ['admin', 'operator', 'viewer']:
            db.execute('INSERT INTO users VALUES(?,?,?)', (role, passwords.hash('synthetic-password'), role))
    with TestClient(app) as client:
        yield client, app, fhir


def headers(client, role='operator'):
    result = client.post('/api/auth/token', json={'username': role, 'password': 'synthetic-password'})
    assert result.status_code == 200
    return {'Authorization': 'Bearer ' + result.json()['access_token']}


@pytest.mark.parametrize('event', ['A01', 'A04', 'A08'])
def test_parse_and_r4_mapping(event):
    import fhir.resources
    assert fhir.resources.__fhir_version__ == '4.0.1'
    patient = parse(message(event))
    assert patient['mrn'] == 'SYN-1001'
    result = resources(patient)
    for resource in result:
        validate_resource(resource)
    assert result[0]['birthDate'] == '1980-01-01'
    assert result[0]['identifier'][0]['system'] == SYSTEM
    assert ('Encounter' in [r['resourceType'] for r in result]) == (event != 'A08')


@pytest.mark.parametrize('change', [
    lambda x: x.replace('ADT^A04', 'ORM^O01'),
    lambda x: x.replace('|T|2.5.1', '|P|2.5.1'),
    lambda x: x.replace('SYN-1001', 'REAL-1001'),
    lambda x: x.replace('19800101', '99990101'),
    lambda x: x.replace('ONCOSENSE^MR', 'OTHER^MR'),
    lambda x: x.split('PV1')[0],
])
def test_reject_bad_messages(change):
    with pytest.raises(MessageError):
        parse(change(message()))


def test_ack_control_and_no_raw_echo():
    raw = message(control='MSG1')
    assert 'MSA|AA|MSG1\r' in ack(raw, 'AA')
    assert 'Synthetic' not in ack(raw, 'AA')


def test_auth_rbac_and_audit(setup):
    client, app, _ = setup
    assert client.get('/api/messages').status_code == 401
    viewer = headers(client, 'viewer')
    assert client.post('/api/hl7', json={'message': message()}, headers=viewer).status_code == 403
    assert client.get('/api/audit', headers=viewer).status_code == 403
    admin = headers(client, 'admin')
    assert client.get('/api/audit', headers=admin).status_code == 200
    with app.state.store.db() as db:
        stored = db.execute('SELECT password FROM users LIMIT 1').fetchone()[0]
        assert stored.startswith('$argon2')
    for _ in range(10):
        client.post('/api/auth/token', json={'username': 'no-user', 'password': 'wrong'})
    assert client.post('/api/auth/token', json={'username': 'operator', 'password': 'wrong'}).status_code == 429


def test_queue_idempotency_conflicts_and_retry(setup):
    client, app, fhir = setup
    h = headers(client)
    raw = message(control='CTRL1')
    first = client.post('/api/hl7', json={'message': raw}, headers=h)
    assert first.status_code == 200
    key = first.json()['id']
    assert client.post('/api/hl7', json={'message': raw}, headers=h).json()['duplicate']
    assert client.post('/api/hl7', json={'message': raw.replace('Demo||', 'Different||')}, headers=h).status_code == 409
    fhir.fail = True
    for expected in ['retry', 'retry', 'failed']:
        result = client.post('/api/messages/' + key + '/retry', headers=h)
        assert result.json()['status'] == expected
    assert result.json()['attempts'] == 3
    assert client.get('/api/messages/' + key, headers=h).json()['parsed']['mrn'] == 'SYN-1001'


def test_duplicate_patient_detection_and_a08(setup):
    _, app, _ = setup
    engine = app.state.engine
    engine.receive(message(), 'test')
    with pytest.raises(Conflict):
        engine.receive(message(mrn='SYN-2002'), 'test')
    with pytest.raises(Conflict):
        engine.receive(message().replace('Synthetic^Demo', 'Changed^Name'), 'test')
    updated, _ = engine.receive(message('A08').replace('Synthetic^Demo', 'Changed^Name'), 'test')
    assert all(r['resourceType'] != 'Encounter' for r in json.loads(updated['payload']))


def test_fhir_crud_all_resources(setup):
    client, _, _ = setup
    h = headers(client)
    fixture = json.loads((__import__('pathlib').Path(__file__).parent / 'fixtures' / 'fhir-resources.json').read_text())
    for resource in fixture:
        kind, key = resource['resourceType'], resource['id']
        assert client.post('/api/fhir/' + kind, json=resource, headers=h).status_code == 201
        assert client.get('/api/fhir/' + kind + '/' + key, headers=h).status_code == 200
        assert client.put('/api/fhir/' + kind + '/' + key, json=resource, headers=h).status_code == 200
        assert client.get('/api/fhir/' + kind, headers=h).status_code == 200
    assert client.get('/api/fhir/Patient?_include=*', headers=h).status_code == 400
    invalid = {**fixture[0], 'meta': {}}
    assert client.post('/api/fhir/Patient', json=invalid, headers=h).status_code == 422
    assert client.post('/api/fhir/Unknown', json={}, headers=h).status_code == 400


def test_dicom_patient_association_preview_and_ai_boundary(setup):
    client, app, fhir = setup
    h = headers(client)
    assert client.post('/api/pacs/studies/study1/link', headers=h).status_code == 409
    row, _ = app.state.engine.receive(message(), 'test')
    app.state.engine.route(row['id'], 'test')
    linked = client.post('/api/pacs/studies/study1/link', headers=h)
    assert linked.status_code == 200
    assert linked.json()['resourceType'] == 'ImagingStudy'
    assert client.get('/api/pacs/studies', headers=h).status_code == 200
    result = client.get('/api/pacs/instances/instance1/preview', headers=h)
    assert result.status_code == 200 and result.content.startswith(b'\x89PNG')
    assert client.get('/api/analysis-capability', headers=h).json()['enabled'] is False
    ds = pydicom.dcmread(io.BytesIO(dicom_bytes()))
    assert ds.PatientID == 'SYN-1001' and ds.pixel_array.shape == (128, 128)


def test_http_adapters_send_real_requests(tmp_path):
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            self.send_response(200)
            self.send_header('Content-Type', 'application/fhir+json')
            self.end_headers()
            self.wfile.write(b'{"resourceType":"Bundle","type":"transaction-response"}')
        def do_GET(self):
            calls.append((self.path, self.headers.get('Authorization')))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'[]')
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = 'http://127.0.0.1:' + str(server.server_port)
        settings = Settings(database=str(tmp_path / 'http.sqlite3'), secret='test-' * 10,
                            fhir_url=url + '/fhir', orthanc_url=url, orthanc_password='test-password')
        client = FHIR(settings)
        client.transaction(resources(parse(message())))
        PACS(settings).studies()
        assert calls[0][0] == '/fhir'
        assert calls[0][1]['entry'][0]['request']['method'] == 'PUT'
        assert calls[1][0] == '/studies?expand=true'
        assert calls[1][1].startswith('Basic ')
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_configuration_rejects_unsafe_external_servers():
    with pytest.raises(ValueError):
        Settings(secret='test-' * 10, fhir_url='http://external.example/fhir').validate()


def test_queue_survives_restart(tmp_path):
    path = str(tmp_path / 'persist.sqlite3')
    row, _ = Engine(Store(path), FakeFHIR()).receive(message(), 'test')
    with Store(path).db() as db:
        db.execute("UPDATE messages SET status='processing' WHERE id=?", (row['id'],))
    restarted = Engine(Store(path), FakeFHIR())
    restarted.recover()
    assert restarted.route(row['id'], 'worker')['status'] == 'delivered'


def test_rejection_ack_is_available_and_errors_are_sanitised(setup):
    client, _, _ = setup
    h = headers(client)
    response = client.post('/api/hl7', json={'message': message().replace('ADT^A04', 'ORM^O01')}, headers=h)
    assert response.status_code == 422
    assert 'MSA|AR|' in response.json()['ack']
    assert 'Synthetic^Demo' not in response.text
    assert client.post('/api/hl7', json={'message': 'x' * 140000}, headers=h).status_code == 413


def test_successful_delivery_replay_and_a08_preserves_encounter(setup):
    client, app, fhir = setup
    first, _ = app.state.engine.receive(message('A01'), 'test')
    assert app.state.engine.route(first['id'], 'test')['status'] == 'delivered'
    count = len(fhir.resources)
    assert app.state.engine.route(first['id'], 'test')['attempts'] == 1
    assert len(fhir.resources) == count
    update, _ = app.state.engine.receive(message('A08').replace('Synthetic^Demo', 'Updated^Demo'), 'test')
    app.state.engine.route(update['id'], 'test')
    assert next(r for r in fhir.resources.values() if r['resourceType'] == 'Encounter')['status'] == 'in-progress'


def test_ui_and_openapi_are_served(setup):
    client, _, _ = setup
    page = client.get('/')
    assert page.status_code == 200 and 'Interoperability workspace' in page.text
    assert page.headers['Cache-Control'] == 'no-store'
    schema = client.get('/openapi.json').json()
    assert '/api/hl7' in schema['paths']
    assert schema['components']['securitySchemes']['HTTPBearer']['scheme'] == 'bearer'


def test_external_references_are_rejected():
    resource = {'resourceType': 'Observation', 'id': 'syn-test', 'meta': {'tag': [TAG]},
                'status': 'final', 'code': {'text': 'Synthetic only'},
                'subject': {'reference': 'https://hospital.example/Patient/real'}}
    with pytest.raises(ValueError):
        validate_resource(resource)
