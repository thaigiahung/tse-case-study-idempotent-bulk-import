# AI Log — Idempotent Bulk Import (MIG-2318)

A running record of how AI tools (Claude Code, Opus 5.5) were used on this case study: my prompts, the AI's output, my decisions, and the corrections I made. It feeds the README section "How I used AI tools, and what I had to correct".

---

## Entry 1 — Read the brief and plan with two subagents

**My prompt (summary):**
> Read the requirement `tse-case-study-idempotent-bulk-import.pdf`. We need to implement it within 2 hours. Pass the content to 2 subagents:
> 1. **Solution Architect**: design the architecture (model, API specs, tests, ...) so it fits the time. Use Django REST Framework. Compare SQLite and PostgreSQL: will PostgreSQL take more time?
> 2. **Engineering Manager**: check the solution and estimate each task to see whether it fits. Move items that can wait to a later phase (these become "What I would do next").
> Record my prompts, decisions and feedback in AI_Log.md so we can summarize at the end.

**What the AI did:**
- Read the 2-page PDF and pulled out the requirements: per-record result, owner must exist, retries safe (also concurrent), a policy for changed data, tests that prove it, Part 2 written reply, out-of-scope items.
- Ran the Solution Architect subagent, then the Engineering Manager subagent on the architect's output (in that order, because the EM reviews the design).

**Output:** see `docs/architecture.md` and `docs/plan-review.md`.

### Solution Architect: key proposals (`docs/architecture.md`)
- **Identity:** a record is identified by `(clinic_id, source_id)`. The clinic comes from the URL: `POST /api/clinics/{clinic_id}/clients/bulk` and `/patients/bulk`. There is no Clinic table and no auth.
- **Duplicate guard:** a database unique constraint on `(clinic_id, source_id)` for both Client and Patient. Patient has a foreign key to Client.
- **Insert pattern:** one transaction per request, with records sorted by `source_id`. Per record: look up, try the insert inside a savepoint, and if a duplicate-key error comes back, re-fetch the existing row.
  - `bulk_create(ignore_conflicts)` was rejected because under concurrency both requests report "created".
  - `update_or_create` was rejected because it cannot tell "existed" from "updated".
- **No Idempotency-Key header:** the natural key also catches the same record arriving in a different or re-chunked batch.
- **Changed data on resend:** update the record (the legacy system is the source of truth during migration), with status `updated` and the same id.
- **Response:** HTTP 200 with one result per record (`index`, `source_id`, `status`, `id`, `error`) plus a summary. Statuses are `created`, `existed`, `updated` and `failed`. Batches over 500 records get 413.
- **Tests:** 16 cases with pytest-django. The concurrency tests use a thread barrier, real committed transactions and a file-based SQLite test database.
- **SQLite vs PostgreSQL: SQLite.** The unique constraint works the same on both. SQLite needs `transaction_mode: IMMEDIATE` and `timeout: 20` (Django 5.1+). PostgreSQL would cost an estimated **30–45 extra minutes** (Docker compose, psycopg, waiting for the database, Windows friction), which is 25–35% of the time box. The README will say production would use PostgreSQL with the same constraints.
- **Part 2:** a transactional outbox gives at-least-once delivery. The tool gets `created`, the notification is not lost, and a rerun returns `existed` without sending a second email.

### Engineering Manager: review (`docs/plan-review.md`)
**Verdict: approve with changes.** The design covers every requirement, but it is about 15–20 minutes over-scoped and has no time to check the README commands on a fresh clone.

**The EM's corrections to the architect's design** (this is where AI output got challenged):
| Architect proposed | EM decision | Reason |
|---|---|---|
| Custom `serve` command that runs migrate + runserver | Drop it: `migrate` goes in the install steps, start with `runserver` | Zero code beats 10 lines; the autoreloader would run migrate twice |
| `select_for_update()` | Drop it (Postgres next step) | Does nothing on SQLite, so it can't be tested |
| Sort the batch by `source_id` | Drop it (Postgres next step) | Only prevents Postgres deadlocks; crashes on a record with no `source_id` |
| Validate records inside the transaction | Validate before the transaction | Holds the SQLite write lock for less time |
| 16 tests | 9 MUST (about 13 cases with parametrize) + 3 SHOULD; drop T16 | T13 already proves the constraint exists |
| WAL journal mode (optional) | Skip it | IMMEDIATE + timeout is enough |
| `GET /api/health` | Drop it | Not asked for |
| `updated` status, savepoint path + T13, IMMEDIATE, SQLite | **Keep** | Pin `Django>=5.2,<6` and `djangorestframework>=3.16`; Python 3.10+ |

**Estimate:** MUST tasks are 103 min + 17 min buffer = 120 min. SHOULD items add 13 min, only if a checkpoint is hit early. The EM agrees with SQLite and the +30–45 min estimate for PostgreSQL.

**Schedule:** scaffold until 0:08, then models and serializers, service until 0:35, views until 0:43. Concurrency tests come first among the tests, until 0:57. The other MUST tests run until 1:15, which is the **feature freeze**. Then README until 1:27, Part 2 until 1:37, a fresh-clone check until 1:43, then buffer.

**Cut list for "What I would do next":** PostgreSQL + docker-compose; row locks and key ordering; `source_updated_at` so an old retried batch can't overwrite newer data; a per-clinic import lock at cutover; the notification outbox (described in Part 2, not built); owners arriving after their patients; throttling with 429; an import-run progress table; auth; loading a batch in fewer queries; the deferred tests and a multi-process HTTP test; CI; logs and metrics. No Idempotency-Key header, with the reason.

**My decisions / feedback:** see Entry 2.

---

## Entry 2 — My review of the design: corrections to the AI's proposals

**My prompt (verbatim intent):**
> - *`updated` status and update-on-resend:* this is dangerous if the data was updated by someone in Provet. If we then receive the migration request with different data and override it, it may cause an incident. Return an error in this case, and note in the assumptions that this case needs more clarification.
> - *`clinic_id` in the URL:* it should be inside the body, in each patient or owner object. If it is in the URL, we have to split into multiple requests.
> - *Response code should be 207.* Inside each object, return its own status code (200/400/...) and the error code. Returning 200 at the top level when records underneath have errors is confusing.
> - Use SQLite.
> - Each PR must go through `/code-review`, and the coding agent must fix the findings before pushing and creating the PR.

**What I corrected in the AI's output, and why:**
| # | AI proposed (architect, and the EM agreed) | My decision | Why |
|---|---|---|---|
| D1 | Changed data on resend: **overwrite** ("legacy wins"), status `updated` | **Reject with 409 `conflict`**. Return the existing id and the differing fields. Write nothing. Flagged as an open question for the migration team. | Both agents assumed the legacy system is always right. After a clinic goes live, staff edit records in Provet, and a silent overwrite would corrupt live medical and billing data. A loud conflict is safe and reversible. Losing a delta is a smaller problem than overwriting a nurse's correction. |
| D2 | `clinic_id` in the URL path | **`clinic_id` in each record** | The migration tool can send one batch across clinics. A URL-scoped API would force it to split requests. |
| D3 | Top-level **200** with per-record status | **207 Multi-Status**, plus `status_code` (201/200/400/409/422/500) and `error.code` per record | A 200 that hides failures is misleading. Per-record HTTP-style codes are clear to the tool. |
| D4 | SQLite (recommended) | **SQLite**, confirmed | — |
| D5 | — | **Every PR: run `/code-review`, the coding agent fixes the findings, then push and open the PR** | A quality gate on AI-written code. |

**What the AI did:** rewrote `docs/architecture.md` as v2, one consistent spec with D1–D5 and the EM's accepted changes merged in. Added a note at the top of `docs/plan-review.md` on which parts are superseded.

**Effect on the design:**
- Per-record `status` stays `created` / `existed` / `failed` (the brief's three outcomes). `status_code` and `error.code` give the reason: 422 for a missing owner, 409 for a conflict.
- Test T14 now asserts a conflict and that the DB is unchanged.
- T7 (the same `source_id` in two clinics in one batch) is promoted to MUST.
- New SHOULD test T16: two concurrent requests with different data for the same key give exactly one 201 and one 409.

---

## Entry 3 — Commit the plan, then build with parallel Sonnet subagents

**My prompt:**
> Commit and push everything before starting. Then use subagents with the Sonnet 5.5 model to implement. We can use several subagents, each taking its own task, if the tasks are independent.

**What the AI did:**
- Committed and pushed the design docs and this log to `main` (`5272c3f`).
- Split the work so the agents could run in parallel. The build is a chain (scaffold → models → service → API), but the tests and the Part 2 reply do not depend on the code, so a fixed **contract** lets them start at the same time.
  - **Agent A (core, Sonnet):** two stacked PRs. PR1 `feat/scaffold-models` (into main): scaffold, settings, models, migration, serializers. PR2 `feat/import-api` (into PR1): service and views.
  - **Agent B (tests, Sonnet, separate worktree):** writes the tests **from the spec, not from A's code**, so they check the code independently. It does not change implementation code or weaken a test to make it pass; it reports implementation bugs instead. It runs the tests once A's branch exists, then PR3 `test/import-tests` (into PR2).
  - **Agent C (Part 2, Sonnet, separate worktree):** `docs/part2-reply.md`, PR4 `docs/part2-reply` (into main).
- **The contract:**
  - module and URL names
  - the result JSON
  - a `find_existing()` hook that the deterministic race test (T13) can monkeypatch
  - the rule that the re-fetch after an `IntegrityError` does not use that hook
- **Each PR follows the D5 workflow:** commit, run `/code-review high`, fix the findings, then push and open the PR. The agents don't merge.
- The agents don't edit AI_Log.md. They report their code-review findings to me, and I log them here, so the branches don't conflict.

**Agent results / code-review findings:**

**Agent C, Part 2 reply: PR #1** (`docs/part2-reply`, 369 words). `/code-review high` found 5 issues, all fixed:
- *Important:* the reply said "the email service ignores repeats" as a fact. It now says each task has a unique id, that we need the email service to ignore repeats, and that we will confirm this with them.
- *Important:* the reply presented the design as if it were built. The "described, not built" note moved to the opening paragraph.
- *Nit:* "a rerun never sends a second email" contradicted the rare double-send caveat. It now says a rerun "does not by itself cause" a second email.
- *Nit:* the codes 201, 200 and 409 are now called record codes inside the usual batch response (HTTP 207).
- *Nit:* "flagged for a person" now names an owner (our team) and how it is recovered (we resend it from our side).

**Agent B, tests (written before the implementation existed):** commit `abe5728` on `test/import-tests`, not pushed yet. Covers all 10 MUST tests (T1–T4, T7, T8, T10, T11, T13, T14) and all 4 SHOULD tests (T6, T12, T15, T16). It added a few extras: the email `""` vs omitted case (A7), a T14 change to several fields, a T7 variant for patients, and a bad-date check.
- The concurrency tests use 8 threads with a barrier, 5 iterations with 4 keys per batch, and close each thread's DB connection.
- Assumptions it stated: every bad envelope (null, string or dict `records`) gives 400; `fields` names are sorted; T13 patches the pre-select for the whole request.

**Agent A, core: PR #2** (`feat/scaffold-models` into main) and **PR #3** (`feat/import-api` into PR #2). It reported no deviations from the contract.
- `/code-review high` on PR #2:
  - *Fixed:* an omitted optional field behaved differently from `null` or `""`. Omitted fields now default to None.
  - *Rejected, with reasons:* auth and settings hardening (out of scope), the limits of SQLite IMMEDIATE (a spec decision), future dates of birth (not in the spec), splitting `requirements.txt` (fixed by the contract), missing tests (owned by Agent B).
- `/code-review high` on PR #3:
  - *Fixed:* each record now runs inside its own savepoint. Without it, a DB error outside the INSERT would abort the outer transaction on Postgres.
  - *Fixed:* results now echo the trimmed keys.
  - *Fixed:* malformed JSON now returns 400 in the same `{"error": ...}` shape.
  - *Rejected:* returning 503 on a lock timeout, auth, and a body-size limit (all out of scope).
- Smoke test against a real `runserver`: 201 then 200 with the same ids; 409 with the changed fields; 422 for a missing owner; 413 for a batch that is too large; 8 threads posting the same 200-record batch gave exactly one row per key, every thread saw the same ids, and there were no "database is locked" errors.
- Behaviour to note: a resend that **omits** `email` for a client stored with an email gives 409 (omitted means None, and None differs from the stored email).

**Agent B, tests: PR #4** (`test/import-tests` into PR #3).
- It rebased onto A's branch and **every test passed on the first run, with no test changes**: 26 passed in each of 3 runs, and the concurrency tests did not flake. Written from the spec alone, the tests matched A's code from the start.
- `/code-review high` on the tests:
  - *Fixed:* added tests for a malformed JSON body and a non-object record.
  - *Fixed:* in the concurrency helper, a failing worker now calls `barrier.abort()`, so the real error is reported instead of 8 timeouts.
  - Result: 28 passed. I re-ran the suite myself: 28 passed in 4.42s.
  - *Rejected:* a test for the DB-error 500 path, and a race test for patients.
- Implementation issues B found (it did not touch the implementation):
  - **Important:** a SQLite lock timeout on the outer transaction is not caught. The tool would get Django's HTML 500 page instead of the retryable JSON 500/503 that the spec promises.
  - *Open question:* an empty `date_of_birth` (`""`) is rejected with 400, while an empty `email` is accepted as None.
  - *Nits:* an extra owner query per existing patient; the redundant `record`/`data` argument; hard-coded `SECRET_KEY` and `DEBUG=True`.

**Orchestrator's own check:** I re-ran the suite (28 passed) and read `importer/services.py` myself. It matches the spec. I found the same two cleanups as the review: `data` is passed twice, and the owner check costs an extra query.

---

## Entry 4 — Fix the review findings and draft the README

**My prompt:**
> Yes, fix both and draft the README in parallel.

**Decision:** fix the lock-timeout response, so the tool gets a JSON 503 with `Retry-After` instead of Django's HTML page. Accept an empty `date_of_birth` as None, consistent with `email`. Include the three cleanups. Two Sonnet agents run in parallel:
- **Agent D (fixes):** PR `fix/review-findings`, into PR #4.
- **Agent E (README + AI log):** PR `docs/readme`, into PR #4.

**Agent E, README: PR #5** (`docs/readme` into PR #4).
- It ran the README commands on a fresh venv: install and migrate worked, the tests gave 28 passed, `runserver` started and one POST returned 207.
- `/code-review high`:
  - *Fixed:* a duplicate separator in this log, and assumption A7 now says email is compared case-sensitively.
  - *Left:* the README claimed every malformed body gets the 400 envelope, but a non-JSON `Content-Type` gets DRF's 415. The orchestrator fixed that line in the README.

**Agent D, fixes: PR #6** (`fix/review-findings` into PR #4). 30 passed in each of 3 runs.
- A lock timeout now returns a JSON 503 `database_busy` with `Retry-After: 5`, and there is a test for it. The view catches `OperationalError` rather than `DatabaseError`, so a real bug such as an `IntegrityError` is not reported as "busy".
- An empty `date_of_birth` (`""`) is now None (`BlankableDateField`), with a test.
- The redundant parameter is gone, and the owner is compared by `owner_id` (no extra query).
- `SECRET_KEY` and `DEBUG` come from environment variables, with dev defaults.
- `/code-review high` found 6 issues, none caused by this diff. All were rejected to keep the change in scope; the notable ones are kept for "next steps" or the interview:
  - `ALLOWED_HOSTS=[]` breaks `DEBUG=0` (next: read it from the environment).
  - A mid-batch `OperationalError` per record becomes a 500 `internal_error` inside the 207.
  - 415 and a too-large body skip the JSON envelope.
  - Two savepoints per record.
  - Email is compared case-sensitively.

---

## Entry 5 — My review comments on PR #2

**My prompt:**
> I added comments to PR #2. Check and resolve them.

**My comments and how they were resolved:**
| My comment | Resolution |
|---|---|
| `SECRET_KEY` should live in a `.env`, not in the code. If keeping it is more convenient, note it in "What next". | Moved into PR #2: `SECRET_KEY`, `DEBUG` and `ALLOWED_HOSTS` now come from `DJANGO_*` environment variables, with dev-only defaults so the README commands still need no setup. "What next" now covers a `.env` file or secrets manager, removing the fallback key, and refusing to start without it. |
| Why limit `clinic_id` to 64 characters? We don't know its length. Use 255 to avoid a later migration. | Agreed. `clinic_id` is now 255 in both models and the serializer. The initial migration was regenerated in place, since it has not been applied anywhere outside local dev. |
| Is `validate_email` needed when the field already has `default=None, allow_null=True, allow_blank=True`? | **Yes, it is needed. I checked before answering:** with `allow_blank=True`, DRF keeps `""` as `""`, and `default=None` only covers an omitted key. With the hook removed, 2 tests fail, because a resend with `""` vs an omitted email becomes a 409. The hook stays, with a comment explaining why. |

**`/code-review high` on the fix** found 8 issues:
- *Fixed:*
  - **Important:** with `DJANGO_DEBUG=0`, the empty `ALLOWED_HOSTS` rejects every request. It now comes from `DJANGO_ALLOWED_HOSTS`.
  - **Important:** `clinic_id` was 255 long but still limited to `[A-Za-z0-9_-]`, which contradicts "opaque id" (`kettu.espoo` would fail). It is now a plain `CharField(max_length=255)`.
  - *Nit:* `DJANGO_DEBUG=true` turned debug off; it now accepts 1, true, yes and on.
- *Rejected:*
  - Dev defaults that fail open: accepted for convenience, as my comment allowed, and noted in "What next".
  - The empty `date_of_birth`: already fixed in PR #6.
  - Editing the migration in place: no shared DB has applied it; the stale local `db.sqlite3` was deleted.
  - Same-clinic owner not enforced in the DB: the service enforces it; added to "What next".
  - No tests in PR #2: by design, they are in PR #4.

**Propagated up the stack** by merging, not rebasing, so no force-push: #2 → #3 → #4 → #5 and #6. There was one conflict, in `config/settings.py` on the fix branch, resolved in favour of the newer PR #2 version. Tests: 28 passed on PR #4, 30 passed on PR #6.

---

## Entry 6 — My review comment on PR #3

**My prompt:**
> I merged PR #2. I added a minor comment to PR #3. Fix it, then I'll merge.

**My comment:** `MAX_BATCH_SIZE` "should be from .env with default 500 too".

**Resolution:** `IMPORT_MAX_BATCH_SIZE` is now read from the environment in `config/settings.py` (default 500), and `services.MAX_BATCH_SIZE` takes its value from there. PR #3 was retargeted to `main`, since PR #2 is merged (with a merge commit, so the retarget was clean).

**`/code-review high` on the change** found 8 issues:
- *Fixed (caused by this change):*
  - **Important:** an empty value crashed startup, and `0` gave 413 on every request. Now empty means 500, and a value below 1 raises `ImproperlyConfigured` at startup.
  - **Important:** raising the limit could have no effect, because Django's `DATA_UPLOAD_MAX_MEMORY_SIZE` (2.5 MB) rejects the body before the 413 check runs. The body cap now grows with the limit (2 KB per record).
- *Rejected:*
  - The lock timeout giving an HTML 500, and the extra owner query: already fixed in PR #6.
  - 415 and a too-large body not using the JSON envelope, and the missing trailing slash: already documented.
  - `override_settings` not taking effect: the tests patch `services.MAX_BATCH_SIZE`, which works.
  - A non-duplicate `IntegrityError` reported as a retryable 500: it was already there before this PR and cannot happen today. Added to "What next".
- **Added test:** `test_batch_size_limit_is_configurable` (the limit is patched to 2: 3 records give 413, 2 give 207).

**Propagated** by merging: #3 → #4 → #5 and #6, with no conflicts. Tests: 29 passed on PR #4, 31 passed on PR #6.

---

## Entry 7 — Is `/bulk` in the URL RESTful?

**My prompt:**
> Does having "/bulk" in the URL follow REST API best practice?

**AI answer:** not strictly. In REST a URL names a resource, and `bulk` describes the call, not a resource. It is a common, pragmatic convention (Elasticsearch `_bulk`, Microsoft Graph `$batch`). The alternatives:
- **(B)** POST an array to the collection: `POST /api/clients`.
- **(C)** Model the import as a resource: `POST /api/client-imports`, then `GET /api/client-imports/{id}`. This is the most RESTful, and it fits progress reporting.

A per-record idempotent `PUT` would be too slow for migration runs.

**My decision:** keep `/bulk` for this submission. Renaming now would mean changing tests and docs after PRs #2–#4 were merged, for a cosmetic gain. The README now explains the choice under design decisions and lists option C under "What I would do next".

---

## Entry 8 — Part 2 reply: check against the code, and make it sound human

**My prompt:**
> I merged #5. Check whether the Part 2 reply matches the current code base. Your reply sounds very AI; rephrase it in a human tone. For question 2, "Will the notification be lost?", your answer assumes we will have the outbox pattern to prevent the loss. With the current implementation, is that still true?

**Check against the code:**
| Question | The reply said | The code does | Match? |
|---|---|---|---|
| 1. What does the tool get back? | 201 `created` inside the batch response | Yes, a 207 batch response with 201 for that record | ✅ |
| 2. Will it be lost? | "No", because of the outbox | **There is no notification code and no outbox** | ❌ |
| 3. Rerun? | 200 `existed` with the same id, or 409 `conflict` with no write | Yes | ✅ |

**My correction:** the AI answered "No, it won't be lost", based on a design that was never built. With a plain save-then-call setup, which is what the brief describes, a failed call **is** lost. A rerun does not recover it, because the client then already exists, returns `existed`, and nothing triggers the call again. That is the honest answer, and it is also the strongest argument for the outbox.

**What changed:**
- Rewrote `docs/part2-reply.md` in a plainer, more human tone: shorter sentences, no "short version" or "honest caveat" phrases, no "think of it as" explanations.
- The reply now says outright that no notification call exists today. It then explains the risk of a plain save-then-call setup, and the outbox as the planned fix.

**`/code-review high` on the rewrite** found 6 issues, all fixed:
- *Important:* "a rerun doesn't create anyone new" was wrong. Records that failed the first time are created on the rerun and do get an email.
- *Important:* the rewrite had dropped the unique id per note that the email team needs to spot repeats (a fix from the first review).
- *Important:* Q1 claimed 201 unconditionally. The current code runs the whole batch in one transaction, so a call made during the import would come before the commit, and an HTTP exception would abort the batch. The reply now says the call happens only after the whole batch is saved, and its failure doesn't change the results.
- *Important:* "nothing gets dropped" was too strong. Flagged notes are now resent by our team, and a rerun won't bring them back.
- *Nit:* the intro now says plainly that no call exists yet.
- *Nit:* the README's AI section is updated to match the new reply.

---

## Entry 9 — Part 2: answer only what was asked

**My prompt:**
> The paragraph on how we'd prevent the loss (outbox, retries, flagging, a unique id per email) is redundant. They asked whether the notification is lost, not how we prevent it, so it should go to "What I would do next". Same for the question about whether existing clients need a welcome email.

**What changed** (this supersedes the reply described in Entry 8):
- `docs/part2-reply.md` now only answers the team's three questions (252 words). The intro says no notification call exists yet. Q2 says a plain "save, then call" can lose the notification for good.
- The prevention design moved into one README "What I would do next" item: the outbox in the same transaction, a worker with retries, flagged tasks resent by our team, and a unique id per task so the email service can ignore repeats. The welcome-email question to the clinics is a separate item.
- `docs/architecture.md` §9 is marked "target design, not built".

**`/code-review high`** found 6 issues, all fixed:
- *Important:* this log's Entry 8 still described the outbox paragraph inside the reply. This entry corrects that.
- *Important:* Q3 said newly created clients "get" a welcome email, which contradicts Q2, where the call can fail. It now says we only *make the call* for new clients.
- *Nit:* Q1 now says the batch response is 207, with `created` (201) for that client.
- *Nit:* Q3 now uses the API's exact values: `existed`, and `failed` with code `conflict`.
- *Nit:* architecture §9 still claimed "not lost". It now carries the "target design, not built" note.
- *Nit:* "Entry 7 is missing". It was real: PR #5 was merged a moment before the `/bulk` commit (README note + Entry 7) was pushed, so that commit never reached `main`. It is now merged into this PR.

---

## Entry 10 — Part 2: add the planned fix and the welcome-email suggestion back

**My prompt:**
> Add the reply about the planned fix and about not sending welcome emails to migrated owners back.

**My decision:** I changed my mind on Entry 9. The reply should still say *what happens* first, but a team that hears "yes, it can be lost" will ask straight away what we'll do about it. So the reply now answers each question honestly first, then adds:
- after Q2, one paragraph on the fix before notifications go live: a task saved in the same step as the client, a background job that retries, failed tasks flagged and resent by us (a rerun won't bring them back), and a unique id per task so a rare repeat can be skipped, which we still need to confirm with the email team;
- at the end, the suggestion not to send welcome emails to migrated owners at all.

Both items also stay in the README's "What I would do next".

**`/code-review high`** found 4 issues, all fixed:
- *Important:* the README's AI section still said the two paragraphs had been moved out; it now says they were moved out and then put back, and why.
- *Nit:* the "keep welcome emails off" suggestion read as contradicting the planned fix. The closing now says everything above only matters if the clinics want the emails.
- *Nit:* Q1 said the call happens right after the batch is saved, which doesn't hold once a background job sends the email. It now says the email is sent separately from the import.
- *Nit:* "in the same step" was vague; it now says the task and the client are both saved or neither is.
