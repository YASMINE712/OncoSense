import re
import httpx
from fhir.resources import get_fhir_model_class
from .hl7 import TAG

TYPES = {'Patient', 'Encounter', 'Practitioner', 'Observation', 'DiagnosticReport', 'ImagingStudy', 'ServiceRequest'}


def validate_resource(resource):
    kind = resource.get('resourceType')
    if kind not in TYPES:
        raise ValueError('Unsupported resource type')
    # fhir.resources 6.4 uses FHIR R4 models. Terminology/profile validation remains server-side.
    get_fhir_model_class(kind).parse_obj(resource)
    if TAG not in resource.get('meta', {}).get('tag', []):
        raise ValueError('Synthetic resource tag required')
    if not re.fullmatch(r'syn-[A-Za-z0-9.-]{1,58}', resource.get('id', '')):
        raise ValueError('Resource id must start syn-')
    def check_references(value):
        if isinstance(value, dict):
            if 'reference' in value and not re.fullmatch(
                r'(Patient|Encounter|Practitioner|Observation|DiagnosticReport|ImagingStudy|ServiceRequest)/syn-[A-Za-z0-9.-]{1,58}',
                value['reference']
            ):
                raise ValueError('Only relative synthetic references are supported')
            for child in value.values():
                check_references(child)
        elif isinstance(value, list):
            for child in value:
                check_references(child)
    check_references(resource)
    return resource


class FHIR:
    def __init__(self, settings):
        self.url = settings.fhir_url
        self.headers = {'Accept': 'application/fhir+json', 'Content-Type': 'application/fhir+json'}
        if settings.fhir_token:
            self.headers['Authorization'] = 'Bearer ' + settings.fhir_token

    def request(self, method, path='', **kwargs):
        headers = {**self.headers, **kwargs.pop('extra_headers', {})}
        with httpx.Client(timeout=15, follow_redirects=False) as client:
            response = client.request(method, self.url + ('/' + path if path else ''), headers=headers, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else {}

    def transaction(self, items):
        for item in items:
            validate_resource(item)
        return self.request('POST', json={'resourceType': 'Bundle', 'type': 'transaction',
                            'entry': [{'resource': item, 'request': {'method': 'PUT',
                                       'url': item['resourceType'] + '/' + item['id']}} for item in items]})


class PACS:
    def __init__(self, settings):
        self.url = settings.orthanc_url
        self.auth = (settings.orthanc_user, settings.orthanc_password)

    def request(self, method, path, **kwargs):
        with httpx.Client(timeout=20, follow_redirects=False, auth=self.auth) as client:
            response = client.request(method, self.url + path, **kwargs)
        response.raise_for_status()
        return response

    def studies(self):
        return self.request('GET', '/studies', params={'expand': 'true'}).json()

    def study(self, key):
        return self.request('GET', '/studies/' + key).json()
