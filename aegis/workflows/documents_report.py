from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from aegis.appdata import get_app_data_dir
from aegis.doc_index import DocumentIndex
from aegis.tasks.engine import TaskEngine
from aegis.tasks.store import TaskStore


def start_documents_report(engine: TaskEngine, store: TaskStore, guardian,
                           workspace_id: str, workspace_path,
                           question: str, document_filter: list[str] | None,
                           model_summary: bool = False) -> dict:
    task = engine.create_task("documents_report", workspace_id, {"question": question})
    for i, (step_id, tool) in enumerate((
        ("load_index", "document_index.read"),
        ("verify_excerpts", "document_evidence.verify"),
        ("write_report", "report.write"),
    )):
        engine.add_step(task.id, step_id, i, tool, "1", {},
                        "read" if step_id != "write_report" else "write", "project")
    engine.start_task(task.id)
    index = DocumentIndex(workspace_id)
    index.index_workspace(workspace_path)
    query_terms = set(re.findall(r"[^\W_]+", question.lower()))
    excerpts = []
    evidence_errors = []
    for row in index.connection.execute("SELECT id,path,sha256 FROM documents"):
        if document_filter and row["path"] not in document_filter:
            continue
        chunk = index.connection.execute(
            "SELECT text FROM chunks WHERE document_id=? ORDER BY chunk_no LIMIT 1",
            (row["id"],),
        ).fetchone()
        if not chunk:
            continue
        text = chunk["text"][:1500]
        if re.search(r"(?i)(ghp_|sk-|AIza|-----BEGIN.*PRIVATE KEY-----|password\s*=|token\s*=)", text):
            continue
        evidence = index.get_document_evidence(
            row["id"], text[:500], workspace=workspace_path
        )
        if not evidence["verified"]:
            evidence_errors.append({
                "path": row["path"],
                "error": evidence.get("error", "evidence_not_verified"),
            })
            continue
        score = len(query_terms & set(re.findall(r"[^\W_]+", text.lower())))
        if score:
            excerpts.append({"path": row["path"], "sha256": row["sha256"],
                             "excerpt": text[:500], "verified": True,
                             "score": score})
    index.close()
    engine.mark_step_running(task.id, "load_index")
    engine.complete_step(task.id, "load_index", "executed")
    engine.transition_step(task.id, "load_index", "verified")
    engine.mark_step_running(task.id, "verify_excerpts")
    engine.complete_step(task.id, "verify_excerpts", "executed")
    engine.transition_step(task.id, "verify_excerpts", "verified")
    now = datetime.now(timezone.utc).isoformat()
    lines = [
        "AEGIS Document Report", f"Question: {question}", f"Workspace: {workspace_id}",
        f"Timestamp UTC: {now}", "",
        "Verified excerpts:",
    ]
    if excerpts:
        for item in excerpts[:20]:
            lines.append(f"- {item['path']} sha256={item['sha256']} verified=true")
            lines.append(item["excerpt"])
    else:
        lines.append("Insufficient evidence: no verified excerpts found.")
    if evidence_errors:
        lines.extend(["", "Evidence not verified:"])
        lines.extend(f"- {item['path']}: {item['error']}" for item in evidence_errors[:20])
    model_note = "Model summary: not requested (deterministic verified excerpts only)"
    model_provider_id = None
    model_provider_model = None
    if model_summary:
        model_note = "Model summary unavailable: no model gateway provider configured"
        try:
            from aegis.gateway.config import load_config
            from aegis.gateway.router import ModelRouter
            config = load_config()
            if not config.providers:
                raise RuntimeError("no model gateway provider configured")
            router = ModelRouter(config, store)
            payload = json.dumps([{
                "path": e["path"], "sha256": e["sha256"], "excerpt": e["excerpt"][:500]
            } for e in excerpts[:10]], sort_keys=True)[:4000]
            request_hash = hashlib.sha256(payload.encode()).hexdigest()
            decision, provider = router.call(
                "Summarize only these verified document excerpts. "
                "Return exactly JSON {\"summary\":\"...\"}; do not invent facts.\n" + payload,
                schema={"type":"object","required":["summary"],"properties":{"summary":{"type":"string","maxLength":1500}},"additionalProperties":False},
                data_class="project",
            )
            summary = decision.get("summary")
            if set(decision) == {"summary"} and isinstance(summary, str) and summary and summary.isprintable() and len(summary) <= 1500:
                model_note = "MODEL-GENERATED SUMMARY (UNVERIFIED; deterministic verified excerpts above remain authoritative)\n" + summary
                model_provider_id = provider.id
                model_provider_model = provider.model
                store.append_event(task.id, "model_call", {
                    "provider_id": provider.id, "model_id": provider.model,
                    "data_class": "project", "request_hash": request_hash,
                    "outcome": "succeeded",
                })
            else:
                model_note = "Model summary unavailable: invalid model response"
                store.append_event(task.id, "model_call", {
                    "provider_id": "none", "model_id": "none",
                    "data_class": "project", "request_hash": request_hash,
                    "reason": "invalid_model_response",
                    "outcome": "invalid_response",
                })
        except Exception as exc:
            reason = str(exc).splitlines()[0][:200] or type(exc).__name__
            model_note = f"Model summary unavailable: {reason}"
            store.append_event(task.id, "model_call", {
                "provider_id": "none", "model_id": "none",
                "data_class": "project", "reason": reason, "outcome": "failed",
            })
    lines.extend(["", "MODEL SUMMARY", model_note])
    txt = "\n".join(lines)
    manifest = {
        "question": question, "workspace_id": workspace_id, "generated_at": now,
        "excerpts": excerpts, "evidence_errors": evidence_errors,
        "model_summary": model_note,
        "model_used": model_provider_id is not None,
        "providers": [model_provider_id] if model_provider_id else [],
        "model_calls": ([{"provider_id": model_provider_id,
                          "model_id": model_provider_model}]
                        if model_provider_id else []),
    }
    js = json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args = {
        "workspace_id": workspace_id, "task_id": task.id,
        "filename_txt": f"health-{stamp}.txt",
        "filename_json": f"health-{stamp}.json",
        "txt_sha256": hashlib.sha256(txt.encode()).hexdigest(),
        "json_sha256": hashlib.sha256(js.encode()).hexdigest(),
        "txt_bytes": len(txt.encode()), "json_bytes": len(js.encode()),
    }
    from aegis.workflows.project_health import REPORT_WRITE_SPEC
    proposal = guardian.propose(task.id, "write_report", workspace_id,
                                REPORT_WRITE_SPEC, args)
    staging = get_app_data_dir() / "staging" / workspace_id / task.id
    staging.mkdir(parents=True, exist_ok=True)
    (staging / args["filename_txt"]).write_bytes(txt.encode())
    (staging / args["filename_json"]).write_bytes(js.encode())
    engine.store.transition_task(task.id, "awaiting_approval")
    return {
        "task": engine.store.get_task(task.id),
        "proposal": proposal,
        "excerpts": excerpts,
        "evidence_errors": evidence_errors,
        "read_findings_summary": [
            {
                "check": "document_evidence",
                "status": "ok" if excerpts else "warning",
            }
        ],
    }
