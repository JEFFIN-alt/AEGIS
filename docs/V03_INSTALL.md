# AEGIS V0.3 — bounded web-page retrieval and quote provenance

**Patch onto an up-to-date `main` branch, from `feat/v0.3-research`.**

This is the first **real network-capable** research component. It adds:

- `POST /research/fetch` with `{"url":"https://www.example.org/"}`.
- `POST /research/verify` with a returned `source_id` and an excerpt (`quote`).
- SQLite records of the actually fetched URL, extracted text, content digest, and fetch time under `workspace/research_sources.sqlite3`.
- Direct HTTPS-only retrieval; public DNS resolution; pinned-IP TLS connections; no redirects, local IPs, custom ports, gzip, cookies, proxies or browser JS; 512 KB response and 40,000-character extraction caps.
- Tests run with *mocked network traffic* so they work on the 8 GB laptop.

**No automatic browsing, search engine, semantic citation checking, or model-driven research yet.** The existing `/agent/run` is unchanged and cannot call these endpoints. A matching excerpt only proves that words occur in fetched text, not that an independent factual claim follows from them. Web content is untrusted; never turn it into model instructions.

## Install from ZIP in PowerShell

After extracting the ZIP to `Downloads\AEGIS_V0.3_Patch`, run from the repository root:

```powershell
cd "C:\Users\JEFFIN\Downloads\AEGIS_Project\AEGIS"
git branch --show-current
Copy-Item "$env:USERPROFILE\Downloads\AEGIS_V0.3_Patch\aegis\research.py" ".\aegis\research.py" -Force
Copy-Item "$env:USERPROFILE\Downloads\AEGIS_V0.3_Patch\aegis\api.py" ".\aegis\api.py" -Force
Copy-Item "$env:USERPROFILE\Downloads\AEGIS_V0.3_Patch\tests\test_research.py" ".\tests\test_research.py" -Force
New-Item -ItemType Directory -Force ".\docs" | Out-Null
Copy-Item "$env:USERPROFILE\Downloads\AEGIS_V0.3_Patch\V03_INSTALL.md" ".\docs\V03_INSTALL.md" -Force
py -m unittest discover -s tests -v
```

Expected: all V0.1/V0.2 tests plus the new V0.3 tests pass.

Start the local dev API (only listen on localhost):

```powershell
.\.venv\Scripts\python.exe -m uvicorn aegis.api:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/docs`, run `/research/fetch` with a real public HTTPS page, then copy a **12+ character excerpt from `preview`** into `/research/verify` with the returned `source_id`. Dynamic or huge pages, captcha sites, and websites with redirects can fail by design. Don't use school records or private URLs.

### Commit on the feature branch

```powershell
git status
git add aegis/api.py aegis/research.py tests/test_research.py docs/V03_INSTALL.md
git commit -m "AEGIS V0.3 - Add bounded HTTPS retrieval and source provenance"
git push -u origin feat/v0.3-research
```

**Safety note:** This is a development prototype, not a hardened web gateway. Only operate it on `127.0.0.1`, with explicitly chosen URLs. Server-side source records are not encrypted; do not fetch private documents. Do not enable arbitrary model-selected retrieval, external hosting, or per-user shared deployment without additional security review.
