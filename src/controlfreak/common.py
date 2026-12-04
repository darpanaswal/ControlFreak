"""Shared helpers: data locations, file IO, the JSON request type and answer validation."""

from __future__ import annotations

import datetime as dt
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[1]  # in a checkout: <repo>/src/controlfreak


def data_dir(name: str) -> Path:
    """prompts/ or library/: inside the installed package (the wheel carries copies), else at the repository root."""
    installed = PACKAGE_DIR / name
    return installed if installed.is_dir() else REPO_ROOT / name


PROMPTS_DIR = data_dir("prompts")


class PipelineError(RuntimeError):
    pass


@dataclass
class JsonRequest:
    """One LLM call: system prompt, user message, and the JSON schema the answer must match."""

    custom_id: str
    system: str
    user: str
    schema: Dict[str, Any]
    schema_name: str = "result"


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- IO


def read_jsonl(path: Path) -> Iterator[Dict[str, Any]]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                log(f"warning: skipping invalid JSON at {path}:{line_no}: {exc}")


def write_jsonl(path: Path, rows: Iterable[Dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    count = 0
    with tmp.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            count += 1
    tmp.replace(path)
    return count


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- answer validation


def validate(value: Any, schema: Dict[str, Any], path: str = "$") -> List[str]:
    """Minimal JSON-schema check for the subset the answer schemas use."""
    errors: List[str] = []
    kind = schema.get("type")
    checks = {"object": dict, "array": list, "string": str, "boolean": bool}
    if kind in checks and not isinstance(value, checks[kind]):
        return [f"{path}: expected {kind}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']}")
    if kind == "object":
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing {key!r}")
        if schema.get("additionalProperties") is False:
            errors.extend(f"{path}: unexpected {key!r}" for key in value if key not in properties)
        for key, sub in properties.items():
            if key in value:
                errors.extend(validate(value[key], sub, f"{path}.{key}"))
    if kind == "array" and "items" in schema:
        for i, item in enumerate(value):
            errors.extend(validate(item, schema["items"], f"{path}[{i}]"))
    return errors


def coerce(value: Any, schema: Dict[str, Any]) -> Any:
    """Fix harmless type slips: "true"/"false" strings, a bare string for a list."""
    kind = schema.get("type")
    if kind == "boolean" and isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    if kind == "array" and isinstance(value, str):
        value = [value]
    if kind == "array" and isinstance(value, list):
        return [coerce(item, schema.get("items", {})) for item in value]
    if kind == "object" and isinstance(value, dict):
        props = schema.get("properties", {})
        return {key: coerce(val, props[key]) if key in props else val for key, val in value.items()}
    return value


def extract_json(text: str) -> Any:
    """Parse the first complete JSON object in ``text``."""
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in output")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    return obj


def dedupe(items: List[Any]) -> List[Any]:
    """Drop repeated items, keeping order; works for unhashable items such as dicts."""
    seen, out = set(), []
    for item in items:
        key = json.dumps(item, sort_keys=True)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def parse_and_validate(text: str, schema: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    try:
        obj = extract_json(text)
    except ValueError as exc:
        return None, f"invalid JSON: {exc}: {text[:200]!r}"
    obj = coerce(obj, schema)
    errors = validate(obj, schema)
    if errors:
        return None, "schema violation: " + "; ".join(errors[:5])
    for key, value in obj.items():  # repeated list items
        if isinstance(value, list):
            obj[key] = dedupe(value)
    return obj, None
