# Verification record

## Completed locally

- 22 automated tests passed on Python 3.11.
- All mapped resources and seven synthetic resource fixtures validate against the FHIR R4 4.0.1 Python models, with a version assertion preventing accidental R4B substitution.
- Tests cover both failure and success paths: unauthenticated requests, role restrictions, Argon2 hashes, rate limiting, rejected HL7 and AR ACKs, accepted messages and AA ACKs, duplicate/reused control IDs, patient identity conflicts, A08 encounter preservation, retry limits and restart recovery.
- Real loopback HTTP requests verify FHIR transaction routing and authenticated Orthanc client requests against an isolated test server.
- Synthetic DICOM generation, decoding, patient-to-ImagingStudy linkage and grayscale preview pass using test adapters.
- App HTML and OpenAPI routes respond through FastAPI's test client; JavaScript syntax was checked with Node.
- `pip check` reports no broken requirements.
- A real Uvicorn process passed a loopback HTTP smoke check: health, login, synthetic generation, HL7 receipt/ACK, queue listing and OpenAPI retrieval. The process was stopped and its temporary database removed afterwards.
- `docker compose config --quiet` passes with supplied test environment variables.

## Not verified live

Docker Desktop was started, but Docker Hub image-layer downloads repeatedly failed or stalled with TLS/connection timeouts. No claim of a running HAPI/Orthanc stack or completed live smoke test is made. Run `docker compose up -d --build`, then `docker compose exec app python -m interop.smoke` when registry access is working.

The UI has API/serving and JavaScript syntax checks; it has not been manually exercised in a browser in this implementation session. The private AI inference path is deliberately unavailable rather than replaced with a simulated prediction.

## Scope

This is a single-process synthetic-data lab. Full HL7 conformance, MLLP transport, hospital identity reconciliation, patient-level access policies, immutable audit storage, encrypted database storage, load testing, clinical validation and hospital deployment are outside the verified scope. Optional OIE integration is documented as future work.
