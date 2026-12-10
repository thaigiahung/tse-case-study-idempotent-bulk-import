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
