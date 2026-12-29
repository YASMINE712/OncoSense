# OncoSense interoperability laboratory

## What was inspected and preserved

The existing public repository contained a documentation showcase, a workflow diagram and a training curve. The separate private project contained PyTorch training/preparation scripts and checkpoints; it did not contain a callable web backend, database, API or simulated PACS integration. This module is an additive, independent Python service. Existing model files and private code are neither changed nor copied here.

## Implemented versus simulated

| Capability | Status |
| --- | --- |
| HL7 ADT A01/A04/A08 over authenticated HTTP | Implemented narrow profile with MSH/PID/PV1 validation and ACK |
| FHIR R4 conversion and seven resource APIs | Implemented using R4 models and HAPI-compatible HTTP |
| Durable queue, replay detection, identity conflicts, retries | Implemented with SQLite transactions and a single worker |
| Roles, Argon2 hashing, expiring JWT, audit history | Implemented for a local synthetic lab |
| Orthanc study search, patient link and DICOM preview | Implemented HTTP adapters |
| Synthetic HIS sender and geometric DICOM phantom | Simulated source applications; generated data only |
| Private AI inference | Preserved outside this service; no callable adapter or predictions supplied |
| HL7 MLLP listener, OIE/Mirth, real hospital deployment | Not implemented; optional future work |

## Local installation without Docker

From the repository root, use Python 3.11:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r interop/requirements.txt
$env:INTEROP_SECRET = python -c "import secrets; print(secrets.token_urlsafe(48))"
$env:ORTHANC_PASSWORD = 'your-local-Orthanc-password'
python -m interop.manage admin
uvicorn interop.app:create_app --factory --host 127.0.0.1 --port 8000
```

Open `http://localhost:8000`; interactive API documentation is at `/docs` and the generated schema at `/openapi.json`. HAPI/Orthanc must be running for outbound operations; receiving, parsing and monitoring HL7 work when destinations are offline.

## Docker deployment

1. Start Docker Desktop with Linux containers. HAPI is a JVM service; allow enough memory for it as well as Orthanc and Python (approximately 4 GB available is a reasonable lab starting point).
2. Copy `.env.example` to `.env`. Replace both secrets with independent random URL-safe strings. For example, run `python -c "import secrets; print(secrets.token_urlsafe(48))"` twice. Never commit `.env`.
3. Run `docker compose up -d --build` from the repository root. HAPI may take several minutes to initialise. During startup the queue retries destination failures.
4. Create the first account interactively: `docker compose exec app python -m interop.manage admin`.
5. Open `http://localhost:8000`. HAPI and Orthanc are accessible only to services on the Compose network; neither their HTTP services nor DICOM ports are published to the host. A one-shot BusyBox service sets the HAPI data-volume owner to the image's non-root UID before HAPI starts.
6. Stop with `docker compose stop`. Named volumes retain synthetic state. Do not delete volumes unless you intend to reset the lab.

HAPI is pinned to a named version; Orthanc uses its maintained `latest` tag. After a successful pull, pin Orthanc to the tested image digest for repeatable releases. Containers here are a local demonstration, not a production deployment configuration.

## Demonstration scenarios

### Registration, ACK and FHIR delivery

Sign in as the administrator, generate A04 and select **Validate and receive**. Inspect the ACK, parsed patient and FHIR JSON. The ACK's AA means that the message is durably accepted into the local queue; delivery is tracked separately. The worker runs every ten seconds and attempts delivery at most three times. You can also use **Retry now**. Search for the patient name `Synthetic` after delivery.

Replay the identical message: it returns the same queue ID and does not create another message. Reuse the same source/control ID with different content: it is rejected. Register the same demographics with another synthetic identifier: it is held for manual review by rejection, rather than silently merged. This is a conservative demo rule, not a master patient index or probabilistic matching system.

### Admission and demographic update

Generate A01 to create/update a synthetic inpatient Encounter. Generate A08 and change the patient's name, retaining its identifier. A08 updates Patient demographics but does not overwrite the admission state of an existing Encounter. The narrow profile still requires a PV1 visit identifier for all supported events.

### PACS linkage

After the A04 patient is delivered, select **Create DICOM phantom**, then **Retrieve studies**, then **Link to FHIR**. The service checks the DICOM PatientID against the FHIR Patient identifier and writes an ImagingStudy with the DICOM StudyInstanceUID. Use the returned Orthanc instance ID to view the generated phantom. It is a geometric secondary-capture DICOM object, deliberately not a synthetic medical diagnosis or mammogram.

The preview is a single-frame grayscale transport demonstration. It min/max scales pixels and handles MONOCHROME1 inversion; it does not implement clinical windowing, presentation states or the private model preprocessing recipe.

### Failure and recovery

Stop HAPI with `docker compose stop hapi`, submit a new message and inspect the retry state. Start HAPI with `docker compose start hapi` before all three attempts are exhausted. The application persists attempts/errors and records route outcomes. A failed terminal message requires operator review and a corrected message with a new control ID; the UI cannot reset the retry limit. Restarting the app recovers messages interrupted while processing. Outbound transactions use deterministic PUT IDs, allowing safe replay after an ambiguous timeout.

### Resource API

Use the UI resource editor or Swagger to create, retrieve, search and update Patient, Encounter, Practitioner, Observation, DiagnosticReport, ImagingStudy and ServiceRequest. Examples are in `tests/fixtures/fhir-resources.json`. Every input requires a synthetic tag and a `syn-` logical ID. The facade's POST creates through upstream FHIR PUT with `If-None-Match: *`, preserving that logical ID and requesting rejection if it already exists. The facade's PUT updates the supplied ID. Verify the external server's support for this HTTP precondition before using it. Related references must be relative references to supported synthetic resources. Search deliberately supports a restricted set of parameters and always adds the synthetic tag filter. Arbitrary `_include`, remote references and pagination forwarding are not supported.

## Configuration and security decisions

- `INTEROP_DATABASE`: SQLite file; use a persistent, access-restricted local volume.
- `INTEROP_SECRET`: minimum 32 characters, used for HS256 tokens with a 30-minute expiry and explicit audience. Rotating it invalidates sessions.
- `FHIR_URL`, `FHIR_TOKEN`: local HAPI endpoint or an explicitly authorised HTTPS FHIR sandbox. External FHIR requires `ALLOW_EXTERNAL_FHIR=true`; never point this demo at a real hospital or populate it with real records.
- `ORTHANC_URL`, `ORTHANC_USER`, `ORTHANC_PASSWORD`: local-only PACS endpoint and credentials.
- Administrator: all operations and user creation/audit access. Operator: ingest, retry, FHIR writes and PACS linkage. Viewer: read-only data access. This is role-based lab access, not hospital patient/department-level authorisation.
- Argon2 hashes replace plaintext passwords. Browser bearer tokens are kept in memory, not local storage. Sensitive responses use `no-store`. Failed logins are limited by client IP in memory; run one application process for this lab.
- Audit records contain actor/action/target/outcome, not raw HL7 bodies or server credentials. They are append-only through the app API, but SQLite administrators can change the database; this is not a tamper-proof audit store.
- Source data is limited to synthetic identifiers/test-mode messages and tagged FHIR resources. These controls cannot prove that arbitrary free-text submissions are fictional: users must exclusively enter generated/approved synthetic fixtures.
- SQLite is not encrypted by this module. Use host/disk encryption and least-privilege volume permissions. Do not store real health information. Upstream TLS verification stays enabled; redirects are not followed. Compose exposes only the local app port.

These choices reflect minimisation, purpose limitation, access control and traceability principles relevant to Moroccan Law 09-08/CNDP. They do not constitute compliance assessment, certification or approval. See the [CNDP](https://www.cndp.ma/) for authoritative requirements.

## HL7 profile and protocol limits

The parser accepts the standard `|^~\&` encoding with v2.3 through v2.5.1, processing ID `T`, ADT A01/A04/A08, one PID/PV1, synthetic MRN in PID-3 with authority ONCOSENSE/type MR, structured Latin-letter PID-5 name, full PID-7 birthdate, supported PID-8 sex and PV1-2 class plus PV1-19 visit ID. It rejects repeated required segments and unsupported event types. It intentionally does not support escape decoding, repeating identifiers, partial dates, Z segments or arbitrary site profiles. Latin-only names are a demo restriction, unsuitable for production Moroccan identity handling without extension and testing.

ACK includes a fresh message ID and the original message control ID in MSA-2. Rejected messages receive AR with HTTP 422 or 409; AA denotes local durable receipt, not remote delivery. This transport is HTTP JSON, not an MLLP endpoint and not enhanced acknowledgement mode.

## Optional Open Integration Engine

OIE is intentionally not bundled or described as tested. A future adapter could receive MLLP and call `POST /api/hl7` with a least-privilege operator token, then return the resulting ACK. It must retain source IDs, map HTTP failures, avoid logging payloads and refresh short-lived credentials. The current Python queue already demonstrates transformation/routing/monitoring without an additional JVM integration engine. See the [Open Integration Engine project](https://github.com/OpenIntegrationEngine) before selecting a supported version and licence.

## Architecture

```mermaid
flowchart LR
  HIS[Synthetic HIS sender / browser] -->|Authenticated HTTP ADT| API[OncoSense FastAPI]
  API -->|ACK receipt| HIS
  API --> Parser[MSH PID PV1 profile validation]
  Parser --> Queue[(SQLite inbox / identity checks / audit)]
  Queue --> Worker[Durable integration worker]
  Worker -->|FHIR R4 transaction PUT| HAPI[HAPI FHIR R4]
  API -->|Search / read / create / update| HAPI
  API -->|REST study / DICOM retrieval| Orthanc[Local Orthanc PACS]
  Orthanc -->|PatientID + StudyInstanceUID| Link[FHIR Patient / ImagingStudy link]
  Link --> HAPI
  API -. optional private adapter .-> AI[Existing private AI workflow]
  OIE[Optional future OIE / MLLP] -. HTTP operator API .-> API
```

## Verification

```powershell
python -m pytest tests -q
```

Tests use isolated temporary databases, generated HL7/DICOM fixtures and a loopback HTTP server. They verify parsing, mapping against R4 models, duplicate controls, role checks, hashing, retry limits, restart recovery, all seven resource APIs, PACS patient linkage and image retrieval. These tests do not establish live HAPI/Orthanc interoperability. The live smoke test is separately opt-in:

```powershell
docker compose exec app python -m interop.smoke
```

Interview explanation: HL7 is the event input, FHIR is the structured exchange model, Orthanc stores the imaging objects, SQLite records delivery state, and the worker decouples admission receipt from FHIR availability. Deterministic resource IDs and a transaction bundle make retransmission predictable. The private AI model is a separate concern; this lab deliberately never invents model output.
