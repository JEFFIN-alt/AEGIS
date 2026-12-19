# AEGIS Copilot Instructions

## Core principle

- AI can suggest. Python decides.
- Models are advisors: deterministic Python code performs validation, policy,
  planning, scheduling, execution, verification, and state transitions.
- Guardian v2 is the final authority for actions. No model output may bypass
  Guardian or grant approval.
- Do not introduce inline self-approval. An HTTP request must not both propose
  and approve an action.
- Proposal and approval are separate operations with action-hash binding,
  single-use approval tokens, expiry, and replay protection.

## Scope and phase discipline

- Implement one roadmap phase at a time.
- Preserve existing functionality unless the active approved phase explicitly
  changes it.
- Read relevant code and specifications before editing.
- Do not speculate across later phases or integrate later components into the
  active phase without approval.
- Update directly related architecture, security, roadmap, README, API, and
  test documentation when behavior changes.

## Security boundaries

- Never bypass Guardian.
- Never introduce unrestricted shell execution or arbitrary project-code
  execution.
- Do not execute project tests until the relevant isolated subsystem is
  approved.
- GUI support is Windows-only and experimental.
- `/gui/observe` is read-only.
- `/agent/gui` is dry-run only.
- `/agent/gui/act` must not accept inline `approved` and must not execute for
  `dry_run=false` until the separate proposal/approval system exists.
- Secret data must never be hosted.
- Project and Personal data remain local-only unless explicit consent is
  recorded.
- Public data is allowed only for providers configured to accept that data
  class.
- Paid providers are disabled by default.
- Hosted provider limits are 50 requests/provider/day.
- Local providers are limited to 200 requests/day.
- Tool arguments, paths, URLs, coordinates, approvals, and identities must not
  be trusted solely because they came from a model.

## Existing work and destructive operations

- Preserve untracked and modified work.
- Do not reset, clean, move, overwrite, or delete existing work without
  explicit permission for the exact operation.
- No automatic Git staging, commits, tags, branches, merges, resets, or pushes.
- Do not claim existing work is unchanged unless repository status or diff
  evidence confirms it.

## Testing

- Run relevant tests after implementation.
- Do not weaken or bypass tests.
- Add focused tests for introduced or changed behavior.
- Never claim tests passed unless actual command output was observed.
- Report tests not run and the reason.
- Do not run project code or tests during read-only inspections unless
  explicitly authorized.

## Terminal formatting

- On Windows, guide the user with PowerShell 5.1.
- Use Ubuntu/WSL commands only where required and label those blocks separately.
- Give exactly one single-line command per code block.
- Never combine commands or chain commands with `&&`, `;`, or pipelines inside
  an instructional command block unless the only purpose is a user inspection
  and it is explicitly required.
- Wait for the user's output before giving the next interactive command.
- Explain expected output for each command.
