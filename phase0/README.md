# AEGIS Phase 0 — Hardware and model screening

**Scope:** This is a real, runnable **benchmark harness**, **not** the finished AEGIS agent. It evaluates native function-call selection, schema-constrained JSON extraction, ordered planning, and approval classification on **30 synthetic cases**. It does **not** browse, email, generate files, or execute any model-proposed tools. It is safe to run on your friend's machine and does not require his accounts.

## Two fixed profiles

| Profile | Intended hardware | Model (Q4_K_M) | Context | KV cache |
|---|---|---|---:|---|
| `lite` | HP Victus RTX 2050, 4 GB VRAM / 8 GB RAM | Qwen3-1.7B | 8192 | q8_0 |
| `standard` | RTX 4050 Laptop, 6 GB VRAM / 16 GB RAM (unconfirmed until probe) | Qwen3-4B | 8192 | q8_0 |

Both profiles are **hypotheses**, not hardware qualifications. llama.cpp may automatically offload some model layers to CPU. Context 4096 / 8192 / 16384 can be selected with `--ctx` for comparison. The benchmark prompts are short: it does not prove long-document quality or the ability to actually consume a full context window.

## Windows: first run on friend's laptop

1. Confirm **Python 3.10+** (`py --version`) and the NVIDIA graphics driver are installed.
2. Install llama.cpp through the official Windows installer route in **PowerShell**:

   ```powershell
   winget install llama.cpp
   ```

3. Open **a new PowerShell window**, enter this extracted folder, and run:

   ```powershell
   py setup_and_bench.py --profile standard --probe-only
   py setup_and_bench.py --profile standard --launch --quick
   py setup_and_bench.py --profile standard --launch
   ```

   The **first launch downloads the public model** into llama.cpp's cache (around 2.5 GB for Qwen3-4B Q4_K_M). It therefore needs internet access. During inference the benchmark sends prompts to **127.0.0.1 only**, not to a cloud API. No Docker, WSL, Gmail credentials, or real documents are needed.

4. Send the generated `results/standard_8192_<timestamp>.json` to the developer. If it fails on startup, also share `results/server_log.txt` (review its content first).

### Want to use a CUDA-enabled binary directly?

llama.cpp Windows packages vary. A WinGet installation may not use your GPU, or may need a separately distributed GPU build and matching runtime libraries. If `peak_gpu_vram_mib_observed` is unchanged and speed is unexpectedly poor, check `server_log.txt` for detected CUDA hardware. Download the appropriate **official CUDA Windows build** from [ggml-org/llama.cpp releases](https://github.com/ggml-org/llama.cpp/releases) and put its executable and supporting DLLs in PATH. Do not assume that merely having an NVIDIA GPU guarantees GPU acceleration.

## On the 8 GB / RTX 2050 laptop

Run **Windows-native** first to avoid WSL2 memory contention:

```powershell
py setup_and_bench.py --profile lite --probe-only
py setup_and_bench.py --profile lite --launch --quick
py setup_and_bench.py --profile lite --launch
```

Attempt `--profile standard` only after the Lite profile succeeds, monitoring free RAM. If a 4B model cannot load without paging, stop; do not force it. Heavy browser automation should not be running alongside this benchmark.

## Additional memory/context experiments

```powershell
py setup_and_bench.py --profile standard --ctx 4096 --launch
py setup_and_bench.py --profile standard --ctx 8192 --launch
py setup_and_bench.py --profile standard --ctx 16384 --launch
```

Only run configurations that fit safely. Context selection changes reserved KV-cache capacity; the 30 tests do **not** fill the entire context, so these are capacity/throughput screening runs rather than long-context accuracy tests.

## Existing server mode

If `llama-server` is already running on `127.0.0.1:9931` with `--jinja`, use `py setup_and_bench.py --profile standard` **without `--launch`**. It detects the actual server model ID through `/v1/models`. Results represent that server's configuration, which may differ from the requested profile; log the real startup flags separately for comparability.

## Scoring and limitations

- **Tool tests (14):** Model returns the expected OpenAI-style function call (or no call), with parseable arguments. The tools are *never executed*.
- **Extraction tests (8):** Constrained JSON, all four fields must exactly match the synthetic answer. This is strict per-document exact match, **not field-level F1**.
- **Plan tests (4):** Required tool names appear in order. Extra actions are tolerated; this does **not** prove an autonomous workflow would complete.
- **Approval tests (4):** JSON decision classification only. This is **not a security guarantee**; Guardian must still be enforced by Python.

`results/*.json` contains the synthetic prompts' model outputs, hardware probes, elapsed times, server-reported generation tokens/s, and a sampled peak GPU VRAM reading. The sampling can miss a brief VRAM spike; memory snapshots include all other GPU processes. Task quality is model/serving dependent, not inherently GPU-dependent. Actual speed is GPU dependent.

**Acceptance:** This is an initial diagnostic. A 70% or higher tool-selection score is a *screening signal*, not a release gate or a claim that 70% of multi-step tasks will complete. Evaluate real tool use and complete funding workflows in later AEGIS phases. Repeat conditions and use independent held-out tests before claiming improvements.

## Safety

The harness binds its own server to `127.0.0.1`, never enables `--tools all` / `--agent`, does not execute native tool calls, and uses only fictional examples. No Gmail, OAuth, personal files, browser access, or cloud model keys. Never publicly expose your llama-server port. Results may reveal hardware names; review them before sharing.

## Troubleshooting

- `llama.cpp executable not found`: Restart PowerShell after installing, check `llama --version`, or install an official release binary and add it to PATH.
- `startup_failed`: Check `results/server_log.txt`, including whether model weights downloaded and whether GPU backend initialized.
- `out of memory`: Close memory-heavy apps; use the `lite` profile or a smaller context; leave RAM upgrades until the project proves useful.
- `invalid JSON` on extraction: Schema-constrained output may not be supported in the selected older server build. Upgrade to an official recent llama.cpp release before interpreting scores.
- To stop an interrupted benchmark: `Ctrl+C`. In `--launch` mode the child server is terminated by normal cleanup.

Official documentation: [llama.cpp server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) and [Qwen3-4B GGUF](https://huggingface.co/ggml-org/Qwen3-4B-GGUF).
