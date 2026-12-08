# Research Notes — Employee Leave Management System

This is the pre-build research, done on 2026-11-06 before writing any code. It covers how production leave and HRMS systems are usually designed and how an AI agent can be added safely. Each finding is mapped to what it means for this assignment. Final decisions and their reasons are in [`DECISIONS.md`](./DECISIONS.md).

---

## 1. The assignment (from `Christ-FS-Coding-LeaveTracker.docx`)

| Area | Requirement |
|---|---|
| Employee | Apply for leave, view leave history and status, attach documents |
| Manager | View pending requests, approve or reject with comments, view documents, **ask for more information** |
| Validation | **If consecutive leave is more than 3 days, documents are mandatory and two approvals are needed: Manager, then HOD** |
| Payload | `employeeName`, `fromDate`, `toDate`, `reason` |
| Deliverable | **Something the assessors can run themselves**, plus a README with run instructions |
| Evaluated on | Workflow implementation, form validation, CRUD, **use of AI tools**, code and system knowledge |
| Plus points | Audit logs, friendly error messages, colour coding in the UI, responsive web/mobile layout |

The heaviest-weighted items are the **workflow**, the **portal UI**, and the **"use of AI tools"** (an agentic feature fits here directly).

---

## 2. How production leave systems are built

### 2.1 Core entities
Production LLDs and HRMS products such as Odoo, Oracle HCM and Keka share a common set of entities:
- **User / Employee**, with a role and a reporting line (`manager_id`; the HOD is found through the department)
- **Department**, which has an HOD
- **LeaveType**: policy stored as data (paid?, documentation required?, accrual rate, carry-forward cap) instead of hard-coded
- **LeaveRequest**, whose status follows a state machine
- **Approval / ApprovalStep**, one row per approver decision. Multi-level chains are rows, not columns.
- **Attachment**
- **AuditLog** (append-only)
- *(Optional)* **LeaveBalance and a LeaveTransaction ledger**: append-only grant/consume/reversal rows with the balance derived from them, and idempotent accrual jobs keyed by period

**Implication:** model approvals as a separate `approval_steps` table so "Manager → HOD" is just data, and adding a third level later needs no schema change. Balances and accrual are **not in the spec**, so they are noted as a future extension.

### 2.2 Request state machine
The usual production lifecycle is `PENDING → APPROVED → TAKEN`, `PENDING → REJECTED`, `APPROVED → CANCELLED`. Multi-level systems route long absences to a second approver (HR or HOD) after the manager.

Mapped to our spec:
```
                    ┌─────────── request info ───────────┐
                    ▼                                    │
 SUBMIT ─► PENDING_MANAGER ──approve──► (≤3 days) APPROVED
              │    ▲                 └► (>3 days) PENDING_HOD ──approve──► APPROVED
              │    │ employee responds              │   ▲
              │    └──── INFO_REQUESTED ◄───────────┘   │ (HOD can also request info)
              ├──reject──► REJECTED   (HOD can reject too)
              └──withdraw (employee)──► CANCELLED   (allowed while not final)
```
- Transitions are kept in **one explicit table** (`(state, action, role) → next_state`). Any other move is rejected with a clear 409 error. This keeps the workflow testable and stops illegal jumps (for example, an HOD approving before the manager).
- `INFO_REQUESTED` remembers which stage asked, so the employee's response goes back to that same approver.

### 2.3 Concurrency and integrity
- A plain "check for overlap, then insert" is a **race**: two simultaneous submissions can both pass the check.
- The production fix in Postgres is an **exclusion constraint**: `EXCLUDE USING gist (employee_id WITH =, daterange(from,to,'[]') WITH &&) WHERE (status NOT IN ('REJECTED','CANCELLED'))` with `btree_gist`. The database itself guarantees no overlapping active leaves.
- For approver actions, use **optimistic locking** (a `version` column) so two managers clicking at the same moment can't both act on the same request.
- Every state change and its audit row are written **in the same DB transaction**.

### 2.4 "Consecutive days" counting
HRMS products count leave as **business days** (excluding weekends and public holidays). Policies such as India's "sandwich rule" count intervening weekends when leave surrounds them. The assignment only says "consecutive leaves more than 3", so this is an **assumption we have to state**. → see DECISIONS.md.

### 2.5 Documents
Industry practice: medical or supporting certificates become mandatory beyond about 2–3 consecutive days, which matches the assignment's threshold of 3. Good practice is to whitelist MIME types (pdf/png/jpg), cap file size, store under random names (never the user-supplied path), and serve files only through an authorised endpoint, never as a public static folder.

### 2.6 Audit logs
Use an append-only table: `actor, action, entity, entity_id, before/after (JSON), comment, timestamp, request_id/correlation id`. Never update or delete rows. Expose it as a per-request timeline in the UI, because it doubles as the "history" the user sees.

---

## 3. Making it agentic: how production HR agents work

The field is moving from FAQ bots to agents that **complete the request**. Recurring production patterns:

| Pattern | What it means for us |
|---|---|
| **Tool calling, not free text.** The model proposes tool calls (`check_overlap`, `get_my_requests`, `draft_leave_request`) and the application executes them | The agent calls our **existing service layer**, so every business rule still applies |
| **Agent acts with the user's own permissions**, never as a service account with full access | Each tool runs under the logged-in user's identity and RBAC |
| **Human confirmation before write actions** | The agent **drafts**; the user clicks **Confirm** to submit. The agent never submits, approves or rejects on its own |
| **Agent never denies, only humans decide** | For managers the agent only **summarises and flags**; the approve/reject buttons stay human |
| **Ask a clarifying question when dates or type are ambiguous** | Natural-language dates ("next Mon to Wed") are resolved against today's date and echoed back for confirmation |
| **Prompt-injection defence.** Free-text fields (reason, comments) are untrusted | Leave reasons are passed to the model as data and never let it bypass a tool's checks; tools re-validate everything |
| **Audit what the agent did and why** | Agent-initiated drafts and submissions are tagged `via=assistant` in the audit log |
| **Fail closed and degrade gracefully** | No API key, or the model is down → the portal still works fully and the assistant panel shows "unavailable" |

Agent features worth building, ranked by value against the time they take:
1. **Employee assistant:** "I need leave from next Monday to Thursday for my sister's wedding" → structured draft (dates resolved, day count, a warning that >3 days needs documents and HOD approval) → user confirms. *Directly addresses "Usage of AI tools" and "Form validation".*
2. **Approver co-pilot:** a one-click summary for managers/HODs: request facts, overlapping team leaves, document present?, previous requests, suggested questions to ask. Advisory only.
3. *(Stretch)* "What's the status of my leave?" Q&A over the user's own data.

---

## 4. Production-grade engineering checklist

- **Layered backend:** routers (HTTP) → services (business rules and the state machine) → repositories/ORM. Pydantic schemas at the boundary.
- **Config via environment variables** (12-factor), with `.env.example` committed.
- **Migrations** (Alembic), not `create_all` in production.
- **Consistent error envelope:** `{ "error": { "code", "message", "details" } }` with human-friendly messages, so the UI can show them directly (a plus point).
- **AuthN/AuthZ:** JWT login, role-based guards (EMPLOYEE / MANAGER / HOD). A manager only sees their own reports, and an HOD only their department.
- **Structured logging** with a request ID; `/health` (liveness) and `/ready` (DB check) endpoints.
- **OpenAPI/Swagger** docs, generated automatically.
- **Testing pyramid:** unit tests (state machine, day counting, validators) → API integration tests (full approve/reject/info flows, RBAC denials, upload validation) → a few E2E smoke tests. CI-style `make test`.
- **Docker:** multi-stage build, non-root user, healthcheck, `docker compose up` brings up app + DB with seed data. A single command for assessors.
- **Seed data and demo accounts** so assessors can log in as Employee, Manager and HOD immediately.

---

## 5. Out of scope for the original build (researched, deliberately deferred)
- Leave balances, accrual and the carry-forward ledger: not required. Would be added as an append-only `leave_transactions` ledger.
- Public-holiday calendar per region: would plug into the day-counting function.
- Email/Slack notifications: would hook onto the same domain events that write audit rows.
- SSO/OIDC: we use local JWT auth for the demo.

Items 1-4 remain out of scope in Headroom, for the reasons the README gives. §7 below is
the research behind them, so that choosing to build one later starts from a design rather
than a blank page.

---

## 6. Multi-tenancy (research for the Headroom revamp)

Done before writing the tenancy code. The question was not "shared schema or not" - it was
*what shared-schema isolation actually gets wrong in practice*, because the failure mode is
a disclosure, not a bug report.

### 6.1 The three models

| Model | Isolation | Cost |
|---|---|---|
| Database per tenant | Strongest; trivially restorable per customer | Migrations × tenants; no pool sharing; onboarding is an ops task |
| Schema per tenant | Strong | Same migration fan-out; Postgres degrades with thousands of schemas (one `pg_class` row per table per tenant) |
| Shared schema + RLS | A policy, not a wall | One migration, one pool - but correctness must be proven continuously |

Chosen: shared schema + RLS ([D-100](./DECISIONS.md)), with proof as a CI gate.

### 6.2 The five things implementations get wrong

Each of these came up repeatedly in post-mortems and vendor guidance, and each is now a
test:

1. **`ENABLE` without `FORCE`.** `ENABLE ROW LEVEL SECURITY` does not apply to the table's
   **owner**. Applications very often connect as the owner, so the policy exists and does
   nothing. `FORCE` fixes that case - but **a superuser bypasses row security even with
   `FORCE`**, which is why Headroom switches to an unprivileged role per transaction rather
   than relying on deployment hygiene.
2. **Session-level `SET` instead of transaction-local `set_config(..., true)`.** With a
   connection pool, a session setting outlives the request and is handed to whoever gets
   that connection next. This is the classic cross-tenant leak, and it is timing-dependent,
   so it survives testing and appears in production.
3. **`USING` without `WITH CHECK`.** Widely repeated as "a tenant can then insert rows
   labelled with another tenant's id". Testing this directly showed Postgres falls back to
   `USING` for new rows, so the simple case is safe - but the claim becomes true the moment
   `USING` carries a condition that is not about ownership. Written out explicitly and
   pinned by a test.
4. **Unique constraints that omit the tenant key.** **Constraint checks do not apply row
   security.** A globally unique `users.email` is an existence oracle across customers,
   reachable through a duplicate-key error. This one is invisible to any test that only
   checks reads.
5. **Indexes that do not lead with the tenant key**, which is a performance problem rather
   than a safety one: every query is tenant-scoped, so the tenant column belongs first.

### 6.3 What to do about ids

Sequential global ids mean tenant A can guess tenant B's object ids. The options are opaque
ids (UUIDv7, or per-tenant encoding) or making guessing useless. Headroom does the latter:
every id-bearing endpoint answers **404** rather than 403 for another tenant's object, since
"exists but forbidden" is itself a disclosure. Opaque ids remain the stronger answer and are
a migration, not a redesign, because ids are already surrogate keys.

## 7. Designed, not built

Research for the three things most often asked of a leave product that Headroom does not
do. Written down so the decision not to build them is a decision rather than an omission.

### 7.1 Balances as an append-only ledger
Mutable balance columns lose history and cannot answer "why is this number what it is".
Production systems use an append-only ledger: accruals, deductions and **reversals** as new
rows, never updates. Requirements that came out of this: an **idempotency key** per accrual
run (so a retried monthly job does not double-credit), periodic **snapshots** so a balance
is not a full-table sum forever, and reversal rather than deletion so a cancelled leave
leaves a trail. This fits the existing audit/transaction pattern directly.

### 7.2 Versioned workflow templates
If an approval chain is configurable, it will be changed - and changing it must not rewrite
history or strand in-flight requests. The pattern is a **versioned template**, with each
request instance pinned to the version that was active when it was submitted. Headroom's
approval steps are already rows rather than columns, so this is additive.

### 7.3 Holiday calendars belong to a work location
The common mistake is one holiday calendar per company. A company with people in two
countries has two sets of public holidays, and the calendar that applies follows the
**employee's work location**, not the employer. Same for working weeks: Sunday-Thursday is
the working week in parts of the world, so "weekend" is a per-person property.

---

## Sources
- [Low-Level Design: Employee Leave Management System (techinterview.org)](https://www.techinterview.org/post/3233464881/lld-employee-leave-management/)
- [Odoo – eh_hr_leave_pro (append-only ledger, idempotent accrual)](https://apps.odoo.com/apps/modules/17.0/eh_hr_leave_pro)
- [Oracle HCM – Managing Leave Accrual](https://docs.oracle.com/cd/G40410_01/hcm92pbr53/eng/hcm/hpay/ManagingLeaveAccrual-3e39ce.html)
- [Udyamo HRMS – Applying & Approving Leaves](https://udyamo-hrms-book.pages.dev/en/part-5/ch24-applying-approving-leaves)
- [ClayHR – Why overlapping leave requests are allowed](https://www.clayhr.com/articles/why-does-clayhr-allow-overlapping-leave-requests)
- [Supabase – Range columns & exclusion constraints](https://supabase.com/blog/range-columns)
- [Preventing double bookings with PostgreSQL exclusion constraints (DEV)](https://dev.to/ripazocom/preventing-double-bookings-with-postgresql-exclusion-constraints-5efn)
- [Cybertec – PostgreSQL EXCLUDE beyond UNIQUE](https://www.cybertec-postgresql.com/en/postgresql-exclude-beyond-unique/)
- [Keka – Leave policy in India](https://www.keka.com/compliance/leave-policy)
- [Payoneer – Leave policy in India 2026](https://www.payoneer.com/resources/workforce-management/leave-policy/india/)
- [Rework – Time Off and Leave Agent build blueprint](https://resources.rework.com/vi/libraries/ai-agents/ai-time-off-leave-agent)
- [Workativ – HR AI agent for leave management](https://workativ.com/blog/hr-ai-agent-for-leave-management-automate-from-request-to-approval)
- [C# Corner – Employee leave request agent](https://www.c-sharpcorner.com/article/ai-agents-in-practice-employee-leave-request-agent)
- [OWASP – AI Agent Security Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/AI%5FAgent%5FSecurity%5FCheat%5FSheet.html)
- [Hardening AI features against prompt injection (DEV)](https://dev.to/kowshik_jallipalli_a7e0a5/hardening-ai-features-practical-defense-against-prompt-injection-and-risky-tools-3b)
- [PostgreSQL – Row Security Policies (FORCE, USING, WITH CHECK)](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)
- [PostgreSQL – `set_config` and transaction-local settings](https://www.postgresql.org/docs/current/functions-admin.html)
- [AWS – Multi-tenant data isolation with PostgreSQL RLS](https://aws.amazon.com/blogs/database/multi-tenant-data-isolation-with-postgresql-row-level-security/)
- [Crunchy Data – Row-level security for tenants in Postgres](https://www.crunchydata.com/blog/row-level-security-for-tenants-in-postgres)
- [Citus – Designing your SaaS database for scale](https://docs.citusdata.com/en/stable/use_cases/multi_tenant.html)
- [FastAPI production template (GitHub)](https://github.com/aidynomirtay/fastapi_production_template)
- [cookiecutter-fastapi-docker (GitHub)](https://github.com/vitalk/cookiecutter-fastapi-docker)
