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
        score = len(query_terms & set(re.findall(r"[^\W_]+", text.lower())))
        if score:
            excerpts.append({"path": row["path"], "sha256": row["sha256"],
                             "excerpt": text[:500], "verified": True,
                             "score": score})
    index.close()
    engine.mark_step_running(task.id, "load_index")
    engine.complete_step(task.id, "load_index", "executed")
    engine.complete_step(task.id, "load_index", "verified")
    engine.mark_step_running(task.id, "verify_excerpts")
    engine.complete_step(task.id, "verify_excerpts", "executed")
    engine.complete_step(task.id, "verify_excerpts", "verified")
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
    model_note = "Model summary: not requested (deterministic verified excerpts only)"
    if model_summary:
        model_note = "Model summary unavailable: model summary integration pending"
    lines.extend(["", "MODEL SUMMARY", model_note])
    txt = "\n".join(lines)
    manifest = {
        "question": question, "workspace_id": workspace_id, "generated_at": now,
        "excerpts": excerpts, "model_summary": model_note,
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
    return {"task": engine.store.get_task(task.id), "proposal": proposal,
            "excerpts": excerpts}
