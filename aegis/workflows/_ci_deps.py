"""CI workflow permissions and dependency/lockfile analysis helpers."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from ._yaml_subset import _parse_safe_workflow_yaml

_UNSUPPORTED_LOCKFILES = frozenset({
    "poetry.lock",
    "uv.lock",
    "Pipfile.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
})
_UNSUPPORTED_MANIFESTS = frozenset({
    "pyproject.toml",
    "package.json",
    "Pipfile",
})

_PIP_INSTALL_RE = re.compile(
    r"^(?:(?:[^\s;|&\"']*[\\/])?python3?(?:\.\d+)?(?:\.exe)?"
    r"(?:\s+(?:-[A-Za-z]+|-[WX]\s+\S+))*\s+-m\s+)?"
    r"(?:[^\s;|&\"']*[\\/])?pip3?(?:\.\d+)?(?:\.exe)?\s+install\b(.*)$",
    re.I,
)
_LEADING_ENV_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"(?:\\.|[^\"\\])*\"|[^\s]*)\s+)+"
)
_ENV_PREFIX_RE = re.compile(
    r"^(?:[^\s;|&\"']*[\\/])?env(?:\s+(?:-[iu0]+|--ignore-environment|--null|-u\s+\S+|-C\s+\S+))*\s+",
    re.I,
)
_EXEC_CMD_PREFIX_RE = re.compile(
    r"^(?:exec|command(?:\s+-[pvV]+)?)\s+",
    re.I,
)
_SUDO_PREFIX_RE = re.compile(
    r"^sudo(?:\s+(?:-[EHinPSv]+|-u\s+\S+))*\s+",
    re.I,
)
_SHELL_C_WRAPPER_RE = re.compile(
    r"^(?:(?:ba|da|z|k)?sh)\s+-[a-z]*c[a-z]*\s+(.+)$",
    re.I,
)
_ALT_PKG_INSTALL_RE = re.compile(
    r"^(?:uv\s+(?:pip\s+install|sync|add)|poetry\s+(?:install|add)|"
    r"pipenv\s+install|npm\s+(?:install|ci)|pnpm\s+(?:install|add)|yarn\s+(?:install|add))\b",
    re.I,
)
_UNANALYZABLE_INSTALL_RE = re.compile(
    r"\b(?:eval|xargs)\b.*\b(?:pip3?|uv|poetry|npm|pnpm|yarn|install)\b|\bfind\b.*-exec\b.*\bpip3?\b",
    re.I,
)
_PIP_BOOTSTRAP_PACKAGES = frozenset({"pip", "setuptools", "wheel"})
_PIP_OPTIONS_WITH_ARG = frozenset({
    "-r", "--requirement", "-c", "--constraint", "-i", "--index-url",
    "--extra-index-url", "-f", "--find-links", "--trusted-host",
    "--target", "-t", "--prefix", "--root", "--src", "--python-version",
    "--platform", "--implementation", "--abi", "--only-binary", "--no-binary",
    "--cache-dir", "--proxy", "--cert", "--client-cert", "--timeout",
    "--retries", "--exists-action", "--config-settings", "-C", "--global-option",
    "--install-option", "--build-option", "--report", "--log",
})
_IGNORED_SHELL_PREFIXES = ("echo ", "printf ", "::")
_REQ_SPEC_SPLIT_RE = re.compile(r"(===|==|~=|!=|<=|>=|<|>)")

GITHUB_PERMISSION_SCOPES = frozenset({
    "actions",
    "attestations",
    "checks",
    "contents",
    "deployments",
    "discussions",
    "id-token",
    "issues",
    "models",
    "packages",
    "pages",
    "pull-requests",
    "repository-projects",
    "security-events",
    "statuses",
})
GITHUB_PERMISSION_VALUES = frozenset({"read", "write", "none"})


def _normalize_req_path(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _parse_requirements_text(text: str) -> list[str]:
    """Return normalized logical requirement lines, skipping comments and pip options."""
    logical: list[str] = []
    buffer = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            if buffer:
                logical.append(buffer.strip())
                buffer = ""
            continue
        if line.endswith("\\"):
            buffer += line[:-1].strip() + " "
            continue
        combined = (buffer + line).strip()
        buffer = ""
        # Strip inline comments preceded by whitespace.
        combined = re.sub(r"\s+#.*$", "", combined).strip()
        if not combined or combined.startswith("-"):
            continue
        # Remove trailing --hash options from lockfile entries before pin analysis.
        combined = re.sub(r"\s+--hash=\S+", "", combined).strip()
        if combined:
            logical.append(combined)
    if buffer.strip():
        combined = re.sub(r"\s+#.*$", "", buffer.strip()).strip()
        combined = re.sub(r"\s+--hash=\S+", "", combined).strip()
        if combined and not combined.startswith("-"):
            logical.append(combined)
    return logical


def _classify_requirement(spec: str) -> str:
    """Classify a single requirement line as 'exact' or 'broad'."""
    main = spec.split(";", 1)[0].strip()
    if " @ " in main or main.startswith(("http://", "https://", "git+", "file:")):
        return "broad"
    match = _REQ_SPEC_SPLIT_RE.search(main)
    if not match:
        return "broad"
    op = match.group(1)
    if op == "==" and "*" not in main[match.end():]:
        # Multiple comma-separated specifiers with == and no broad comparator is exact.
        clauses = [c.strip() for c in main[match.start():].split(",") if c.strip()]
        if all(c.startswith("==") and not c.startswith("===") and "*" not in c for c in clauses):
            return "exact"
    return "broad"


def _classify_permissions(declared: bool, value: Any) -> dict[str, Any]:
    if not declared:
        return {
            "declared": False,
            "classification": "missing",
            "value": None,
            "error": None,
        }
    if isinstance(value, str):
        if value == "read-all":
            return {
                "declared": True,
                "classification": "read_only",
                "value": value,
                "error": None,
            }
        if value == "write-all":
            return {
                "declared": True,
                "classification": "write_enabled",
                "value": value,
                "error": None,
            }
        return {
            "declared": True,
            "classification": "invalid",
            "value": value,
            "error": f"invalid permissions scalar: {value!r}",
        }
    if isinstance(value, dict):
        if not value:
            return {
                "declared": True,
                "classification": "read_only",
                "value": {},
                "error": None,
            }
        has_write = False
        normalized: dict[str, str] = {}
        for scope, level in value.items():
            if not isinstance(scope, str) or scope not in GITHUB_PERMISSION_SCOPES:
                return {
                    "declared": True,
                    "classification": "invalid",
                    "value": value,
                    "error": f"unknown permission scope: {scope!r}",
                }
            if not isinstance(level, str) or level not in GITHUB_PERMISSION_VALUES:
                return {
                    "declared": True,
                    "classification": "invalid",
                    "value": value,
                    "error": f"invalid permission level for {scope}: {level!r}",
                }
            normalized[scope] = level
            if level == "write":
                has_write = True
        return {
            "declared": True,
            "classification": "write_enabled" if has_write else "read_only",
            "value": normalized,
            "error": None,
        }
    return {
        "declared": True,
        "classification": "invalid",
        "value": None,
        "error": "permissions must be 'read-all', 'write-all', or a scope mapping",
    }


def _split_shell_commands(script: str) -> list[str]:
    """Join backslash line continuations and split a shell script into segments."""
    joined = re.sub(r"\\\r?\n[ \t]*", " ", script)
    segments: list[str] = []
    for raw_line in joined.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Split on shell command separators outside quotes.
        start = 0
        in_single = False
        in_double = False
        escaped = False
        idx = 0
        while idx < len(line):
            ch = line[idx]
            if in_double:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_double = False
            elif in_single:
                if ch == "'":
                    in_single = False
            else:
                if ch == '"':
                    in_double = True
                elif ch == "'":
                    in_single = True
                elif ch == "#" and (idx == 0 or line[idx - 1].isspace()):
                    line = line[:idx].rstrip()
                    break
                elif ch in ";|" or (ch == "&" and idx + 1 < len(line) and line[idx + 1] == "&"):
                    part = line[start:idx].strip()
                    if part:
                        segments.append(part)
                    if (ch == "&" or ch == "|") and idx + 1 < len(line) and line[idx + 1] == ch:
                        idx += 2
                    else:
                        idx += 1
                    start = idx
                    continue
            idx += 1
        tail = line[start:].strip()
        if tail:
            segments.append(tail)
    return segments


def _tokenize_shell_args(arg_str: str) -> list[str]:
    tokens: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    for ch in arg_str:
        if in_double:
            if escaped:
                buf.append(ch)
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            else:
                buf.append(ch)
        elif in_single:
            if ch == "'":
                in_single = False
            else:
                buf.append(ch)
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch.isspace():
                if buf:
                    tokens.append("".join(buf))
                    buf = []
            else:
                buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def _is_disabled_condition(condition: Any) -> bool:
    if condition is False:
        return True
    if isinstance(condition, str):
        normalized = condition.strip().lower()
        return normalized in {"false", "${{ false }}", "${{false}}"}
    return False


def _unwrap_shell_segment(segment: str, depth: int = 0) -> list[str]:
    """Conservatively unwrap simple shell wrappers without emulating full bash."""
    if depth > 6:
        return [segment]
    seg = segment.strip()
    if not seg or seg.startswith("#"):
        return []
    # Strip leading shell negation (e.g. ! pip install requests).
    if seg.startswith("! "):
        return _unwrap_shell_segment(seg[2:], depth + 1)
    # Unwrap outer parentheses for simple subshell forms like (pip install pkg).
    if seg.startswith("(") and seg.endswith(")"):
        inner = seg[1:-1].strip()
        return [s for part in _split_shell_commands(inner) for s in _unwrap_shell_segment(part, depth + 1)]
    # Strip shell control keywords left after splitting on ';' / newlines.
    for kw in ("then ", "else ", "do "):
        if seg.lower().startswith(kw):
            return _unwrap_shell_segment(seg[len(kw):], depth + 1)
    if seg.lower() in {"fi", "done", "then", "else"}:
        return []
    if seg.lower().startswith(("if ", "elif ", "while ", "until ")):
        # Drop the condition portion only if it does not invoke an install command.
        cond = seg.split(" ", 1)[1].strip()
        if re.search(r"\b(?:pip3?|uv|poetry|npm|pnpm|yarn|install)\b", cond, re.I):
            return _unwrap_shell_segment(cond, depth + 1)
        return []
    # Strip leading env command wrapper (e.g., env PIP_NO_CACHE_DIR=1 pip install ...).
    stripped = _ENV_PREFIX_RE.sub("", seg)
    if stripped != seg:
        return _unwrap_shell_segment(stripped, depth + 1)
    # Strip leading env assignments (e.g., PIP_NO_CACHE_DIR=1 pip install ...).
    stripped = _LEADING_ENV_RE.sub("", seg)
    if stripped != seg:
        return _unwrap_shell_segment(stripped, depth + 1)
    # Strip leading exec / command wrappers.
    stripped = _EXEC_CMD_PREFIX_RE.sub("", seg)
    if stripped != seg:
        return _unwrap_shell_segment(stripped, depth + 1)
    # Strip leading sudo wrapper.
    stripped = _SUDO_PREFIX_RE.sub("", seg)
    if stripped != seg:
        return _unwrap_shell_segment(stripped, depth + 1)
    # Unwrap simple bash -c / sh -c quoted string commands.
    shell_match = _SHELL_C_WRAPPER_RE.match(seg)
    if shell_match:
        arg_tokens = _tokenize_shell_args(shell_match.group(1))
        if arg_tokens:
            inner_cmd = arg_tokens[0]
            if "$" in inner_cmd or "`" in inner_cmd:
                return [seg]
            parts = _split_shell_commands(inner_cmd)
            return [s for part in parts for s in _unwrap_shell_segment(part, depth + 1)]
    return [seg]


def _collect_ci_install_analysis(
    root: Path,
    inventory: list[Path],
    *,
    read_bytes: Callable[[Path], bytes],
) -> dict[str, Any]:
    root_resolved = root.resolve(strict=True)
    workflows = sorted(
        p for p in inventory
        if p.relative_to(root_resolved).parts[:2] == (".github", "workflows")
        and p.suffix.lower() in {".yml", ".yaml"}
    )
    installed_files: set[str] = set()
    constraint_files: set[str] = set()
    non_lockfile_installs: list[str] = []
    incomplete_analysis: list[str] = []
    parse_errors: list[str] = []

    for path in workflows:
        try:
            text = read_bytes(path).decode("utf-8", errors="replace")
        except OSError as exc:
            parse_errors.append(f"{path.name}: {exc}")
            continue
        try:
            parsed = _parse_safe_workflow_yaml(text)
        except ValueError as exc:
            parse_errors.append(f"{path.name}: {exc}")
            continue

        jobs = parsed.get("jobs")
        if not isinstance(jobs, dict):
            continue
        for job_id, job_body in jobs.items():
            if not isinstance(job_body, dict):
                continue
            if _is_disabled_condition(job_body.get("if")):
                continue
            steps = job_body.get("steps")
            if not isinstance(steps, list):
                continue
            for step in steps:
                if not isinstance(step, dict):
                    continue
                if _is_disabled_condition(step.get("if")):
                    continue
                run_script = step.get("run")
                if not isinstance(run_script, str) or not run_script.strip():
                    continue
                raw_segments = _split_shell_commands(run_script)
                expanded: list[str] = []
                for raw_seg in raw_segments:
                    expanded.extend(_unwrap_shell_segment(raw_seg))
                for segment in expanded:
                    low = segment.lower()
                    if low.startswith(_IGNORED_SHELL_PREFIXES):
                        continue
                    if _SHELL_C_WRAPPER_RE.match(segment) or _UNANALYZABLE_INSTALL_RE.search(segment):
                        msg = f"{path.name}:{job_id}:{segment[:80]}"
                        incomplete_analysis.append(msg)
                        non_lockfile_installs.append(msg)
                        continue
                    if _ALT_PKG_INSTALL_RE.match(segment):
                        non_lockfile_installs.append(f"{path.name}:{job_id}:{segment[:80]}")
                        continue
                    match = _PIP_INSTALL_RE.match(segment)
                    if not match:
                        continue
                    tokens = _tokenize_shell_args(match.group(1))
                    idx = 0
                    found_req_or_target = False
                    has_upgrade = False
                    step_targets: list[str] = []
                    step_non_lock: list[str] = []
                    while idx < len(tokens):
                        tok = tokens[idx]
                        if tok in {"-r", "--requirement"} and idx + 1 < len(tokens):
                            installed_files.add(_normalize_req_path(tokens[idx + 1]))
                            found_req_or_target = True
                            idx += 2
                            continue
                        if tok.startswith("-r") and len(tok) > 2:
                            installed_files.add(_normalize_req_path(tok[2:]))
                            found_req_or_target = True
                            idx += 1
                            continue
                        if tok.startswith("--requirement="):
                            installed_files.add(_normalize_req_path(tok.split("=", 1)[1]))
                            found_req_or_target = True
                            idx += 1
                            continue
                        if tok in {"-c", "--constraint"} and idx + 1 < len(tokens):
                            constraint_files.add(_normalize_req_path(tokens[idx + 1]))
                            idx += 2
                            continue
                        if tok.startswith("-c") and len(tok) > 2:
                            constraint_files.add(_normalize_req_path(tok[2:]))
                            idx += 1
                            continue
                        if tok.startswith("--constraint="):
                            constraint_files.add(_normalize_req_path(tok.split("=", 1)[1]))
                            idx += 1
                            continue
                        if tok in {"-U", "--upgrade"}:
                            has_upgrade = True
                            idx += 1
                            continue
                        if tok in {"-e", "--editable"} and idx + 1 < len(tokens):
                            step_non_lock.append(f"{path.name}:{job_id}:{tok} {tokens[idx + 1]}")
                            found_req_or_target = True
                            idx += 2
                            continue
                        if tok in _PIP_OPTIONS_WITH_ARG:
                            idx += 2
                            continue
                        if tok.startswith("-"):
                            idx += 1
                            continue
                        step_targets.append(tok)
                        found_req_or_target = True
                        idx += 1
                    is_bootstrap_upgrade = (
                        has_upgrade
                        and not step_non_lock
                        and bool(step_targets)
                        and all(t.lower() in _PIP_BOOTSTRAP_PACKAGES for t in step_targets)
                    )
                    if not is_bootstrap_upgrade:
                        non_lockfile_installs.extend(step_non_lock)
                        for target in step_targets:
                            non_lockfile_installs.append(f"{path.name}:{job_id}:{target}")
                        if not found_req_or_target:
                            non_lockfile_installs.append(f"{path.name}:{job_id}:pip install")

    return {
        "installed_files": sorted(installed_files),
        "constraint_files": sorted(constraint_files),
        "non_lockfile_installs": non_lockfile_installs[:20],
        "incomplete_analysis": incomplete_analysis[:20],
        "parse_errors": parse_errors[:20],
    }


def analyze_dependencies(
    root: Path,
    inventory: list[Path],
    walk_warnings: list[dict[str, Any]],
    *,
    read_bytes: Callable[[Path], bytes],
    finding_fn: Callable[[str, str, dict, str], dict],
) -> dict:
    root_resolved = root.resolve(strict=True)
    root_files = [path for path in inventory if path.parent.resolve() == root_resolved]
    requirements_files = sorted(
        p for p in root_files
        if p.name.startswith("requirements") and p.suffix.lower() == ".txt"
    )
    lockfiles = sorted(
        p for p in root_files
        if p.name.startswith("requirements") and p.suffix.lower() == ".lock"
    )
    other_manifests = sorted(
        p for p in root_files if p.name in _UNSUPPORTED_MANIFESTS
    )
    unsupported_lockfiles = sorted(
        p for p in root_files if p.name in _UNSUPPORTED_LOCKFILES
    )
    unsupported_formats = sorted(
        {p.name for p in other_manifests} | {p.name for p in unsupported_lockfiles}
    )
    manifests = requirements_files + other_manifests
    lockfile_names = {p.name for p in lockfiles}

    count = 0
    manifest_exact_pins: list[str] = []
    manifest_broad_ranges: list[str] = []
    lockfile_exact_pins: list[str] = []
    lockfile_broad_ranges: list[str] = []
    empty_lockfiles: list[str] = []
    non_empty_lockfile_names: set[str] = set()
    by_file: list[dict[str, Any]] = []
    broad_by_file: dict[str, list[str]] = {}

    for path in requirements_files + lockfiles:
        is_lock = path in lockfiles
        try:
            data = read_bytes(path).decode("utf-8", errors="replace")
        except OSError:
            continue
        entries = _parse_requirements_text(data)
        exact: list[str] = []
        broad: list[str] = []
        for entry in entries:
            if _classify_requirement(entry) == "exact":
                exact.append(f"{path.name}:{entry}")
            else:
                broad.append(f"{path.name}:{entry}")
        broad_by_file[path.name] = broad
        by_file.append({
            "path": path.name,
            "kind": "lockfile" if is_lock else "manifest",
            "requirement_count": len(entries),
            "exact_pin_count": len(exact),
            "broad_range_count": len(broad),
            "broad_entries": broad[:20],
        })
        if is_lock:
            if entries:
                non_empty_lockfile_names.add(path.name)
            else:
                empty_lockfiles.append(path.name)
            lockfile_exact_pins.extend(exact)
            lockfile_broad_ranges.extend(broad)
        else:
            count += len(entries)
            manifest_exact_pins.extend(exact)
            manifest_broad_ranges.extend(broad)

    for path in other_manifests:
        try:
            data = read_bytes(path).decode("utf-8", errors="replace")
        except OSError:
            continue
        if path.name == "package.json":
            try:
                parsed = json.loads(data)
                if isinstance(parsed, dict):
                    deps = parsed.get("dependencies")
                    dev_deps = parsed.get("devDependencies")
                    dep_count = (
                        (len(deps) if isinstance(deps, dict) else 0)
                        + (len(dev_deps) if isinstance(dev_deps, dict) else 0)
                    )
                else:
                    dep_count = 0
            except json.JSONDecodeError:
                dep_count = 0
            count += dep_count
            by_file.append({
                "path": path.name,
                "kind": "manifest_unsupported",
                "requirement_count": dep_count,
                "exact_pin_count": 0,
                "broad_range_count": 0,
                "broad_entries": [],
            })
        else:
            line_count = len([line for line in data.splitlines() if line.strip()])
            count += line_count
            by_file.append({
                "path": path.name,
                "kind": "manifest_unsupported",
                "requirement_count": line_count,
                "exact_pin_count": 0,
                "broad_range_count": 0,
                "broad_entries": [],
            })

    for path in unsupported_lockfiles:
        by_file.append({
            "path": path.name,
            "kind": "lockfile_unsupported",
            "requirement_count": 0,
            "exact_pin_count": 0,
            "broad_range_count": 0,
            "broad_entries": [],
        })

    if not manifests and lockfiles:
        count = len(lockfile_exact_pins) + len(lockfile_broad_ranges)

    ci_analysis = _collect_ci_install_analysis(root, inventory, read_bytes=read_bytes)
    ci_installed_files = ci_analysis["installed_files"]
    ci_constraint_files = ci_analysis["constraint_files"]
    ci_non_lockfile_installs = ci_analysis["non_lockfile_installs"]
    ci_incomplete_analysis = ci_analysis["incomplete_analysis"]
    ci_parse_errors = ci_analysis["parse_errors"]
    ci_uses_lockfile = bool(
        ci_installed_files
        and non_empty_lockfile_names
        and not ci_non_lockfile_installs
        and not ci_incomplete_analysis
        and not ci_parse_errors
        and all(item in non_empty_lockfile_names for item in ci_installed_files)
    )

    if ci_uses_lockfile:
        advisory_unpinned = list(lockfile_broad_ranges)
    elif lockfiles and not manifests:
        advisory_unpinned = list(lockfile_broad_ranges)
    else:
        advisory_unpinned = list(manifest_broad_ranges)
        if ci_installed_files:
            for item in ci_installed_files:
                if item in lockfile_names:
                    advisory_unpinned.extend(broad_by_file.get(item, []))

    has_supported = bool(requirements_files or lockfiles)
    has_any = bool(manifests or lockfiles or unsupported_lockfiles)
    if not has_any:
        status = "missing"
        message = "No dependency manifests or lockfiles found"
    elif not has_supported and unsupported_formats:
        status = "info"
        message = (
            f"Unsupported dependency format(s) detected ({', '.join(unsupported_formats)}); "
            "pins were NOT checked. Does not check for vulnerabilities."
        )
    elif empty_lockfiles and not (ci_uses_lockfile and not lockfile_broad_ranges):
        status = "warning"
        message = (
            f"Empty lockfile detected ({', '.join(empty_lockfiles)}); cannot verify pinned "
            "dependencies. A lockfile improves reproducibility but does not guarantee "
            "vulnerability-free dependencies."
        )
    elif ci_uses_lockfile and not lockfile_broad_ranges:
        status = "ok"
        message = (
            "Lockfile detected and installed exclusively by parsed CI steps; manifest ranges "
            "reported separately. A lockfile improves reproducibility but does not guarantee "
            "vulnerability-free dependencies."
        )
    elif ci_parse_errors and lockfiles:
        status = "warning"
        message = (
            "Could not parse one or more CI workflows to verify lockfile usage. "
            "A lockfile improves reproducibility but does not guarantee vulnerability-free dependencies."
        )
    elif advisory_unpinned or lockfile_broad_ranges or (ci_non_lockfile_installs and manifest_broad_ranges):
        status = "warning"
        if lockfiles and not ci_uses_lockfile:
            message = (
                "Broad or unpinned dependency ranges detected; CI does not install exclusively "
                "from a non-empty lockfile. A lockfile improves reproducibility but does not "
                "guarantee vulnerability-free dependencies."
            )
        elif lockfile_broad_ranges:
            message = (
                "Lockfile contains broad or unpinned dependency entries. "
                "A lockfile improves reproducibility but does not guarantee vulnerability-free dependencies."
            )
        else:
            message = (
                "Broad or unpinned dependency ranges detected; no lockfile found. "
                "Advisory pin check only; does not check for vulnerabilities."
            )
    elif ci_incomplete_analysis and lockfiles:
        status = "warning"
        message = (
            "CI dependency installation analysis is incomplete due to dynamic or "
            "unsupported wrapper command(s). A lockfile improves reproducibility "
            "but does not guarantee vulnerability-free dependencies."
        )
    elif ci_non_lockfile_installs and lockfiles and not ci_uses_lockfile:
        status = "warning"
        message = (
            "CI performs additional non-lockfile or alternative package-manager "
            "installation(s). A lockfile improves reproducibility but does not "
            "guarantee vulnerability-free dependencies."
        )
    elif unsupported_formats and not ci_uses_lockfile and not manifest_exact_pins and not lockfile_exact_pins:
        status = "info"
        message = (
            f"Unsupported dependency format(s) detected ({', '.join(unsupported_formats)}); "
            "pins were NOT checked. Does not check for vulnerabilities."
        )
    else:
        status = "ok"
        if lockfiles:
            message = (
                "Exact dependency pins and lockfile detected. "
                "A lockfile improves reproducibility but does not guarantee vulnerability-free dependencies."
            )
        else:
            message = "Dependency manifests detected with exact pins; advisory check only (does not check for vulnerabilities)."

    if unsupported_formats and "not checked" not in message.lower():
        message += (
            f" Unchecked unsupported format(s): {', '.join(unsupported_formats)}."
        )

    evidence = {
        "manifests": [p.name for p in manifests],
        "requirements_files": [p.name for p in requirements_files],
        "lockfiles": [p.name for p in lockfiles],
        "empty_lockfiles": empty_lockfiles,
        "unsupported_formats": unsupported_formats,
        "has_lockfile": bool(lockfiles),
        "ci_installed_files": ci_installed_files,
        "ci_constraint_files": ci_constraint_files,
        "ci_non_lockfile_installs": ci_non_lockfile_installs,
        "ci_incomplete_analysis": ci_incomplete_analysis,
        "ci_parse_errors": ci_parse_errors,
        "ci_uses_lockfile": ci_uses_lockfile,
        "count": count,
        "exact_pin_count": len(manifest_exact_pins),
        "broad_range_count": len(manifest_broad_ranges),
        "lockfile_exact_pin_count": len(lockfile_exact_pins),
        "lockfile_broad_range_count": len(lockfile_broad_ranges),
        "manifest_exact_pins": manifest_exact_pins[:50],
        "manifest_broad_ranges": manifest_broad_ranges[:20],
        "lockfile_exact_pins": lockfile_exact_pins[:50],
        "lockfile_broad_ranges": lockfile_broad_ranges[:20],
        "advisory_unpinned": advisory_unpinned[:20],
        "by_file": by_file,
        "walk_warnings": walk_warnings[:50],
    }
    return finding_fn("dependencies", status, evidence, message)


def analyze_ci(
    root: Path,
    inventory: list[Path],
    walk_warnings: list[dict[str, Any]],
    *,
    read_bytes: Callable[[Path], bytes],
    relative_path: Callable[[Path, Path], str],
    finding_fn: Callable[[str, str, dict, str], dict],
) -> dict:
    root_resolved = root.resolve(strict=True)
    workflows = sorted(
        p for p in inventory
        if p.relative_to(root_resolved).parts[:2] == (".github", "workflows")
        and p.suffix.lower() in {".yml", ".yaml"}
    )
    checked: list[str] = []
    missing_permissions: list[str] = []
    read_only_workflows: list[str] = []
    write_enabled_workflows: list[str] = []
    invalid_permissions: list[str] = []
    workflow_details: list[dict[str, Any]] = []

    for path in workflows:
        checked.append(path.name)
        rel = relative_path(root, path)
        try:
            data = read_bytes(path).decode("utf-8", errors="replace")
        except OSError as exc:
            invalid_permissions.append(path.name)
            workflow_details.append({
                "workflow": path.name,
                "path": rel,
                "status": "invalid",
                "workflow_permissions": _classify_permissions(False, None),
                "jobs": {},
                "parse_error": str(exc),
            })
            continue

        try:
            parsed = _parse_safe_workflow_yaml(data)
        except ValueError as exc:
            invalid_permissions.append(path.name)
            workflow_details.append({
                "workflow": path.name,
                "path": rel,
                "status": "invalid",
                "workflow_permissions": _classify_permissions(False, None),
                "jobs": {},
                "parse_error": str(exc),
            })
            continue

        wf_perm = _classify_permissions("permissions" in parsed, parsed.get("permissions"))
        jobs_raw = parsed.get("jobs")
        jobs_info: dict[str, dict[str, Any]] = {}
        invalid_jobs_error: str | None = None

        if jobs_raw is not None and not isinstance(jobs_raw, dict):
            invalid_jobs_error = "jobs must be a mapping"
        elif isinstance(jobs_raw, dict):
            for job_id, job_body in jobs_raw.items():
                if not isinstance(job_body, dict):
                    jobs_info[str(job_id)] = {
                        "declared": False,
                        "classification": "invalid",
                        "effective_classification": "invalid",
                        "source": "job",
                        "value": None,
                        "error": "job definition must be a mapping",
                    }
                    continue
                if "permissions" in job_body:
                    j_perm = _classify_permissions(True, job_body.get("permissions"))
                    jobs_info[str(job_id)] = {
                        **j_perm,
                        "effective_classification": j_perm["classification"],
                        "source": "job",
                    }
                else:
                    jobs_info[str(job_id)] = {
                        "declared": False,
                        "classification": "missing",
                        "effective_classification": wf_perm["classification"],
                        "source": "workflow" if wf_perm["declared"] else "none",
                        "value": None,
                        "error": None,
                    }

        classifications = [wf_perm["classification"]]
        classifications.extend(j["effective_classification"] for j in jobs_info.values())
        job_declared_classes = [j["classification"] for j in jobs_info.values() if j["declared"]]

        if invalid_jobs_error or wf_perm["classification"] == "invalid" or "invalid" in classifications:
            wf_status = "invalid"
            invalid_permissions.append(path.name)
        elif wf_perm["classification"] == "write_enabled" or "write_enabled" in job_declared_classes:
            wf_status = "write_enabled"
            write_enabled_workflows.append(path.name)
        elif not wf_perm["declared"] and (not jobs_info or any(j["effective_classification"] == "missing" for j in jobs_info.values())):
            wf_status = "missing"
            missing_permissions.append(path.name)
        else:
            wf_status = "read_only"
            read_only_workflows.append(path.name)

        workflow_details.append({
            "workflow": path.name,
            "path": rel,
            "status": wf_status,
            "workflow_permissions": wf_perm,
            "jobs": jobs_info,
            "parse_error": invalid_jobs_error,
        })

    evidence = {
        "workflows": checked,
        "missing_permissions": missing_permissions,
        "read_only_workflows": read_only_workflows,
        "write_enabled_workflows": write_enabled_workflows,
        "invalid_permissions": invalid_permissions,
        "workflow_details": workflow_details,
        "walk_warnings": walk_warnings[:50],
    }
    if not workflows:
        status = "missing"
        message = "No CI workflows found"
    elif invalid_permissions:
        status = "warning"
        message = "CI workflow YAML or permissions declaration is invalid"
    elif write_enabled_workflows:
        status = "warning"
        message = "CI workflow grants write permissions"
    elif missing_permissions:
        status = "warning"
        message = "CI workflow is missing explicit permissions"
    else:
        status = "ok"
        message = "CI workflows declare read-only permissions"
    return finding_fn("ci", status, evidence, message)
