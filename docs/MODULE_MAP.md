# AEGIS module map (learn this first)

Core idea in one line: **AI can suggest. Python decides.**
Nothing writes, sends, or executes without a proposal that a human
approves first. That rule is the whole project.

## The one workflow to demo: Project Health

`python demo_project_health.py <any-project-folder>`

Read-only scan → health score → fix-first list. No server, no model,
no network. The full app runs the same scanner behind approval.

## Modules, in the order to learn them

| Order | File | What it does, in plain words |
|---|---|---|
| 1 | `demo_project_health.py` | One-command demo. Start here. |
| 2 | `aegis/workflows/project_health.py` | The scanner: structure, docs, license, dependencies, CI, tests, large files, secrets, git. Deterministic Python, no AI. |
| 3 | `aegis/guardian.py`, `aegis/guardian_v2.py` | The safety policy. Decides what is allowed, what needs approval, what is blocked. |
| 4 | `aegis/tasks/engine.py` | Task lifecycle: create → propose → approve → execute. The heart of "Python decides". |
| 5 | `aegis/tasks/store.py` | Saves tasks, proposals, audit events to disk so a restart loses nothing. |
| 6 | `aegis/api.py` | FastAPI server. The web UI and API talk to this. |
| 7 | `aegis/index.html`, `aegis/ui.js` | Phase 12A friendly UI: Home skill cards, Approval modal, Add project. |
| 8 | `aegis/brain.py` | Optional model calls. Model text is labelled unverified; deterministic findings stay authoritative. |
| 9 | `aegis/coding/` | Bounded coding assistant: static analysis + proposal-gated patch diffs. Never runs project code. |
| 10 | `aegis/github_monitor.py`, `aegis/doc_index.py`, `aegis/research*.py` | Side workflows: GitHub digests, document search, research reports. Learn last. |

## Interview answers (30 seconds each)

- **What is AEGIS?** A local-first AI employee prototype where the AI
  only proposes actions and deterministic Python policy decides what
  actually runs, with human approval for every write.
- **Why not let the AI act directly?** Because models hallucinate and
  can be prompt-injected. Approval + policy + audit trail makes every
  action explainable and reversible.
- **What works today?** Project Health scanning (demo above), the
  proposal/approval/execute task engine, the friendly web UI, secret
  scanning with redaction, and a bounded coding assistant that never
  executes project code.
- **What does it not do yet?** No autonomous execution, no project
  test execution, GUI automation is experimental. Feature freeze:
  polish Project Health before adding anything new.
