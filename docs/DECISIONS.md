# Architecture & Decision Log

This is a running log of the key decisions, the options considered and why each was chosen. Entries are added as the build goes, not written afterwards. Research behind these decisions is in [`RESEARCH.md`](./RESEARCH.md).

Format: **Context → Options → Decision → Why → Trade-off accepted**

---

## D-001 — Who actually uses this system? (Stakeholder analysis)

**Context.** The brief names only *Employee* and *Manager* (plus *HOD* in the validation rule). A real organisation has more people involved in leave, and leaving them out produces a demo that breaks on its first real edge case. The original build was for an **airline**, which adds operational stakeholders that a typical office company doesn't have. Headroom keeps the richer cast and lets each workspace decide which of it they use - see D-101.

| Actor | What they need | In a real org | **This build** |
|---|---|---|---|
| **Employee** (everyone, including managers and HODs) | Apply, attach documents, track status, respond to info requests, withdraw | Core | ✅ Built |
| **Reporting Manager** (L1 approver) | Queue of their *direct reports'* requests, approve/reject/ask for info with comments, view documents, see who else on the team is off | Core | ✅ Built |
| **HOD** (L2 approver, >3 days) | Queue of department requests already approved by the manager, same actions | Core | ✅ Built |
| **HR Admin** | Owns policy (leave types, thresholds, holidays), sees all requests, verifies medical docs, resolves stuck or conflicting cases, reads the audit trail, runs reports | Always exists; final escalation point | ✅ Read-all dashboard + audit log viewer. Policy editing ⏭ deferred |
| **Delegate / acting approver** | Approves while the manager is on leave, so requests don't stall | Very common (SAP, Workday, Darwinbox all have it) | ⏭ Designed (approver resolved at runtime), not built |
| **Peers / team** | "Who's out this week?", **without** seeing reasons or documents | Common | ◐ Team-overlap warning shown to approvers only |
| **Payroll / Finance** | Approved leave → loss-of-pay, encashment. Read-only consumer | Integration | ⏭ Approved data exposed via API; CSV export is a stretch goal |
| **Crew scheduling / Ops control** *(airline-specific)* | Pilot and cabin-crew leave affects the roster, DGCA flight-duty-time limits and minimum staffing. Leave isn't just HR, it's operational capacity | Critical at an airline | ◐ The co-pilot's "team overlap / coverage" flag shows the idea; full roster integration ⏭ |
| **Auditor / Compliance** | Tamper-evident history of who did what and when | Required | ✅ Append-only audit log |
| **System (scheduler)** | SLA reminders, auto-escalation when an approver doesn't act, marking leave as taken | Common | ⏭ Designed, not built |
| **AI assistant** (non-human actor) | Acts *on behalf of* a user | New | ✅ Built, with the user's own permissions, and every action audited as `via=assistant` |

**Real-world edge cases that follow from this, and our rules for them:**
1. **Roles are not exclusive.** A manager is also an employee who applies for leave. → Every user can apply. Approval authority comes from the **org structure** (`manager_id`, `department.hod_id`), not only from a role flag.
2. **No self-approval (separation of duties).** Nobody can act on their own request, even if they are their own HOD in the org chart.
3. **Manager and HOD are the same person** for someone (for example a direct report of the HOD) → the single approval counts for both levels? **No.** We route L2 to HR Admin so that >3-day leave always gets two *different* sign-offs, which is the intent of the rule.
4. **An HOD applies for leave** → L1 is their own manager. The L2 "HOD" step is skipped in favour of HR Admin, since they can't approve themselves.
5. **No manager or HOD assigned** → falls back to HR Admin. A request never gets stuck with nobody to approve it.
6. **Privacy.** Leave reasons and medical documents are visible only to the requester, the approvers in their chain, and HR. Never to peers.

**Decision.** Build roles `EMPLOYEE`, `MANAGER`, `HOD`, `HR_ADMIN`, with routing resolved from the org structure plus the fallbacks above. Delegation, SLA escalation, payroll export and roster integration are documented as the next steps.

**Why.** It covers what the brief asks for, plus the edge cases an evaluator is likely to probe ("what if the manager applies?", "what if there's no HOD?"), without spending the 3-hour budget on features nobody will demo.

**Trade-off.** Approver resolution is a small routing function and not a configurable workflow engine (Camunda/Temporal). That's enough for 2 levels. The `approval_steps` table keeps the option open for N levels.

---

## D-002 — Counting "consecutive leave > 3 days"

**Options.** Calendar days (inclusive) vs. working days (excluding weekends and holidays).
**Decision.** **Calendar days, inclusive** (`toDate − fromDate + 1`). Nov 1 → Nov 5 = 5 days → documents required, plus Manager → HOD approval.
**Why.** It matches the brief's literal word "consecutive" and their sample payload, and an assessor can check it in their head. The UI shows the working-day count alongside as information.
**Trade-off.** It's stricter than a working-day policy (Fri→Mon = 4 calendar days → triggers the HOD step). The rule sits in one function (`policy.requires_escalation`), so changing it is a one-line change.

## D-003 — Stack

**Decision.** Backend: **FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL**. Frontend: **React + Vite + TypeScript + Tailwind**. Tests: **pytest** and **Vitest**.
**Why.** It's quick to build in 3 hours, the OpenAPI/Swagger docs come for free (useful for the "code and system knowledge" evaluation), Pydantic gives strong request validation, and it's typed end to end.
**Trade-off.** Python isn't the fastest runtime. That's irrelevant at this scale.

## D-004 — Database: PostgreSQL (Neon) over MongoDB

**Context.** We're deploying to Render with a managed database. Supabase, Neon and Mongo Atlas were all considered.
**Decision.** **PostgreSQL**, hosted on **Neon** (free tier, serverless, standard connection string).
**Why.**
- The domain is **relational**: users → manager, users → department → HOD, requests → approval steps → audit. Mongo would push referential integrity into application code.
- **Integrity guarantees the brief implicitly depends on:** foreign keys, transactions (a state change and its audit row commit together), and a **DB-level exclusion constraint** that blocks overlapping active leave for the same employee even under concurrent submissions (see RESEARCH §2.3). Mongo has none of these out of the box.
- Neon over Supabase: we only need a database, not Supabase's auth/storage stack. Neon is just Postgres, so local Docker and production behave the same.
**Trade-off.** We need schema migrations (Alembic). That's a feature, not a cost.

## D-005 — Agentic AI scope

**Decision.** (1) An **employee assistant**: natural language → a structured leave **draft** via tool calls, and the user **confirms** before anything is submitted. (2) An **approver co-pilot**: summarises a request and flags overlaps, missing documents and history. **Advisory only.**
**Why.** It addresses "Usage of AI tools" directly, and it follows production agent guardrails (RESEARCH §3): tools run under the user's own RBAC, there's a human confirmation before any write, the AI never approves or rejects, free text is treated as untrusted, and every action is audited. If there's no API key or the model fails, the portal still works fully.
**Trade-off.** It needs an `ANTHROPIC_API_KEY` for the AI panel. Assessors without one still get the complete portal.

## D-006 — Deliverable & deployment

**Decision.** `docker compose up` (app + Postgres + seed data) as the primary way to run it. Deploy to **Render** (Docker web service) with **Neon** Postgres for a live URL.
**Why.** The brief requires something they can run themselves. Docker makes that one command, and the live URL removes setup friction entirely.
**Trade-off.** Render's free tier cold-starts (around 30–50 s on first hit). This is documented in the README.

## D-007 — Where uploaded documents live

**Context.** Render's container filesystem is **ephemeral**: files written to disk disappear on every redeploy or restart.
**Options.** Local disk (breaks on Render) · S3/Supabase Storage (an extra service and credentials) · **Postgres `bytea` behind a storage interface**.
**Decision.** Store attachments in Postgres (`attachments.content`, a deferred column so lists never load blobs), with a 5 MB cap enforced while streaming the upload, and only PDF/PNG/JPG allowed.
**Status (post-build):** the planned `StorageBackend` interface was *not* built in the time box. Blob reads and writes are confined to two call sites in `LeaveService`, so extracting the interface later is a small refactor.
**Why.** There's no extra infrastructure, it works the same locally and on Render, and the attachment commits in the same transaction as the request, so you can't end up with a request missing its document or a document with no request.
**Trade-off.** Putting blobs in the database doesn't scale to large volumes. That's fine for medical certificates at demo scale, and the interface makes the migration path explicit.

## D-008 — Model-agnostic LLM layer (Groq by default) — ⚠️ *Superseded by D-012*

**Context.** We're using a Groq key, but we don't want to be locked into one vendor.
**Options.** (a) Groq SDK directly (locked in) · (b) LiteLLM (a heavy dependency that hides the loop) · (c) **our own `LLMProvider` interface plus an OpenAI-compatible adapter**.
**Decision.** (c). A small `LLMProvider` protocol (`chat(messages, tools) -> ChatResult`) with two implementations:
- `OpenAICompatProvider`: configured by `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL`. That one adapter covers **Groq, OpenAI, OpenRouter, Together, Ollama/vLLM (local), and Anthropic's/Gemini's OpenAI-compatible endpoints**. Switching provider means changing environment variables, not code.
- `FakeProvider`: deterministic and offline. It's used by the tests and evals, and as a **demo mode** when no key is set, so assessors still see the AI flow.
**Why.** Most providers now speak the OpenAI chat-completions and tools format. Writing the agent loop ourselves (rather than using a framework) keeps it about 100 lines, fully testable, and lets us explain every step in the interview.
**Trade-off.** Provider-specific extras such as prompt caching or reasoning settings aren't exposed. A native adapter can be added behind the same interface if one is ever needed.

## D-009 — Workflow vs agent: use the simplest pattern per feature — ⚠️ *Implementation superseded by D-012 (principles kept)*

Following "start with the simplest thing that works" (AGENTIC_PATTERNS_GUIDE §1):
- **Approver co-pilot → workflow, not agent.** The facts it needs are always the same (request, overlaps with the team's leave, documents, history), so **our code gathers them deterministically** and makes one LLM call to summarise and flag. This is predictable, cheap and testable, and the model can't invent the data.
- **Employee assistant → a bounded tool-calling agent (ReAct).** Here the steps really aren't known in advance: the user may ask about status, draft a leave, or ask a follow-up question. Guardrails:
  - **step limit** (6) and repeated-call detection; tool errors go back to the model as messages, not exceptions
  - **least privilege**: the agent's tools are `get_today`, `list_my_requests`, `get_request_status`, `check_overlap`, `draft_leave_request`. **It has no submit, approve or reject tool at all**, so the security comes from the tool set, not from the system prompt
  - **human in the loop**: `draft_leave_request` returns a validated draft card, and only the user's click on **Confirm** calls the normal REST endpoint, with all the usual validation
  - **untrusted text**: user-supplied reasons and comments are passed as delimited data
  - **structured output** is validated with Pydantic, with one retry that feeds the validation error back
  - **tracing**: every run is stored in `agent_runs` (steps, tool calls, latency, tokens) and appears in the audit log as `via=assistant`

## D-010 — How this submission stands out

Most candidates will vibe-code a CRUD app with a form and a table. We set ourselves apart with **evidence**, not more features:
1. **The workflow is correct by construction**: an explicit transition table, plus a DB exclusion constraint, plus optimistic locking, **and a concurrency test that proves it** (two parallel submits → exactly one succeeds).
2. **Agent evals**: a golden set of natural-language requests → expected draft and tool trajectory, run with `make eval`, and the results reported honestly in `docs/EVALS.md`, including failures.
3. **Zero-friction demo**: one command, seeded org, one-click "log in as Employee / Manager / HOD / HR" buttons, and AI demo mode without a key.
4. **Docs that show the thinking**: RESEARCH, DECISIONS, WORKLOG (timestamped), Mermaid diagrams (architecture, state machine, ER), and Limitations stated plainly.
5. **"Usage of AI tools" is an evaluated skill**, so `docs/AI_USAGE.md` records *how* AI was used to build this: what was delegated, what was verified, and what the AI got wrong and how we caught it.
6. **CI**: GitHub Actions runs lint, type-check, tests and the Docker build, with a status badge in the README.
7. **Domain framing**: the README opens with the airline context (crew availability is operational capacity), not just "a leave app".

## D-011 — UI design process: use specialised design skills, each for a defined purpose

**Context.** The UI is graded (colour coding, responsiveness, friendly errors), and AI-generated UIs tend to look generic. We have a set of design skills installed: `interface-design`, `emil-design-eng`, `mobile-native`, `break-ui`, `web-design-guidelines`, `impeccable`, `animate`, `design-taste-frontend`, and others.
**Decision.** Use each skill for one specific job, so they don't overlap:
| Stage | Skill | Why this one |
|---|---|---|
| Visual direction, tokens, layout of a **product/dashboard** UI | `interface-design` | Built for dashboards and admin tools. `design-taste-frontend` targets landing pages, which is the wrong fit |
| Component polish and micro-interactions | `emil-design-eng` (+ `animate` only where motion carries meaning, such as status changes) | Small, purposeful motion; not decoration |
| Mobile/responsive behaviour | `mobile-native` | The brief lists "Responsive web/mobile app" as a plus point |
| Stress test with worst-case data | `break-ui` | Long names, 30-day spans, empty queues: show it doesn't break |
| Final accessibility/UX audit | `web-design-guidelines` | A checklist-based review before submission |
**Status colour semantics** (used consistently everywhere): Pending Manager = amber, Pending HOD = indigo, Info Requested = sky, Approved = green, Rejected = red, Cancelled = slate. The colour always comes **with a text label and icon** (never colour alone, for accessibility).

## D-012 — Agents on LangGraph (revises D-008/D-009)

**Context.** On review, a hand-rolled loop reinvents what LangGraph gives us for free and is the industry default for stateful agents: **durable checkpoints, `interrupt()` for human-in-the-loop, recursion limits, streaming, and LangSmith tracing**. The deciding factor is human confirmation before submit. Done properly, the agent **pauses mid-graph**, the user may answer minutes later, and the run **resumes**. That needs persisted state, which is exactly what LangGraph checkpointers provide.
**Decision.**
- **Model-agnostic:** a `get_chat_model()` factory driven by `LLM_PROVIDER` / `LLM_MODEL` / `LLM_BASE_URL` / `LLM_API_KEY`. Providers: `groq` (default), `openai_compat` (OpenAI, OpenRouter, vLLM, Ollama, Gemini's/Anthropic's OpenAI-compatible endpoints), and `fake` (a scripted, deterministic tool-calling model for tests, evals and keyless demo). All return a LangChain `BaseChatModel`, so the graphs don't know which provider they're running on.
- **Employee assistant = agent graph:** `agent ⇄ tools (read-only) → [draft ready] → confirm (interrupt) → submit → END`. The submit node calls the **same `LeaveService.submit()`** as the REST API, under the user's identity, and writes audit `via=assistant`. The model never holds a submit tool. Submission happens only in a graph node that runs **after a human resume**.
- **Approver co-pilot = workflow graph:** `gather_facts (code) → summarise (LLM, structured output) → validate → END`. It's deterministic where it can be and the LLM is used only where needed (D-009's principle, kept).
- **Checkpointer:** `PostgresSaver` (`langgraph-checkpoint-postgres`) in prod, so pending confirmations survive restarts. `InMemorySaver` in tests.
- **Guardrails stay as in D-009:** least-privilege tools, recursion limit, untrusted-text delimiting, Pydantic validation, and every run traced (`agent_runs` table, plus optional LangSmith via env).
**Trade-off.** A heavier dependency than a 100-line loop, and the LangGraph API changes quickly, so versions are pinned. Worth it for durable interrupts and standard tooling a reviewer will recognise.

## D-013 — Engineering standards (the "modern, industry-standard" bar)

Influenced by the author's earlier projects (Helix: provider abstraction with a stub default, FastAPI serving the SPA, CI on Postgres, prompt-injection regression tests, a "Known gaps" README; Nirmit: Pydantic as the single contract source, a "headless brain" where all business logic lives in the backend).

**Backend**
- `uv` + `pyproject.toml` with a lockfile · `ruff` (lint + format) · `mypy` · `pre-commit`
- FastAPI with an **async** stack: SQLAlchemy 2.0 typed `Mapped[]` models + `psycopg` 3 (async) · `pydantic-settings` for config · `Annotated[..., Depends()]` dependency injection · lifespan handler
- Layers: `api` (routers, thin) → `services` (business rules, state machine, transactions) → `models`/`repositories`. Routers never touch the ORM directly.
- Errors as **RFC 9457 Problem Details** (`application/problem+json`), each with a stable `code` and a human-friendly `detail`, so the UI shows the message as-is
- Auth: JWT (PyJWT) + `pwdlib` (argon2). RBAC enforced in dependencies **and** re-checked in services (defence in depth).
- Structured JSON logging (`structlog`) with a request-ID middleware, and the same ID in audit rows · `/health` (liveness) + `/ready` (DB)
- Alembic migrations run on container start · versioned API `/api/v1`

**Frontend**
- Vite + React + TypeScript (strict) · TanStack Query (server state) · React Router · React Hook Form + **Zod** (the same rules as the backend; the server stays authoritative)
- Tailwind + shadcn/ui (Radix, accessible primitives) · `sonner` toasts for friendly errors
- **API types generated from OpenAPI** (`openapi-typescript`): Pydantic is the single source of truth, so frontend and backend can't drift
- ESLint + Prettier · Vitest + Testing Library

**Quality & delivery**
- Tests run against **real Postgres**, not SQLite, because the exclusion constraint and `FOR UPDATE` behaviour are Postgres-specific. Unit tests (pure domain logic) → integration tests (httpx `AsyncClient`, full flows, RBAC, concurrency) → agent tests (fake model, interrupt/resume) → evals (golden set)
- GitHub Actions: lint, type-check, tests with a Postgres service, frontend build, Docker build
- Multi-stage Dockerfile, non-root, `HEALTHCHECK`; FastAPI serves the built SPA (one image, one port) · `docker-compose.yml` with healthy `depends_on` · **`render.yaml` Blueprint** (deployment as code)
**Dropped:** the SQLite fallback. It can't enforce the overlap constraint, and we won't ship a mode that's less correct. Docker is the run path.

## D-014 — Packaging & runtime

**Decision.** One Docker image: a Node stage builds the SPA, a `uv` stage installs the **locked** Python deps, and a slim, **non-root** runtime has a `HEALTHCHECK`. FastAPI serves the SPA from the same origin (one port, no CORS in production, no separate web server). The entrypoint runs `alembic upgrade head` and then starts uvicorn.
**Why.** "Give us an executable" becomes a single `docker compose up`. Same-origin removes a whole class of CORS and cookie problems.
**Trade-off.** Running migrations on startup is fine for one instance. With several replicas they should be a separate release step (Render `preDeployCommand`) so instances don't race.
**Verified:** a fresh volume runs the migration, seeds the data, starts the Postgres checkpointer and reports healthy, and the E2E passes against the container.

## D-015 — Frontend direction ("ops desk at dawn")

Applied with the `interface-design` skill (D-011):
- **Signature:** a request is a *ticket*. Dates are set like a departure board (`16 DEC → 20 DEC`, JetBrains Mono) and the approval chain is drawn as **legs on a route** that light up as each approver clears it. It suits an airline and makes "where is my leave stuck?" obvious at a glance.
- **Palette:** night-sky ink for structure, cloud surfaces, and one accent (sunrise orange) reserved for primary actions. Status colours follow runway/ATC-light semantics and **always come with an icon and a label**.
- **Rejected defaults:** sidebar plus KPI-card grid → top bar with role-aware tabs; generic data table → ticket rows (except the audit log, where a dense table *is* the right tool); Inter → Manrope.
- **Server-driven affordances:** the API returns `allowedActions` for the viewer, so the UI never shows a button that would fail.

## D-016 — Things deliberately *not* done (time box)
`mypy` is configured but not yet clean (about 20 typing errors, mostly LangGraph generics), so it isn't a CI gate. There's no frontend unit tests (the E2E covers the critical paths instead). There's no rate limiting on `/auth/login` and no refresh tokens (sessions use an 8-hour JWT in `sessionStorage`). All of these are listed so a reviewer doesn't have to find them.

---
## Phase 2: operational extras (requested after the core build)

## D-017 — Database host: Supabase instead of Neon (revises D-004's host, not the engine)

**Context.** The author asked to switch to Supabase. It's still PostgreSQL, so every guarantee in D-004 holds (exclusion constraint, transactions, append-only trigger).
**Decision.** Use the Supabase **session pooler or direct connection (port 5432)**, *not* the transaction pooler (6543).
**Why.** The transaction-mode pooler doesn't support session-level state or server-side prepared statements. psycopg 3 and the LangGraph `PostgresSaver` both rely on these, and the failures would be intermittent. `btree_gist` is available on Supabase, and the migration enables it.
**Trade-off.** Session mode allows fewer concurrent connections than transaction mode. That's fine for a single small web service with a pool of 5.

## D-018 — Supporting-document verification: signals → AI pre-check → human decision

**Context.** "Ask for documents" is only useful if somebody checks them. In real HR operations, reused or edited medical certificates are a known abuse pattern, and approvers rarely open PDFs.
**Decision.** A *workflow* (not an agent), which runs as a background task after upload:
1. **Deterministic signals (cheap, can't hallucinate):** a SHA-256 fingerprint catches the same file attached to another request. Only the *later* copy is marked suspicious; the original is labelled "original upload", so the first person isn't penalised. PDF `Producer` metadata from image editors (Photoshop, Canva…) raises a warning.
2. **Extraction:** a live LLM (when configured) or offline regex heuristics pull out the document type, the person's name, the issuer and the dates covered. The output is validated with Pydantic, with one retry.
3. **Cross-check against the request:** does the name match the employee, do the document's dates cover the leave dates, and is it a relevant document type?
4. **Human decision:** an approver or HR clicks **Verify** or **Flag** (a note is required to flag). It's audited, and the employee is notified. **The AI never sets the verification status.**
**Why.** It turns "documents required" from a checkbox into an actual control, while keeping a person accountable. Document text is untrusted input: it's delimited and schema-validated, and a test proves that injected text can't produce a verdict.
**Trade-off.** Scanned images have no text layer, so they get "signals only / needs manual review". OCR would be the next step.

## D-019 — Blackout periods (policy as data)

**Decision.** HR defines windows, organisation-wide or per department (e.g. "C-check · VT-AKB", "Year-end peak travel"). Any leave overlapping one **always gets level-2 (HOD) review**, even a single day, but **doesn't require documents**. The documents rule stays tied to the brief's "more than 3 days".
**Why.** Airlines have predictable crunch periods. A hard block is too blunt (emergencies happen), so the rule escalates instead of forbidding, and the employee is warned *while applying*.

## D-020 — Delegation (out-of-office approver)

**Decision.** Each approver can name a delegate. The delegate can act on the approver's queue **only on days the approver is on approved leave**. This is computed live from leave data, so there's no "out of office" flag to forget to switch off. The step records `acted_by` separately from `approver`, so the audit shows "Meera (delegate) approved for Vikram". Two existing rules still apply: nobody approves their own leave, and nobody signs off two levels of the same request.
**Why.** Without delegation, a manager's leave stalls their whole team's requests. This is one of the most common real complaints about leave systems.

## D-021 — Team coverage (roster awareness)

**Decision.** "Team" means people sharing a manager, which matches a line maintenance shift or a crew base. For any range we compute, per day, who's off (approved, plus pending shown as tentative) against a **minimum on duty** (`MIN_TEAM_AVAILABLE_RATIO`, default 50%, rounded up). It's used in three places:
- the **apply form**, live and showing the effect of *your* leave, with one-tap "fully covered instead" alternative dates;
- the **approver sheet**, showing what happens if this request is approved;
- the manager's **team calendar**.
Peers see names and dates only, **never reasons** (D-001 privacy).
**Why.** It moves the conflict to the earliest point (while the employee is applying) instead of a rejection days later. For an airline, staffing *is* the product.
**Trade-off.** It works per team, not per licence or skill (e.g. B1-certified engineers). The next step would be skill-based minimums.

## D-022 — In-app notifications

**Decision.** A `notifications` table is written **in the same transaction** as the event (so it can never announce a change that rolled back), surfaced through a header bell. Recipients are chosen per event: the next approver, the employee on each decision, the approver when info is provided, and the employee when a document is flagged.
**Why.** It closes the loop without email infrastructure. The table is also the **outbox** an email or Slack worker would read later.

## D-023 — UI for the extras (interface-design + emil-design-eng)
- **Coverage strip:** each day is a small "departure board" cell with a fuel-gauge-style bar (share of the team on duty), green, amber at minimum, red when short; the requested range is outlined in ink and blackout days are hatched. A short cascade animation runs once (12ms stagger). It's decorative and never blocks input.
- **Team calendar:** a roster grid with approved leave as solid ink bars and pending as dashed amber, an "on duty" footer row against the minimum, and today marked in sunrise orange.
- **Popovers** (bell, account) scale from their trigger (`--radix-popover-content-transform-origin`), 180ms ease-out in and 120ms out. The notification *list* itself doesn't animate, because it's opened many times a day.
- **Hit areas** of 40px or more on icon buttons; hover effects gated behind `(hover: hover)`; `prefers-reduced-motion` respected.
- **Known compromise:** the delegate picker uses a native `<select>`. It's accessible and mobile-native, but it can't be styled to the token system. A Radix Select would be the polish step.

## D-024 — UI quality passes: every installed design skill, each for one job

Run after the extras, in this order. Each produced concrete, committed changes. None was a rubber stamp:
| Skill | What it found → what changed |
|---|---|
| `impeccable` (audit + craft floor) | **WCAG failures in our own tokens:** `ink-3` 3.75:1 → 5.0:1, white-on-orange buttons 3.0:1 → 5.6:1, placeholders off the 2.1:1 `ink-4`. Banned patterns removed: eyebrow kicker, decorative blur orb and gradient, hero-metric header, a unicode ✓ used as an icon. Themed browser surfaces (selection, caret, `accent-color`, scrollbar, focus) |
| `design-taste-frontend` | Mostly out of scope (it targets marketing pages, §13). Applied the universal tells: an en-dash placeholder and a second hero-metric block (Approvals) |
| `web-design-guidelines` (Vercel) | Labels not programmatically associated; **destructive actions with no confirmation** → inline two-step confirm; **no deep links** → URL state (`?request=`, tabs, filters) with one shared sheet; skip link; single `h1`; enabled submits. Deliberate deviation: **sentence case** labels kept app-wide instead of Title Case, because consistency beats a mixed system |
| `mobile-native` | Safe areas (`viewport-fit=cover` + `env()` on header, sheet and assistant), Android keyboard resizing, long-press selection on controls, horizontal scrollers no longer trigger back-swipe. Real-device verification still pending |
| `break-ui` | Schema-limit worst-case data through the real API (`e2e/worst_case.py`, kept as a regression fixture): a URL overflowing the sheet, dates splitting at 320px, long job titles squeezing the roster, `day(s)`-style plurals |
| `find-animation-opportunities` | 4 kept (status/verification/leg state changes settle in, unread badge bump), 4 rejected, and **one existing animation found replaying on every date edit** (coverage cascade) → fixed |
| `redesign-skill` | Vite's default favicon replaced with the plane mark; meta description; scaffold assets removed |
| `designer-skills:design-review` | Captured 375/768/1280. Found the global focus ring **reshaping round buttons**, plus 2 mobile composition issues → fixed. See `docs/design-review/DESIGN_REVIEW.md` |
Not run, deliberately: the other `designer-skills` (brief, tokens, IA, tasks, flow, grill-me) are upfront planning workflows for new work. Their outputs already exist as D-011/D-015/D-023. `animate` was covered by the motion fixes above.


---

# Headroom: from one company's portal to a product

Entries from here on cover the revamp from a single-tenant airline portal into something
any company can sign up for. The original decisions (D-001..D-024) still hold except where
one of these supersedes it; where that happens it is said so explicitly.

## D-100 — Multi-tenancy model: shared schema with row-level security

**Context.** One deployment, many companies. The data model was single-tenant throughout:
no table carried any notion of whose row it was.

**Options.**
1. **Database per tenant.** Strongest isolation, and the obvious choice if customers demand
   it contractually. But migrations multiply by the customer count, connection pools do not
   share, and "add a column" becomes an operational project.
2. **Schema per tenant.** Lighter than (1), same migration fan-out, and Postgres gets slow
   with thousands of schemas (one `pg_class` row per table per tenant).
3. **Shared schema, `org_id` on every row, enforced by RLS.** One migration, one pool. The
   isolation is a policy rather than a wall, so it has to be *proven*, not assumed.

**Decision.** (3), with the proof treated as part of the feature: `tests/integration/test_tenancy.py`
is a CI gate, and it is mutation-tested - removing RLS, dropping FORCE, or adding a
tenant-blind unique index each turn it red.

**Why.** For a product at this stage the operational cost of (1) and (2) buys isolation that
(3) also gives, provided the policies are right. Making "are they right?" an executable
question is cheaper than making it an architectural one.

**Trade-off accepted.** A policy bug is a cross-tenant leak, where in (1) it would be a bug
with no blast radius. Mitigated by defence in depth: the application also filters on
`org_id`, so a leak needs both layers to fail. A mutation test confirms the database layer
alone still holds when the application layer is removed. If a customer ever requires
physical separation, `org_id` is the seam to split on.

## D-101 — Tenant context: transaction-local, set from the token, never from input

**Context.** RLS only isolates if every connection carries the right tenant, and carries it
in a way a pooled connection cannot leak into the next request.

**Decision.** Four things, each load-bearing:

* **`set_config('app.org_id', ..., true)`** - the `true` makes it transaction-local. A
  session-level `SET` survives on a pooled connection and is handed to whoever gets it next.
* **`SET LOCAL ROLE headroom_app`** - an unprivileged role (`NOLOGIN NOINHERIT NOBYPASSRLS`,
  DML only). This is what actually makes the policies bind: `FORCE ROW LEVEL SECURITY`
  covers a non-superuser table owner, but **a superuser bypasses row security regardless**.
  Deployments connect as a superuser more often than anyone admits, so the app does not rely
  on being configured correctly; it drops its own privileges on every transaction. Startup
  logs a warning when the connection is a superuser.
* **An `after_begin` listener**, so the binding is re-applied to *every* transaction. The
  first version bound once per request and was wrong: `commit()` ends the transaction and
  releases a transaction-local setting, so any read after a commit ran unbound. Services
  here commit and then read back the fresh state, so this was a live cross-tenant read on
  any deployment where the first point did not save us.
* **A `ContextVar` filled from the verified JWT**, scoped with `use_org()`. Never from a
  header, a path or a body - the tenant is a signed claim, so pointing a token at another
  workspace requires the signing key.

**Trade-off accepted.** Every path to the database must go through the session factory.
Anything bypassing it - a raw `asyncpg` connection, a background job building its own
engine - gets no binding. The isolation tests assert the unbound default is "sees nothing",
so a new path that forgets is caught rather than silently trusted.

## D-102 — Every unique constraint carries `org_id`

**Context.** Two customers will have an `admin@` address, a "Sales" department, and a
first employee.

**Decision.** `org_id` leads every unique constraint, every composite index, and the
GiST exclusion constraint that prevents overlapping leave.

**Why.** Not only so both customers can use the name. **Postgres checks constraints without
applying row security**, so a globally unique `users.email` answers "does this person work
for another customer on this platform?" through a duplicate-key error - a working existence
oracle that no amount of correct policy would close. The schema-invariant test enumerates
unique indexes on tenant tables and fails on any that omits `org_id`.

**Trade-off accepted.** Lookups must know the tenant first, which is why sign-in asks for
the workspace before the e-mail. That is also better for the person signing in, who finds
out they are in the wrong place before they type a password rather than after.

## D-103 — Policy is per-organisation data, clamped by platform ceilings

**Context.** The inherited build read its rules from environment variables: one escalation
threshold, one maximum span, one coverage ratio, for everybody. A hospital ward and a
logistics depot do not share a leave policy.

**Options.** A rules DSL or per-tenant configuration files (powerful, and a new language to
learn and support); hard-coded industry presets (fast to ship, wrong for the first customer
who is nearly but not quite a hospital); plain columns on the organisation row.

**Decision.** Columns on `organizations`, edited in the app, each clamped by a platform
ceiling from the environment. An organisation may be **stricter than the platform, never
more permissive** - so a tenant cannot raise its own upload limit to 100MB.

**Why.** Six numbers cover what real policy variation actually is at this stage, and they
are editable by HR without a deploy. The ceilings keep one tenant from degrading the
platform for the others. Presets remain useful as *starting values*, which is a
different thing from being the mechanism, and are not built.

**Trade-off accepted.** It does not express conditional policy ("directors may book twelve
months ahead"). A versioned workflow engine would replace
policy-as-columns when that is wanted; it is designed in RESEARCH §7.2 and not built. Requests already in flight keep the rules they were submitted
under, because the approval chain is recorded on the request when it is created.

**Supersedes** the policy half of D-004 (validation rules), which described these as
deployment-wide settings.

## D-104 — Workspace-scoped identity and invitations

**Context.** E-mail is unique per organisation, not globally. So "who is signing in?" has
two parts, and an invitation link has to resolve a tenant before it can be checked at all.

**Decision.** Sign-in takes a workspace slug, resolved on an unbound session, before the
session is bound and the user looked up. Invitation tokens are `o{org_id}.{secret}` and only
the SHA-256 hash is stored; the prefix tells the server which tenant to bind so acceptance
never reads across tenants. Sign-in failure is one message for all three causes - unknown
workspace, unknown e-mail, wrong password - so the form is not an account-existence oracle.

**Trade-off accepted.** People must remember their workspace. The sign-in page resolves and
shows the company name as the slug is typed, and the browser remembers the last one, so in
practice it is typed once.

## D-105 — Administration is a feature, not a seed script

**Context.** Onboarding a company previously meant editing `seed.py` and redeploying. That
is not a product.

**Decision.** `/org/*` endpoints and a workspace console covering people, departments,
reporting lines, roles, invitations and policy. Every mutation lands in the same append-only
audit trail as a leave decision, so "who changed this person's manager, and when?" is as
answerable as "who approved this leave?".

**Why.** The guard rails are where the real work is, and they are the part a seed script
never had to think about: last-HR-administrator demotion, reporting cycles, self-reporting,
deleting a department that still has people in it, an invitation token replayed after it was
used. Each has a test.

**Trade-off accepted.** Invitation links are copied by the administrator and sent by hand -
there is no mail delivery. The UI says so rather than showing a "sent!" toast for a message
nobody sent.
