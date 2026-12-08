# Headroom

**Live demo: https://headroom-07hj.onrender.com** · sign in with any account on the page,
or create your own workspace. Free instance, so the first load can take 30-60s.

![Python](https://img.shields.io/badge/Python-3.11-3776AB) ![FastAPI](https://img.shields.io/badge/FastAPI-0.162-009688) ![React](https://img.shields.io/badge/React-19-61DAFB) ![Postgres](https://img.shields.io/badge/PostgreSQL-17-4169E1) ![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1C3C3C)

Multi-tenant leave and absence management. Any company signs up, invites its people, sets
its own policy, and gets an approval chain that is audited end to end. It also includes an
AI assistant that drafts leave from plain English and never submits anything without the
employee's confirmation.

**The thing most leave tools leave out is whether the team can spare the person.** A leave
decision is a staffing decision - approvers here see who else is already off, how thin that
leaves the team, and what the alternatives are, *before* they decide. That is as true of a
hospital ward or a support rota as it is of an airline.

<p align="center"><img src="docs/screenshots/05-approver-sheet-copilot.png" width="820" alt="Approver reviewing a request with the AI co-pilot"></p>

> **Where this came from.** Headroom began as
> [akasa-leave-management](https://github.com/Achindra2003/akasa-leave-management), a
> single-tenant leave portal built for one airline, used here with its author's permission.
> Turning it into something any company can sign up for meant retrofitting tenancy into a
> schema where no table knew whose row it was - and the interesting part was not writing the
> policies, it was proving they hold. The revamp is documented from
> [D-100](docs/DECISIONS.md) onwards; the original decisions (D-001..D-024) are kept intact,
> because they are still why the thing is shaped the way it is.
>
> If you only read one thing, read [the isolation suite](backend/tests/integration/test_tenancy.py)
> and the mutation-test table below. Everything else here is ordinary; that part is not.

## Multi-tenancy, and why it is the first thing in this README

One deployment, many companies, one shared schema - which means isolation is a *policy*
rather than a wall, and a policy has to be proven. So it is, three ways:

| Layer | What enforces it |
|---|---|
| Database | `org_id` on every tenant table, with `ENABLE` **and** `FORCE ROW LEVEL SECURITY` and both `USING` and `WITH CHECK` |
| Connection | Each request runs `SET LOCAL ROLE headroom_app` - an unprivileged role that cannot bypass RLS. `FORCE` binds a non-superuser *owner*; **a superuser bypasses row security regardless**, so the app drops its own privileges rather than trusting how it was deployed |
| Context | `set_config('app.org_id', ..., true)` - transaction-local, so a pooled connection cannot carry one tenant into the next request - re-applied on every transaction, and set from the verified JWT, never from client input |

Plus the thing that is easy to miss: **`org_id` leads every unique constraint**, because
Postgres checks constraints *without* applying row security. A globally unique `users.email`
would answer "does this person work for another customer on this platform?" through a
duplicate-key error, which no amount of correct policy would close.

[`tests/integration/test_tenancy.py`](backend/tests/integration/test_tenancy.py) is a CI
gate: 23 tests across the database, the API and the schema's own invariants. It is
**mutation-tested**, which is the part that makes it worth anything:

| Deliberate break | Result |
|---|---|
| Drop RLS on `users` | 4 tests fail |
| `ENABLE` without `FORCE` | fails |
| `WITH CHECK` omitted | fails |
| Add a tenant-blind unique index on `users.email` | fails |
| Remove the application-level `org_id` filters, leave RLS | **passes** - the database is a real backstop, not decoration |
| Remove both layers | 11 tests fail, including the API probes |

The same screen in two companies on one deployment - each sees its own people, its own
policy, its own timezone, and nothing of the other:

<p align="center">
  <img src="docs/screenshots/13-workspace-settings.png" width="49%" alt="Northwind Logistics workspace settings">
  <img src="docs/screenshots/14-second-workspace-settings.png" width="49%" alt="Meridian Health workspace settings">
</p>

---

## Run it locally (one command)

Requires Docker Desktop (or Docker Engine with Compose v2).

```bash
docker compose up --build
```
Open **http://localhost:8000** and click any demo account. No setup, keys or seed scripts
are needed: Postgres starts, migrations run, and **two** demo workspaces are seeded.

Two, deliberately. `northwind` and `meridian` share a deployment and a database and cannot
see a byte of each other's data - and they run *different policy*, so the same three-day
request behaves differently in each:

| Workspace | | Escalates at | Longest request | Min. team on duty | Timezone |
|---|---|---|---|---|---|
| **Northwind Logistics** | `northwind` | 3 days | 30 days | 50% | Asia/Kolkata |
| **Meridian Health** | `meridian` | 2 days | 21 days | 75% | Europe/London |

The one-click accounts on the sign-in page are Northwind's:

| Account | Role | Try this |
|---|---|---|
| **Rohan Mehta** | Employee | Apply for 5 days → the form asks for a document → submit |
| **Ananya Sharma** | Manager (L1) | Approve Rohan's request → it moves to the HOD |
| **Vikram Rao** | HOD (L2) | Give the second sign-off for leave longer than 3 days |
| **Meera Joshi** | HOD + delegate | Vikram is on leave today, so his queue appears here. Open Rohan's request to see the document checks and coverage |
| **Priya Nair** | HR admin | **People, departments, settings**, all requests, audit log, blackout periods |
| **Kabir Singh** | Employee (edge case) | His manager *is* his HOD, so level 2 routes to HR. His certificate is a **reused file**, and verification flags it |

To see the other side, sign in with workspace `meridian`, e-mail `harriet@meridian.demo` -
Meridian's HR admin. Same deployment, different company, different rules. Or click
**Create a workspace** and build your own from nothing: departments, people, policy.

All demo passwords are `Headroom@2026`. API docs (Swagger) are at **http://localhost:8000/api/docs**.

```bash
docker compose down -v      # stop and wipe the demo data (next `up` reseeds both workspaces)
```

**AI is optional.** Without a key, the assistant runs on a deterministic offline model, so the whole flow is demoable. To use a real LLM, copy `.env.example` to `.env`, set `LLM_API_KEY` (Groq by default; any OpenAI-compatible provider works), and run `docker compose up` again.

<details><summary>Run without Docker (dev mode)</summary>

```bash
docker compose up -d db                      # Postgres only
cd backend && uv sync && uv run alembic upgrade head && uv run python run_dev.py   # :8000
cd frontend && npm ci && npm run dev         # :5173 (proxies /api to :8000)
```
</details>

---

## What it does

**Brief requirements → where they live**

| Requirement | Implementation |
|---|---|
| Submit / view / status of requests | Apply form + "My leave history" with status filters ([`MyLeaves.tsx`](frontend/src/pages/MyLeaves.tsx)) |
| Managers: view pending, approve, reject, comment | Approvals queue + request sheet; a comment is **required** to reject ([`RequestSheet.tsx`](frontend/src/components/RequestSheet.tsx)) |
| **> 3 consecutive days → documents + Manager → HOD** | Enforced server-side in [`policy.py`](backend/app/domain/policy.py) and [`workflow.py`](backend/app/domain/workflow.py); the UI shows the upload area as soon as the range exceeds 3 days |
| Attach / view documents | PDF/PNG/JPG ≤ 5 MB, served only to people in the approval chain, and every view is audited |
| Ask for more information | `INFO_REQUESTED` state; the employee responds (and can add documents) and the request **returns to whoever asked** |
| Leave fields (`employeeName`, `fromDate`, `toDate`, `reason`) | Same camelCase contract on the wire ([`schemas.py`](backend/app/schemas.py)) |
| ➕ Audit logs | Append-only `audit_logs` table (**a DB trigger blocks UPDATE/DELETE**), per-request timeline, HR audit view |
| ➕ Friendly errors | RFC 9457 `problem+json` with per-field messages written for people, shown verbatim in the UI |
| ➕ Colour coding | Each status has a colour **plus an icon and a label** (never colour alone) |
| ➕ Self-serve workspaces | Sign-up, invitations, people, departments, reporting lines, roles and policy, all in-app ([`org.py`](backend/app/api/routes/org.py), [D-105](docs/DECISIONS.md)) |
| ➕ Responsive | Mobile-first layouts, 16px inputs (no iOS zoom), safe-area aware ([mobile screenshot](docs/screenshots/07-mobile.png)) |

**Beyond the brief**
- **AI leave assistant (LangGraph agent).** "Next Monday for 3 days for my cousin's wedding" becomes a validated draft, and the employee then clicks **Confirm**. The graph *pauses* on a checkpointed `interrupt()` until they do.
- **Approver co-pilot (LangGraph workflow).** It summarises a request and flags teammates off on the same dates, missing documents, short notice and frequent requests. It is advisory only.
- **Real-org routing.** No self-approval. Manager = HOD → level 2 goes to HR. An HOD applying → their manager, then HR. No manager → HR. ([D-001](docs/DECISIONS.md))
- **Correct under concurrency.** A Postgres **exclusion constraint** makes overlapping leave impossible even with simultaneous submits, and **optimistic locking** stops two approvers acting on the same request at once.

---

## Operational extras (what a real HR desk needs)

| Feature | What it does | Why it matters |
|---|---|---|
| **Document verification** ([D-018](docs/DECISIONS.md)) | Every upload is fingerprinted (SHA-256) and pre-checked: **the same file reused on another request**, PDF made in an image editor, and an AI/heuristic read of name, dates and document type **cross-checked against the request**. An approver then clicks **Verify** or **Flag** | "Documents required" becomes an actual control. The AI advises; a human decides, and every decision is audited |
| **Team coverage** ([D-021](docs/DECISIONS.md)) | Live "team on duty" strip **while applying**, with one-tap fully-covered alternative dates; "if approved" view for approvers; a manager **team calendar**. The minimum is **per workspace** | Conflicts surface before anyone submits, not in a rejection days later. A ward at 75% and a depot at 50% are both right |
| **Blackout periods** ([D-019](docs/DECISIONS.md)) | HR defines windows (stocktake, peak season, a maintenance check); any overlapping leave also goes to the HOD | Escalates instead of blocking outright, because emergencies still happen |
| **Per-workspace policy** ([D-103](docs/DECISIONS.md)) | Escalation threshold, longest request, booking horizon, upload limits and minimum coverage, edited in-app and clamped by platform ceilings | A tenant can be stricter than the platform, never more permissive |
| **Delegation** ([D-020](docs/DECISIONS.md)) | Approvers name a delegate who acts **only while they're on approved leave**; the step records who really decided | A manager's holiday doesn't stall the whole team's requests |
| **Notifications** ([D-022](docs/DECISIONS.md)) | Bell with per-event messages, written in the same transaction as the change | Closes the loop; the same table is the outbox for future email/Slack |

<p align="center">
  <img src="docs/screenshots/09-team-calendar.png" width="49%" alt="Team calendar">
  <img src="docs/screenshots/08-delegate-doc-verification.png" width="49%" alt="Delegate reviewing with coverage">
</p>

---

## Architecture

```mermaid
flowchart LR
  subgraph Browser
    SPA["React SPA<br/>TanStack Query · RHF+Zod<br/>types generated from OpenAPI"]
  end
  subgraph Container["Docker image (one port)"]
    API["FastAPI /api/v1<br/>JWT · RBAC · problem+json<br/>binds org_id per request"]
    SVC["LeaveService<br/>(the ONLY place state changes)"]
    DOM["Domain (pure)<br/>policy · state machine · routing"]
    AI["AI layer (LangGraph)<br/>assistant agent · co-pilot workflow"]
  end
  LLM[("LLM provider<br/>Groq / OpenAI-compatible / offline")]
  PG[("PostgreSQL (Supabase in prod)<br/>row-level security per tenant<br/>exclusion constraint · audit trigger<br/>LangGraph checkpoints")]

  SPA -- "same origin" --> API --> SVC --> DOM
  API --> AI -- "tools run as the user" --> SVC
  AI --> LLM
  SVC --> PG
  AI -- "checkpointer" --> PG
```

Business rules live in a **pure domain layer** with no framework or I/O, which is unit-tested in milliseconds. The REST API **and** the AI assistant both go through the same `LeaveService`, so an AI-initiated request gets exactly the same validation, routing, RBAC and audit as one from the form.

### Request lifecycle

```mermaid
stateDiagram-v2
  [*] --> PENDING_MANAGER: submit
  PENDING_MANAGER --> APPROVED: approve (≤ 3 days)
  PENDING_MANAGER --> PENDING_HOD: approve (> 3 days)
  PENDING_HOD --> APPROVED: approve
  PENDING_MANAGER --> REJECTED: reject (comment required)
  PENDING_HOD --> REJECTED: reject (comment required)
  PENDING_MANAGER --> INFO_REQUESTED: ask for info
  PENDING_HOD --> INFO_REQUESTED: ask for info
  INFO_REQUESTED --> PENDING_MANAGER: employee responds (L1 asked)
  INFO_REQUESTED --> PENDING_HOD: employee responds (L2 asked)
  PENDING_MANAGER --> CANCELLED: withdraw
  PENDING_HOD --> CANCELLED: withdraw
  INFO_REQUESTED --> CANCELLED: withdraw
  APPROVED --> [*]
  REJECTED --> [*]
  CANCELLED --> [*]
```
The whole lifecycle is **one transition table** ([`workflow.py`](backend/app/domain/workflow.py)). Any other move returns `409` with a human-readable reason. The API also returns `allowedActions` *for the current viewer*, so the UI only ever renders buttons that will work.

### Data model

```mermaid
erDiagram
  organizations ||--o{ departments : "owns (org_id, RLS)"
  organizations ||--o{ users : "owns (org_id, RLS)"
  organizations ||--o{ leave_requests : "owns (org_id, RLS)"
  organizations ||--o{ invitations : issues
  departments ||--o{ users : has
  users ||--o| departments : "is HOD of"
  users ||--o{ users : manages
  users ||--o{ leave_requests : applies
  leave_requests ||--|{ approval_steps : "routed through (L1, L2)"
  leave_requests ||--o{ attachments : has
  leave_requests ||--o{ comments : has
  users ||--o{ audit_logs : "acted (append-only)"
  users ||--o{ agent_runs : "AI traces"
```
Approval steps are **rows, not columns**, so adding a third level (e.g. an operations
sign-off) needs no schema change. Every table below `organizations` carries `org_id` and an
RLS policy; `organizations` itself is the one row a tenant may read about itself.

### The AI assistant (LangGraph)

```mermaid
flowchart LR
  S((start)) --> A[agent<br/>LLM + tools]
  A -- tool calls --> T[tools<br/>read-only / draft]
  T -- "valid draft, ≤3 days" --> C{{"confirm<br/>interrupt() ⏸"}}
  T -- otherwise --> A
  A -- answer --> E((end))
  C -- "user clicks Confirm" --> SUB[submit<br/>LeaveService]
  C -- "Discard" --> E
  T -. "draft > 3 days" .-> F["hand off to form<br/>(document upload)"]
  SUB --> E
```
- **Least privilege.** The model's tools are `get_leave_policy`, `list_my_requests` and `draft_leave_request`. There is **no submit, approve or reject tool**. Submission only happens in a graph node that runs after a human resumes the interrupt, so prompt injection can't approve anything. This is tested in [`test_ai.py`](backend/tests/integration/test_ai.py).
- **Model-agnostic.** `LLM_PROVIDER=groq | openai_compat | fake`. The same graphs run on Groq, OpenAI, OpenRouter, Ollama, or the offline scripted model.
- **Durable.** In production a Postgres checkpointer keeps pending confirmations through restarts.
- **Observable and evaluated.** Every run is stored in `agent_runs` (tool calls, latency, provider), and there's a 12-scenario golden-set eval ([EVALS.md](docs/EVALS.md)).

---

## Testing

| Layer | What | Command |
|---|---|---|
| Unit (55) | Day counting, validation, state machine, routing edge cases | `cd backend && uv run pytest tests/unit` |
| **Tenant isolation (22)** | Cross-tenant reads, writes, updates and deletes; binding lifetime across commits and pooled connections; privilege escalation; every id-bearing endpoint probed as the wrong tenant; schema invariants over every tenant table. **Mutation-tested** (see the table above) | `cd backend && uv run pytest tests/integration/test_tenancy.py` |
| Integration (81 incl. the above) | Real Postgres via HTTP: full workflows, RBAC/privacy, **5 concurrent identical submits → exactly 1 succeeds**, optimistic locking, append-only audit, document access, AI interrupt/confirm/discard, prompt-injection inertness (chat *and* document text), blackouts, delegation window, notifications, coverage, reuse detection | `make test` |
| Agent evals (12) | NL → draft accuracy, trajectory, safety (offline or live model) | `make eval` |
| E2E | Headless browser drives Employee → Manager → HOD → delegate → HR (coverage, doc verification, team calendar, blackouts) on desktop and mobile | `make e2e` |
| Feature sweep | All 39 features in Chrome, logged step by step with screenshots ([FEATURE_SWEEP.md](docs/FEATURE_SWEEP.md)) | `python e2e/feature_sweep.py` |
| Production check | Non-destructive verification of the live deployment: auth, RBAC, security headers, upload sniffing, rate limits, live AI, load | `python e2e/prod_check.py <url>` |
| Static | ruff, strict TypeScript | `make lint` |

CI runs all of these on every push, including `docker compose up` and the E2E against the built image.

Every test runs against **two** seeded organisations, and `org.other` is always there to
probe with - so a new endpoint that forgets its tenant is caught by the suite that already
exists, not by a test somebody remembers to write.

Tests run against **real Postgres, not SQLite**. Row-level security, the overlap guarantee,
row versioning and the audit trigger are all database features, and mocking them would test
nothing.

---

## Docs

| Doc | What's in it |
|---|---|
| [`docs/RESEARCH.md`](docs/RESEARCH.md) | How production leave systems and HR agents are built (with sources) and what we took from them |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Every key decision: context, options, choice, why, trade-off |
| [`docs/EVALS.md`](docs/EVALS.md) | Agent eval method and results, including what failed and how it was fixed |
| [`docs/SECURITY_AND_SCALE.md`](docs/SECURITY_AND_SCALE.md) | Security posture and scalability, measured on the live deployment, with known gaps stated plainly |
| [`docs/FEATURE_SWEEP.md`](docs/FEATURE_SWEEP.md) | Step-by-step log of every feature exercised in Chrome |
| [`docs/design-review/DESIGN_REVIEW.md`](docs/design-review/DESIGN_REVIEW.md) | Visual review at 375/768/1280 and the UI quality passes (D-024) |
| [`docs/AI_USAGE.md`](docs/AI_USAGE.md) | How AI tools were used to *build* this, and where they were wrong |
| [`docs/WORKLOG.md`](docs/WORKLOG.md) | Timestamped log of the time-boxed build |

## Project layout
```
backend/
  app/domain/      pure business rules: policy.py, workflow.py, enums, errors
  app/services/    LeaveService (transactions, RBAC re-checks, audit), org_service (admin)
  app/api/         thin FastAPI routers, deps, presenters
  app/ai/          llm.py (provider factory), assistant.py, copilot.py, tools.py, fake_model.py
  app/core/        config, db, tenancy.py (org binding), security, logging, errors, clock
  alembic/         migrations (RLS policies, app role, btree_gist, audit trigger)
  tests/           unit/ + integration/ (real Postgres)
  evals/           golden-set agent evals
frontend/src/      pages/, components/ (ticket rows, approval legs, sheet, assistant), api/
e2e/smoke.py       multi-role browser test
Dockerfile · docker-compose.yml · render.yaml · .github/workflows/ci.yml
```

## What it does not do, and why

Two different things get called a limitation, and conflating them is dishonest, so they are
separated here.

**Scope decisions - researched, designed, deliberately not built.**

- **No leave balances, accrual or carry-forward.** Everyone may apply for anything inside
  the span and horizon limits. The design is in [RESEARCH §7.1](docs/RESEARCH.md): an
  append-only ledger with reversals, an idempotency key per accrual run so a retried
  monthly job cannot double-credit, and periodic snapshots so a balance is not a
  full-table sum forever. It was left out because it is table stakes that every competitor
  has, and because it rewrites the day-counting function that the escalation threshold -
  and therefore all approval routing - depends on. That is the riskiest change available
  and the least distinctive.
- **The approval chain is two levels, in code rather than configuration.** Routing is a
  pure function ([`workflow.py`](backend/app/domain/workflow.py)) and approval steps are
  already rows rather than columns, so a versioned N-level engine is additive when it is
  wanted. [RESEARCH §7.2](docs/RESEARCH.md) covers why instances must pin the template
  version active at submit.
- **Holiday calendars and per-person working weeks.** Weekends and holidays count toward
  the escalation threshold (calendar days, [D-002](docs/DECISIONS.md)); the working-day
  count is shown for information. The design is in [RESEARCH §7.3](docs/RESEARCH.md), and
  the part most implementations get wrong is that a calendar follows the employee's **work
  location**, not the employer.

**Simply not built.** No qualification offered for these - they are gaps, not judgements.

- **No email or Slack delivery, and no SSO.** Invitation links are copied by the
  administrator and sent by hand; the UI says so rather than showing a "sent!" toast for a
  message nobody sent. The `notifications` table is shaped to be the outbox.
- **One leave type.** No sick/annual/parental distinction, so no per-type rules.
- **Documents live in Postgres** (`bytea`, fine at this scale, [D-007](docs/DECISIONS.md)).
  Moving to object storage means putting the two `Attachment.content` call sites in
  `LeaveService` behind a storage interface. That interface was planned and not built.
- **Coverage is per team, not per skill or licence.** Scanned image documents get signal
  checks only; there is no OCR.
- **No per-tenant rate limiting, and no tenant-scoped backup or restore.** Limits are per
  IP and per account, and recovery is whole-database. See
  [SECURITY_AND_SCALE §6.6](docs/SECURITY_AND_SCALE.md).
