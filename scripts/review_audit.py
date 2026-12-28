#!/usr/bin/env python3
"""Read-only evidence inventory for the standalone Review skill."""
from __future__ import annotations
import argparse
import csv
import json
import re
import sys
from pathlib import Path
from typing import Any

MANIFEST_NAMES = ("review-manifest.json", "review_manifest.json")
CHECKLIST_NAMES = {"checklist.md", "checklist.mdx", "todo.md", "tasks.md", "execution-checklist.md"}
CHECKBOX_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(.*?)\s*$")
EXIT_RE = re.compile(r"(?:EXIT(?:_STATUS|_CODE)?|RETURN_CODE)\s*[:=]\s*(-?\d+)", re.I)
PLACEHOLDER_RE = re.compile(
    r"\b(?:TODO|TBD|PLACEHOLDER|LOREM IPSUM|INSERT HERE|FILL THIS IN)\b|"
    r"\[(?:insert|add|provide|your)\s+[^\]]{1,80}\]", re.I)
BOILERPLATE_RE = re.compile(r"^\s*(?:tool|command|action)\s+(?:was\s+)?executed\s+successfully[.! ]*\s*$", re.I)


def safe_resolve(root: Path, relative: str) -> Path:
    """Resolve a manifest path without allowing absolute paths or root escape."""
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("path must be a non-empty relative string")
    raw = Path(relative)
    if raw.is_absolute() or any(part == ".." for part in raw.parts):
        raise ValueError(f"unsafe relative path: {relative}")
    candidate = (root / raw).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        raise ValueError(f"path escapes execution directory: {relative}")
    return candidate


def read_text(path: Path, limit: int = 200_000) -> str:
    data = path.read_bytes()
    return data[:limit].decode("utf-8", errors="replace")


def parse_checklist(path: Path, root: Path) -> list[dict[str, Any]]:
    found = []
    try:
        content = read_text(path)
    except OSError:
        return found
    for line_no, line in enumerate(content.splitlines(), 1):
        match = CHECKBOX_RE.match(line)
        if match:
            found.append({
                "line": line_no, "text": match.group(2).strip(),
                "checked": match.group(1).lower() == "x",
                "evidence_status": "CHECKED" if match.group(1).lower() == "x" else "UNCHECKED",
                "path": path.relative_to(root).as_posix(),
            })
    return found


def schema_errors(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Supported JSON-Schema subset: type, enum, required, properties, items, minItems."""
    errors: list[str] = []
    expected = schema.get("type")
    type_map = {
        "object": dict, "array": list, "string": str, "integer": int,
        "number": (int, float), "boolean": bool, "null": type(None),
    }
    if expected in type_map:
        klass = type_map[expected]
        if expected == "integer":
            valid = isinstance(value, int) and not isinstance(value, bool)
        elif expected == "number":
            valid = isinstance(value, (int, float)) and not isinstance(value, bool)
        else:
            valid = isinstance(value, klass)
        if not valid:
            return [f"{path}: expected {expected}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: value is not in enum")
    if isinstance(value, dict):
        for required in schema.get("required", []):
            if required not in value:
                errors.append(f"{path}: missing required property {required!r}")
        for key, child_schema in schema.get("properties", {}).items():
            if key in value and isinstance(child_schema, dict):
                errors.extend(schema_errors(value[key], child_schema, f"{path}.{key}"))
    if isinstance(value, list):
        minimum = schema.get("minItems")
        if isinstance(minimum, int) and len(value) < minimum:
            errors.append(f"{path}: expected at least {minimum} item(s), got {len(value)}")
        child_schema = schema.get("items")
        if isinstance(child_schema, dict):
            for index, item in enumerate(value):
                errors.extend(schema_errors(item, child_schema, f"{path}[{index}]"))
    return errors


def has_output_evidence(text: str) -> bool:
    markers = ("STDOUT:", "OUTPUT:", "RESPONSE:", "RESULT:", "TOOL_RESPONSE:")
    upper = text.upper()
    for marker in markers:
        pos = upper.find(marker)
        if pos >= 0 and text[pos + len(marker):].strip():
            return True
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return False
    if isinstance(parsed, dict):
        return any(parsed.get(k) not in (None, "", [], {}) for k in
                   ("stdout", "output", "response", "result", "tool_response"))
    return False


def audit_log(root: Path, spec: dict[str, Any]) -> dict[str, Any]:
    path_value = spec.get("path")
    item = {
        "id": spec.get("id") or path_value or "unnamed-log", "path": path_value,
        "required": bool(spec.get("required", spec.get("mandatory", True))),
        "status": "UNVERIFIABLE", "size_bytes": None,
        "expected_action": spec.get("action") or spec.get("tool") or spec.get("command"),
        "expected_command": spec.get("command"),
        "recorded_exit_status": None, "explanation": "",
    }
    if not path_value:
        item.update(status="FAIL", explanation="Log declaration has no path.")
        return item
    try:
        path = safe_resolve(root, path_value)
    except ValueError as exc:
        item.update(status="FAIL", explanation=str(exc))
        return item
    if not path.is_file():
        item.update(status="INCOMPLETE", explanation="Expected execution log is missing.")
        return item
    item["size_bytes"] = path.stat().st_size
    if item["size_bytes"] == 0:
        item.update(status="FAIL", explanation="Execution log is empty (zero bytes).")
        return item
    try:
        content = read_text(path)
    except OSError as exc:
        item.update(status="UNVERIFIABLE", explanation=f"Cannot read log: {exc}")
        return item
    item["content_excerpt"] = content[:12_000]
    expected = item["expected_action"]
    if expected and str(expected).strip().lower() not in content.lower():
        item.update(status="UNVERIFIABLE", explanation="Log does not contain the expected action/tool identifier.")
        return item
    expected_command = item.get("expected_command")
    if expected_command and str(expected_command).strip().lower() not in content.lower():
        item.update(status="UNVERIFIABLE", explanation="Log does not contain the declared command.")
        return item
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if not lines or all(BOILERPLATE_RE.match(line) for line in lines):
        item.update(status="UNVERIFIABLE", explanation="Log contains only a success assertion, not execution evidence.")
        return item
    match = EXIT_RE.search(content)
    if not match:
        item.update(status="UNVERIFIABLE", explanation="No captured exit/return status was found in the log.")
        return item
    item["recorded_exit_status"] = int(match.group(1))
    expected_exit = spec.get("expected_exit_status", 0)
    if item["recorded_exit_status"] != expected_exit:
        item.update(status="FAIL", explanation=f"Recorded exit status {item['recorded_exit_status']} does not match expected {expected_exit}.")
        return item
    if not has_output_evidence(content) and not spec.get("allow_missing_output", False):
        item.update(status="UNVERIFIABLE", explanation="Log has action and exit status but no captured output/response.")
        return item
    item.update(status="PASS", explanation="Expected action, exit status, and captured output are present.")
    return item


def audit_artifact(root: Path, spec: dict[str, Any]) -> dict[str, Any]:
    path_value = spec.get("path")
    item = {
        "id": spec.get("id") or path_value or "unnamed-artifact", "path": path_value,
        "required": bool(spec.get("required", spec.get("mandatory", True))),
        "format": spec.get("format", "file"), "status": "UNVERIFIABLE",
        "size_bytes": None, "schema_errors": [], "explanation": "",
    }
    if not path_value:
        item.update(status="FAIL", explanation="Artifact declaration has no path.")
        return item
    try:
        path = safe_resolve(root, path_value)
    except ValueError as exc:
        item.update(status="FAIL", explanation=str(exc))
        return item
    fmt = str(item["format"]).lower()
    if fmt == "directory":
        if not path.is_dir():
            item.update(status="INCOMPLETE", explanation="Expected output directory is missing.")
            return item
        children = [p for p in path.iterdir() if p.is_file() and not p.is_symlink()]
        nonempty = [p for p in children if p.stat().st_size > 0]
        item["size_bytes"] = sum(p.stat().st_size for p in children)
        item["file_count"] = len(children)
        item["empty_file_count"] = len(children) - len(nonempty)
        item["files"] = [
            {"path": p.relative_to(root).as_posix(), "size_bytes": p.stat().st_size}
            for p in children[:100]
        ]
        if not children:
            item.update(status="INCOMPLETE", explanation="Output directory contains no files.")
            return item
        if not nonempty:
            item.update(status="FAIL", explanation="Output directory contains only empty files; it cannot count as successful output.")
            return item
        item.update(status="PASS",
                    explanation="Directory contains non-empty files; semantic contents still require reviewer inspection.")
        return item
    if not path.is_file():
        item.update(status="INCOMPLETE", explanation="Expected output artifact is missing.")
        return item
    item["size_bytes"] = path.stat().st_size
    if item["size_bytes"] == 0:
        item.update(status="FAIL", explanation="Artifact is empty (zero bytes).")
        return item
    try:
        content = read_text(path)
    except OSError as exc:
        item.update(status="UNVERIFIABLE", explanation=f"Cannot read artifact: {exc}")
        return item
    item["content_excerpt"] = content[:20_000]
    placeholders = [m.group(0) for m in PLACEHOLDER_RE.finditer(content)]
    if placeholders:
        item.update(status="UNVERIFIABLE", placeholder_markers=placeholders[:10],
                    explanation="Possible placeholder/template markers found; semantic review is required.")
        return item
    if fmt == "json":
        try:
            value = json.loads(content)
        except json.JSONDecodeError as exc:
            item.update(status="FAIL", explanation=f"Malformed JSON at line {exc.lineno}, column {exc.colno}.")
            return item
        if isinstance(spec.get("schema"), dict):
            item["schema_errors"] = schema_errors(value, spec["schema"])
            if item["schema_errors"]:
                item.update(status="FAIL", explanation="JSON does not satisfy the declared schema.")
                return item
    elif fmt == "jsonl":
        records = [line for line in content.splitlines() if line.strip()]
        if not records:
            item.update(status="UNVERIFIABLE", explanation="JSONL contains no non-empty records.")
            return item
        try:
            for line_no, line in enumerate(content.splitlines(), 1):
                if line.strip():
                    json.loads(line)
        except json.JSONDecodeError as exc:
            item.update(status="FAIL", explanation=f"Malformed JSONL record at line {line_no}: {exc.msg}.")
            return item
    elif fmt == "csv":
        rows = list(csv.reader(content.splitlines()))
        if len(rows) < 2 or not rows[0] or not any(any(c.strip() for c in row) for row in rows[1:]):
            item.update(status="UNVERIFIABLE", explanation="CSV has no meaningful data rows.")
            return item
    elif fmt in ("markdown", "text", "txt", "file", "binary"):
        if not content.strip():
            item.update(status="FAIL", explanation="Artifact contains no readable content.")
            return item
    else:
        item.update(status="UNVERIFIABLE", explanation=f"Unknown declared artifact format: {fmt}.")
        return item
    item.update(status="PASS", explanation="File exists, is non-empty, and passes declared structural checks.")
    return item


def inventory(root: Path, limit: int = 300) -> list[dict[str, Any]]:
    records = []
    for path in sorted(root.rglob("*")):
        if len(records) >= limit:
            break
        try:
            rel = path.relative_to(root)
            if "review" in rel.parts or any(part.startswith(".") for part in rel.parts):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            records.append({"path": rel.as_posix(), "size_bytes": path.stat().st_size,
                            "extension": path.suffix.lower()})
        except OSError:
            continue
    return records


def audit_run(run_dir: str | Path, skill: str | None = None) -> dict[str, Any]:
    root = Path(run_dir).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"execution directory does not exist or is not a directory: {root}")
    manifest_path = next((root / name for name in MANIFEST_NAMES if (root / name).is_file()), None)
    result: dict[str, Any] = {
        "execution_dir": str(root), "skill": skill or "unknown", "manifest_path": None,
        "manifest": None, "checklist_items": [], "logs": [], "artifacts": [], "tasks": [],
        "inventory": inventory(root), "warnings": [],
    }
    if manifest_path:
        result["manifest_path"] = str(manifest_path)
        try:
            manifest = json.loads(read_text(manifest_path))
        except (OSError, json.JSONDecodeError) as exc:
            result.update(manifest_error=f"Cannot parse review manifest: {exc}", overall_status="UNVERIFIABLE")
            return result
        if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
            result.update(manifest_error="Manifest must be an object with schema_version=1.", overall_status="UNVERIFIABLE")
            return result
        result["manifest"] = manifest
        result["skill"] = manifest.get("skill") or skill or "unknown"
        checklist_spec = manifest.get("checklist")
        checklist_value = checklist_spec.get("path") if isinstance(checklist_spec, dict) else checklist_spec
        if checklist_value:
            try:
                checklist_path = safe_resolve(root, checklist_value)
                if checklist_path.is_file():
                    result["checklist_items"] = parse_checklist(checklist_path, root)
                else:
                    result["warnings"].append(f"Checklist is missing: {checklist_value}")
            except ValueError as exc:
                result["warnings"].append(str(exc))
        logs_by_id, artifacts_by_id = {}, {}
        for spec in manifest.get("logs", []):
            if isinstance(spec, dict):
                item = audit_log(root, spec)
                result["logs"].append(item)
                logs_by_id[str(spec.get("id") or spec.get("path"))] = item
                logs_by_id[str(spec.get("path"))] = item
        for spec in manifest.get("artifacts", []):
            if isinstance(spec, dict):
                item = audit_artifact(root, spec)
                result["artifacts"].append(item)
                artifacts_by_id[str(spec.get("id") or spec.get("path"))] = item
                artifacts_by_id[str(spec.get("path"))] = item
        for task in manifest.get("tasks", []):
            if not isinstance(task, dict):
                continue
            check_status = "NOT DECLARED"
            check_text = task.get("checklist_item")
            if check_text:
                wanted = re.sub(r"\s+", " ", str(check_text)).strip().lower()
                match = next((x for x in result["checklist_items"]
                              if wanted == re.sub(r"\s+", " ", x["text"]).strip().lower()
                              or wanted in re.sub(r"\s+", " ", x["text"]).strip().lower()), None)
                check_status = match["evidence_status"] if match else "NOT FOUND"
            expected_logs = task.get("expected_logs", [])
            expected_artifacts = task.get("expected_artifacts", [])
            linked = [logs_by_id.get(str(x)) for x in expected_logs] + [artifacts_by_id.get(str(x)) for x in expected_artifacts]
            statuses = [x["status"] for x in linked if x is not None and x.get("required", True)]
            if not linked or any(x is None for x in linked):
                status = "UNVERIFIABLE"
            elif "FAIL" in statuses:
                status = "FAIL"
            elif "INCOMPLETE" in statuses:
                status = "INCOMPLETE"
            elif "UNVERIFIABLE" in statuses:
                status = "UNVERIFIABLE"
            elif statuses and all(x == "PASS" for x in statuses):
                status = "PASS"
            else:
                status = "UNVERIFIABLE"
            result["tasks"].append({
                "id": task.get("id") or f"task-{len(result['tasks'])+1}",
                "description": task.get("description", ""),
                "mandatory": bool(task.get("mandatory", True)),
                "checklist_status": check_status, "status": status,
                "expected_logs": expected_logs, "expected_artifacts": expected_artifacts,
                "recovery": task.get("recovery", ""),
                "explanation": "Structural checks only; semantic quality is assessed by the independent reviewer.",
            })
        mandatory = [x for x in result["tasks"] if x["mandatory"]]
        if not mandatory:
            result["overall_status"] = "UNVERIFIABLE"
            result["warnings"].append("No mandatory tasks are declared.")
        elif all(x["status"] == "PASS" for x in mandatory):
            result["overall_status"] = "STRUCTURALLY_VALID"
        elif any(x["status"] == "FAIL" for x in mandatory):
            result["overall_status"] = "FAILED"
        elif any(x["status"] == "INCOMPLETE" for x in mandatory):
            result["overall_status"] = "INCOMPLETE"
        else:
            result["overall_status"] = "UNVERIFIABLE"
    else:
        result["warnings"].append("Legacy run has no manifest; inspect target skill instructions and infer its own requirements.")
        candidates = []
        for path in root.rglob("*"):
            try:
                if path.is_file() and path.name.lower() in CHECKLIST_NAMES and "review" not in path.relative_to(root).parts:
                    candidates.append(path)
            except OSError:
                continue
        for path in candidates[:20]:
            result["checklist_items"].extend(parse_checklist(path, root))
        result["overall_status"] = "UNVERIFIABLE"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only execution evidence auditor for Review.")
    parser.add_argument("run_dir", help="Exact execution directory, not a parent containing multiple runs.")
    parser.add_argument("--skill", help="Target skill name for legacy runs without a manifest.")
    args = parser.parse_args(argv)
    try:
        result = audit_run(args.run_dir, args.skill)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc), "overall_status": "UNVERIFIABLE"}, indent=2))
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result.get("overall_status") == "STRUCTURALLY_VALID" else 1


if __name__ == "__main__":
    raise SystemExit(main())
