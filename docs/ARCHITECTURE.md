# AEGIS Revised Architecture Specification v1.1

## 1. Vision

AEGIS is a dependable, local-first, model-independent AI automation platform.
Its central rule is:

**AI can suggest. Python decides.**

AEGIS separates model-produced suggestions from deterministic policy,
execution, verification, persistence, and recovery. A model may be absent,
changed, unavailable, or incorrect without becoming an authority for code,
paths, approvals, or side effects.

## 2. Core components

- **API:** local-first request boundary, authentication/trust-boundary
  integration point, and task/workspace coordination.
- **Task Engine:** persistent task/step state, intents, transitions, recovery,
  cancellation, and execution-history coordination.
- **Guardian v2:** final deterministic policy authority for proposals,
  approvals, tool selection, scope, arguments, and side effects.
- **Typed ToolRegistry:** named/versioned tools with typed arguments, risk,
  data classification, schemas, and Guardian-gated execution.
- **Proposal/Approval:** separate proposal creation and approval operations
  binding an approval to an exact action hash.
- **Model Gateway:** provider-independent model invocation and capability
  routing.
- **Context Builder:** bounded, classified context assembly with provenance.
- **Verification:** deterministic, tool-specific validation of step outcomes.
- **Verification primitives:** bounded file/text/hash/quote/Git/subprocess
  verifiers in `aegis.verify`, backed by the allowlisted command interface.
- **Read-only command interface:** fixed Git metadata commands executed with
  `shell=False`, timeouts, process-tree termination, and bounded output.
- **Hash-chained Audit:** append-only task event history for application
  integrity and diagnosis.
- **Fixed Python Workflows:** deterministic orchestration for approved
  workflows rather than unrestricted model planning.
- **Readers and Bounded Tools:** constrained filesystem, repository, document,
  and network operations.

## 3. Trust and model independence

Models do not:

- grant approvals;
- supply or change paths or workspace identifiers;
- supply unrestricted shell commands;
- supply desktop coordinates or approvals;
- execute tools directly;
- override Guardian;
- create authoritative facts from untrusted source text.

Python validates model output independently of model-side JSON/schema support.
Provider changes must not alter task semantics or approved tool identities.

The API's local-only dependency validates loopback peer, Host, Origin and fetch
metadata. It is a network boundary, not user authentication: there is no
shared-secret caller authentication yet, so same-user local processes can call
the API. The service must not be exposed through a proxy, tunnel, or public
interface. OpenAPI/Swagger is the supported integration surface; the bundled
web UI intentionally exposes only Chat and Studio/read-only capabilities.

## 4. Workspace model

The API accepts a `workspace_id`, never a caller-supplied raw filesystem path
as the workspace authority. Application code resolves a workspace identifier
to an application-managed location.

Reports and task artifacts are stored in the application data directory,
keyed by `workspace_id` and `task_id`. Raw exports require a separate
approved action and must not occur as an implicit side effect of report
creation.

Canonical persistence paths (Phase 10D.2):

- **Tasks & proposals:** one canonical store via `task_store()`
  (`AEGIS_TASKS_DB` if set, otherwise `<app_data>/tasks.sqlite3`). All API
  routes including `POST /agent/research` use this single store.
- **Research sources:** one canonical per-workspace store via
  `aegis/research_store.py` at
  `<app_data>/workspaces/<workspace_id>/research_sources.sqlite3` (shared by
  single-source `fetch_and_store`, `multi_report`, `read_source`, and
  `verify_quote`). Existing legacy `<workspace>/research_sources.sqlite3` and
  `<app_data>/workspaces/<workspace_id>/research.sqlite3` rows are migrated
  idempotently with `INSERT OR IGNORE` without overwriting newer canonical rows.
- **Document index:** read-only routes (`GET /documents`,
  `GET /documents/search`) open existing indexes via
  `DocumentIndex.open_readonly()` and never create `documents.sqlite3` or its
  parent directory if absent.

Workspace/path resolution must enforce containment, symlink/junction rejection,
and allowed root/scope checks.

## 5. Task state machine

The Task Engine's task states are:

`draft`, `awaiting_approval`, `running`, `verifying`, `completed`, `partial`,
`failed`, `cancelled`, `paused`, `paused_unknown`.

The following architecture rules are normative:

- `running -> awaiting_approval` is allowed when a proposal/approval boundary
  is encountered.
- `completed` and `partial` require passing through `verifying`.
- `paused_unknown` requires explicit reconciliation resolution before
  `completed` or `partial`.
- Terminal states cannot transition back to active states.
- No task transition may bypass an approval or verification phase required by
  the workflow.

Task transitions must be explicit and enforced by Python.

## 6. Step state machine

Normative valid step transitions:

```text
pending -> running
pending -> skipped
running -> executed
running -> failed
running -> unknown
executed -> verified
executed -> unverified
executed -> failed
unknown -> pending
unknown -> verified
unknown -> failed
```

The application must expose these transitions explicitly as
`VALID_STEP_TRANSITIONS`.

Additional rules:

- A step cannot execute outside an authorized task/workflow state.
- A step cannot move from pending directly to verified.
- Step transitions are enforced at the `TaskStore` persistence boundary via
  `transition_step()`, `update_step()` (when `status` is supplied), and
  `complete_step()`, raising `InvalidStepTransitionError` for invalid or
  unknown statuses. Metadata-only `update_step()` calls omit `status`.
- `TaskEngine.complete_step()` accepts only `running -> {executed, failed,
  unknown}`; subsequent transitions such as `executed -> verified` go through
  `transition_step()`.
- `unknown` is not assumed to be applied or not applied.
- Only a verified completed reconciliation may move an unknown effect to
  `verified`; a not-applied result resets to `pending` only when the intent is
  retry-safe, and a user resolution is required for an unknown outcome.
- `unverified` requires subsequent workflow policy for retry, verification,
  failure, or partial completion.

## 7. Intents, idempotency, and crash recovery

Every proposal-backed side effect uses one atomic begin transaction. The
transaction validates the approved proposal and exact action hash, moves the
task and step to `running`, creates a proposal-linked intent, records the
audit events, and consumes the single-use proposal. It commits before the
handler is called. The handler therefore never runs without both a durable
intent and a consumed approval.

An intent records at minimum:

- task and step identity;
- action hash;
- tool identity and version;
- idempotency key, when supported;
- retry safety;
- reconciliation state;
- timestamps and audit correlation.

Idempotency keys are tool/provider semantics, not merely advisory fields.
Duplicate intents must not create duplicate side effects. Unsupported
idempotency must prevent unsafe automatic retry.

During crash recovery:

1. open intents are identified;
2. tool-specific reconciliation is requested;
3. reconciliation returns only `completed`, `not_applied`, or `unknown`;
4. unknown states remain conservative and require explicit resolution;
5. task and step states are updated atomically or through documented
   crash-safe compensating operations.

Finalization is also one SQLite transaction: the step passes through
`executed` to `verified` (or a conservative unknown state), the intent is
reconciled, the task is advanced through `verifying`, and the run receipt is
recorded. A `not_applied` result resets to `pending` only for a retry-safe
intent and requires a new proposal before another execution. Non-retry-safe
and unknown outcomes become `paused_unknown` and are never blindly retried.

The built-in reconcile contracts are:

- `report.write`: both report hashes must match for `completed`; absent output
  is `not_applied`; a partial or mismatched pair is `unknown`.
- `workspace.apply_patch`: the new file hash is `completed`, the old hash is
  `not_applied`, and any other state is `unknown`.
- `fetch_user_url`: the proposal's source id must exist and pass the canonical
  source hash check for `completed`; an absent source is `not_applied` and is
  blocked from automatic retry because the operation is external.

Reconciliation contracts are tool-specific. A generic provider hook is not
sufficient unless it has verifiable tool-specific evidence.

`retry_safe` is enforced; when an open intent reconciles as `not_applied` and
`retry_safe` is `False`, recovery does **not** reset the step to `pending` for
automatic retry. Instead, it leaves the step `unknown`, appends a
`retry_blocked` event, and transitions the task to `paused_unknown`.

Idempotency enforcement is atomic inside `TaskStore.create_intent()` and
`TaskStore.begin_authorized_execution()`:
`idempotency="supported"` requires a non-empty `idempotency_key` and returns
the existing intent if `(task_id, step_id, idempotency_key)` is open or
reconciled `completed` (rejecting non-completed reconciled keys);
`idempotency="unsupported"` rejects any `idempotency_key`; a second open
intent for the same `(task_id, step_id)` is always rejected.

## 8. Cancellation

Cancellation semantics:

- draft/pending work may be cancelled;
- cancellation requests are persistent;
- an open side-effect intent is not falsely reported as cancelled;
- while an effect is open or outcome is unknown, cancellation is deferred/
  reconciled rather than claimed complete;
- tool-specific cancellation returns applied/not applied/unknown;
- cancelled terminal tasks do not allow later execution of their steps.

## 9. Proposal and approval lifecycle

Guardian v2 creates a proposal containing:

- task and step identity;
- tool identity/version;
- normalized typed arguments;
- action hash;
- risk and data classification;
- summary;
- creation and expiry timestamps;
- approval/consumption/rejection state.

Proposal and approval are separate endpoints and operations. Approval:

- binds to the exact action hash;
- uses a single-use token;
- enforces expiry;
- rejects replay;
- consumes the token before authorized execution;
- never accepts model-supplied approval.

An HTTP request must not simultaneously create a proposal and approve it.
Inline `approved` fields are prohibited.

## 10. Audit

Events are hash-chained per task and include persistent event identity,
timestamp, event type, step identity, payload, previous hash, and current hash.

Audit fields should record:

- task/step transitions;
- tool identity and version;
- action hashes and intent identities;
- approval/consumption state;
- reconciliation outcomes;
- verification outcomes;
- error classes, not sensitive details;
- workspace and task identifiers.

Audit fields must never record:

- secrets or credentials;
- raw private documents;
- complete prompts containing private/secret content;
- provider authorization material;
- matched secret values.

Hash chaining is tamper-evident for ordinary application/database modification
and operational diagnosis, not tamper-proof. SQLite is not a trusted
append-only WORM store. Hash verification does not prove absence of deletion
from an externally controlled database. Tail truncation can make deleted
suffix events indistinguishable from a valid shortened chain unless external
backup/metadata validation is used.

## 11. Fixed Python workflows

Models do not plan arbitrary tool sequences. Approved workflows are fixed
Python programs with bounded inputs and tool sets.

The first workflow is **Project Health Report**:

- read-only deterministic project checks;
- repository structure and README presence/content checks;
- LICENSE/dependency/CI/test detection;
- test detection only, without test execution;
- no large-file scanning beyond configured limits;
- secret-pattern detection that reports only finding classes/locations,
  never matched values;
- Git metadata through allowlisted read-only commands;
- offline/no-model operation;
- report generation within an application-managed workspace/task location.

## 12. Readers and bounded tools

Tools expose typed arguments and bounded resource use. Network tools use
classified data and approved destinations. Commands use allowlisted arguments,
`shell=False`, timeouts, and no test runner or arbitrary shell.

## 13. Bounded desktop automation

GUI support is experimental and Windows-only. Observation and planning do not
execute side effects. Execution requires the same proposal/approval and audit
boundaries as other tools. Advanced desktop automation is out of scope.

## 14. Guardian v2 and proposals

Guardian v2 adds typed ToolSpecs, deterministic action hashes, and
separate proposal/approval operations. Proposals contain normalized typed
arguments and exact tool/action identity. Approval is separate from proposal
creation and is consumed once. `dry_run=false` GUI execution and model-selected
research do not execute inline; they require the proposal/approval lifecycle.

## 15. Project Health Report

Phase 5 adds a fixed, offline, read-only Project Health workflow. Workspaces
are selected by `workspace_id` and resolved through local workspace
configuration; API requests do not accept raw workspace paths. Reports are
written only after separate approval to application data under
`reports/<workspace_id>/<task_id>/`.

Deterministic checks cover structure, documentation, dependencies, CI, test
detection, large files, secret-pattern locations, and allowlisted Git metadata.
Test detection is not test execution. Report evidence is bounded and excludes
raw private document/secret contents. No model or provider is used.

Project Health report text/JSON is staged under application data so task
creation and approval/execution may survive process restarts. Report writes
use temp-file replacement and SHA-256/size verification. Existing matching
output is treated as an idempotent success.

## 16. Model Gateway

The provider-independent gateway routes model calls through deterministic
Python policy. Providers may be local llama.cpp or OpenAI-compatible hosted
services. `auto`, `local_only`, and `hosted_only` are policy modes, not model
decisions. A configured `default_mode` is used whenever a caller omits an
explicit mode; callers can only override it with another validated mode.
Legacy model entry points use the same local gateway adapter, so they cannot
silently bypass routing, privacy checks, or usage accounting. Project/Personal
hosted calls require recorded consent; Secret calls are local-only; public
hosted calls require provider configuration and paid opt-in is required for
paid providers. Usage is reserved atomically in the canonical task store
before every provider attempt (including retries), so concurrent callers
cannot exceed a provider's UTC-day limit. Timeout/rate-limit failures have
bounded retry; fallback is deterministic and fail-closed.

## 17. GitHub Monitoring

Phase 8 provides OS-scheduled, metadata-only GitHub monitoring for issues and
releases. Requests are fixed to HTTPS `api.github.com`, use no redirects,
bounded responses, and optional environment-sourced tokens. ETag and
Last-Modified caching, persistent last-seen state, deterministic app-data
digests, and per-run status records are local. The first run establishes a
baseline without flooding; later runs create digests only for newly seen IDs.
Monitoring does not modify repositories or invoke models.

Digest/state updates use a persisted pending digest intent. Reconciliation
regenerates or verifies digest files and only then advances last_seen and
ETag/Last-Modified state, making crashes before or after file materialization
safe and idempotent.

## 18. Document Intelligence

Phase 9 adds bounded PDF, DOCX, TXT, and Markdown readers and a workspace
document index stored in application data. Workspace scans are read-only,
deny-list and symlink-safe, and bounded by file count, depth, and text totals.
Search and evidence lookup are deterministic. Evidence verification re-reads
the current source file, compares its bounded text SHA-256 with the indexed
digest, and checks the excerpt against current text; missing, changed, or
tampered records are unverified. Model summaries, if introduced, are separate
and unverified. Multi-source research remains explicit-URL only and reuses
bounded SSRF-safe fetching/provenance checks; zero successful URLs produce no
report or approval proposal. Phase 9B adds a documents_report task flow and
bounded deterministic document evidence reports; app-data report writes remain
approval-gated and restart-safe.

Project Health reports may optionally request an assisted summary. Findings
remain deterministic and authoritative; model text is bounded, labeled
unverified, and stored as staging along with the report. Model/provider
failures fall back to explicit unavailable notes.

All Project Health filesystem checks share one deterministic, read-only walker.
It rejects symlinks/junctions and escaping paths, skips deny-listed and
irrelevant directories, sorts traversal, and enforces the common file-count,
depth, read-byte, and text-file caps. Structure, documentation, dependency,
CI, test, large-file, and secret checks derive their candidates from that
bounded inventory; test discovery never executes tests.

Phase 7 hardening coverage includes consent grant/revoke effects, provider
metadata without key exposure, route gating, Project Health model-summary
validation/fallback, audit hashing, and restart-safe staged reports.

## 19. Bounded Coding Assistant

The coding assistant uses static repository scans, AST syntax parsing, bounded
stacktrace parsing, deterministic diffs, and optional strictly schema-validated
model assistance. It never executes project code or test runners. Patch writes
require separate proposals/approval and atomic verified application. Git
checkpoints record read-only metadata only; they do not auto-commit or push.

Coding analysis path filters are workspace-relative, deny-list and symlink
safe, and restrict findings to the selected file or directory. Until a
router-backed coding summary is enabled, `use_model=true` returns an explicit
deterministic-only fallback with `model_used=false`. Patch proposals bind the
caller-provided `expected_old_sha256`; a mismatch rejects before proposal or
write, and atomic replacement fsyncs the file plus its parent directory when
the platform supports directory fsync.

## 19.1 Coding patch core

`coding_patch` tasks validate a workspace-relative target, read and hash the
current file, and create a `workspace.apply_patch` proposal. Approval and
execution are separate. Execution atomically replaces the file only after
hash/action/workspace verification, and stages args for restart-safe replay.

Run receipts are derived from persisted task events. They report successful
model providers/calls, fallback outcomes, and approval counts from the audit
stream; deterministic tasks report no model/provider rather than fabricated
metadata.

## 20. Phase 10D integration status

Phase 10D.1 through 10D.8 are implemented as the current hardening baseline:
legacy inline side-effect routes return 410; canonical stores are shared by
all API lifecycles; durable intents recover conservatively; task/step states and
workspace conflicts are enforced; gateway routing applies configured modes,
privacy classes, consent, limits and retries; document/coding evidence is
verified; Project Health traversal is bounded; and the API-level E2E suite
covers proposal creation, approval, execution, replay and tamper spot checks.
Project test execution and GUI execution remain intentionally disabled.
