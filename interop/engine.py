import hashlib
import json
import uuid
import httpx
from . import hl7
from .store import now


class Conflict(ValueError):
    pass


class Engine:
    def __init__(self, store, fhir):
        self.store, self.fhir = store, fhir

    def receive(self, raw, actor):
        parsed = hl7.parse(raw)
        source = parsed['sender'] + ':' + parsed['facility']
        digest = hashlib.sha256(raw.replace('\r\n', '\r').replace('\n', '\r').strip().encode()).hexdigest()
        demographics = json.dumps([parsed['family'].casefold(), parsed['given'].casefold(), parsed['birth']])
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT * FROM messages WHERE source=? AND control=?',
                               (source, parsed['control'])).fetchone()
            if prior:
                if prior['digest'] != digest:
                    raise Conflict('Control ID reused for different content')
                return dict(prior), True
            bound = db.execute('SELECT demographics FROM bindings WHERE mrn=?', (parsed['mrn'],)).fetchone()
            if bound and bound['demographics'] != demographics and parsed['event'] != 'A08':
                raise Conflict('Existing patient identifier has different demographics; review required')
            possible = db.execute('SELECT mrn FROM bindings WHERE demographics=? AND mrn!=?',
                                  (demographics, parsed['mrn'])).fetchone()
            if possible:
                raise Conflict('Possible duplicate patient under another identifier; review required')
            key = uuid.uuid4().hex
            db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (key, source, parsed['control'], digest, json.dumps(hl7.resources(parsed)),
                        json.dumps(parsed), 'pending', 0, None, now()))
            db.execute('INSERT OR REPLACE INTO bindings VALUES(?,?)', (parsed['mrn'], demographics))
        self.store.audit(actor, 'hl7.accept', key)
        return self.get(key), False

    def get(self, key):
        with self.store.db() as db:
            row = db.execute('SELECT * FROM messages WHERE id=?', (key,)).fetchone()
        if row is None:
            raise KeyError(key)
        return dict(row)

    def route(self, key, actor):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM messages WHERE id=?', (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            if row['status'] not in {'pending', 'retry'} or row['attempts'] >= 3:
                return self.get(key)
            db.execute('UPDATE messages SET status=?, attempts=attempts+1, updated=? WHERE id=?',
                       ('processing', now(), key))
        try:
            self.fhir.transaction(json.loads(row['payload']))
            status, error = 'delivered', None
        except (httpx.HTTPError, ValueError):
            status = 'failed' if row['attempts'] + 1 >= 3 else 'retry'
            error = 'FHIR delivery failed; inspect server availability and resource validation'
        with self.store.db() as db:
            db.execute('UPDATE messages SET status=?,error=?,updated=? WHERE id=?', (status, error, now(), key))
        self.store.audit(actor, 'fhir.route', key, status)
        return self.get(key)

    def recover(self):
        # On restart a transaction may have reached HAPI; deterministic PUTs make replay idempotent.
        with self.store.db() as db:
            db.execute("UPDATE messages SET status='retry',error='Interrupted delivery',updated=? WHERE status='processing'", (now(),))
