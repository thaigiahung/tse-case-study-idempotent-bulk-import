# MIG-2318: Idempotent Bulk Import, Architecture (v2, the spec to build from)

Status: final design for a ~2 hour build. Stack: Python 3.10+ (developed on 3.13), Django 5.2 LTS, Django REST Framework, SQLite.
Rule: a clinic must never end up with the same client or patient twice, however often a batch is sent.

**Version history**
- v1: Solution Architect draft.
- v2 merges two sets of changes:
  - The Engineering Manager's review (`docs/plan-review.md`): no `serve` command, no `select_for_update`, no sorting, validate before the transaction, 9 MUST tests, no WAL, no health endpoint, pinned versions.
  - Hung's decisions, which **override** the architect and the EM:

| # | Decision | Replaces |
|---|---|---|
| D1 | **Changed data on resend: reject it with a `conflict` (409) per record. Never overwrite.** The record may have been edited in Provet by clinic staff, and overwriting it silently could cause an incident. This needs clarification with the migration team (see assumption A3). | "update, legacy wins, `updated`" |
| D2 | **`clinic_id` goes inside each record in the body, not in the URL.** One batch can then carry records from several clinics, with no need to split requests per clinic. | `/api/clinics/{clinic_id}/...` |
| D3 | **HTTP 207 Multi-Status for a processed batch. Each record carries its own `status_code` (201/200/400/409/422/500) and an error code.** A top-level 200 that hides failures underneath is confusing. | top-level 200 |
| D4 | **SQLite**, confirmed. | — |
| D5 | **Every PR goes through `/code-review`. The coding agent fixes the findings before it pushes and opens the PR.** | — |

---

## 1. Key assumptions

| # | Assumption | Why |
|---|---|---|
| A1 | `source_id` is unique **per clinic**, not globally. Identity is `(clinic_id, source_id)`. | 46 clinics come from separate legacy databases. Two clinics can both have a client `"1001"`. |
| A2 | `clinic_id` is a **required field in every record** (an opaque string such as `kettu-espoo`). One batch may mix clinics. There is no Clinic table and no auth. | It lets the tool send any batch shape (D2). In production the allowed clinics would come from the authenticated migration credential. |
| A3 | **A resend with different data is a conflict, not an update.** We cannot tell a legitimate delta from a record a clinic user has edited in Provet since the first import. Overwriting the second case is the dangerous one, so we reject and report it. **This is an open question for the migration team:** how should real deltas be applied (see "What I would do next")? | D1 |
| A4 | Owners are sent before their patients, in an earlier request (as the brief says). | Patients whose owner is missing fail per record. |
| A5 | A patient's owner must belong to the **same clinic** as the patient. | Owner lookup is `(record.clinic_id, owner_source_id)`. |
| A6 | `source_id` and `clinic_id` are compared exactly (case-sensitive), with surrounding whitespace stripped. | Legacy ids are opaque. |
| A7 | "Same data" means the **validated** values are equal. `""` email equals `null`, dates are compared as dates, strings are trimmed. | Otherwise every resend would look like a conflict. |

---

## 2. Data model (`importer/models.py`)

```
Client
  id            BigAutoField PK         -- the "Provet id" returned to the tool
  clinic_id     CharField(255)
  source_id     CharField(255)
  first_name    CharField(255)
  last_name     CharField(255)
  email         EmailField(null=True, blank=True)   -- "" is normalised to NULL
  created_at    DateTimeField(auto_now_add)
  updated_at    DateTimeField(auto_now)
  Meta.constraints = [UniqueConstraint(fields=["clinic_id", "source_id"],
                                       name="uniq_client_per_clinic")]

Patient
  id            BigAutoField PK
  clinic_id     CharField(255)
  source_id     CharField(255)
  name          CharField(255)
  species       CharField(100)
  date_of_birth DateField(null=True, blank=True)
  owner         ForeignKey(Client, on_delete=PROTECT, related_name="patients")
  created_at / updated_at
  Meta.constraints = [UniqueConstraint(fields=["clinic_id", "source_id"],
                                       name="uniq_patient_per_clinic")]
```

- **The unique constraints are the idempotency guarantee.** Application checks can race. The DB constraint cannot.
- The composite unique index also serves the lookups. Django indexes `owner_id` automatically.
- `owner` is a real FK. The API speaks `owner_source_id`, and the service resolves it within the record's clinic.
- No payload hash: we compare a few fields directly.

---

## 3. Idempotency strategy

### Pattern: validate first, then one transaction per request, with a savepoint and an `IntegrityError` catch per record

```
POST batch
  envelope check: body is an object, "records" is a list of 1..500   -> 400 / 413, nothing processed
  PHASE 1 (no DB): validate each record with its own serializer instance
                   invalid -> result failed / 400 / validation_error
  PHASE 2: with transaction.atomic():                  # one transaction per request (IMMEDIATE on SQLite)
     for each valid record, in request order:
        [patients] owner = Client(clinic_id, owner_source_id) or -> failed / 422 / owner_not_found
        existing = Model.filter(clinic_id, source_id).first()
        if existing is None:
            try:
                with transaction.atomic():             # SAVEPOINT
                    obj = Model.objects.create(...)
                -> created / 201 / id
                continue
            except IntegrityError:                     # lost a race with another writer
                existing = Model.filter(clinic_id, source_id).first()
                if existing is None -> failed / 500 / internal_error   # was not a duplicate
        if same_data(existing, validated) -> existed / 200 / existing.id
        else                              -> failed / 409 / conflict, id = existing.id, fields = [changed fields]
                                             (nothing written)
  return 207 with results in request order + summary
```

One generic helper serves both endpoints: `import_batch(model, records, serializer_cls, resolve_fn)`.

**Why this pattern**

| Option | Verdict |
|---|---|
| `get_or_create` | It handles the race, but we still need the compare step to detect a conflict. Writing it out is ~20 lines and easier to explain. |
| `update_or_create` | It overwrites, which is the opposite of D1. Rejected. |
| `bulk_create(ignore_conflicts=True)` then re-select | It cannot tell `created` from `existed` under concurrency (both racers report `created`), and it gives no per-record errors. Rejected. |
| Per-record savepoint + `IntegrityError` (**chosen**) | Exact status per record, failures isolated per record, and the same code works on SQLite and Postgres. |

**Why one outer transaction:** a request commits completely or not at all. Per-record failures are *results*, not exceptions, so they never roll back the batch. The savepoint stops a duplicate-key error from breaking the outer transaction (without it, Django raises `TransactionManagementError`).

**Why validate before the transaction:** it needs no DB, so it keeps SQLite's write lock short.

### Behaviour under the three failure modes

| Failure mode | What happens |
|---|---|
| Response lost after commit, tool resends | Every row already exists with identical data, so every record is `existed` (200) with the **same id** as the first time. |
| Tool crashes and resends its last batch | If the first request committed, the result is the same as above. If it did not commit, it rolled back completely, so the resend returns `created`. Both are correct. |
| Two workers send the same batch in parallel | **SQLite** (IMMEDIATE): the second transaction waits for the write lock (`timeout`), then sees the committed rows and returns `existed` with the same ids. **Postgres:** B's INSERT blocks on the unique index until A commits, then raises `IntegrityError`. The savepoint rolls back only that insert, B re-fetches A's row, and returns `existed`. Either way there is exactly one row. |

The same key twice **within one batch**: the second occurrence is `existed` if its data is identical, otherwise `conflict`.

### `Idempotency-Key` header? No.
The natural key `(clinic_id, source_id)` stays stable across retries, workers and re-chunked batches. An Idempotency-Key only dedupes *identical requests* and needs a response store. It could be added later only to replay byte-identical responses for audit.

---

## 4. Changed data on resend: **reject with `conflict` (409), never overwrite** (D1)

- Identical (validated) data gives `existed` / 200 with the existing id and no write (`updated_at` does not change).
- Different data gives `failed` / 409 / `conflict`. The result includes the **existing id** and the list of differing **field names**. The stored record is not touched.
- For patients, a different `owner_source_id` is a conflict too. The owner is resolved first: if the new owner does not exist, the result is `owner_not_found` (422).
- **Why:** we cannot tell "the legacy system has a newer value" from "a vet nurse fixed this record in Provet yesterday". Silently overwriting the second case corrupts live data, and that is worse than a duplicate. A conflict is loud, safe and reversible: nothing is lost, and the tool can report it.
- **Trade-off (in README):** legitimate deltas that change a record also come back as `conflict`. How deltas should be applied is an open question for the migration team. Options, as next steps: an explicit update endpoint or `mode=update`, an optional `source_updated_at` with a "never overwrite a record edited in Provet" rule, or a per-clinic "import locked" flag at cutover.

---

## 5. API spec

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/clients/bulk` | Import up to 500 clients |
| POST | `/api/patients/bulk` | Import up to 500 patients |

### Request (clients)
```json
{ "records": [
  { "clinic_id": "kettu-espoo", "source_id": "C-1001", "first_name": "Aino", "last_name": "Virtanen", "email": "aino@example.fi" },
  { "clinic_id": "kettu-espoo", "source_id": "C-1002", "first_name": "Mikko", "last_name": "Korhonen" },
  { "clinic_id": "kettu-turku", "source_id": "C-1001", "first_name": "", "last_name": "Laine" }
]}
```

### Request (patients)
```json
{ "records": [
  { "clinic_id": "kettu-espoo", "source_id": "P-77", "name": "Musti", "species": "dog", "date_of_birth": "2019-04-02", "owner_source_id": "C-1001" },
  { "clinic_id": "kettu-espoo", "source_id": "P-78", "name": "Mirri", "species": "cat", "owner_source_id": "C-9999" }
]}
```

### Response: `207 Multi-Status` (whenever the batch was processed, even if every record succeeded)
```json
{
  "results": [
    { "index": 0, "clinic_id": "kettu-espoo", "source_id": "C-1001", "status": "created", "status_code": 201, "id": 17 },
    { "index": 1, "clinic_id": "kettu-espoo", "source_id": "C-1002", "status": "failed",  "status_code": 409, "id": 12,
      "error": { "code": "conflict", "message": "Record already exists with different data.", "fields": ["last_name"] } },
    { "index": 2, "clinic_id": "kettu-turku", "source_id": "C-1001", "status": "failed",  "status_code": 400, "id": null,
      "error": { "code": "validation_error", "message": "Invalid record.", "fields": { "first_name": ["This field may not be blank."] } } }
  ],
  "summary": { "total": 3, "created": 1, "existed": 0, "failed": 2 }
}
```
- `results` are in **request order**. `index` matches each result to its record even if keys repeat or are missing.
- `status` is `created` | `existed` | `failed`, the three outcomes the brief names. `status_code` and `error.code` say why.
- Always returning 207 for a processed batch keeps the tool's parsing uniform: one response shape, and the per-record codes decide.

### Per-record status codes
| `status_code` | `status` | `error.code` | When |
|---|---|---|---|
| 201 | created | — | New record saved. |
| 200 | existed | — | Same key, identical data. Same id as the first time. |
| 400 | failed | `validation_error` | Missing or blank required field, bad email or date, too long. `fields` gives details. |
| 409 | failed | `conflict` | Same key, different data. `id` is the existing record, `fields` lists what differs. Nothing written. |
| 422 | failed | `owner_not_found` | (patients) no client with `owner_source_id` in the patient's clinic. |
| 500 | failed | `internal_error` | An unexpected DB error on this record (logged). Safe to retry. |

### Request-level status codes
| Code | When |
|---|---|
| **207** | Batch processed. Read each record's `status_code`. |
| 400 | Malformed envelope: invalid JSON, `records` missing, not a list, or empty. Nothing processed. |
| 413 | More than 500 records. Nothing processed. |
| 500 / 503 | Whole batch failed (for example DB lock timeout). Nothing committed, so **safe to resend**. |

**Retry rule for the tool:** on a network error or a 5xx, resend the whole batch. Within a 207, records with 500 can be resent. 400, 409 and 422 need a fix or a human decision first. Resending them unchanged gives the same answer.

---

## 6. SQLite vs PostgreSQL (D4: SQLite)

| Aspect | SQLite | PostgreSQL |
|---|---|---|
| Uniqueness guarantee | Real UNIQUE index. | Same. |
| Concurrency | One writer at a time. Concurrent requests serialize: correct, not parallel. | Row-level locks. The same key blocks until the first commits, then raises `IntegrityError`. |
| Pitfall | Django's default DEFERRED transactions return `database is locked` **immediately**. Fix: `OPTIONS = {"transaction_mode": "IMMEDIATE", "timeout": 20}` (Django 5.1+). | Deadlocks if batches lock keys in different orders. Fixed by sorting (next step). |
| Tests | The default in-memory test DB breaks with threads. Use `TEST: {"NAME": BASE_DIR / "test_db.sqlite3"}` and `django_db(transaction=True)`. | Works with threads, and really exercises the `IntegrityError` path. |
| Reviewer setup | Nothing extra. | Docker, a compose file, psycopg, wait-for-db. Risk: Docker not running, port taken. |

**Time delta:** Postgres costs about **+30 to 45 minutes** (25 to 35% of the box). The correctness guarantee (UNIQUE) is the same on both, and the code has no SQLite-only features. README line: *"Production would use PostgreSQL. The same constraints and code apply. Concurrent writers then run in parallel, and the savepoint + IntegrityError branch handles the race (covered here by a deterministic test)."*

---

## 7. Test plan (pytest + pytest-django)

MUST (9 tests, with parametrize where it fits):

| # | Test | Req |
|---|---|---|
| T1 | Client batch of new records: request 207, each record 201 `created`, ids returned in request order, rows in DB. | 1 |
| T2 | Mixed batch (valid + blank `first_name` + bad email + missing `clinic_id`): valid ones 201, bad ones 400 `validation_error` with `fields`, request 207. | 1 |
| T3 | Envelope (parametrized): `records` missing, not a list, empty → 400. 501 records → 413. No rows written. | 1 |
| T4 | Patient batch, one owner missing: that one 422 `owner_not_found`, the others 201 with the right owner FK. | 2 |
| T7 | Same `source_id` for two different clinics **in one batch** → two rows, both 201. | A1, D2 |
| T8 | Resend an identical batch (parametrized: clients, patients) → all 200 `existed`, **same ids**, same row count, `updated_at` unchanged. | 3 |
| T10 | Same key twice in one batch: identical → second is 200 `existed`. Different → second is 409 `conflict`. One row. | 3, 4 |
| T11 | **Concurrent duplicates:** 8 threads post the same client batch at the same time (barrier), 5 iterations → exactly N rows, the same id per key in every thread, exactly one 201 per key, the rest 200. | 3, 5 |
| T13 | **Race branch, deterministic:** monkeypatch the pre-select to miss while the row exists → INSERT hits `IntegrityError` → 200 `existed` with the existing id, and the next record in the same batch is still created. | 3, 5 |
| T14 | Resend with a changed `last_name` → 409 `conflict`, existing id, `fields == ["last_name"]`, the DB still holds the old value. | 4 |

SHOULD (only if a checkpoint is hit early): T6 owner only in another clinic → 422. T12 concurrent patients. T15 patient resent with a different (existing) owner → 409. T16 concurrent requests with **different** data for the same key → exactly one 201, the other 409, one row.

**Writing the concurrency test reliably (T11):** `@pytest.mark.django_db(transaction=True)`, a file-based test DB, `threading.Barrier(n)`, an `APIClient` per thread, `connection.close()` in `finally`, collect results, then `join()` and assert on DB counts **and** ids. On SQLite, IMMEDIATE serializes the threads, so T11 never reaches the `IntegrityError` branch. **T13 covers it.** Fallback if T11 is flaky at 1:05: call the service function from the threads instead of going through HTTP.

---

## 8. Project layout and commands

```
manage.py
requirements.txt     # Django>=5.2,<6.0 ; djangorestframework>=3.16,<4 ; pytest>=8 ; pytest-django>=4.9
pytest.ini           # DJANGO_SETTINGS_MODULE=config.settings, testpaths = tests
config/              # settings.py (SQLite IMMEDIATE + timeout + TEST NAME), urls.py
importer/
  models.py  serializers.py  services.py  views.py  urls.py  migrations/
tests/
  conftest.py  test_clients.py  test_patients.py  test_idempotency.py  test_concurrency.py
docs/architecture.md  docs/plan-review.md  docs/part2-reply.md
README.md  AI_Log.md
```

- Logic lives in `services.py` (plain functions, testable without HTTP). Views are thin.
- Serializers are plain `serializers.Serializer`, **not** `ModelSerializer`. A ModelSerializer would add a unique validator that rejects every resend.

**README commands:**
```
# once
python -m venv .venv
# macOS/Linux: source .venv/bin/activate     Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate

# start the service
python manage.py runserver

# run the tests
python -m pytest
```
`.gitignore`: `.venv`, `db.sqlite3`, `test_db.sqlite3`, `__pycache__`.

---

## 9. Part 2 outline (notification after client creation)

> **Target design, not built.** The prototype makes no notification call and has no outbox. With a plain "save, then call", a failed call is lost, and a rerun cannot recover it. The reply actually sent (`docs/part2-reply.md`) says this. The outbox below is listed in the README under "What I would do next".

- **What the tool gets back:** the normal per-record result, 201 `created` with the id. The client *is* saved, and the notification is a follow-up job, not part of the import result. A notification failure never turns a record into `failed`.
- **Mechanism, transactional outbox:** in the same DB transaction that creates the client, we also save an "outbox" row ("send welcome email for client 17"). Both are saved or neither. A background worker sends pending rows and marks them sent.
- **Will it be lost? No.** A failed call leaves the row pending, and the worker retries with backoff. After N failures it is flagged for a person. A server crash does not lose it either, because the row is in the database.
- **At-least-once:** in rare cases the email could be sent twice (sent, then a crash before it was marked sent). The receiving service dedupes on the event id.
- **Rerun:** an existing client returns `existed` (or `conflict`). Only `created` writes an outbox row, so a rerun **does not send a second welcome email**.
- **Business flag:** migrated clients are *existing* customers. Should they get a "welcome" email at all? Agree on a "suppress notifications during migration" switch with the clinics.

---

## 10. Out of scope (one README line each)

- **Owners after their patients, or in the same request:** process clients before patients in a combined request. Across requests, park orphan patients as `pending_owner` and link them when the owner arrives. Today they return 422 and can safely be resent later.
- **Throttling:** batch cap (done), per-clinic DRF throttling returning `429 Retry-After`, and the tool backs off exponentially with jitter.
- **Progress across multi-day runs:** an `ImportRun`/`ImportBatch` table keyed by a tool-supplied run id, with counts and a `GET` status endpoint. Idempotency makes overlapping resends harmless.

---

## 11. Risks and pitfalls for the implementer

1. **SQLite DEFERRED transactions** give an instant `database is locked`. Set `transaction_mode: "IMMEDIATE"` and `timeout`.
2. **In-memory test DB with threads** gives flaky lock errors. Use a file-based `TEST.NAME`.
3. **`TestCase` in concurrency tests** never commits, so the threads cannot see the data. Use `transaction=True`.
4. **Thread DB connections not closed** lock the file or break teardown. Close them in `finally`.
5. **`IntegrityError` caught without a savepoint** breaks the outer transaction. Always wrap the INSERT in a nested `atomic()`.
6. **Treating every `IntegrityError` as a duplicate:** only report `existed` or `conflict` if the re-fetch finds the row. Otherwise `internal_error`.
7. **Whole-list serializer validation** fails the whole batch on one bad record. Validate per record.
8. **False conflicts:** comparing raw input to DB values (`""` vs `None`, `str` vs `date`, untrimmed strings) turns every resend into a 409. Compare validated values. T8 guards this.
9. **`ModelSerializer`** adds a unique validator that rejects resends. Use a plain `Serializer`.
10. **A record with no or invalid `clinic_id`** must fail validation (400), never fall back to a default clinic. An unscoped lookup would merge clinics' data.
