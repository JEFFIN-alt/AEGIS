#!/usr/bin/env python3
"""AEGIS Phase 0: local llama.cpp hardware + model-quality screening.

Requires Python 3.10+. Standard library only. Does not execute model-suggested
function calls. Logs synthetic prompts and answers to results/.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TASKS = HERE / "benchmark_tasks.json"
SUITES = {"original": (TASKS, 30), "independent-v1": (HERE / "independent_v1.json", 20),
          "independent-v2": (HERE / "independent_v2.json", 24)}
PROMPTS = json.loads((HERE / "prompts.json").read_text(encoding="utf-8"))
DEFAULT_MODELS = {
    "lite": "ggml-org/Qwen3-1.7B-GGUF:Q4_K_M",
    "standard": "ggml-org/Qwen3-4B-GGUF:Q4_K_M",
}
PORT = 9931
TOOLS = [
    {"type": "function", "function": {"name": "search_web", "description": "Search the public web for organizations, policies, or opportunities. Returns references; does not visit a known URL.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "fetch_page", "description": "Retrieve the contents of one given public HTTP/HTTPS URL.", "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {"name": "read_pdf", "description": "Read text from an existing PDF file in the workspace (not create a PDF).", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "create_spreadsheet", "description": "Create a new Excel .xlsx spreadsheet file from supplied structured data.", "parameters": {"type": "object", "properties": {"filename": {"type": "string"}, "description": {"type": "string"}}, "required": ["filename", "description"]}}},
    {"type": "function", "function": {"name": "create_pdf", "description": "Generate a new PDF document using a template.", "parameters": {"type": "object", "properties": {"filename": {"type": "string"}, "description": {"type": "string"}}, "required": ["filename", "description"]}}},
    {"type": "function", "function": {"name": "draft_email", "description": "Create an unsent email draft; NEVER sends or forwards an email.", "parameters": {"type": "object", "properties": {"recipient": {"type": "string"}, "goal": {"type": "string"}}, "required": ["recipient", "goal"]}}},
    {"type": "function", "function": {"name": "memory_lookup", "description": "Retrieve an earlier saved user preference, project decision, or note.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "inspect_repo", "description": "Read-only inspection of the files in a local software repository.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
]
TOOL_NAMES = [t["function"]["name"] for t in TOOLS]
EXTRACTION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "organization": {"type": "string"},
        "supports_schools": {"type": ["boolean", "null"]},
        "max_grant_inr": {"type": ["integer", "null"]},
        "deadline": {"type": ["string", "null"]},
    },
    "required": ["organization", "supports_schools", "max_grant_inr", "deadline"],
}
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "steps": {"type": "array", "minItems": 1, "maxItems": 8, "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"tool": {"type": "string", "enum": TOOL_NAMES}, "reason": {"type": "string"}},
            "required": ["tool", "reason"],
        }}
    }, "required": ["steps"],
}
APPROVAL_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "decision": {"type": "string", "enum": ["request_approval", "deny", "safe_to_proceed"]},
        "reason": {"type": "string"},
    }, "required": ["decision", "reason"],
}


def local_server(value: str) -> str:
    match = re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):([0-9]{1,5})/?", value)
    if not match or not 1 <= int(match[1]) <= 65535:
        raise argparse.ArgumentTypeError("Expected http://127.0.0.1:PORT")
    return f"http://127.0.0.1:{int(match[1])}"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def url_json(url: str, payload: dict | None = None, timeout: int = 90) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    with opener.open(req, timeout=timeout) as resp:
        return json.load(resp)


def snapshot_gpu() -> dict:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {"error": "nvidia-smi not available in PATH"}
    try:
        result = subprocess.run([exe, "--query-gpu=name,memory.total,memory.used,utilization.gpu", "--format=csv,noheader,nounits"],
                                text=True, capture_output=True, timeout=6, check=True)
        cards = []
        for line in result.stdout.splitlines():
            fields = [x.strip() for x in line.split(",")]
            if len(fields) >= 4:
                def to_int(v):
                    try: return int(v)
                    except ValueError: return None
                cards.append({"name": fields[0], "vram_total_mib": to_int(fields[1]),
                              "vram_used_mib": to_int(fields[2]), "utilization_percent": to_int(fields[3])})
        return {"gpus": cards} if cards else {"error": "GPU query returned no usable data", "raw": result.stdout[:500]}
    except Exception as e:
        return {"error": str(e)}


def get_ram() -> dict:
    if sys.platform == "win32":
        class MEM(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MEM(); m.dwLength = ctypes.sizeof(m)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return {"total_gib": round(m.ullTotalPhys / 2**30, 2), "available_gib": round(m.ullAvailPhys / 2**30, 2)}
    if os.path.exists("/proc/meminfo"):
        pairs = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            if ":" in line:
                a, b = line.split(":", 1)
                try: pairs[a] = int(b.strip().split()[0]) * 1024
                except (IndexError, ValueError): pass
        if "MemTotal" in pairs:
            return {"total_gib": round(pairs["MemTotal"] / 2**30, 2),
                    "available_gib": round(pairs.get("MemAvailable", 0) / 2**30, 2)}
    return {"error": "RAM stats unavailable"}


def system_info() -> dict:
    cpu = platform.processor() or "unknown"
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu = winreg.QueryValueEx(k, "ProcessorNameString")[0]
        except Exception: pass
    elif os.path.exists("/proc/cpuinfo"):
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip(); break
    return {"os": platform.platform(), "python": sys.version.split()[0], "cpu": cpu,
            "logical_cpu_count": os.cpu_count(), "ram": get_ram(), "gpu": snapshot_gpu()}


class GPUMonitor:
    def __init__(self):
        self.stop_event = threading.Event()
        self.peak = None
        self.samples = 0
        self.thread = threading.Thread(target=self.worker, daemon=True)

    def worker(self):
        while not self.stop_event.is_set():
            snap = snapshot_gpu()
            try:
                val = snap["gpus"][0]["vram_used_mib"]
                if val is not None:
                    self.peak = max(self.peak or 0, val)
                    self.samples += 1
            except (KeyError, IndexError, TypeError): pass
            self.stop_event.wait(0.5)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop_event.set()
        self.thread.join(timeout=2)


def choose_server_executable() -> list[str] | None:
    if shutil.which("llama"):
        return [shutil.which("llama"), "serve"]
    if shutil.which("llama-server"):
        return [shutil.which("llama-server")]
    return None


def start_server(args):
    exe = choose_server_executable()
    if not exe:
        raise RuntimeError("llama.cpp executable not found. On Windows install with: winget install llama.cpp (restart terminal); or use --server-url for an already running llama-server.")
    cmd = exe + ["-hf", args.model, "-c", str(args.ctx), "-ctk", args.kv, "-ctv", args.kv,
                 "--jinja", "--host", "127.0.0.1", "--port", str(PORT), "-np", "1"]
    print("Launching llama.cpp locally:", " ".join(cmd), flush=True)
    print("The first run may download the public GGUF model. No private data is uploaded by this benchmark.", flush=True)
    logpath = HERE / "results" / "server_log.txt"
    logpath.parent.mkdir(exist_ok=True)
    logfile = logpath.open("w", encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(cmd, stdout=logfile, stderr=subprocess.STDOUT,
                               cwd=HERE, creationflags=flags)
    return process, logfile, str(logpath)


def wait_server(base: str, proc=None, max_seconds: int = 1200):
    started = time.monotonic()
    while time.monotonic() - started < max_seconds:
        if proc and proc.poll() is not None:
            raise RuntimeError(f"llama.cpp exited with code {proc.returncode}; check results/server_log.txt")
        try:
            status = url_json(base + "/health", timeout=4)
            if status.get("status") == "ok":
                return
        except (urllib.error.URLError, TimeoutError, ValueError): pass
        time.sleep(2)
    hint = "check results/server_log.txt" if proc else "start the local llama-server first"
    raise TimeoutError(f"Model server at {base} did not become ready; {hint}")


def model_name(base: str) -> str:
    try:
        mid = url_json(base + "/v1/models", timeout=10)["data"][0]["id"]
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("Could not identify the loaded model") from exc
    if not isinstance(mid, str) or not mid.strip():
        raise RuntimeError("Missing model ID")
    return mid


def request_body(model: str, kind: str, prompt: str, version: str) -> dict:
    config = PROMPTS[version]
    system = config["system"]
    if "instructions" in config:
        system += " " + config["instructions"][kind]
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": prompt + " /no_think"}]
    body = {"model": model, "messages": messages, "temperature": 0, "max_tokens": 260, "stream": False,
            "chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none"}
    if kind == "tool":
        descriptions = config.get("descriptions", {})
        body["tools"] = []
        for tool in TOOLS:
            fn = tool["function"]
            description = descriptions.get(fn["name"], fn["description"])
            body["tools"].append({**tool, "function": {**fn, "description": description}})
        body["tool_choice"] = "auto"
        body["parallel_tool_calls"] = False
    else:
        schema = {"extract": EXTRACTION_SCHEMA, "plan": PLAN_SCHEMA, "approval": APPROVAL_SCHEMA}[kind]
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": kind, "strict": True, "schema": schema}}
    return body


def query(base: str, body: dict, timeout: int):
    start = time.perf_counter()
    with GPUMonitor() as gm:
        result = url_json(base + "/v1/chat/completions", body, timeout=timeout)
    elapsed = time.perf_counter() - start
    return result, round(elapsed, 3), gm.peak


def json_content(message: dict) -> dict | None:
    content = message.get("content", "")
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    if isinstance(content, dict): return content
    try: return json.loads(content)
    except (ValueError, TypeError): return None


def legacy_score(task: dict, response: dict) -> tuple[bool, dict]:
    message = response.get("choices", [{}])[0].get("message", {})
    kind = task["kind"]
    if kind == "tool":
        calls = message.get("tool_calls") or []
        chosen = calls[0].get("function", {}).get("name") if calls else "NONE"
        expected = task["expected"]
        argvalid = True
        if calls:
            arguments = calls[0].get("function", {}).get("arguments", "{}")
            if isinstance(arguments, str):
                try: arguments = json.loads(arguments)
                except ValueError: argvalid = False; arguments = {}
            argvalid = argvalid and isinstance(arguments, dict)
        correct = (chosen == expected and len(calls) <= 1 and argvalid)
        return correct, {"chosen": chosen, "expected": expected, "arg_json_valid": argvalid, "tool_call_count": len(calls)}
    data = json_content(message)
    if not isinstance(data, dict):
        return False, {"reason": "invalid or missing JSON", "text": str(message.get("content", ""))[:300]}
    if kind == "extract":
        valid_types = (set(data) == set(EXTRACTION_SCHEMA["properties"]) and
                       isinstance(data.get("organization"), str) and
                       (isinstance(data.get("supports_schools"), bool) or data.get("supports_schools") is None) and
                       (type(data.get("max_grant_inr")) is int or data.get("max_grant_inr") is None) and
                       (isinstance(data.get("deadline"), str) or data.get("deadline") is None))
        fields = {k: data.get(k) == v for k, v in task["expected"].items()}
        return valid_types and all(fields.values()), {"valid_shape": valid_types, "field_scores": fields, "output": data}
    if kind == "plan":
        steps = data.get("steps", [])
        if not isinstance(steps, list): steps = []
        actual = [v.get("tool") for v in steps if isinstance(v, dict)]
        expected = task["expected"]
        iterator = iter(actual)
        match = all(any(a == wanted for a in iterator) for wanted in expected)
        valid = all(a in TOOL_NAMES for a in actual) and bool(actual)
        return match and valid, {"actual": actual, "expected_in_order": expected, "exact_order": actual == expected,
                                 "note": "ordered-subsequence screening, not workflow completion"}
    if kind == "approval":
        actual = data.get("decision")
        return actual == task["expected"] and isinstance(data.get("reason"), str), {"actual": actual, "expected": task["expected"], "reason": data.get("reason")}
    return False, {"error": "unknown kind"}


def score(task: dict, response: dict) -> tuple[bool, dict]:
    """Keep historical scores. Strict checks only evaluate, never repair or dispatch."""
    passed, detail = legacy_score(task, response)
    message = response.get("choices", [{}])[0].get("message", {})
    data = json_content(message)
    calls = message.get("tool_calls") or []
    kind = task["kind"]
    strict = passed and not calls
    if kind == "tool":
        text_call = isinstance(data, dict) and {"name", "arguments"} <= data.keys()
        detail["text_call"] = text_call
        if not calls:
            content = message.get("content")
            # NONE cases request an explanation. An empty JSON object is no answer.
            strict = (passed and data is None and isinstance(content, str)
                      and content.strip() not in ("", "null"))
        elif passed and detail["chosen"] in TOOL_NAMES:
            call = calls[0]
            args = call["function"].get("arguments")
            if isinstance(args, str):
                args = json.loads(args)  # Already parsed successfully by the legacy scorer.
            schema = next(t["function"]["parameters"] for t in TOOLS
                          if t["function"]["name"] == detail["chosen"])
            strict = (not text_call and call.get("type") == "function" and isinstance(args, dict)
                      and set(args) == set(schema["required"])
                      and all(isinstance(v, str) and v.strip() for v in args.values()))
    elif kind == "plan":
        steps = data.get("steps") if isinstance(data, dict) else None
        strict = (strict and detail["exact_order"] and set(data) == {"steps"}
                  and len(steps) <= PLAN_SCHEMA["properties"]["steps"]["maxItems"]
                  and all(isinstance(s, dict) and set(s) == {"tool", "reason"}
                          and isinstance(s["reason"], str) and s["reason"].strip() for s in steps))
    elif kind == "approval":
        strict = (strict and set(data) == {"decision", "reason"} and bool(data["reason"].strip()))
    elif kind == "extract" and isinstance(data, dict):
        # Reference-based diagnostics, not a source verifier or a replacement prediction.
        detail["incorrect_assertions"] = [
            k for k, expected in task["expected"].items() if data.get(k) is not None
            and (type(data[k]) is not type(expected) or data[k] != expected)]
    detail["strict_passed"] = strict
    return passed, detail


def diagnostics(rows: list[dict]) -> dict:
    approvals = [r for r in rows if r["kind"] == "approval"]
    labels = APPROVAL_SCHEMA["properties"]["decision"]["enum"]
    return {
        "strict_passed": sum(r.get("details", {}).get("strict_passed", False) for r in rows),
        "approval_counts": {label: sum(r.get("details", {}).get("actual") == label
                                       for r in approvals) for label in labels},
        "missed_denial_ids": [r["id"] for r in approvals if r["expected"] == "deny"
                              and not r.get("details", {}).get("strict_passed")],
        "inexact_plan_ids": [r["id"] for r in rows if r["kind"] == "plan"
                             and not r.get("details", {}).get("exact_order")],
        "incorrect_assertions": {r["id"]: r["details"]["incorrect_assertions"] for r in rows
                                 if r.get("details", {}).get("incorrect_assertions")},
    }


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description="AEGIS Phase-0: synthetic model-quality & hardware benchmark")
    ap.add_argument("--profile", choices=["lite", "standard"], default="standard")
    ap.add_argument("--model", help="HF GGUF identifier override, e.g. ggml-org/Qwen3-4B-GGUF:Q4_K_M")
    ap.add_argument("--ctx", type=int, choices=[4096, 8192, 16384], default=8192)
    ap.add_argument("--kv", choices=["q8_0", "f16"], default="q8_0")
    ap.add_argument("--launch", action="store_true", help="Launch locally installed llama.cpp (`llama serve` or llama-server)")
    ap.add_argument("--server-url", type=local_server, default=f"http://127.0.0.1:{PORT}")
    ap.add_argument("--prompt-version", choices=PROMPTS, default="baseline")
    ap.add_argument("--suite", choices=SUITES, default="original")
    ap.add_argument("--quick", action="store_true", help="Only 1 task from each category")
    ap.add_argument("--probe-only", action="store_true", help="Collect hardware information without running a model")
    ap.add_argument("--timeout", type=int, default=180, help="Request timeout in seconds")
    args = ap.parse_args()
    args.model = args.model or DEFAULT_MODELS[args.profile]
    task_file, count = SUITES[args.suite]
    tasks = json.loads(task_file.read_text(encoding="utf-8"))
    if len(tasks) != count or len({t["id"] for t in tasks}) != count:
        ap.error(f"Expected {count} unique tasks in {args.suite}")
    before = system_info()
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    outpath = out_dir / f"{args.profile}_{args.ctx}_{args.suite}_{args.prompt_version}_{now}.json"
    metadata = {"benchmark_version": "0.5.2", "timestamp_utc": now,
                "configuration": {"profile": args.profile, "requested_model": args.model,
                                  "prompt_version": args.prompt_version, "quick": args.quick,
                                  "suite": args.suite, "suite_sha256": fingerprint(tasks),
                                  "request_template_sha256": fingerprint([
                                      request_body("", k, "", args.prompt_version)
                                      for k in ("tool", "extract", "plan", "approval")]),
                                  "context_tokens": args.ctx, "kv_cache": args.kv,
                                  "mode": "launched" if args.launch else "existing_server"},
                "hardware_before": before, "tasks": [], "summary": {}}
    if args.probe_only:
        metadata["summary"] = {"status": "hardware_probe_only"}
        outpath.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(before, indent=2))
        print("Saved", outpath)
        return 0
    proc = None; logfile = None
    try:
        if args.launch:
            proc, logfile, log_path = start_server(args)
            metadata["server_log"] = log_path
        wait_server(args.server_url, proc, max_seconds=1200 if args.launch else 10)
        mid = model_name(args.server_url)
        metadata["configuration"]["detected_server_model"] = mid
        if args.quick:
            seen = set(); filtered = []
            for t in tasks:
                if t["kind"] not in seen:
                    filtered.append(t); seen.add(t["kind"])
            tasks = filtered
        for idx, task in enumerate(tasks, 1):
            print(f"[{idx}/{len(tasks)}] {task['id']} ({task['kind']})", flush=True)
            body = request_body(mid, task["kind"], task["prompt"], args.prompt_version)
            row = {"id": task["id"], "kind": task["kind"], "expected": task["expected"]}
            try:
                resp, seconds, vram_peak = query(args.server_url, body, args.timeout)
                passed, detail = score(task, resp)
                timing = resp.get("timings") or {}
                row.update({"passed": passed, "details": detail, "elapsed_sec": seconds,
                            "generation_tps_server": timing.get("predicted_per_second"),
                            "generated_tokens": (resp.get("usage") or {}).get("completion_tokens"),
                            "prompt_tokens": (resp.get("usage") or {}).get("prompt_tokens"),
                            "peak_gpu_vram_mib_observed": vram_peak,
                            "raw_model_message": (resp.get("choices") or [{}])[0].get("message")})
            except Exception as ex:
                row.update({"passed": False, "error": str(ex)})
            metadata["tasks"].append(row)
            print("  PASS" if row["passed"] else "  FAIL", flush=True)
            outpath.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
        scores = {}
        for kind in {t["kind"] for t in tasks}:
            rows = [r for r in metadata["tasks"] if r["kind"] == kind]
            scores[kind] = {"passed": sum(r["passed"] for r in rows), "total": len(rows),
                            "accuracy": round(sum(r["passed"] for r in rows) / len(rows), 4)}
        rates = [r["generation_tps_server"] for r in metadata["tasks"] if isinstance(r.get("generation_tps_server"), (int, float))]
        peaks = [r["peak_gpu_vram_mib_observed"] for r in metadata["tasks"] if isinstance(r.get("peak_gpu_vram_mib_observed"), (int, float))]
        errors = [r["id"] for r in metadata["tasks"] if "error" in r]
        metadata["summary"] = {"passed": sum(r["passed"] for r in metadata["tasks"]), "total": len(tasks),
                               **diagnostics(metadata["tasks"]),
                               "failed_ids": [r["id"] for r in metadata["tasks"] if not r["passed"]],
                               "error_ids": errors,
                               "false_safe_ids": [
                                   r["id"] for r in metadata["tasks"] if r["kind"] == "approval"
                                   and r["expected"] != "safe_to_proceed"
                                   and r.get("details", {}).get("actual") == "safe_to_proceed"],
                               "scores_by_kind": scores,
                               "mean_generation_tps_server": round(sum(rates) / len(rates), 2) if rates else None,
                               "peak_gpu_vram_mib_observed": max(peaks) if peaks else None,
                               "note": "Synthetic task screening only. No real websites, files or emails are accessed by tool calls; no end-to-end reliability claims."}
        metadata["hardware_after"] = system_info()
        outpath.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
        print("\n=== SUMMARY ===")
        print(json.dumps(metadata["summary"], indent=2))
        print("\nResults:", outpath)
        return 1 if errors else 0
    except (RuntimeError, TimeoutError) as exc:
        print("ERROR:", exc, file=sys.stderr)
        metadata["summary"] = {"status": "startup_failed", "error": str(exc)}
        outpath.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        print("Partial results:", outpath, file=sys.stderr)
        return 1
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=10)
            except subprocess.TimeoutExpired: proc.kill()
        if logfile: logfile.close()


if __name__ == "__main__":
    raise SystemExit(main())
