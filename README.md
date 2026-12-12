# AEGIS — Local-first AI employee (early development)

**Status: V0.1 foundation.** The repository currently contains **two separate components**:

1. **`aegis/`**: a working **offline deterministic tool-layer demo** with a permission gate, a shared tool registry, fictional funder records, CSV generation, and **draft-only** emails. It contains **no language model, real research or Gmail access yet**.
2. **`phase0/`**: a 30-task local-model and hardware screening harness. When tested later on the RTX 4050 host, it can download and benchmark an open-weight Qwen model through llama.cpp.

Developed on an 8 GB RAM / RTX 2050 laptop. Intended to be cloned and hardware-tested later on a friend's RTX 4050 / 16 GB RAM system **if those specs are confirmed**. No RAM upgrade is required to develop the current deterministic tool layer.

## Developer: run without an AI model or GPU

Requires **Python 3.10+** and Git. In PowerShell, inside this repository:

```powershell
py -m unittest discover -s tests -v
py -m aegis
```

The offline demo creates `workspace/funders_demo.csv` using **fictional source URLs and fictional organizations**, and prints **draft-only** emails. There is no internet access, Gmail token, model download, or sending capability. Never use its fictional funder list for real outreach.

To run the small optional HTTP service:

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m uvicorn aegis.api:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/docs` for the API explorer. `/health` and `/tools` are read-only. `POST /demo/funding` runs the synthetic demonstration, saving its CSV inside `workspace/`. **Do not expose this development server publicly.**

## Collaborator: hardware and inference benchmark later

After the repo is on GitHub, clone it, enter `phase0` and run the probe first:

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

If the repository is private, GitHub access must be granted before cloning. The clone URL above assumes you create a repository named `JEFFIN-alt/AEGIS`; it does not exist automatically.

## Workflow

- **On developer laptop**: code, unit-test, commit and push; optional Lite Qwen benchmark when it fits RAM.
- **On friend's laptop**: clone or pull, run the same unit tests, benchmark real hardware, report reproducible failures.
- **CI**: run standard-library-only unit tests on pushes. It does not run Qwen inference.
- **Next development target**: model interface with strict JSON schema, real source retrieval and citation provenance, without unsafe external actions.

## Safety status / known limitations

- Guardian is only an **initial** permission gate, not a hardened security boundary.
- The example email-send tool is a **non-networked stub** even when approved.
- The synthetic CSV demo **does not verify URLs or research claims**; real citation provenance is a later milestone.
- There is no autonomous planning loop, memory DB, Gmail OAuth, browser automation, or meaningful model quality assessment yet.
- Never commit personal data, `.env`, OAuth tokens, model weights, benchmark results or real inbox contents.
- Repository access and publishing to GitHub are separate actions; this ZIP has **not** been published.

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
py -m unittest discover -s tests -v
```

When the CUDA-enabled llama-server is available on the friend's machine, run
it with `--jinja --host 127.0.0.1 --port 9931` and the chosen model. Then
start FastAPI and use `/docs` to try `/agent/status` followed by `/agent/run`.
Actual model compatibility and accuracy remain **unverified** until Phase 0.

**Safety notice:** AEGIS is not currently suitable for public deployment,
real funder research, processing private email, or granting arbitrary tool access.
