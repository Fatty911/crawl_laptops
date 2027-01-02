"""Extensible hardware blocklist for known defective CPUs, GPUs, and architectures."""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

BLOCKLIST_PATH = Path(__file__).resolve().parent.parent / "config" / "hardware_blocklist.json"
VALID_COMPONENTS = ("cpu", "gpu")


def _compile_model_pattern(model: str) -> re.Pattern[str]:
    tokens = [re.escape(part) for part in re.split(r"[\s-]+", model.strip()) if part]
    body = r"[\s-]*".join(tokens)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.I)


def _compile_entry(entry: dict[str, Any]) -> tuple[re.Pattern[str], ...]:
    raw_patterns = entry.get("patterns")
    if isinstance(raw_patterns, list) and raw_patterns:
        return tuple(re.compile(str(pattern), re.I) for pattern in raw_patterns if str(pattern).strip())
    models = entry.get("models")
    if isinstance(models, list) and models:
        return tuple(_compile_model_pattern(str(model)) for model in models if str(model).strip())
    return ()


@lru_cache(maxsize=8)
def _load_cached(resolved_path: str, mtime_ns: int, size: int) -> dict[str, Any]:
    del mtime_ns, size
    data = json.loads(Path(resolved_path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError(f"{resolved_path}: expected a JSON object with an entries list")
    entries: list[dict[str, Any]] = []
    for raw in data["entries"]:
        if not isinstance(raw, dict):
            raise ValueError(f"{resolved_path}: blocklist entry must be a JSON object")
        entry_id = str(raw.get("id") or "").strip()
        component = str(raw.get("component") or "").strip().lower()
        if not entry_id or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", entry_id):
            raise ValueError(f"{resolved_path}: invalid blocklist entry id {entry_id!r}")
        if component not in VALID_COMPONENTS:
            raise ValueError(f"{resolved_path}: unsupported component {component!r} for {entry_id}")
        compiled = _compile_entry(raw)
        if not compiled:
            raise ValueError(f"{resolved_path}: blocklist entry {entry_id} has no match patterns or models")
        entries.append({**raw, "id": entry_id, "component": component, "_compiled": compiled})
    return {
        "version": data.get("version", 1),
        "updated_at": str(data.get("updated_at") or ""),
        "entries": entries,
    }


def load_hardware_blocklist(path: str | Path = BLOCKLIST_PATH) -> dict[str, Any]:
    """Load the hardware blocklist config with compiled regex matchers."""
    target = Path(path).resolve()
    stat = target.stat()
    return _load_cached(str(target), stat.st_mtime_ns, stat.st_size)


def public_hardware_blocklist(blocklist: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the public UI-safe summary of active hardware blocklist entries."""
    source = load_hardware_blocklist() if blocklist is None else blocklist
    public_entries = []
    for entry in source.get("entries", []):
        public_entries.append(
            {
                "id": entry["id"],
                "component": entry["component"],
                "vendor": str(entry.get("vendor") or ""),
                "architecture": str(entry.get("architecture") or ""),
                "label": str(entry.get("label") or entry["id"]),
                "models": [str(m) for m in entry.get("models") or [] if str(m).strip()],
                "reason": str(entry.get("reason") or ""),
            }
        )
    return {
        "version": source.get("version", 1),
        "updated_at": str(source.get("updated_at") or ""),
        "entries": public_entries,
    }


def _component_texts(record: dict[str, Any], component: str) -> list[str]:
    evidence = record.get("evidence")
    evidence_value = evidence.get(component) if isinstance(evidence, dict) else None
    candidates: list[Any] = [
        record.get(component),
        evidence_value,
        record.get("title"),
        record.get("model"),
    ]
    field_evidence = record.get("field_evidence")
    if isinstance(field_evidence, dict):
        readings = field_evidence.get(component)
        if isinstance(readings, list):
            for reading in readings:
                if isinstance(reading, dict):
                    candidates.append(reading.get("value"))
                    candidates.append(reading.get("raw"))
    result: list[str] = []
    for value in candidates:
        if value is None:
            continue
        text = unicodedata.normalize("NFKC", str(value)).strip()
        if text:
            result.append(text)
    return result


def match_blocked_hardware(
    record: dict[str, Any], blocklist: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Return every active blocklist entry matched by a laptop record."""
    source = load_hardware_blocklist() if blocklist is None else blocklist
    entries = source.get("entries", [])
    if not entries:
        return []
    text_cache: dict[str, list[str]] = {}
    matched: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        entry_id = str(entry.get("id") or "")
        component = str(entry.get("component") or "").lower()
        if not entry_id or entry_id in seen or component not in VALID_COMPONENTS:
            continue
        compiled = entry.get("_compiled") or _compile_entry(entry)
        texts = text_cache.get(component)
        if texts is None:
            texts = _component_texts(record, component)
            text_cache[component] = texts
        if any(pattern.search(text) for text in texts for pattern in compiled):
            seen.add(entry_id)
            matched.append(entry)
    return matched


def blocked_hardware_reasons(
    record: dict[str, Any], blocklist: dict[str, Any] | None = None
) -> list[str]:
    """Return deterministic publish-gate rejection reasons for blocked hardware."""
    return [
        f"blocked_{entry['component']}:{entry['id']}"
        for entry in match_blocked_hardware(record, blocklist)
    ]


def active_block_reasons(blocklist: dict[str, Any] | None = None) -> set[str]:
    """Return the set of currently authorized hardware-blocklist rejection codes."""
    source = load_hardware_blocklist() if blocklist is None else blocklist
    return {
        f"blocked_{entry['component']}:{entry['id']}"
        for entry in source.get("entries", [])
        if entry.get("id") and entry.get("component") in VALID_COMPONENTS
    }
