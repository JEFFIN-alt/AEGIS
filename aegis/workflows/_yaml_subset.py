"""Bounded stdlib-only YAML subset parser for GitHub Actions workflows."""

from __future__ import annotations

import json
import re
from typing import Any

_MAX_YAML_DEPTH = 32
_YAML_KEY_VALUE_RE = re.compile(r"""^((?:'(?:''|[^'])*'|"(?:\\.|[^"\\])*"|[^:#\s][^:#]*?))\s*:(?:\s(.*))?$""")
_YAML_ALIAS_RE = re.compile(r"^\*[A-Za-z0-9_-]+$")
_YAML_GLOB_RE = re.compile(r"^\*\*?$|\*[\*./?\[\]-][^\s#]*$")


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for index, ch in enumerate(line):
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
            elif ch == "#" and (index == 0 or line[index - 1].isspace()):
                return line[:index].rstrip()
    if in_single or in_double:
        raise ValueError("unclosed quoted string")
    return line.rstrip()


def _parse_yaml_scalar(raw: str) -> Any:
    value = raw.strip()
    if value == "":
        return None
    if value.startswith(("!", "&")):
        raise ValueError("unsupported YAML tag or anchor")
    if value.startswith("*"):
        if _YAML_GLOB_RE.match(value):
            return value
        if _YAML_ALIAS_RE.match(value):
            raise ValueError("unsupported YAML alias")
        raise ValueError("unsupported or ambiguous YAML '*' scalar")
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            raise ValueError("unclosed single-quoted scalar")
        return value[1:-1].replace("''", "'")
    if value.startswith('"'):
        if len(value) < 2 or not value.endswith('"'):
            raise ValueError("unclosed double-quoted scalar")
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("invalid double-quoted scalar") from exc
    if value.startswith("{"):
        return _parse_yaml_flow_mapping(value)
    if value.startswith("["):
        return _parse_yaml_flow_sequence(value)
    lowered = value.lower()
    if lowered in {"null", "~"}:
        return None
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    return value


def _split_yaml_flow(inner: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    in_single = False
    in_double = False
    escaped = False
    for index, ch in enumerate(inner):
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
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth < 0:
                    raise ValueError("unbalanced flow delimiter")
            elif ch == "," and depth == 0:
                parts.append(inner[start:index].strip())
                start = index + 1
    if depth != 0 or in_single or in_double:
        raise ValueError("unclosed flow collection")
    tail = inner[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_yaml_flow_mapping(raw: str) -> dict[str, Any]:
    if not raw.endswith("}"):
        raise ValueError("unclosed flow mapping")
    inner = raw[1:-1].strip()
    result: dict[str, Any] = {}
    if not inner:
        return result
    for entry in _split_yaml_flow(inner):
        if not entry:
            continue
        match = _YAML_KEY_VALUE_RE.match(entry)
        if not match:
            raise ValueError("invalid flow mapping entry")
        key = _unquote_yaml_key(match.group(1))
        if key in result:
            raise ValueError(f"duplicate YAML key: {key}")
        result[key] = _parse_yaml_scalar(match.group(2) or "")
    return result


def _parse_yaml_flow_sequence(raw: str) -> list[Any]:
    if not raw.endswith("]"):
        raise ValueError("unclosed flow sequence")
    inner = raw[1:-1].strip()
    if not inner:
        return []
    return [_parse_yaml_scalar(item) for item in _split_yaml_flow(inner) if item]


def _unquote_yaml_key(raw: str) -> str:
    key = raw.strip()
    if key.startswith(("!", "&", "*")):
        raise ValueError("unsupported YAML tag, anchor, or alias in key")
    if key.startswith("'"):
        if len(key) < 2 or not key.endswith("'"):
            raise ValueError("unclosed single-quoted key")
        return key[1:-1].replace("''", "'")
    if key.startswith('"'):
        if len(key) < 2 or not key.endswith('"'):
            raise ValueError("unclosed double-quoted key")
        try:
            parsed = json.loads(key)
        except json.JSONDecodeError as exc:
            raise ValueError("invalid double-quoted key") from exc
        if not isinstance(parsed, str):
            raise ValueError("non-string mapping key")
        return parsed
    return key


def _is_block_scalar_indicator(value: str) -> bool:
    return bool(re.fullmatch(r"[|>][+-]?[1-9]?|[|>][1-9][+-]?", value.strip()))


def _parse_safe_workflow_yaml(text: str) -> dict[str, Any]:
    """Safely parse a bounded subset of GitHub Actions YAML using stdlib only.

    Rejects tab indentation, multi-document streams, YAML tags/anchors/aliases,
    merge keys, duplicate keys, malformed indented content after scalar
    permissions, unbalanced quotes/flow collections, and excessive nesting.
    Preserves keys like ``on`` as strings and captures block scalar text
    (such as ``run: |``) as literal strings so downstream scanners can inspect
    shell commands without treating their contents as YAML keys.
    """
    cleaned_text = text.lstrip("\ufeff")
    raw_lines = cleaned_text.splitlines()
    tokens: list[tuple[int, int, str, str | None]] = []
    block_indent: int | None = None
    block_lines: list[str] = []
    block_target_index: int | None = None
    seen_content = False
    seen_doc_start = False
    seen_doc_end = False

    def flush_block() -> None:
        nonlocal block_indent, block_lines, block_target_index
        if block_target_index is not None:
            lno, ind, cont, _ = tokens[block_target_index]
            tokens[block_target_index] = (lno, ind, cont, "\n".join(block_lines))
        block_indent = None
        block_lines = []
        block_target_index = None

    i = 0
    while i < len(raw_lines):
        raw_line = raw_lines[i]
        line_no = i + 1
        i += 1
        if block_indent is not None:
            if not raw_line.strip():
                block_lines.append("")
                continue
            leading_chars = raw_line[:len(raw_line) - len(raw_line.lstrip(" \t"))]
            if "\t" in leading_chars and len(leading_chars) <= block_indent:
                raise ValueError(f"tab indentation not permitted at line {line_no}")
            leading = len(raw_line) - len(raw_line.lstrip(" "))
            if leading > block_indent:
                block_lines.append(raw_line[block_indent + 2:] if leading >= block_indent + 2 else raw_line.lstrip(" "))
                continue
            flush_block()

        stripped_leading = raw_line.lstrip(" \t")
        if not stripped_leading or stripped_leading.startswith("#"):
            continue
        prefix = raw_line[:len(raw_line) - len(stripped_leading)]
        if "\t" in prefix:
            raise ValueError(f"tab indentation not permitted at line {line_no}")
        stripped_marker = _strip_yaml_comment(stripped_leading).strip()
        if stripped_marker == "---":
            if seen_content or seen_doc_start or seen_doc_end:
                raise ValueError(f"multi-document workflow YAML is not supported at line {line_no}")
            seen_doc_start = True
            continue
        if stripped_marker == "...":
            if not seen_content and not seen_doc_start:
                raise ValueError(f"unexpected document end marker at line {line_no}")
            seen_doc_end = True
            continue
        if seen_doc_end:
            raise ValueError(f"multi-document workflow YAML is not supported at line {line_no}")

        seen_content = True
        indent = len(prefix)
        content = _strip_yaml_comment(stripped_leading)
        if not content:
            continue

        # Join multi-line flow collections ({ ... } / [ ... ]) safely.
        if not content.startswith("- "):
            kv = _YAML_KEY_VALUE_RE.match(content)
            raw_val = (kv.group(2) or "").strip() if kv else ""
            if raw_val.startswith(("{", "[")):
                opener = raw_val[0]
                closer = "}" if opener == "{" else "]"
                if not raw_val.endswith(closer):
                    joined = content
                    closed = False
                    while i < len(raw_lines):
                        next_raw = raw_lines[i]
                        next_stripped = next_raw.lstrip(" \t")
                        if "\t" in next_raw[:len(next_raw) - len(next_stripped)]:
                            raise ValueError(f"tab indentation not permitted at line {i + 1}")
                        i += 1
                        if not next_stripped or next_stripped.startswith("#"):
                            continue
                        piece = _strip_yaml_comment(next_stripped).strip()
                        if not piece:
                            continue
                        joined += " " + piece
                        if piece.endswith(closer):
                            kv_joined = _YAML_KEY_VALUE_RE.match(joined)
                            val_joined = (kv_joined.group(2) or "").strip() if kv_joined else ""
                            try:
                                _split_yaml_flow(val_joined[1:-1])
                                closed = True
                                content = joined
                                break
                            except ValueError:
                                continue
                    if not closed:
                        raise ValueError(f"unclosed flow collection at line {line_no}")

        tokens.append((line_no, indent, content, None))
        if not content.startswith("- "):
            match = _YAML_KEY_VALUE_RE.match(content)
            if match and match.group(2) and _is_block_scalar_indicator(match.group(2)):
                block_indent = indent
                block_lines = []
                block_target_index = len(tokens) - 1
        else:
            after_dash = content[2:]
            offset = len(after_dash) - len(after_dash.lstrip(" "))
            item_body = after_dash.strip()
            match = _YAML_KEY_VALUE_RE.match(item_body)
            if match and match.group(2) and _is_block_scalar_indicator(match.group(2)):
                # Use the key column (after "- "), not the "-" column, so sibling keys
                # in the same sequence-item mapping are never swallowed.
                block_indent = indent + 2 + offset
                block_lines = []
                block_target_index = len(tokens) - 1

    flush_block()

    if not tokens:
        raise ValueError("empty workflow YAML")

    def parse_node(pos: int, min_indent: int, depth: int) -> tuple[Any, int]:
        if depth > _MAX_YAML_DEPTH:
            raise ValueError("YAML nesting exceeds maximum depth")
        line_no, indent, content, _block = tokens[pos]
        if indent < min_indent:
            return None, pos
        if content == "-" or content.startswith("- "):
            return parse_seq(pos, indent, depth)
        return parse_map(pos, indent, depth)

    def parse_seq(pos: int, seq_indent: int, depth: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        while pos < len(tokens):
            line_no, indent, content, block_text = tokens[pos]
            if indent < seq_indent:
                break
            if indent > seq_indent:
                raise ValueError(f"unexpected indentation at line {line_no}")
            if not (content == "-" or content.startswith("- ")):
                break
            body = "" if content == "-" else content[2:].strip()
            pos += 1
            if not body:
                if pos < len(tokens) and tokens[pos][1] > seq_indent:
                    val, pos = parse_node(pos, seq_indent + 1, depth + 1)
                    items.append(val)
                else:
                    items.append(None)
                continue
            match = _YAML_KEY_VALUE_RE.match(body)
            if match and not body.startswith(("{", "[", "'", '"')):
                key = _unquote_yaml_key(match.group(1))
                raw_val = (match.group(2) or "").strip()
                item_map: dict[str, Any] = {}
                if _is_block_scalar_indicator(raw_val):
                    item_map[key] = block_text if block_text is not None else ""
                elif raw_val:
                    item_map[key] = _parse_yaml_scalar(raw_val)
                elif pos < len(tokens) and tokens[pos][1] > seq_indent:
                    child, pos = parse_node(pos, seq_indent + 1, depth + 1)
                    item_map[key] = child
                else:
                    item_map[key] = None
                while pos < len(tokens) and tokens[pos][1] > seq_indent:
                    sub_line, sub_indent, sub_content, _sub_block = tokens[pos]
                    if sub_content == "-" or sub_content.startswith("- "):
                        raise ValueError(f"unexpected sequence item at line {sub_line}")
                    extra_map, pos = parse_map(pos, sub_indent, depth + 1)
                    for ek, ev in extra_map.items():
                        if ek in item_map:
                            raise ValueError(f"duplicate YAML key: {ek}")
                        item_map[ek] = ev
                items.append(item_map)
            else:
                items.append(_parse_yaml_scalar(body))
                while pos < len(tokens) and tokens[pos][1] > seq_indent:
                    raise ValueError(f"unexpected indented content at line {tokens[pos][0]}")
        return items, pos

    def parse_map(pos: int, map_indent: int, depth: int) -> tuple[dict[str, Any], int]:
        mapping: dict[str, Any] = {}
        while pos < len(tokens):
            line_no, indent, content, block_text = tokens[pos]
            if indent < map_indent:
                break
            if indent > map_indent:
                raise ValueError(f"unexpected indentation at line {line_no}")
            if content == "-" or content.startswith("- "):
                break
            match = _YAML_KEY_VALUE_RE.match(content)
            if not match:
                raise ValueError(f"invalid mapping entry at line {line_no}")
            key = _unquote_yaml_key(match.group(1))
            if key == "<<":
                raise ValueError(f"unsupported YAML merge key at line {line_no}")
            if key in mapping:
                raise ValueError(f"duplicate YAML key: {key} at line {line_no}")
            raw_val = (match.group(2) or "").strip()
            pos += 1
            if _is_block_scalar_indicator(raw_val):
                if key == "permissions":
                    raise ValueError(
                        f"block scalar is not valid for permissions at line {line_no}"
                    )
                mapping[key] = block_text if block_text is not None else ""
            elif raw_val:
                mapping[key] = _parse_yaml_scalar(raw_val)
                if pos < len(tokens) and tokens[pos][1] > map_indent:
                    raise ValueError(
                        f"unexpected indented content after {key!r} at line {tokens[pos][0]}"
                    )
            elif pos < len(tokens) and tokens[pos][1] > map_indent:
                child, pos = parse_node(pos, map_indent + 1, depth + 1)
                mapping[key] = child
            else:
                mapping[key] = None
        return mapping, pos

    parsed, next_pos = parse_node(0, 0, 0)
    if next_pos != len(tokens):
        raise ValueError(f"unexpected trailing YAML at line {tokens[next_pos][0]}")
    if not isinstance(parsed, dict):
        raise ValueError("workflow YAML root must be a mapping")
    return parsed
