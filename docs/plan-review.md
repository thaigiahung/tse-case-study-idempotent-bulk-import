# MIG-2318: Engineering Manager review of the architecture and the build plan

Reviewer role: Engineering Manager. Input: the brief (PDF) and `docs/architecture.md`.

> **Superseded in part by Hung's decisions (see `docs/architecture.md` v2, D1–D5):**
> - Changed data now gives **409 `conflict`**, not `updated` (this overrides the "Keep" in 1.2).
> - `clinic_id` moves into each record.
> - The request returns **207**, with a `status_code` per record.
> - Every PR goes through `/code-review` and the findings are fixed before it is pushed.
>
> All other EM changes are accepted. The estimates still hold: the per-record status codes and `clinic_id` validation add about 3 minutes, and conflict-instead-of-update saves about 2.
Constraint: one engineer plus an AI assistant, **about 120 minutes, hard stop**. Reviewers run the README's start and test commands exactly as written, then we walk through the code in a 10-minute interview.

---

## 1. Verdict

**Approve with changes.** The design is sound and covers every requirement. The core idea is right: the `(clinic_id, source_id)` unique constraint is the guarantee, and everything else turns a constraint hit into a clean per-record answer. It is about **15 to 20 minutes over-scoped** for a 2-hour box, and the architect's own budget has only a 10-minute buffer and no time for a clean-venv check of the README commands. Below I cut the parts that do nothing on SQLite or that we cannot test, keep everything the brief asks for, and leave a 17-minute buffer.

### 1.1 Requirement coverage

| Requirement | Covered? | Notes |
|---|---|---|
| 1. Batches with a result per record | Yes | `results[]` in request order, with `index`, `status`, `id` and `error.code`. Partial failure returns 200. Good. |
| 2. Patients need an existing owner, the rest of the batch goes through | Yes | `owner_not_found` per record, and the outer transaction is not rolled back. |
| 3. Retrying is always safe, one after another or at the same time, with the same ids | Yes | Unique constraint, IMMEDIATE transactions, and the savepoint fallback. Proven by T8 to T13. |
| 4. Changed data on resend: decide and explain why | Yes | Update, legacy wins, reported as `updated`. The reasoning (deltas carry real changes) is correct and easy to defend. |
| 5. Tests that prove it, including concurrent duplicates | Yes | T11 (threads) and T13 (the race branch, made deterministic). Not only the happy path. |
| Part 2: notification reply | Yes | Outbox, at-least-once delivery, a rerun does not send the email again, and the "do not welcome migrated clients" flag. This is a strong outline. |
| Deliverables: code + tests, README with install, start and test commands, AI usage, what next, Part 2 | Mostly | **Gap:** the plan has no step that checks the README commands on a clean venv / fresh clone, and no time for it. That is the single most likely way to fail review day. Added as a MUST task (#13). **Gap:** the AI usage section needs to be fed from `AI_Log.md` *while* building, not reconstructed at the end. |
| Out of scope: one or two lines each | Yes | Section 10 is ready to paste into the README. |

### 1.2 Decisions I am challenging

| Choice | Decision | Why |
|---|---|---|
| **`updated` status and update-on-resend** | **Keep.** | The brief names three outcomes. `updated` is a fourth, but requirement 4 explicitly asks us to decide, and "legacy is the source of truth until cutover, deltas carry changes" is the most defensible answer. The cost is one field-compare helper plus one test. The README must say in one line: *"`updated` is a kind of already existed: same record, same id, the stored data was changed to match the legacy system."* Keep the last-write-wins caveat and `source_updated_at` as next steps. **Patient owner re-pointing** costs nothing extra, because the owner is resolved before the lookup anyway, but its test (T15) is SHOULD, not MUST. |
| **Custom `serve` management command** | **Drop.** | The brief allows "plus anything we need to install first". `python manage.py migrate` is a setup step, so put it in Prerequisites and make the start command plain `python manage.py runserver`. A custom command that wraps `runserver` adds a file to explain, and the autoreloader re-runs it in a child process, so `migrate` runs twice. That is harmless, but it is one more thing a reviewer can ask about. Zero code is better than 10 lines here. |
| **16 tests** | **Cut to 9 MUST tests** (about 13 cases with `parametrize`) **+ 3 SHOULD.** | Merge T4+T5, run T8+T9 as one test parametrized over clients and patients, and reduce T3 to one parametrized test. Drop T16: T13 already depends on the constraint raising `IntegrityError`, so it proves the constraint exists. T12 is redundant if both endpoints share one generic upsert helper (they should), so it is SHOULD. T6/T7 (clinic isolation) and T15 (owner change) are SHOULD. Fewer, sharper tests are also easier to walk through. |
| **Savepoint + `IntegrityError` path** | **Keep, with T13.** | On SQLite with IMMEDIATE this branch never runs under real concurrency, but it is about 8 lines. It is what makes the code correct on Postgres, and it is the strongest "why it is correct" answer in the interview. T13 (monkeypatch the pre-select to miss) is the only test that reaches it, so keep T13 as MUST. Be ready to say in one sentence why T11 alone does not reach it. |
| **`select_for_update()`** | **Drop.** | It does nothing on SQLite. Code we cannot test and that does nothing on the chosen DB is a liability in a walkthrough. Use a plain `.filter(...).first()`. Mention the row lock as a Postgres next step. |
| **Sorting records by `source_id`** | **Drop.** | It only prevents deadlocks on Postgres. It is also a bug trap: records that fail validation may have no `source_id` (or not a string), so the sort key can raise before validation reports a clean error. Process in request order. Postgres next step. |
| **Validation inside the transaction** | **Change.** | Validate every record with its own serializer **before** opening `transaction.atomic()`, which needs no DB access, and run only owner resolution and upserts inside. That keeps the SQLite write lock short and makes the service read in two clean phases. |
| **SQLite `transaction_mode="IMMEDIATE"` (Django 5.1+)** | **Keep. Pin versions.** | This is the right fix for the instant `database is locked` problem. Pin `Django>=5.2,<6.0` (5.2 LTS supports Python 3.10 to 3.13), `djangorestframework>=3.16,<4`, `pytest>=8`, `pytest-django>=4.9`. The README states "Python 3.10+ (developed on 3.13)". **Skip WAL**: IMMEDIATE + `timeout` is enough, and WAL adds `-wal`/`-shm` files and one more thing to explain. |
| **413 for more than 500 records** | Keep it if it is one line, otherwise use 400. | The envelope check is the same either way. |
| **`GET /api/health`** | **Drop.** | Not asked for. |
| **`clinic_id` in the URL** | **Keep.** | Scoping by clinic is a correctness concern: an unscoped `source_id` would *merge two clinics' clients*, which is worse than a duplicate. It costs one column and one path segment. Its test is SHOULD. |
| **`internal_error` branch** | Keep the 2 lines, no test. | It is a defensive fallback. Mention it, do not spend time testing it. |

### 1.3 SQLite vs Postgres

**I agree with SQLite, and I agree with the +30 to 45 minutes.** If anything the estimate is optimistic on the *reviewer's* side: Docker not running, port 5432 already taken, or an image pull on a slow network are all failures we cannot fix after we submit. The correctness guarantee, a UNIQUE index, is the same on both, and T13 covers the Postgres-only code path without needing Postgres. Spending 25 to 35 percent of the box on infrastructure would come straight out of tests and Part 2, which is exactly what the brief warns against. Postgres + docker-compose goes on the "What I would do next" list.

### 1.4 Risk for the 10-minute walkthrough

These are the parts that are hard to explain. Prepare a 2-sentence answer for each, and put the same answers in a short README section, "Why this is correct", so it doubles as the walkthrough script:
1. Why the DB constraint, not an app-level check, is the guarantee.
2. IMMEDIATE vs DEFERRED on SQLite (why the default gives `database is locked` immediately).
3. Why the INSERT is wrapped in a nested `atomic()` (the savepoint).
4. Why T11 passes on SQLite without reaching the race branch, and how T13 covers it.
5. Why there is no `Idempotency-Key` (the natural key survives re-chunked batches).

---

## 2. Task breakdown

Estimates assume an AI assistant writes first drafts and the engineer reviews every diff.

| # | Task | Est. (min) | Priority | Notes |
|---|---|---|---|---|
| 1 | Project scaffold + settings | 8 | MUST | venv, pinned `requirements.txt`, `startproject config`, `startapp importer`, DRF in `INSTALLED_APPS` (keep the default `auth`/`contenttypes`, which DRF needs), `DATABASES.OPTIONS = {transaction_mode: IMMEDIATE, timeout: 20}`, `TEST.NAME = BASE_DIR/"test_db.sqlite3"`, `pytest.ini` (`DJANGO_SETTINGS_MODULE`, `testpaths = tests`), `.gitignore` (db files, `.venv`). Write the README's install, start and test commands **now**, so every later run uses them. Commit. |
| 2 | Models + migration | 5 | MUST | `Client`, `Patient`, `UniqueConstraint(clinic_id, source_id)` on both, FK `owner` with `PROTECT`, `created_at`/`updated_at`. `makemigrations`, then read the generated migration and check that the constraints are in it. |
| 3 | Serializers / validation | 6 | MUST | Two plain `serializers.Serializer` input classes (not ModelSerializer: a ModelSerializer adds a unique validator that would fail resends). `email` with `allow_blank` and `allow_null`, `""` normalised to `None`. `date_of_birth` optional. Strings trimmed by DRF's default `trim_whitespace`. |
| 4 | Bulk service logic | 16 | MUST | One generic `upsert_batch(model, clinic_id, records, resolve)` in `services.py`. Phase 1: validate each record (no DB). Phase 2, in `atomic()`: resolve the owner, `filter().first()`, otherwise INSERT in a nested `atomic()`, catch `IntegrityError`, re-fetch, otherwise `internal_error`. Compare **validated** values with the model's values, then `existed` or `updated` (with `save(update_fields=...)`). No sorting, no `select_for_update`. |
| 5 | Views / URLs | 8 | MUST | Two thin `APIView`s. Envelope check (`records` is a list, 1 to 500 items, otherwise 400/413), call the service, shape `results` + `summary`. `clinic_id` regex in the URL pattern. Includes one manual curl smoke test (POST twice, same ids). |
| 6a | Tests: concurrency (T11, T13) | 14 | MUST | **Written first among the tests (riskiest).** T11: 8 threads, `threading.Barrier`, an `APIClient` per thread, `connection.close()` in `finally`, 5 iterations, `django_db(transaction=True)`. Assert the row count, one id per `source_id` across threads, and exactly one `created` per record. T13: monkeypatch the pre-select to miss, assert `existed` with the existing id, and that the next record in the same batch is still created. |
| 6b | Tests: sequential idempotency (T1, T8/T9, T10) | 6 | MUST | Create returns ids in request order. Resending an identical batch gives all `existed`, the **same ids**, the same row count and an unchanged `updated_at` (parametrized over clients and patients). The same `source_id` twice in one batch gives one row. |
| 6c | Tests: owner missing / partial failure (T4+T5, T2) | 5 | MUST | A patient batch where one owner is missing: that record is `owner_not_found`, the others are `created`, and the FK is correct. A client batch with a blank name and a bad email: those are `validation_error` with `fields`, the valid ones are created, HTTP 200. |
| 6d | Tests: changed data (T14) | 4 | MUST | Resend with a changed `last_name`: `updated`, the same id, the new value in the DB. An unchanged record in the same batch is `existed`. |
| 6e | Tests: validation / envelope (T3) | 3 | MUST | One parametrized test: `records` missing, not a list, empty → 400. 501 records → 413. No rows written. |
| 7 | Tests: clinic isolation (T6+T7) | 4 | SHOULD | The same `source_id` in two clinics gives two rows. An owner that exists only in another clinic gives `owner_not_found`. |
| 8 | Test: patient owner change (T15) | 3 | SHOULD | The owner moves to an existing client: `updated`. The new owner is missing: `failed`, and the row is unchanged. |
| 9 | Test: concurrent patients (T12) | 3 | SHOULD | Redundant if the helper is generic. Add it only with spare time. |
| 10 | Example JSON files + curl examples | 3 | SHOULD | `examples/clients.json`, `examples/patients.json`, used as `curl.exe ... --data @examples/clients.json`. This avoids quoting JSON by hand in PowerShell. Without it, the README shows a single bash `curl` example. |
| 11 | README | 12 | MUST | Prerequisites (Python 3.10+, venv, `pip install -r requirements.txt`, `python manage.py migrate`), the start command, the test command, the API shape with one example, assumptions (A1 to A6), the changed-data policy and why, "Why this is correct" (the 5 points in section 1.4), out of scope (section 10 of the architecture), AI usage and corrections (from `AI_Log.md`), what I would do next (section 3 below). |
| 12 | Part 2 reply | 10 | MUST | The brief says about 15 minutes. 10 is enough because architecture section 9 is already an outline. Plain language, no code, at most half a page, answering the 3 questions in order. Put it in the README or in `docs/part2-reply.md`, linked from the README. |
| 13 | Final verification on a clean venv | 6 | MUST | `git clone` into a temp folder, then run the README commands **exactly as written**: new venv, install, migrate, `python -m pytest` (3 runs, all green), start the server, POST once. Fix any wording drift. |
| 14 | Buffer | 17 | MUST | Debugging, SQLite locking surprises, README fixes. SHOULD items may use it only while 10 or more minutes of buffer remain. |
| | **MUST total (excluding buffer)** | **103** | | **103 + 17 buffer = 120.** SHOULD items (13 min) only if a checkpoint is met early. |

---

## 3. Cut list: "What I would do next"

These can go straight into the README.

- **PostgreSQL + docker-compose.** SQLite was chosen for zero-setup review. Next I would add a compose file and run the same test suite on Postgres, where the concurrent test actually reaches the `IntegrityError` race branch rather than relying on the deterministic test.
- **Row locks and key ordering on Postgres.** These are no-ops on SQLite, so they were left out. On Postgres I would add `select_for_update()` on the existing-row lookup and sort the batch by `source_id`, so concurrent batches lock rows in the same order and cannot deadlock.
- **Protection against stale updates.** Last write wins today, so an old batch retried after a newer delta can bring back old data. I would accept an optional `source_updated_at` per record and skip the update (return `existed`) when it is older than the stored value.
- **Freeze imports at cutover.** After go-live, clinic staff edit records in Provet and the migration must not overwrite them. I would add a per-clinic "import locked" flag that turns updates into `failed/import_locked`.
- **Notification outbox (Part 2).** Only described, not built. I would add an `Outbox` row in the same transaction as each `created` client, plus a worker with retries, backoff and a dead-letter list. Only `created` writes an event, so reruns never send the email twice.
- **Owners arriving after their patients, or in the same request** (out of scope). I would process clients before patients in a combined request, and park orphan patients as `pending_owner`, linking them when the owner arrives. Today they fail and can safely be resent later.
- **Throttling** (out of scope). I would add per-clinic rate limits (DRF throttling) returning `429` with `Retry-After`, and the tool would back off exponentially with jitter. The batch size cap (500) is already in place.
- **Progress across multi-day runs** (out of scope). I would add an `ImportRun`/`ImportBatch` table keyed by a tool-supplied run id, with per-batch counts and a `GET` status endpoint. Idempotency already makes overlapping resends harmless.
- **Authentication.** There is no auth in this prototype. In production I would derive the clinic from the migration credential instead of trusting the URL.
- **Batch performance.** Today it runs one SELECT and at most one write per record, which is fine for 500. Next I would prefetch the existing rows and owners for the whole batch in 2 queries, with the same constraint as the safety net.
- **More tests** (if cut during the build). Concurrent patient batches, clinic isolation, and owner re-pointing. A multi-process test over real HTTP (live server) instead of threads.
- **CI.** A GitHub Actions matrix (Windows, macOS, Linux × Python 3.10 to 3.13) running the exact README test command.
- **Operability.** Structured logs with a request id and per-batch counts, a health endpoint, and metrics for `failed`/`internal_error` rates.
- **Not planned: `Idempotency-Key` header.** It only dedupes identical requests, and the natural key already covers re-chunked batches. I would add it only to replay byte-identical responses for audit.

---

## 4. Build order and schedule

The guiding rule: **the riskiest unknown first** (SQLite concurrency), and **documents before polish**. Commit at every checkpoint, so the git history also shows the build order.

| Time | Work | Checkpoint (must be true before moving on) |
|---|---|---|
| 0:00 to 0:08 | #1 Scaffold + settings + README commands skeleton | **CP1 (0:08):** `pip install -r requirements.txt` works in a fresh venv. `python manage.py check` is clean. `python -m pytest` runs (exit code 5, "no tests", is fine). Commit. |
| 0:08 to 0:19 | #2 Models + migration, #3 Serializers | The migration contains both `UniqueConstraint`s. |
| 0:19 to 0:35 | #4 Service | |
| 0:35 to 0:43 | #5 Views/URLs + curl smoke | **CP2 (0:43):** POST clients twice gives `created`, then `existed` with the same ids. A patient with a missing owner gives `failed/owner_not_found` while the others are created. Commit. **If later than 0:55:** drop all SHOULD items now. |
| 0:43 to 0:57 | #6a Concurrency tests (T11, T13) | **CP3 (0:57):** T11 green 3 runs in a row. **If T11 is still red at 1:05:** have the threads call `services.upsert_batch` directly instead of going through `APIClient` (that removes the test client from the equation). It still proves concurrent duplicates cannot create rows. Write down the change in `AI_Log.md`/README. |
| 0:57 to 1:15 | #6b to #6e remaining MUST tests | **CP4 (1:15):** all 9 MUST tests green, 3 runs in a row. Commit. **Feature freeze: no new code after 1:15, whatever its state.** If behind, cut in this order: T3 → T14's second half → T13 (and document the race branch as "reasoned, not tested"). Never cut T11, T8/T9 or T4+T5. |
| 1:15 to 1:27 | #11 README | Every command in it has already been run at least once. |
| 1:27 to 1:37 | #12 Part 2 reply | Half a page, answers the 3 questions in order, no code. |
| 1:37 to 1:43 | #13 Clean-clone verification | **CP5 (1:43): shippable.** A fresh clone, a new venv, and the README commands as written: tests green, server starts, one POST works. Commit. |
| 1:43 to 2:00 | #14 Buffer, then SHOULD items #7 → #8 → #10 → #9 | Only start a SHOULD item if 10 or more minutes remain. **Rerun #13 after any change. Code freeze 1:55, final commit and push by 2:00.** If we stop unfinished, the README's "What I would do next" must match what was actually cut. |

---

## 5. Top 5 schedule risks

| # | Risk | Likelihood / impact | Mitigation |
|---|---|---|---|
| 1 | **SQLite locking in the concurrency test** (`database is locked`, `database table is locked`, hangs at teardown) eats 30 minutes or more. | High / High | Set all four settings in step #1 (IMMEDIATE, `timeout`, file-based `TEST.NAME`, `transaction=True`) and close connections in `finally`. Write T11 **first** among the tests, right after CP2. Fallback at 1:05: call the service from the threads. Timebox debugging to 10 minutes before switching. |
| 2 | **False `updated` on an identical resend** because of type or normalisation mismatches (`""` vs `None` email, `str` vs `date`, untrimmed strings). This breaks requirement 3 ("same ids, nothing changed") in a subtle way. | Medium / High | Compare only serializer-validated values against model attribute values in one small helper. T8 asserts `existed` **and** an unchanged `updated_at`, so the bug cannot hide. |
| 3 | **The README commands fail on the reviewer's machine**: `migrate` not run, `python` vs `python3`, PowerShell's `curl` alias, versions not pinned, a Python older than 3.10. | Medium / Very high (first impression) | Keep `migrate` in Prerequisites (do not hide it). Activate the venv first, so `python` works on every OS. Pin versions. Use `curl.exe` or JSON-file examples. Make the clean-clone check (#13) a MUST and repeat it after any late change. |
| 4 | **AI scope creep and code we cannot explain.** The assistant adds a health endpoint, sorting, `select_for_update`, WAL, Docker, extra abstractions, or tests that pass for the wrong reason. | High / Medium (hurts the walkthrough) | This cut list is the scope contract. Review every AI diff before accepting it. Delete code that does nothing on SQLite. Record each correction in `AI_Log.md` as it happens (that also feeds the README section). |
| 5 | **Documents squeezed at the end.** README and Part 2 are rushed or missing, but they are 3 of the 5 deliverables. | Medium / High | Hard feature freeze at 1:15. Write the README commands in step #1. Paste out of scope and next steps from this review and the architecture doc. Draft Part 2 from architecture section 9. If coding is badly behind, write Part 2 at 1:15 regardless of where the code is. |
