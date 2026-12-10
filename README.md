# MIG-2318: Idempotent bulk import

An HTTP service (Django + DRF + SQLite) that imports clients and patients in batches of up to 500 and is safe to rerun.
A clinic never gets the same client or patient twice, however often or however concurrently a batch is sent.

## Quick start

Prerequisite: Python 3.10+ (developed on 3.13). Nothing else to install.

```
python -m venv .venv
# macOS/Linux: source .venv/bin/activate    Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
```

**Start the service:** `python manage.py runserver` (listens on http://127.0.0.1:8000)

**Run the tests:** `python -m pytest` (takes a few seconds)

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/clients/bulk` | Import 1 to 500 clients |
| POST | `/api/patients/bulk` | Import 1 to 500 patients (owners must be imported first) |

Identity of a record is `(clinic_id, source_id)`. `clinic_id` is a required field in every record, so one batch can mix clinics.
Client fields: `first_name`, `last_name`, optional `email`. Patient fields: `name`, `species`, optional `date_of_birth` (`YYYY-MM-DD`), `owner_source_id`.

```
curl -X POST http://127.0.0.1:8000/api/clients/bulk -H "Content-Type: application/json" -d '{"records": [
  {"clinic_id": "kettu-espoo", "source_id": "C-1001", "first_name": "Aino", "last_name": "Virtanen", "email": "aino@example.fi"},
  {"clinic_id": "kettu-espoo", "source_id": "C-1002", "first_name": "Mikko", "last_name": "Korhonen"},
  {"clinic_id": "kettu-turku", "source_id": "C-1001", "first_name": "", "last_name": "Laine"}]}'
```
On Windows PowerShell use `curl.exe`, and put the JSON in a file (`-d "@body.json"`) to avoid quoting problems. Sent a second time, the first record comes back `200 existed`. Sent with a changed `last_name`, it comes back `409 conflict`.

Response, `207 Multi-Status` (here: a second send where `C-1002` was edited):
```json
{
  "results": [
    { "index": 0, "clinic_id": "kettu-espoo", "source_id": "C-1001", "status": "existed", "status_code": 200, "id": 17 },
    { "index": 1, "clinic_id": "kettu-espoo", "source_id": "C-1002", "status": "failed", "status_code": 409, "id": 18,
      "error": { "code": "conflict", "message": "Record already exists with different data.", "fields": ["last_name"] } },
    { "index": 2, "clinic_id": "kettu-turku", "source_id": "C-1001", "status": "failed", "status_code": 400, "id": null,
      "error": { "code": "validation_error", "message": "Invalid record.", "fields": { "first_name": ["This field may not be blank."] } } }
  ],
  "summary": { "total": 3, "created": 0, "existed": 1, "failed": 2 }
}
```
`results` are in request order; `index` ties each result to its record.

**Per-record codes** (`status_code`):

| Code | `status` / `error.code` | Meaning |
|---|---|---|
| 201 | `created` | New record saved. |
| 200 | `existed` | Same key, identical data. Same id as the first time. |
| 400 | `failed` / `validation_error` | Missing or blank field, bad email or date. `fields` has details. |
| 409 | `failed` / `conflict` | Same key, different data. `id` is the stored record, `fields` lists what differs. Nothing written. |
| 422 | `failed` / `owner_not_found` | Patient only: no client with that `owner_source_id` in the patient's clinic. |
| 500 | `failed` / `internal_error` | Unexpected DB error on this record. Safe to retry. |

**Request-level codes:** `207` batch processed (read each record's code). `400` malformed body (invalid JSON, `records` missing, not a list, or empty). `413` more than 500 records (configurable with the `IMPORT_MAX_BATCH_SIZE` environment variable, default 500). `503` `{"error": {"code": "database_busy", ...}}` with `Retry-After: 5`: the whole batch failed (for example a SQLite lock timeout), nothing was saved. For 400 and 413 nothing is processed either. Send `Content-Type: application/json`: any other content type is rejected by DRF with `415` and its default `{"detail": ...}` body, not the envelope above.

**Retry rule for the tool:** on a network error or a 5xx, resend the whole batch. Inside a 207, resend records with 500. Records with 400, 409 and 422 need a fix or a human decision, because resending them unchanged gives the same answer.

## Design decisions and why

- **The guarantee is a database unique constraint on `(clinic_id, source_id)`** for clients and for patients. Application checks can race, a unique index cannot.
- **One transaction per request, one savepoint per record.** Each record is looked up, then inserted inside a savepoint. If the insert hits `IntegrityError` (another writer won), only that savepoint rolls back, the row is re-fetched and reported as `existed` (or `conflict`). Per-record failures are results, not exceptions, so one bad record never rolls back the batch. Records are validated first, without touching the database, which keeps the write lock short.
- **No `Idempotency-Key` header.** The natural key stays stable across retries, parallel workers and re-chunked batches. A header only dedupes identical requests and needs a response store.
- **Changed data on resend is a `409 conflict`, never an overwrite.** We cannot tell "the legacy system has a newer value" from "a nurse corrected this record in Provet yesterday". Silently overwriting the second case would corrupt live data, which is worse than reporting it. The cost: a legitimate delta also comes back as 409. This is an open question for the migration team (see next steps).
- **`clinic_id` per record, not in the URL.** One batch can carry several clinics, so the tool needs no per-clinic splitting.
- **`/bulk` in the URL is a pragmatic choice, not strict REST.** In strict REST a URL names a resource and `bulk` describes the call instead. It is a common convention (Elasticsearch `_bulk`, Microsoft Graph `$batch`), it is explicit, and it keeps `POST /api/clients` free for creating a single client. The RESTful alternative is to make the import itself a resource: `POST /api/client-imports` returns the per-record results, and `GET /api/client-imports/{id}` reports on that import later (see "What I would do next"). I chose POST over a per-record idempotent `PUT /clients/{clinic_id}:{source_id}`: the idempotency comes from the natural key, and one request per record would be too slow for runs that last hours.
- **207 with a code per record.** A top-level 200 over hidden failures is confusing. Every processed batch is 207, so the tool parses one shape.
- **SQLite, with production on PostgreSQL.** SQLite needs no setup for a reviewer. The constraints and code are the same on PostgreSQL. SQLite allows one writer at a time, and Django's default transactions fail instantly with "database is locked". Settings therefore use `transaction_mode: IMMEDIATE` and `timeout: 20`, so concurrent requests queue instead. If the wait still times out, the tool gets the 503 above. `SECRET_KEY`, `DEBUG` and `ALLOWED_HOSTS` come from `DJANGO_SECRET_KEY`, `DJANGO_DEBUG` and `DJANGO_ALLOWED_HOSTS`, with dev defaults, so nothing needs setting to run locally.

## Assumptions

1. `source_id` is unique per clinic, not globally (46 clinics, separate legacy databases).
2. `clinic_id` is required in every record: an opaque string of up to 255 characters, with no format imposed (we don't know the clinics' id format). There is no Clinic table and no authentication.
3. Resending different data is a conflict, not an update (open question, see above).
4. Owners are sent before their patients, in an earlier request. Otherwise the patient fails with 422 and can be resent.
5. A patient's owner must belong to the same clinic as the patient.
6. Keys are compared exactly (case-sensitive), after trimming whitespace.
7. "Same data" means equal validated values: `""`, `null` and an omitted email are the same, an empty `date_of_birth` is no value, strings are trimmed (email is compared case-sensitively).

## Why this is correct, and how the tests prove it

| Requirement | Tests |
|---|---|
| 1. Per-record result, bad records do not sink the batch | `test_new_clients_are_created_in_request_order`, `test_mixed_batch_isolates_invalid_records`, `test_bad_envelope_is_400_and_writes_nothing`, `test_oversized_batch_is_413_and_writes_nothing`, `test_malformed_json_is_400`, `test_non_object_record_fails_only_that_record` |
| 2. Patient needs an existing owner | `test_missing_owner_fails_only_that_record`, `test_owner_in_another_clinic_is_not_found` |
| 3. Rerun is safe: same ids, no duplicates | `test_identical_resend_is_existed_with_same_ids`, `test_empty_vs_omitted_email_is_not_a_conflict`, `test_same_key_twice_in_batch_identical_is_existed`, `test_same_source_id_in_two_clinics_makes_two_rows` |
| 4. Changed data has a defined policy | `test_changed_data_is_a_conflict_and_never_overwrites`, `test_conflict_lists_all_differing_fields_sorted`, `test_patient_with_different_owner_is_a_conflict`, `test_same_key_twice_in_batch_different_is_conflict` |
| 5. Concurrent retries are safe | `test_concurrent_identical_client_batches_create_each_client_once`, `test_concurrent_identical_patient_batches_create_each_patient_once`, `test_concurrent_different_data_for_same_key_yields_one_winner`, `test_race_branch_integrity_error_resolves_to_existed` |

The concurrency tests run 8 threads against a file-based test database and check row counts and ids. On SQLite, IMMEDIATE mode serializes the writers, so the second request simply finds the committed rows and these tests never reach the `IntegrityError` branch. That branch is what protects PostgreSQL. `test_race_branch_integrity_error_resolves_to_existed` covers it deterministically: it makes the pre-select miss a row that exists, so the INSERT hits the constraint, and it asserts `200 existed` with the existing id and that the next record in the batch is still created.

## Part 2

The reply to the Data Migration team about the welcome-email call is in [`docs/part2-reply.md`](docs/part2-reply.md). The prototype makes no notification call. The reply answers the team's three questions as things would stand once a plain "save, then call" is added: the tool still gets `created`, a failed call is lost, and a rerun can't recover it because the client then already exists. It then explains the fix I would make before notifications go live, and suggests not sending welcome emails to migrated owners. Both are also listed under "What I would do next".

## Out of scope

- **Owners arriving after their patients (or in the same request):** today the patient fails with 422 and can be resent. Next: process clients before patients in one request, and park orphans as `pending_owner` until the owner arrives.
- **Throttling:** only the 500-record cap exists. Next: per-clinic DRF throttling returning `429` with `Retry-After`, and exponential backoff with jitter in the tool.
- **Progress across multi-day runs:** not tracked. Next: an `ImportRun`/`ImportBatch` table keyed by a tool-supplied run id, with counts and a status endpoint. Idempotency already makes overlapping resends harmless.

## What I would do next

- **Decide with the migration team how real deltas are applied.** Options: an explicit update endpoint or `mode=update`; an optional `source_updated_at` per record plus a rule never to overwrite a record edited in Provet; a per-clinic "import locked" flag at cutover.
- **PostgreSQL and docker-compose**, running the same tests. There the concurrent test reaches the `IntegrityError` branch for real. Add `select_for_update()` and sort batches by key so concurrent batches cannot deadlock.
- **Make sure welcome emails are never lost (Part 2).** Save a "send welcome email" task in the same transaction as each newly created client (an outbox), so we never have one without the other. A background worker sends the tasks and retries with backoff while the email service is down. Tasks that keep failing are flagged and resent by our team, because a rerun won't recreate them (the client then already exists). Each task has its own id so the email service can ignore a rare repeat send; we still need to confirm with that team that it can.
- **Ask the clinics whether migrated clients should get a welcome email at all.** They are existing customers. My suggestion is to keep notifications off during migration.
- **Authentication:** derive the allowed clinics from the migration credential instead of trusting `clinic_id`.
- **Fewer queries per batch:** prefetch existing rows and owners for the whole batch (one SELECT per record today, fine for 500).
- **More tests and CI:** a multi-process test over real HTTP, and a GitHub Actions matrix (Windows, macOS, Linux; Python 3.10 to 3.13) running the README commands.
- **Secrets and production settings:** load them from a `.env` file or a secrets manager, remove the dev fallback `SECRET_KEY`, and refuse to start when it is missing with `DEBUG` off. The dev defaults are there only so the README commands work with no setup.
- **Same-clinic owner in the database:** the service only links a patient to an owner in the same clinic, but the schema does not enforce it. Add a check (or a composite foreign key on `(clinic_id, source_id)`) so no other code path can link across clinics.
- **Non-retryable database errors:** a database rule violation other than a duplicate key is reported as `500 internal_error` ("safe to retry"), although a retry would fail the same way. It cannot happen today: every required field is validated first, the owner is protected from deletion, and there is no delete endpoint. With more constraints it should get its own non-retryable code.
- **Imports as a REST resource:** replace `/clients/bulk` with `POST /api/client-imports` (and `/patient-imports`), store each import with its per-record results, and add `GET /api/client-imports/{id}`. This is the more RESTful shape, and it is the base for progress reporting across multi-day runs.
- **Operability:** structured logs with a request id and per-batch counts, and metrics for `failed` and `internal_error` rates.

## How I used AI tools, and what I had to correct

Full log with prompts and decisions: [`AI_Log.md`](AI_Log.md). Design and review notes: [`docs/architecture.md`](docs/architecture.md), [`docs/plan-review.md`](docs/plan-review.md).

- I used Claude Code (Opus) as orchestrator. Solution Architect and Engineering Manager subagents did the design and its review. Sonnet subagents wrote the implementation, the tests and the Part 2 draft. The tests were written from the spec, independently of the code. Every PR went through `/code-review`, and I had the findings fixed before merge.
- **I overrode the architect on changed data.** It proposed "update on resend, the legacy system wins". I changed it to a 409 conflict, because records may have been edited in Provet and silent overwrites could cause an incident.
- **I moved `clinic_id` from the URL into each record**, so one batch can carry several clinics.
- **I replaced a top-level 200 with 207 and a status code per record**, so failures are not hidden under a success code.
- **The Engineering Manager cut over-engineering from the plan:** a custom `serve` command, `select_for_update`, sorting of keys, a health endpoint, and 16 tests down to 9 must-have ones. Those became next steps.
- **Code review changed the code:** a per-record savepoint (a DB error outside the INSERT would have aborted the whole transaction on PostgreSQL); omitted optional fields now equal `null` and `""`; malformed JSON returns the same JSON error envelope; trimmed keys are echoed back.
- **Code review of the tests found a real gap:** a SQLite lock timeout returned Django's HTML 500 page. It is now a JSON 503 with `Retry-After`. I also made an empty `date_of_birth` mean "no value", like email, and moved `SECRET_KEY` and `DEBUG` to environment variables.
- **The Part 2 draft overstated its guarantees, twice.** The first review made it admit a rare double send and that the email service must ignore repeated ids. Then I noticed it said a notification "is not lost" because of an outbox the code doesn't have. I had it rewritten in plainer language: today there is no call at all, and a plain "save, then call" can lose a notification for good (a rerun only returns `existed`). For a while I moved the planned fix and the welcome-email question out of the reply, then put them back after the honest answers, because a team told "yes, it can be lost" will ask straight away what we'll do about it.
- **My own review of PR #2:** I asked for `clinic_id` to allow 255 characters (we don't know its format), and for `SECRET_KEY` to come out of the code. I also questioned whether the email `""`-to-`None` hook was needed. It was: without it, 2 tests fail, because DRF keeps `""` as `""` when `allow_blank=True`. Code review of that fix also made `clinic_id` free-form, read `ALLOWED_HOSTS` from the environment, and accept `DJANGO_DEBUG=true`.
- **My review of PR #3:** I asked for the batch size limit to come from the environment. Code review of that change caught that a raised limit would be silently capped by Django's 2.5 MB request-body limit, and that `0` would reject every request. The body cap now scales with the limit, and a value below 1 stops the service at startup.
- I re-ran the test suite and the README commands myself on a fresh virtual environment, and read the service code against the spec.
