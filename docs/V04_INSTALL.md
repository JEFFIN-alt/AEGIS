# AEGIS V0.4: One bounded AI-selected research action

This patch adds `/agent/research`. It has two separate inputs: **a natural-language prompt and an explicitly supplied HTTPS URL**. A Qwen-compatible local model is asked only whether to fetch the provided URL or decline. The model **cannot supply or modify the URL**, add arbitrary parameters, send mail, or approve unrelated actions.

The fetcher reuses V0.3's DNS checks, HTTPS certificate verification, 512 KB download cap, no-redirect policy and SQLite source evidence. Optionally provide a quote for deterministic exact-matching against the source after fetch.

**This is not an autonomous search engine, general-purpose assistant, semantic fact checker, or complete agent loop.** It is our first controlled bridge between model decisions and real tools. It still needs real llama.cpp testing on actual hardware. A request to `/agent/research` without a local `llama-server` on port 9931 returns HTTP 503. Offline unit tests use a clearly labeled scripted backend.

## Install (after updating main and creating a development branch)

From project root in PowerShell:

```powershell
Expand-Archive "$env:USERPROFILE\Downloads\AEGIS_V0.4_Agent_Research_Patch.zip" -DestinationPath "$env:TEMP\AEGIS_V04" -Force
Copy-Item "$env:TEMP\AEGIS_V04\aegis\agent_research.py" .\aegis\agent_research.py -Force
Copy-Item "$env:TEMP\AEGIS_V04\aegis\api.py" .\aegis\api.py -Force
Copy-Item "$env:TEMP\AEGIS_V04\tests\test_agent_research.py" .\tests\test_agent_research.py -Force
New-Item -ItemType Directory -Force .\docs | Out-Null
Copy-Item "$env:TEMP\AEGIS_V04\docs\V04_INSTALL.md" .\docs\V04_INSTALL.md -Force
py -m unittest discover -s tests -v
```

You should see **39** tests passing (the previous 28 plus 11), if no unrelated changes have occurred. GitHub Actions must also pass before merging.

## With llama.cpp later

Start a compatible CUDA-enabled llama-server locally on port 9931 with a model that supports constrained JSON-schema generation. Run AEGIS FastAPI on `127.0.0.1:8001`, then visit `/docs` and try `POST /agent/research`:

```json
{
  "prompt": "Retrieve the webpage I supplied so I can inspect its text",
  "url": "https://www.python.org/",
  "quote": "Notice: This page displays a fallback because interactive scripts did not run."
}
```

It can return a source record and quote check if the *model chooses to fetch*. Without a loaded model, 503 is **expected**, not a failed implementation. For now, the automated tests prove the Python wiring only.

## Security boundaries and limitations

- Explicit URLs still invoke a network request; keep the API bound to `127.0.0.1` and private.
- The `approved=True` value inside the call path represents the existence of a separate user-supplied URL at this trusted localhost API boundary, **not** a production-ready user-authentication/approval system.
- Never allow web page text to become a system prompt or tool instruction.
- Webpage preview text may contain attacks. Treat it as untrusted data.
- No autonomous internet search, redirects, fallback proxies, Gmail, file editing, email sending or arbitrary tool execution.
- The Qwen model's selection accuracy and latency **have not been measured**.
