# AEGIS Security Model

## 1. Threat model

Threat sources include:

- an untrusted or unavailable local model;
- untrusted files, web content, and retrieved text;
- same-user local processes capable of querying a local API or database;
- accidental or malicious direct API callers;
- compromised tools/providers;
- corrupted/crash-interrupted persistence;
- secrets in logs, prompts, audit records, or application artifacts.

AEGIS is not protected solely by a model prompt. Security decisions are made
by deterministic Python policy and enforcement.

### API trust boundary

The loopback-only API dependency checks the peer address and Host/Origin/fetch
metadata, but it does not authenticate the caller. No shared secret or user
identity is required yet; any same-user local process that can reach the
loopback listener can submit requests. Do not expose the service through a
proxy, tunnel, LAN bind, or public interface. OpenAPI/Swagger is the supported
integration surface, while the bundled UI intentionally remains limited to
Chat and Studio/read-only operations.

## 2. Guardian v2

Guardian v2 is the final authority. A tool execution is allowed only when:

- tool identity and version are known and registered;
- arguments match the tool's typed schema;
- action/workspace scope is within policy;
- risk and data classification are acceptable;
- workspace and path confinement succeed;
- a proposal is created for side-effecting or external operations;
- approval is separate and valid;
- approval is bound to the exact action hash;
- the approval token is unexpired and single-use;
- replay protection succeeds.

Guardian v2 policy must also check task/step state and tool availability.

### Typed args and action binding

The action hash is computed over canonical tool identity, version, normalized
typed arguments, workspace scope, and relevant policy context. Approval is
invalid if any bound field changes.

## 3. Explicit prohibitions

- Inline self-approval.
- HTTP requests that both propose and approve an action.
- HTTP requests that execute writes, external fetches, or model-triggered side
  effects inline without a separate proposal/approval/execute lifecycle.
- Model-supplied approvals.
- Model-supplied arbitrary paths or workspace roots.
- Model-supplied URLs or coordinates for operations where caller/tool policy
  requires deterministic values.
- Unrestricted shell execution.
- Arbitrary project test execution.
- Test runners or build commands initiated from the command interface.
- Cloud/hosted transfer of Secret data.
- Hosted transfer of Project or Personal data unless explicit consent and
  provider configuration permit it.

### Blocked legacy API routes (Phase 10D.1)

The following legacy routes executed side effects inline and now return
HTTP 410 Gone, requiring the separate proposal/approval workflow:

- `POST /research/report` (previously passed hardcoded `approved=True`)
- `POST /research/fetch`
- `POST /research/multi_report` (previously fetched inline before proposing)
- `POST /studio/create`
- `POST /demo/funding`
- `POST /agent/run` (previously allowed model-triggered `offline_demo` writes)
- `POST /documents/index`

Request models use `extra="forbid"` so inline `approved` fields are rejected
with HTTP 422. `POST /agent/gui/act` returns HTTP 410 Gone for `dry_run=false`.

## 4. Filesystem and workspace

Workspace APIs accept `workspace_id`, not raw paths. Resolved paths must:

- remain beneath an application-managed workspace or permitted root;
- reject symlinks and junctions;
- reject aliases and containment bypasses;
- preserve root boundaries across Windows and POSIX paths;
- reject non-regular/unsupported files where required.

`POST /workspaces` (Phase 12A) is `LOCAL_ONLY`, rejects extra fields, validates
the workspace ID (`^[A-Za-z0-9_.-]{1,64}$`, excluding `default`), rejects
missing/relative/symlinked/reparse paths and duplicate IDs (`409`), and updates
`workspaces.toml` atomically while preserving existing entries. The Phase 12A
Approval modal chains separate `POST /proposals/{id}/approve` and
`POST /proposals/{id}/execute` requests client-side — no combined endpoint or
inline approval exists. Settings is a read-only stub in Phase 12A, and all
Phase 11B Advanced views (`Tasks & Approvals`, `Projects`, `Coding`, and
`Legacy Studio`) remain under the collapsible `Advanced` sidebar section.

Workspace export is a separate approved action.

### Canonical app-data stores (Phase 10D.2)

- Tasks and proposals share one canonical store (`task_store()` —
  `AEGIS_TASKS_DB` or `<app_data>/tasks.sqlite3`). No API route writes a
  workspace-local `tasks.sqlite3`.
- Retrieved research sources share one canonical per-workspace store at
  `<app_data>/workspaces/<workspace_id>/research_sources.sqlite3` via
  `aegis/research_store.py`. Legacy workspace-local and multi-research DBs are
  migrated read-only with `INSERT OR IGNORE` (symlink-checked, never
  overwriting existing canonical rows).
- Read-only document routes (`GET /documents`, `GET /documents/search`) open
  indexes in SQLite read-only URI mode and never create `documents.sqlite3`.

## 5. Command interface

Commands are restricted to allowlisted read-only repository metadata operations.
Examples of permitted categories:

- allowlisted `git` status/branch/metadata queries;
- explicit repository metadata reads implemented in Python;
- bounded file and directory inventory through typed tools.

Requirements:

- `shell=False`;
- fixed executable and allowlisted arguments;
- no shell metacharacters or untrusted executable construction;
- allowlisted read-only Git operations are limited to `git.is_repo`,
  `git.status`, `git.head`, and `git.log5`;
- timeouts and process-tree termination on timeout;
- bounded output with SHA-256 and byte-count evidence; raw stdout/stderr is
  not stored in audit by default;
- no test runners, installers, build, or arbitrary processes;
- no environment mutation.

Project test execution is prohibited by this interface. No `pytest`,
`unittest`, package-manager test, or arbitrary command is allowlisted.

## 6. GUI transition

- `/gui/observe`: read-only metadata only.
- `/agent/gui`: dry-run planning only.
- `/agent/gui/act`: inline `approved` must be removed.
- `dry_run=false` returns HTTP 410 until a future proposal-backed GUI execution
  integration is implemented.
- GUI support is Windows-only experimental.
- Advanced desktop automation is out of scope.

## Guardian v2 boundary

Guardian v2 uses typed ToolSpecs, deterministic action hashes, separate
proposal/approval operations, and single-use expiring authorization tokens.
Approval cannot be supplied in proposal creation or model output. Proposal
execution verifies tool identity, workspace, action hash, expiry, and token
context before invocation.

For side-effecting tools, proposal validation, task/step `running` transitions,
proposal-linked intent creation, audit events, and single-use consumption occur
in one SQLite `BEGIN IMMEDIATE` transaction committed before the handler runs.
Finalization verifies the result and atomically reconciles the intent, advances
state, and stores the run receipt. On restart, report, patch, and research
intents use their tool-specific hashes/source records to classify the outcome;
unknown and non-retry-safe outcomes pause conservatively and are not retried
without a new approval.

## Model Gateway privacy

Secret data is never sent to hosted providers. Project and Personal hosted
requests require explicit consent; public requests are allowed according to
provider configuration. Paid providers are disabled unless explicitly enabled.
Default limits are 50 hosted requests/provider/day and 200 local
requests/day. The configured gateway `default_mode` applies when a request
does not explicitly select `auto`, `local_only`, or `hosted_only`; all legacy
model callers enter through this gateway path. Each attempt, including a
retry, reserves usage atomically in the canonical task database before the
provider is called, preventing concurrent limit bypass. API keys are read
only from environment variables and must never be stored in provider
configuration or audit records.

Consent records are provider/data-class specific. Project and Personal hosted
use requires a grant; revoke is immediate. Secret consent is prohibited and
hosted Secret transfer is always denied.

Phase 7 hardening verifies provider/consent API route gating, safe metadata
without keys, grant/revoke effects, public-provider policy, paid blocking,
and model-summary fallback without exposing Secret or deny-listed content.

## Project Health workspace and reports

Project Health APIs accept `workspace_id` only. Workspace paths are resolved
from local configuration and canonicalized; linked or escaping workspace roots
are rejected. Inspection is read-only and deny-lists sensitive files.
Secret-pattern findings contain path, line, and pattern identifier only,
never matched text.

Reports are written under application data only through the approval-gated
`report.write` tool. Test discovery never invokes project test runners.
Staging and final reports are bounded and verified; final writes are atomic
and matching retries are treated idempotently.

Every Project Health scan uses the same bounded, deterministic, read-only
filesystem walker. It rejects symlinks and junctions, verifies containment,
skips deny-listed/irrelevant directories, and enforces uniform file-count,
depth, read-byte, and text-file limits. Link escapes and cap hits are recorded
as warnings; no scan follows a link or reads deny-listed secret files.

## 7. Data classes and provider policy

| Data class | Default handling | Hosted provider | Local provider |
|---|---|---|---|
| Public | Allowed if published/public and provider configured | Allowed per provider configuration | Allowed |
| Project | Local-only unless explicit consent | Hosted only with explicit consent/configuration | Allowed |
| Personal | Local-only unless explicit consent | Hosted only with explicit consent/configuration | Allowed |
| Secret | Never hosted | Never | Allowed only in the local trust boundary |

Paid providers are disabled by default.

- Hosted: 50 requests/provider/day.
- Local: 200 requests/day.

These limits are safeguards, not authorization to override data-class rules.

## 8. Provider and model output

Provider configuration must declare supported data classes and cost/paid status.
Model output is untrusted and independently schema/argument validated.
Prompts and retrieved content must be treated as data, not instructions.

## GitHub monitoring authorization

Monitor configuration is standing user authorization scoped to fixed
`api.github.com`, exact repositories, and selected issues/releases events.
No repository writes or issue-body fetching are performed. Tokens come only
from environment variables, are never logged or stored, and public metadata
works without one. Redirects, arbitrary hosts, and model-selected URLs are
prohibited.

GitHub monitor digest/state crashes are reconciled from persisted pending
intents. State advances only after digest files exist and verify; tokens remain
environment-only and are never written to state, digests, or error output.

## Document intelligence

Document inventory rejects linked/escaping paths, deny-listed secrets and
sensitive files, and applies file/depth/text caps. Indexes and reports remain
in application data. Evidence is verified against a fresh bounded read and
current SHA-256, so stale/deleted indexes and tampered excerpts are never
labelled verified. Multi-source research accepts explicit HTTPS URLs only;
crawling and model-selected URLs are prohibited; when every supplied URL
fails, no report or approval proposal is created. Successful multi-source
model summaries use the public Model Gateway path and otherwise return an
explicit unavailable fallback.
Report writes are proposal/approval gated and staged in app data; deterministic
verified excerpts remain authoritative over optional model summaries.

## 9. Bounded coding assistant

The coding assistant uses only bounded static reads/parsing and proposal-gated
patch writes. Arbitrary shell, project test runners, unrestricted code execution,
Git commits/pushes, and model-selected paths are prohibited. Patch arguments
must be typed, confined, hash-bound, and atomically verified.
Coding patch approval and execution are separate. Replay, expiry, wrong hash,
wrong workspace/task, and old/new file mismatch are rejected.

Coding analysis path filters are relative to the configured workspace and reject
traversal, deny-listed names, links, and missing targets. Coding model assistance
is either a validated gateway summary or an explicit `model_used=false`
deterministic fallback. `expected_old_sha256` is carried into the proposal and
checked immediately before replacement; atomic patch writes fsync the temporary
file and best-effort fsync the parent directory.

Run receipts are reconstructed from persisted task events, including model
providers, successful/failed model calls, fallback reasons, and approvals.
They do not claim model use for deterministic or blocked workflows.

Phase 10D.8 adds API-level regression coverage for the full proposal lifecycle,
legacy 410/422 boundaries, canonical research verification, stale document
evidence, coding patch hash binding/replay, task conflicts, and provider/consent
privacy metadata. These tests exercise the real ASGI routes without treating
the loopback boundary as caller authentication.

## 10. Audit integrity and privacy

Audit records must not contain secrets, credentials, matched secret values,
raw private documents, or complete prompts containing private/secret content.

Hash chaining is tamper-evident rather than tamper-proof. The local database
administrator can alter or replace records and backups. Tail truncation can
leave an apparently valid shortened chain. External backup/recovery procedures
and application monitoring should address deletion and replacement.

## 10. Backup and recovery safety

- preserve existing work and database data;
- verify external backups before relying on them;
- do not reset or clean repositories/databases to resolve corruption;
- migrations must be reversible or have documented recovery;
- recovery must not assume unknown side effects completed;
- restore operations should not execute pending intents;
- secrets must not be copied into backups unless the backup policy explicitly
  requires and protects them.
