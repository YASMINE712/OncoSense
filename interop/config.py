import os
from dataclasses import dataclass
from urllib.parse import urlparse


@dataclass
class Settings:
    database: str = os.getenv('INTEROP_DATABASE', 'interop.sqlite3')
    secret: str = os.getenv('INTEROP_SECRET', '')
    fhir_url: str = os.getenv('FHIR_URL', 'http://localhost:8080/fhir').rstrip('/')
    fhir_token: str = os.getenv('FHIR_TOKEN', '')
    orthanc_url: str = os.getenv('ORTHANC_URL', 'http://localhost:8042').rstrip('/')
    orthanc_user: str = os.getenv('ORTHANC_USER', 'oncosense')
    orthanc_password: str = os.getenv('ORTHANC_PASSWORD', '')
    external: bool = os.getenv('ALLOW_EXTERNAL_FHIR', 'false').lower() == 'true'

    def validate(self):
        if len(self.secret) < 32 or self.secret.startswith('replace-'):
            raise ValueError('INTEROP_SECRET must contain at least 32 characters')
        for index, address in enumerate((self.fhir_url, self.orthanc_url)):
            url = urlparse(address)
            if url.username or url.password or url.query or url.fragment:
                raise ValueError('Use separate credentials and a clean server URL')
            local = url.hostname in {'localhost', '127.0.0.1', 'hapi', 'orthanc'}
            if url.scheme not in {'http', 'https'} or not url.hostname:
                raise ValueError('Invalid server URL')
            if not local and (index != 0 or not self.external or url.scheme != 'https'):
                raise ValueError('External FHIR requires explicit opt-in and HTTPS; PACS must stay local')
