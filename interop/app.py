import asyncio
import io
import json
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import jwt
import numpy as np
import pydicom
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from PIL import Image
from pwdlib import PasswordHash
from pydantic import BaseModel, Field

from .clients import FHIR, PACS, TYPES, validate_resource
from .config import Settings
from .engine import Conflict, Engine
from .hl7 import MessageError, SYSTEM, TAG, ack, identity
from .store import Store

passwords = PasswordHash.recommended()
bearer = HTTPBearer(auto_error=False)
dummy_hash = passwords.hash(secrets.token_urlsafe(32))


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class HL7Input(BaseModel):
    message: str = Field(min_length=1, max_length=65536)


class UserInput(Login):
    role: str = Field(pattern='^(admin|operator|viewer)$')


def create_app(settings=None, fhir=None, pacs=None, worker=True):
    settings = settings or Settings()
    settings.validate()
    store = Store(settings.database)
    fhir, pacs = fhir or FHIR(settings), pacs or PACS(settings)
    engine = Engine(store, fhir)
    failures, failures_lock = {}, threading.Lock()

    @asynccontextmanager
    async def lifespan(app):
        engine.recover()
        async def pump():
            while True:
                with store.db() as db:
                    rows = db.execute("SELECT id FROM messages WHERE status IN ('pending','retry') AND attempts<3 ORDER BY updated LIMIT 10").fetchall()
                for row in rows:
                    await asyncio.to_thread(engine.route, row['id'], 'worker')
                await asyncio.sleep(10)
        task = asyncio.create_task(pump()) if worker else None
        yield
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title='OncoSense synthetic interoperability lab', version='0.1.0', lifespan=lifespan)
    app.state.store, app.state.engine = store, engine

    @app.middleware('http')
    async def headers(request, call_next):
        if request.headers.get('content-length', '').isdigit() and int(request.headers['content-length']) > 131072:
            return Response(status_code=413)
        if request.method in {'POST', 'PUT'} and len(await request.body()) > 131072:
            return Response(status_code=413)
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        return response

    @app.exception_handler(httpx.HTTPError)
    async def upstream_error(request, exc):
        store.audit('upstream', 'request.failure', 'remote-service', 'error')
        return Response(content='{"detail":"Upstream service unavailable or request rejected"}',
                        media_type='application/json', status_code=502)

    def auth(token: HTTPAuthorizationCredentials = Depends(bearer)):
        try:
            data = jwt.decode(token.credentials if token else '', settings.secret, algorithms=['HS256'],
                              audience='oncosense-interop', options={'require': ['sub', 'exp', 'aud']})
            with store.db() as db:
                user = db.execute('SELECT username,role FROM users WHERE username=?', (data['sub'],)).fetchone()
            if not user:
                raise ValueError()
            return dict(user)
        except (jwt.PyJWTError, ValueError):
            raise HTTPException(401, 'Authentication required', headers={'WWW-Authenticate': 'Bearer'}) from None

    def roles(*allowed):
        def check(user=Depends(auth)):
            if user['role'] not in allowed:
                raise HTTPException(403, 'Role does not permit this operation')
            return user
        return check

    write = roles('admin', 'operator')

    def kind_check(kind):
        if kind not in TYPES:
            raise HTTPException(400, 'Unsupported resource type')

    def key_check(key):
        if not re.fullmatch(r'[A-Za-z0-9.-]{1,64}', key):
            raise HTTPException(400, 'Invalid resource identifier')

    @app.get('/', include_in_schema=False)
    def index():
        return FileResponse(Path(__file__).parent / 'static' / 'index.html')

    @app.get('/health')
    def health():
        return {'status': 'ok', 'mode': 'synthetic-only'}

    @app.post('/api/auth/token')
    def token(body: Login, request: Request):
        key = request.client.host
        with failures_lock:
            recent = [t for t in failures.get(key, []) if t > time.time() - 60]
            failures[key] = recent
            if len(recent) >= 10:
                raise HTTPException(429, 'Try again later')
            with store.db() as db:
                user = db.execute('SELECT * FROM users WHERE username=?', (body.username,)).fetchone()
            valid = passwords.verify(body.password, user['password'] if user else dummy_hash)
            if not valid or not user:
                recent.append(time.time())
                store.audit('anonymous', 'login', 'session', 'denied')
                raise HTTPException(401, 'Invalid credentials')
        store.audit(user['username'], 'login', 'session')
        value = jwt.encode({'sub': user['username'], 'aud': 'oncosense-interop',
                            'exp': datetime.now(timezone.utc) + timedelta(minutes=30)}, settings.secret, algorithm='HS256')
        return {'access_token': value, 'token_type': 'bearer', 'role': user['role']}

    @app.post('/api/users', status_code=201)
    def add_user(body: UserInput, user=Depends(roles('admin'))):
        if len(body.password) < 12 or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', body.username):
            raise HTTPException(400, 'Username or password does not meet policy')
        with store.db() as db:
            if db.execute('SELECT 1 FROM users WHERE username=?', (body.username,)).fetchone():
                raise HTTPException(409, 'User exists')
            db.execute('INSERT INTO users VALUES(?,?,?)', (body.username, passwords.hash(body.password), body.role))
        store.audit(user['username'], 'user.create', body.username)
        return {'username': body.username, 'role': body.role}

    @app.post('/api/hl7')
    def receive(body: HL7Input, user=Depends(write)):
        try:
            message, duplicate = engine.receive(body.message, user['username'])
            if duplicate:
                store.audit(user['username'], 'hl7.duplicate', message['id'])
            return {'id': message['id'], 'status': message['status'], 'duplicate': duplicate,
                    'ack': ack(body.message, 'AA'), 'ack_meaning': 'Durably accepted; FHIR delivery is asynchronous'}
        except (MessageError, Conflict) as exc:
            store.audit(user['username'], 'hl7.reject', 'incoming', 'rejected')
            return Response(content=json.dumps({'detail': str(exc), 'ack': ack(body.message, 'AR')}),
                            status_code=422 if isinstance(exc, MessageError) else 409, media_type='application/json')

    @app.get('/api/messages')
    def messages(user=Depends(auth)):
        with store.db() as db:
            rows = db.execute('SELECT id,control,status,attempts,error,updated FROM messages ORDER BY updated DESC LIMIT 100').fetchall()
        return [dict(row) for row in rows]

    @app.get('/api/messages/{key}')
    def message(key: str, user=Depends(auth)):
        try:
            row = engine.get(key)
        except KeyError:
            raise HTTPException(404, 'Message not found') from None
        store.audit(user['username'], 'message.read', key)
        return {**{k: v for k, v in row.items() if k not in {'payload', 'parsed', 'digest'}},
                'parsed': json.loads(row['parsed']), 'resources': json.loads(row['payload'])}

    @app.post('/api/messages/{key}/retry')
    def retry(key: str, user=Depends(write)):
        try:
            result = engine.route(key, user['username'])
        except KeyError:
            raise HTTPException(404, 'Message not found') from None
        return {'id': key, 'status': result['status'], 'attempts': result['attempts'], 'error': result['error']}

    @app.get('/api/audit')
    def audit(user=Depends(roles('admin'))):
        store.audit(user['username'], 'audit.read', 'audit')
        with store.db() as db:
            return [dict(row) for row in db.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 200')]

    @app.get('/api/fhir/{kind}')
    def search(kind: str, request: Request, user=Depends(auth)):
        kind_check(kind)
        allowed = {'identifier', 'name', '_id', 'patient', 'subject', 'status', '_count'}
        if set(request.query_params) - allowed:
            raise HTTPException(400, 'Unsupported search parameter')
        params = dict(request.query_params)
        params['_tag'] = TAG['system'] + '|' + TAG['code']
        params['_count'] = min(int(params.get('_count', '20')) if params.get('_count', '20').isdigit() else 20, 100)
        store.audit(user['username'], 'fhir.search', kind)
        return fhir.request('GET', kind, params=params)

    @app.get('/api/fhir/{kind}/{key}')
    def read(kind: str, key: str, user=Depends(auth)):
        kind_check(kind)
        key_check(key)
        result = fhir.request('GET', kind + '/' + key)
        if TAG not in result.get('meta', {}).get('tag', []):
            raise HTTPException(404, 'Synthetic resource not found')
        store.audit(user['username'], 'fhir.read', kind + '/' + key)
        return result

    def save(kind, body, user):
        kind_check(kind)
        try:
            validate_resource(body)
            if body['resourceType'] != kind:
                raise ValueError()
        except (ValueError, TypeError):
            raise HTTPException(422, 'Invalid synthetic FHIR resource') from None
        result = fhir.transaction([body])
        store.audit(user['username'], 'fhir.write', kind + '/' + body['id'])
        return result

    @app.post('/api/fhir/{kind}', status_code=201)
    def create(kind: str, body: dict, user=Depends(write)):
        # The facade uses update-as-create with a precondition so synthetic logical IDs survive.
        kind_check(kind)
        try:
            validate_resource(body)
            if body['resourceType'] != kind:
                raise ValueError()
        except (ValueError, TypeError):
            raise HTTPException(422, 'Invalid synthetic FHIR resource') from None
        result = fhir.request('PUT', kind + '/' + body['id'], json=body,
                              extra_headers={'If-None-Match': '*'})
        store.audit(user['username'], 'fhir.create', kind)
        return result

    @app.put('/api/fhir/{kind}/{key}')
    def update(kind: str, key: str, body: dict, user=Depends(write)):
        key_check(key)
        if body.get('id') != key:
            raise HTTPException(422, 'Body id must match URL')
        return save(kind, body, user)

    @app.get('/api/pacs/studies')
    def studies(user=Depends(auth)):
        store.audit(user['username'], 'pacs.search', 'studies')
        return [s for s in pacs.studies() if s.get('PatientMainDicomTags', {}).get('PatientID', '').startswith('SYN-')]

    @app.post('/api/pacs/studies/{key}/link')
    def link(key: str, user=Depends(write)):
        key_check(key)
        study = pacs.study(key)
        mrn = study.get('PatientMainDicomTags', {}).get('PatientID', '')
        uid = study.get('MainDicomTags', {}).get('StudyInstanceUID', '')
        if not re.fullmatch(r'SYN-[A-Z0-9-]{1,40}', mrn) or not re.fullmatch(r'[0-9.]{1,64}', uid):
            raise HTTPException(422, 'Only synthetic studies with valid UIDs are accepted')
        patient = fhir.request('GET', 'Patient', params={'identifier': SYSTEM + '|' + mrn, '_tag': TAG['system'] + '|synthetic'})
        entries = patient.get('entry', [])
        if len(entries) != 1:
            raise HTTPException(409, 'Exactly one corresponding synthetic FHIR patient required')
        resource = {'resourceType': 'ImagingStudy', 'id': 'syn-' + identity(uid), 'meta': {'tag': [TAG]},
                    'identifier': [{'system': 'urn:dicom:uid', 'value': 'urn:oid:' + uid}],
                    'status': 'available', 'subject': {'reference': 'Patient/' + entries[0]['resource']['id']},
                    'description': 'Synthetic study in local Orthanc; linkage does not represent AI analysis'}
        fhir.transaction([resource])
        store.audit(user['username'], 'pacs.link', key)
        return resource

    @app.get('/api/pacs/instances/{key}/preview')
    def preview(key: str, user=Depends(auth)):
        key_check(key)
        content = pacs.request('GET', '/instances/' + key + '/file').content
        try:
            ds = pydicom.dcmread(io.BytesIO(content))
        except (pydicom.errors.InvalidDicomError, ValueError):
            raise HTTPException(422, 'Unsupported DICOM input') from None
        if not str(ds.get('PatientID', '')).startswith('SYN-'):
            raise HTTPException(422, 'Only synthetic images permitted')
        if ds.SamplesPerPixel != 1 or int(ds.get('NumberOfFrames', 1)) != 1:
            raise HTTPException(422, 'Preview supports single-frame grayscale images only')
        try:
            pixels = ds.pixel_array.astype(float)
        except (ValueError, RuntimeError, NotImplementedError, AttributeError):
            raise HTTPException(422, 'Unable to decode this synthetic DICOM transfer syntax') from None
        pixels = (pixels - pixels.min()) / max(float(np.ptp(pixels)), 1) * 255
        if ds.PhotometricInterpretation == 'MONOCHROME1':
            pixels = 255 - pixels
        output = io.BytesIO()
        Image.fromarray(pixels.astype('uint8')).save(output, format='PNG')
        store.audit(user['username'], 'pacs.preview', key)
        return Response(output.getvalue(), media_type='image/png')

    @app.get('/api/analysis-capability')
    def capability(user=Depends(auth)):
        return {'enabled': False, 'reason': 'Private inference implementation is not part of this repository',
                'handoff': 'Retrieve an authorised synthetic DICOM preview; a future private adapter must apply the original model preprocessing. No prediction is fabricated.'}

    @app.get('/api/demo/hl7')
    def generate(event: str = 'A04', user=Depends(auth)):
        from .synthetic import message
        if event not in {'A01', 'A04', 'A08'}:
            raise HTTPException(400, 'Unsupported event')
        return {'message': message(event)}

    @app.post('/api/demo/dicom')
    def upload_demo(user=Depends(write)):
        from .synthetic import dicom_bytes
        result = pacs.request('POST', '/instances', content=dicom_bytes(),
                              headers={'Content-Type': 'application/dicom'}).json()
        store.audit(user['username'], 'pacs.synthetic-upload', 'generated-phantom')
        return result

    return app
