"""Offline, entirely synthetic funding workflow to prove tool composition."""
import csv
import json
from pathlib import Path
from typing import Any
from .guardian import Policy
from .registry import Tool, ToolRegistry

REQUIRED_FIELDS = ("organization", "region", "eligibility", "source_url")

def validate_funders(data: list[dict[str, Any]]) -> list[dict[str, str]]:
    if not isinstance(data, list):
        raise ValueError("Funders must be a list")
    rows: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("Funder must be an object")
        if any(not isinstance(item.get(k), str) or not item[k].strip() for k in REQUIRED_FIELDS):
            raise ValueError("Missing or invalid required funding field")
        # This verifies the presence of a source field; it DOES NOT verify claims against the web.
        if not item["source_url"].startswith(("https://", "http://")):
            raise ValueError("A URL must have an http(s) scheme")
        rows.append({k: item[k] for k in REQUIRED_FIELDS})
    return rows

def write_csv(rows: list[dict[str, str]], path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as fp:
        writer = csv.DictWriter(fp, fieldnames=REQUIRED_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return str(path)

def make_drafts(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [{"organization": row["organization"],
             "subject": "Inquiry about educational support eligibility",
             "body": (f"Dear {row['organization']} team,\n\n"
                      "We are exploring support for basic computer education. "
                      "Could you share your eligibility criteria and application process?\n\n"
                      "Kind regards"),
             "status": "DRAFT_ONLY"} for row in rows]

def build_registry(policy: Policy) -> ToolRegistry:
    registry = ToolRegistry(policy)
    registry.register(Tool("validate_funders", "Validate synthetic funding rows", "read", validate_funders))
    registry.register(Tool("make_drafts", "Prepare unsent draft emails", "read", make_drafts))
    registry.register(Tool("write_csv", "Create CSV in workspace", "write",
                           lambda rows, path: write_csv(rows, policy.resolve_output(str(path)))))
    registry.register(Tool("send_email", "Demonstration of approval denial", "external",
                           lambda **_: "No real mail integration in starter"))
    return registry

def run_offline_demo(workspace: Path, fixture: Path) -> dict[str, Any]:
    policy = Policy(workspace)
    registry = build_registry(policy)
    source = json.loads(fixture.read_text(encoding='utf-8'))
    rows = registry.execute("validate_funders", data=source)
    csv_file = registry.execute("write_csv", rows=rows, path='funders_demo.csv')
    drafts = registry.execute("make_drafts", rows=rows)
    return {"mode": "OFFLINE_SYNTHETIC_DEMO", "csv_file": csv_file,
            "funders": len(rows), "email_drafts": drafts,
            "warning": "Fictional organizations, no web verification, no emails sent"}
