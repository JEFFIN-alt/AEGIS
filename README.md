# AEGIS — Local-first AI employee (early development)

**Core idea: AI can suggest. Python decides.** Nothing writes, sends, or
executes without a proposal a human approves first.

## Demo in 10 seconds — Project Health

```bash
pip install -r requirements.txt
python demo_project_health.py .          # or any project folder
```

Read-only, offline scan of a project (structure, docs, license,
dependencies, CI, tests, large files, secrets, git) with a health
score and a fix-first list. Nothing is changed, no tests are executed,
no model or network is used. This is the same deterministic scanner
the full app runs behind its proposal/approval workflow.

Example output on this repo: health score **79/100**.

New here? Read [docs/MODULE_MAP.md](docs/MODULE_MAP.md) — every module
in plain words, in the order to learn them.

> **Feature freeze:** Project Health is the one polished workflow.
> New features wait until it is demo-ready end to end.

## Chat with a free API (no cash)
Set `OPENROUTER_API_KEY` (free, no card) and restart — chat works via
OpenRouter free models (50 requests/day). See [docs/FREE_API.md](docs/FREE_API.md).
Try in chat: `remember I like Manglish` or `check my project health` —
both return an approval card; nothing runs without your approval.
Memory lives in one `memory.md` file. Heavy GPU tasks:
[docs/GPU_HEAVY_TASKS.md](docs/GPU_HEAVY_TASKS.md) (honest: no automatic free GPU).

## Full assistant tools (all approval-gated)
Web search (DuckDuckGo/Bing, free, no key), reminders (local, due banner in UI),
file explain/edit (diff shown, then Confirm apply), email + calendar
(read-only, env-var setup), voice (browser mic + speak replies), and a
Telegram bridge (`python -m aegis.telegram_bridge`; approvals stay in the UI).
Setup: [docs/ASSISTANT_SETUP.md](docs/ASSISTANT_SETUP.md).
WhatsApp is honestly not available (Meta business verification required).

AEGIS is a local-first personal assistant prototype. The V0.6 development
workflow researches one public page and saves a question-focused report.
The offline funding demo is a separate example. Model evaluation stays in
`phase0/` and its prompts do not control the application.

Experimental GUI observation and bounded action endpoints were added for
Windows; see the GUI section below. They are not production-ready.

## Project Health Report

Configure workspaces in `workspaces.toml` (or `AEGIS_WORKSPACES_FILE`) using
`[[workspaces]] id = "..." path = "..." description = "..."` entries. Start a
deterministic offline report with `POST /tasks` using `kind`,
`workspace_id`, and no raw path. The task remains awaiting approval; approve
the report proposal separately, then execute `POST /proposals/{id}/execute`.
Reports are stored under AEGIS application data.

Test files are detected but never executed; project test execution requires a
separate approved isolated subsystem.

Project Health reports use restart-safe application-data staging and atomic,
SHA-256-verified writes. Re-executing matching report output is idempotent.

Project Health supports optional `inputs.model_summary=true`. Deterministic
findings remain authoritative; model text is labeled unverified and
unavailable summaries fall back safely. Provider consent can be managed through
the local `/consents` endpoints; project/personal hosted use requires consent.

## GitHub monitoring

Configure monitors in `monitors.toml` (or `AEGIS_MONITORS_FILE`) and run once
with `python -m aegis.monitor_cli` or `python -m aegis.github_monitor`.
Monitoring is metadata-only for configured issues/releases, has no built-in
daemon, and writes digests under AEGIS application data. It never modifies
repositories.

## Document intelligence

Document inventory and search support bounded PDF, DOCX, TXT, and Markdown
workspaces. Indexes and search results stay in application data. Use
`GET /documents/search` and `GET /documents` for read-only access. Legacy inline
write/fetch routes (`POST /documents/index` and `POST /research/multi_report`)
return HTTP 410 and require the proposal/approval workflow instead.
Document and multi-source report files are proposal/approval-gated and stored
under application data. Optional model summaries are bounded and unverified;
deterministic evidence remains authoritative.

## Bounded coding assistant

The coding assistant performs static repository/stacktrace analysis and
proposal-gated patch diffs. It never executes project code/tests or arbitrary
shell commands, and never commits or pushes Git changes.

The `coding_patch` core task stages a workspace.apply_patch proposal;
workspace files change only after separate approval and execution.

## Architecture and roadmap

- [Architecture](docs/ARCHITECTURE.md)
- [Security](docs/SECURITY.md)
- [Roadmap](docs/ROADMAP.md)

The current API is proposal/approval/execute driven for external fetches and
all writes. Task and step state, durable intents, recovery, audit events and
run receipts are persisted in the canonical application-data task store. The
Swagger/OpenAPI surface is the supported integration surface; the bundled web
UI now provides the Phase 12A human-friendly shell: Home with skill cards
(`Check my project`, `Explain a file`, `Propose a fix`, plus coming-soon
placeholders), an Approval modal that chains separate `approve` and `execute`
requests, an Add project flow (`POST /workspaces`), and a friendly Project
Health result viewer. Settings is a read-only stub in Phase 12A. The Phase 11B
Advanced views (`Tasks & Approvals`, `Projects`, `Coding`, and `Legacy Studio`)
remain available under the collapsible `Advanced` section in the sidebar.

### Phase 10D hardening status

10D.1 legacy inline side-effect routes are disabled with HTTP 410; 10D.2
canonical task, research-source and document-index storage is enforced; 10D.3
durable intents and crash recovery protect approved execution; 10D.4 enforces
task/step transitions and workspace conflicts; 10D.5 routes model calls through
the configured gateway; 10D.6 verifies document evidence and coding patches;
10D.7 bounds Project Health traversal and reports resource warnings; and 10D.8
adds API-level end-to-end lifecycle regression coverage and keeps these docs in
sync. Project test execution, GUI execution, and other inline side effects
remain intentionally disabled.

The loopback API has no shared-secret or user-authentication layer yet. The
local-only host/origin checks are a network boundary, not caller identity or
authorization. Run it only on a trusted machine and never expose it through a
proxy, tunnel, or public interface.

## Local chat

From the repository in PowerShell, start the existing FastAPI app on loopback.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn aegis.api:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

Open http://127.0.0.1:8000/ and type `/help` for offline capabilities. With a
local llama.cpp server on port 9931, ask a question and try a follow-up.
The browser shows the conversation until cleared or reloaded. Chat keeps
up to two complete prior exchanges that fit with the question in a
3,000-byte UTF-8 context before formatting for llama.cpp. Each user and
assistant turn has its own role. Older turns may be missing, and the model
can still mistake its own suggestions for user statements. Check important
attributions against the original messages.
Chat has no tool execution or approval path. Keep this unauthenticated
server on a trusted machine. Do not expose it through a proxy or tunnel.

### Starting the local Qwen3 inference server (WSL2 + Windows)

Running AEGIS alone does not start the model server. Both must run for local chat.

In Ubuntu WSL2 (`wsl` from PowerShell):

```bash
cd ~/aegis-llama
export CUDA_LIB_BASE="$HOME/prometheus/.venv/lib/python3.12/site-packages/nvidia"
export LD_LIBRARY_PATH="$PWD/llama-b13170:$CUDA_LIB_BASE/cuda_runtime/lib:$CUDA_LIB_BASE/cublas/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
./llama-b13170/llama-server -hf ggml-org/Qwen3-1.7B-GGUF:Q4_K_M -c 4096 -ctk q8_0 -ctv q8_0 -ngl 99 --parallel 1 --jinja --host 127.0.0.1 --port 9931
```

Keep that terminal open. Then start AEGIS in a separate Windows PowerShell terminal.

## STUDIO | Local documents

Select Studio at the same address. No model is required.

* Place a PDF directly in `workspace/` (or the directory configured by
  `AEGIS_WORKSPACE`). Type its filename, e.g. `notes.pdf`, and press Read PDF.
  Use only trusted files. The parser runs in-process. Limits are 5 MiB,
  40 pages and 60,000 extracted characters. Empty pages are flagged.
  Scanned images need OCR, which is unavailable. Encrypted PDFs are unsupported.
* `POST /studio/create` is disabled (HTTP 410 Gone) because inline workspace
  writes bypass proposal/approval. Use the proposal-gated task workflow instead.
* To include saved research evidence, enter the source ID and one exact
  excerpt from the report below. Studio checks the stored text hash and
  matches the excerpt with whitespace normalized. It includes the URL,
  source ID and hash. The body is your own text. Check its accuracy and
  the relevance of the excerpt yourself.

## V0.6 | Research a page

> **Legacy route notice (Phase 10D.1):** `POST /research/report` and
> `POST /research/fetch` are disabled (HTTP 410 Gone) because they executed
> external fetches and workspace writes inline without separate approval. Use
> `POST /agent/research` to create a proposal, then approve via
> `POST /proposals/{id}/approve` and execute via
> `POST /proposals/{id}/execute_research` (or `/execute`).

```powershell
# Legacy inline route (now returns HTTP 410 Gone):
# POST http://127.0.0.1:8000/research/report
```

The report contains up to three extracts, a source URL, timestamp, record ID
and SHA-256 of the stored text. Each extract is checked against the local
source. This confirms text provenance only. Treat quotations as untrusted
and check whether they answer the question. There is no search, crawling,
automatic follow-up or email. Keep private URLs and secrets out of requests.

* By default, Python ranks sentences and short passages by overlap with
  question terms. Synonyms or indirect answers may be missed. No matches
  produce an `insufficient_evidence` report. HTML and plain text are supported,
  up to 512,000 download bytes and 40,000 extracted characters. Redirects,
  private addresses and PDFs are excluded.
* Set `use_model = $true` to ask a local Qwen3-1.7B llama.cpp server on port
  9931 to select passage numbers once. The question and up to five passages
  go to the local model. No tools are provided. An empty selection abstains.
  An unavailable model, invalid selection or oversized input falls back to
  keyword ranking. The response's `method` records which path ran.
* Canonical source databases, document indexes and reports reside under AEGIS
  application data, keyed by workspace/task. They are unencrypted by default.
  The explicit request is the trusted local boundary; the API has no user
  authentication or shared-secret caller authentication.

For the optional live smoke test, run only when authorizing the specified
public documentation page. It uses a temporary workspace and no model.

```powershell
$env:AEGIS_LIVE_TEST_URL = 'https://example.org/'
try {
    .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_research_report.py -k test_authorized_public_documentation_page -v
} finally {
    Remove-Item Env:AEGIS_LIVE_TEST_URL
}
```

## GUI observation and bounded actions (experimental, Windows-only)

These endpoints are experimental and Windows-only. On non-Windows platforms,
`/gui/observe` returns `available: false`, and `/agent/gui` and `/agent/gui/act`
decline without calling a model.

* `GET /gui/observe` — read-only foreground/top-level window metadata (titles,
  class names, PIDs, screen size). No screenshots, no clicks, no typing.
  Works without a model.
* `POST /agent/gui` — dry-run GUI planning. A local llama.cpp server on port
  9931 chooses among `observe_only`, `suggest_focus_window`, or `decline`.
  `suggest_focus_window` must match an observed window title (case-insensitive).
  The model cannot supply coordinates, code, URLs, or approvals. Always returns
  `dry_run: true` and `executed: false`.
* `POST /agent/gui/act` — bounded GUI planning. `dry_run` defaults to `true`.
  `dry_run: false` returns HTTP 410 Gone until a proposal-backed GUI execution
  integration is implemented. Inline `approved` fields are rejected (HTTP 422).

These GUI endpoints are experimental and Windows-only.

## Developer: run without an AI model or GPU

Requires **Python 3.11+** and Git. Tested in CI on 3.11 and 3.12; local
development uses 3.12. After installing requirements as above:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m aegis
```

The offline demo creates `workspace/funders_demo.csv` using **fictional source URLs and fictional organizations**, and prints **draft-only** emails. There is no internet access, Gmail token, model download, or sending capability. Never use its fictional funder list for real outreach.

Open `http://127.0.0.1:8000/docs` for the API explorer. `/health` and `/tools` are read-only. `POST /demo/funding` is disabled (HTTP 410 Gone) because inline workspace writes require the proposal/approval workflow. **Do not expose this development server publicly.**

## Reproduce the hardware and inference benchmark

Clone the GitHub repository, enter `phase0` and run the probe first:

```powershell
git clone https://github.com/JEFFIN-alt/AEGIS.git
cd AEGIS\phase0
py setup_and_bench.py --profile standard --probe-only
```

Then, after reading [`phase0/README.md`](phase0/README.md), install a supported llama.cpp build with GPU acceleration and run:

```powershell
py setup_and_bench.py --profile standard --launch --quick
py setup_and_bench.py --profile standard --launch
```

Model downloads require internet, free disk space and a llama.cpp binary accessible through PATH. This benchmark uses synthetic tasks, localhost requests and **does not execute the proposed model tool calls**. Share only the generated `phase0/results/*.json` and relevant sanitized server logs with the project owner; do not commit machine-identifying benchmark results, tokens or private documents.

If the repository is private, GitHub access must be granted before cloning.

## Workflow

- **On developer laptop**: code, unit-test, commit and push; optional Lite Qwen benchmark when it fits RAM.
- **On friend's laptop**: clone or pull, run the same unit tests, benchmark real hardware, report reproducible failures.
- **CI**: install the project dependencies from `requirements.lock` and run offline unit tests on Ubuntu and Windows for Python 3.11 and 3.12. CI does not run Qwen inference.
- **Evaluation**: keep benchmark prompts separate from production permissions and review changes before publishing.

## Safety status / known limitations

- Guardian is only an **initial** permission gate, not a hardened security boundary.
- The example email-send tool is a **non-networked stub** even when approved.
- The synthetic CSV demo does not verify URLs or research claims. The research endpoint checks excerpt provenance separately.
- There is no autonomous planning loop, memory DB, Gmail OAuth or browser automation.
- Task state, audit events, durable intents, crash recovery and proposal replay
  protection are implemented in the canonical task store. A shared-secret
  caller-authentication layer is still planned.
- GUI endpoints are Windows-only and experimental. `/agent/gui/act` rejects inline `approved` (HTTP 422) and returns HTTP 410 Gone when `dry_run=false`.
- Legacy inline side-effect routes (`POST /research/report`, `POST /research/fetch`, `POST /studio/create`, `POST /demo/funding`, `POST /agent/run`, `POST /documents/index`, `POST /research/multi_report`) return HTTP 410 Gone. Side effects require the separate proposal/approval/execute lifecycle.
- Never commit personal data, `.env`, OAuth tokens, model weights, benchmark results or real inbox contents.

## V0.2 bounded AI controller (experimental)

This version adds `GET /agent/status` and `POST /agent/run`. The latter calls **a
locally running** `llama-server` on `127.0.0.1:9931` and requests a
schema-constrained JSON decision. The model may only choose between answering,
listing prototype tools, or triggering the **fictional funding demo**. It cannot
supply arbitrary tool arguments, filenames, recipients, URLs or approvals.
The controller validates the decision independently of the model grammar.

Without a local model server, `/agent/status` returns `connected: false` and
`/agent/run` returns HTTP 503. **This is expected on the 8 GB development laptop**
and is not a failed unit test. The scripted backend is test-only; it does not
pretend to be an AI.

To test controller logic without a GPU:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

When the CUDA-enabled llama-server is available on the friend's machine, run
it with `--jinja --host 127.0.0.1 --port 9931` and the chosen model. Then
start FastAPI and use `/docs` to try `/agent/status` followed by `/agent/run`.
V0.5 evaluated Qwen3-1.7B on three synthetic suites. Both calibration prompts
were rejected as production defaults. See [evaluation results](phase0/README.md).

**Safety notice:** AEGIS is not currently suitable for public deployment,
real funder research, processing private email, or granting arbitrary tool access.

## Additional notes

- `/docs` loads Swagger UI assets from CDN. Use `Invoke-RestMethod` or `curl` if you need offline access to the API.
- `/agent/run` is disabled (HTTP 410 Gone) because it allowed model-triggered inline `offline_demo` workspace writes without separate approval. Use `/chat` for read-only chat or proposal-gated `/tasks` / `/agent/research` workflows.
