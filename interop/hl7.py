"""Deliberately narrow HL7 v2.3-2.5.1 ADT profile, not a general HL7 validator."""
import hashlib
import re
import uuid
from datetime import date, datetime, timezone

SYSTEM = 'urn:oncosense:synthetic:mrn'
TAG = {'system': 'urn:oncosense:data-class', 'code': 'synthetic'}


class MessageError(ValueError):
    pass


def parse(raw: str):
    if len(raw.encode()) > 65536:
        raise MessageError('Message exceeds 64 KiB')
    lines = raw.strip().replace('\r\n', '\r').replace('\n', '\r').split('\r')
    if not lines or not lines[0].startswith('MSH|^~\\&|'):
        raise MessageError('Required delimiters are | and ^~\\&')
    segments = {}
    for line in filter(None, lines):
        parts = line.split('|')
        if parts[0] in {'MSH', 'PID', 'PV1'}:
            if parts[0] in segments:
                raise MessageError('Duplicate required segment')
            segments[parts[0]] = parts

    def field(segment, index):
        values = segments.get(segment, [])
        return values[index] if index < len(values) else ''

    control = field('MSH', 9)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', control):
        raise MessageError('Invalid message control ID')
    event = field('MSH', 8).split('^')
    if len(event) < 2 or event[0] != 'ADT' or event[1] not in {'A01', 'A04', 'A08'}:
        raise MessageError('Only ADT A01, A04 and A08 are supported')
    if field('MSH', 10) != 'T' or field('MSH', 11) not in {'2.3', '2.3.1', '2.4', '2.5', '2.5.1'}:
        raise MessageError('Test processing ID T and supported HL7 version required')
    if not field('MSH', 2) or not field('MSH', 3):
        raise MessageError('Sending application and facility required')
    identifier = field('PID', 3).split('^')
    mrn = identifier[0]
    if not re.fullmatch(r'SYN-[A-Z0-9-]{1,40}', mrn):
        raise MessageError('Synthetic identifier SYN- required')
    if len(identifier) < 5 or identifier[3:5] != ['ONCOSENSE', 'MR']:
        raise MessageError('PID-3 authority ONCOSENSE and identifier type MR required')
    name = field('PID', 5).split('^')
    if len(name) < 2 or not all(re.fullmatch(r'[A-Za-z -]{1,60}', n) for n in name[:2]):
        raise MessageError('Family and given names required (demo Latin-letter profile)')
    dob = field('PID', 7)
    try:
        birth = datetime.strptime(dob, '%Y%m%d').date()
        if birth > date.today():
            raise ValueError()
    except ValueError:
        raise MessageError('Valid non-future birth date required') from None
    sex = field('PID', 8)
    if sex not in {'F', 'M', 'O', 'U'}:
        raise MessageError('Invalid PID-8 sex')
    patient_class = field('PV1', 2)
    visit = field('PV1', 19).split('^')[0]
    if patient_class not in {'I', 'O', 'E'} or not re.fullmatch(r'SYN-[A-Z0-9-]{1,40}', visit):
        raise MessageError('PV1 class I/O/E and synthetic visit ID required')
    practitioner = field('PV1', 7).split('^')
    if practitioner[0] and not re.fullmatch(r'SYN-[A-Z0-9-]{1,40}', practitioner[0]):
        raise MessageError('Synthetic practitioner identifier required')
    return dict(control=control, sender=field('MSH', 2), facility=field('MSH', 3),
                version=field('MSH', 11), event=event[1], mrn=mrn, family=name[0],
                given=name[1], birth=birth.isoformat(), sex=sex, visit=visit,
                patient_class=patient_class, practitioner=practitioner)


def ack(raw, code):
    """Never reflect arbitrary invalid input or exception details in an ACK."""
    first = raw.strip().splitlines()[0].split('\r')[0].split('|') if raw.strip() else []
    def safe(index, fallback):
        value = first[index] if len(first) > index else ''
        return value if re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', value) else fallback
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S+0000')
    return (f'MSH|^~\\&|ONCOSENSE|LAB|{safe(2,"UNKNOWN")}|{safe(3,"UNKNOWN")}|{timestamp}||'
            f'ACK|{uuid.uuid4().hex}|T|2.5.1\rMSA|{code}|{safe(9,"UNKNOWN")}\r')


def identity(value):
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def resources(patient):
    pid = 'syn-' + identity(patient['mrn'])
    eid = 'syn-' + identity(patient['mrn'] + ':' + patient['visit'])
    meta = {'tag': [TAG]}
    result = [dict(resourceType='Patient', id=pid, meta=meta,
                   identifier=[{'system': SYSTEM, 'value': patient['mrn']}],
                   name=[{'family': patient['family'], 'given': [patient['given']]}],
                   birthDate=patient['birth'],
                   gender={'F': 'female', 'M': 'male', 'O': 'other', 'U': 'unknown'}[patient['sex']])]
    encounter = dict(resourceType='Encounter', id=eid, meta=meta,
                     identifier=[{'system': 'urn:oncosense:synthetic:visit', 'value': patient['visit']}],
                     status='in-progress' if patient['event'] == 'A01' else 'planned',
                     **{'class': {'system': 'http://terminology.hl7.org/CodeSystem/v3-ActCode',
                                  'code': {'I': 'IMP', 'O': 'AMB', 'E': 'EMER'}[patient['patient_class']]}},
                     subject={'reference': 'Patient/' + pid})
    doctor = patient['practitioner']
    if doctor[0]:
        did = 'syn-' + identity(doctor[0])
        result.append(dict(resourceType='Practitioner', id=did, meta=meta,
                           identifier=[{'system': 'urn:oncosense:synthetic:practitioner', 'value': doctor[0]}]))
        encounter['participant'] = [{'individual': {'reference': 'Practitioner/' + did}}]
    # A08 updates demographics only: do not overwrite an encounter's admission status.
    if patient['event'] != 'A08':
        result.append(encounter)
    return result
