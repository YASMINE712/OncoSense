"""Opt-in live HAPI/Orthanc check; run inside Compose app container."""
from .clients import FHIR, PACS, validate_resource
from .config import Settings
from .hl7 import parse, resources
from .synthetic import dicom_bytes, message


def main():
    settings = Settings()
    settings.validate()
    fhir, pacs = FHIR(settings), PACS(settings)
    capability = fhir.request('GET', 'metadata')
    assert capability['fhirVersion'] == '4.0.1'
    items = resources(parse(message()))
    for item in items:
        validate_resource(item)
        result = fhir.request('POST', item['resourceType'] + '/$validate', json=item)
        assert not any(i['severity'] in {'fatal', 'error'} for i in result.get('issue', [])), result
    fhir.transaction(items)
    assert fhir.request('GET', 'Patient/' + items[0]['id'])['id'] == items[0]['id']
    result = pacs.request('POST', '/instances', content=dicom_bytes(), headers={'Content-Type': 'application/dicom'}).json()
    assert pacs.request('GET', '/instances/' + result['ID'] + '/file').content
    print('Live HAPI R4 validation, transaction, readback and Orthanc DICOM upload/retrieval passed.')


if __name__ == '__main__':
    main()
