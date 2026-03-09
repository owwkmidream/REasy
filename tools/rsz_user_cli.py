from __future__ import annotations

import argparse
import difflib
import inspect
import json
import re
import runpy
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from file_handlers.rsz.rsz_file import RszFile
from tools.rsz_headless_editor import HeadlessRszEditor
from utils.type_registry import TypeRegistry


GAME_ALIASES = {
    "mhr": "mhrise",
}

ENUM_FILE_ALIASES = {
    "dd2": "dd2",
    "dmc5": "dmc5",
    "kunitsugami": "kunitsugami",
    "mhrise": "mhrise",
    "mhst3": "mhst3",
    "mhwilds": "mhws",
    "mhws": "mhws",
    "o2": "o2",
    "pragmata": "pragmata",
    "re2": "re2",
    "re2rt": "re2rt",
    "re3": "re3",
    "re3rt": "re3rt",
    "re4": "re4",
    "re7": "re7",
    "re7rt": "re7rt",
    "re8": "re8",
    "re9": "re9",
    "reresistance": "reresistance",
    "sf6": "sf6",
}

SKILL_ENUM_ALIAS_DIR = PROJECT_ROOT / "skills" / "reasy-rsz-user" / "data" / "enum_aliases"

LOOKUP_GROUP_FILES = {
    "re4": {
        "item": [
            "CH_ITEM_NAME_LOOKUP.json",
            "AO_ITEM_NAME_LOOKUP.json",
            "MC_ITEM_NAME_LOOKUP.json",
        ],
        "weapon": [
            "CH_WEAPON_NAME_LOOKUP.json",
            "AO_WEAPON_NAME_LOOKUP.json",
            "MC_WEAPON_NAME_LOOKUP.json",
        ],
        "status_effect": [
            "STATUS_EFFECT_NAME_LOOKUP.json",
        ],
    }
}

LOOKUP_GROUP_OVERRIDES = {
    "re4": {
        "chainsaw.ItemID": ["item"],
        "chainsaw.WeaponID": ["weapon"],
        "chainsaw.StatusEffectID": ["status_effect"],
    }
}


def _normalize_game_name(value: str | None) -> str | None:
    if not value:
        return None
    lowered = value.strip().lower()
    return GAME_ALIASES.get(lowered, lowered)


def _infer_game_key(game: str | None, registry_path: Path | None = None) -> str | None:
    normalized_game = _normalize_game_name(game)
    if normalized_game:
        return normalized_game
    if registry_path is None:
        return None
    stem = registry_path.stem.lower()
    if stem.startswith("rsz"):
        return stem[3:]
    return None


def resolve_registry_path(
    repo_root: Path,
    registry_path: str | None,
    game: str | None,
    *,
    required: bool,
) -> Path | None:
    if registry_path:
        resolved = Path(registry_path).expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Registry JSON not found: {resolved}")
        return resolved

    normalized_game = _normalize_game_name(game)
    if normalized_game:
        candidate = repo_root / "resources" / "data" / "dumps" / f"rsz{normalized_game}.json"
        if not candidate.is_file():
            raise FileNotFoundError(
                f"Could not resolve --game {game!r} to a registry JSON under "
                f"{repo_root / 'resources' / 'data' / 'dumps'}"
            )
        return candidate

    if required:
        raise ValueError("This command requires --registry <path> or --game <name>.")
    return None


def resolve_enum_path(
    repo_root: Path,
    game: str | None,
    registry_path: Path | None = None,
    *,
    required: bool,
) -> Path | None:
    game_key = _infer_game_key(game, registry_path)
    if not game_key:
        if required:
            raise ValueError("This command requires --game <name> or a registry/game combination that can infer enum JSON.")
        return None

    enum_stem = ENUM_FILE_ALIASES.get(game_key)
    if not enum_stem:
        if required:
            raise FileNotFoundError(f"No enum JSON alias configured for game key: {game_key}")
        return None

    candidate = repo_root / "resources" / "data" / "enums" / f"{enum_stem}_enums.json"
    if not candidate.is_file():
        if required:
            raise FileNotFoundError(f"Enum JSON not found: {candidate}")
        return None
    return candidate


def resolve_enum_alias_path(
    repo_root: Path,
    game: str | None,
    registry_path: Path | None = None,
) -> Path | None:
    game_key = _infer_game_key(game, registry_path)
    if not game_key:
        return None
    alias_stem = ENUM_FILE_ALIASES.get(game_key)
    if not alias_stem:
        return None
    candidate = repo_root / "skills" / "reasy-rsz-user" / "data" / "enum_aliases" / f"{alias_stem}.json"
    if candidate.is_file():
        return candidate
    return None


def load_enum_catalog(
    repo_root: Path,
    game: str | None,
    registry_path: Path | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], Path]:
    enum_path = resolve_enum_path(repo_root, game, registry_path, required=True)
    with enum_path.open("r", encoding="utf-8") as handle:
        return json.load(handle), enum_path


def load_enum_alias_catalog(
    repo_root: Path,
    game: str | None,
    registry_path: Path | None = None,
) -> tuple[dict[str, dict[int, list[str]]], Path | None]:
    alias_path = resolve_enum_alias_path(repo_root, game, registry_path)
    if alias_path is None:
        return {}, None

    with alias_path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)

    catalog: dict[str, dict[int, list[str]]] = {}
    for enum_type, entries in raw.items():
        if not isinstance(entries, list):
            continue
        enum_bucket: dict[int, list[str]] = {}
        for entry in entries:
            if not isinstance(entry, dict) or "value" not in entry:
                continue
            try:
                value = int(entry["value"])
            except (TypeError, ValueError):
                continue
            aliases = [str(item) for item in entry.get("aliases", []) if str(item).strip()]
            if aliases:
                enum_bucket[value] = aliases
        if enum_bucket:
            catalog[enum_type] = enum_bucket
    return catalog, alias_path


def load_name_lookup_catalog(
    repo_root: Path,
    game: str | None,
    registry_path: Path | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], list[Path]]:
    game_key = _infer_game_key(game, registry_path)
    if not game_key:
        return {}, []

    group_map = LOOKUP_GROUP_FILES.get(game_key, {})
    if not group_map:
        return {}, []

    assets_dir = repo_root / "Assets"
    if not assets_dir.is_dir():
        return {}, []

    catalog: dict[str, list[dict[str, Any]]] = {}
    loaded_paths: list[Path] = []

    for group, file_names in group_map.items():
        group_entries: list[dict[str, Any]] = []
        for file_name in file_names:
            path = assets_dir / file_name
            if not path.is_file():
                continue
            with path.open("r", encoding="utf-8") as handle:
                languages = json.load(handle)
            group_entries.append(
                {
                    "source": path.stem,
                    "path": path,
                    "languages": languages,
                }
            )
            loaded_paths.append(path)
        if group_entries:
            catalog[group] = group_entries
    return catalog, loaded_paths


def infer_lookup_groups(game: str | None, registry_path: Path | None, enum_type: str) -> list[str]:
    game_key = _infer_game_key(game, registry_path)
    if game_key:
        override = LOOKUP_GROUP_OVERRIDES.get(game_key, {}).get(enum_type)
        if override is not None:
            return list(override)

    if enum_type == "chainsaw.ItemID" or enum_type.endswith(".ItemID"):
        return ["item"]
    if enum_type == "chainsaw.WeaponID" or enum_type.endswith(".WeaponID"):
        return ["weapon"]
    if "StatusEffect" in enum_type:
        return ["status_effect"]
    return []


def get_lookup_name_records(
    lookup_catalog: dict[str, list[dict[str, Any]]],
    game: str | None,
    registry_path: Path | None,
    enum_type: str,
    value: int,
) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    value_key = str(value)
    for group in infer_lookup_groups(game, registry_path, enum_type):
        for source in lookup_catalog.get(group, []):
            for language, values in source.get("languages", {}).items():
                if not isinstance(values, dict):
                    continue
                name = values.get(value_key)
                if not name or name == "#Rejected#":
                    continue
                records.append(
                    {
                        "group": group,
                        "source": source["source"],
                        "language": language,
                        "name": str(name),
                    }
                )
    return records


def summarize_lookup_names(
    lookup_catalog: dict[str, list[dict[str, Any]]],
    game: str | None,
    registry_path: Path | None,
    enum_type: str,
    value: int,
) -> dict[str, list[str]]:
    summary: dict[str, list[str]] = {}
    for record in get_lookup_name_records(lookup_catalog, game, registry_path, enum_type, value):
        language = record["language"]
        summary.setdefault(language, [])
        if record["name"] not in summary[language]:
            summary[language].append(record["name"])
    return summary


def normalize_lookup_text(value: str | int | None) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).strip().lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[_/\\\-]+", " ", text)
    text = re.sub(r"[()\[\]{}<>,.:;!?\"'`]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def build_lookup_keys(value: str | int | None) -> set[str]:
    normalized = normalize_lookup_text(value)
    if not normalized:
        return set()
    compact = normalized.replace(" ", "")
    keys = {normalized, compact}
    return {item for item in keys if item}


def coerce_int_literal(raw_value: str) -> int:
    return int(raw_value, 0)


def try_parse_int_literal(raw_value: str) -> int | None:
    try:
        return int(str(raw_value).strip(), 0)
    except (TypeError, ValueError):
        return None


def find_enum_entry(enum_values: list[dict[str, Any]], value: int) -> dict[str, Any] | None:
    for entry in enum_values:
        if entry.get("value") == value:
            return entry
    return None


def search_enum_entries(enum_values: list[dict[str, Any]], query: str, *, limit: int | None = None) -> list[dict[str, Any]]:
    lowered = query.strip().lower()
    matched = [
        entry
        for entry in enum_values
        if lowered in str(entry.get("name", "")).lower() or lowered in str(entry.get("value", "")).lower()
    ]
    if limit is not None:
        return matched[:limit]
    return matched


def get_enum_aliases(
    alias_catalog: dict[str, dict[int, list[str]]],
    enum_type: str,
    value: int,
) -> list[str]:
    return alias_catalog.get(enum_type, {}).get(value, [])


def score_candidate_text(
    query: str,
    candidate_text: str,
) -> tuple[float, str]:
    query_keys = build_lookup_keys(query)
    candidate_keys = build_lookup_keys(candidate_text)
    if not query_keys or not candidate_keys:
        return 0.0, "none"

    for query_key in query_keys:
        if query_key in candidate_keys:
            return 1.0, "exact"

    for query_key in query_keys:
        for candidate_key in candidate_keys:
            if len(query_key) >= 3 and query_key in candidate_key:
                return 0.94, "substring"
            if len(candidate_key) >= 3 and candidate_key in query_key:
                return 0.9, "superstring"

    query_norm = normalize_lookup_text(query)
    candidate_norm = normalize_lookup_text(candidate_text)
    ratio = difflib.SequenceMatcher(None, query_norm, candidate_norm).ratio()

    query_tokens = set(query_norm.split())
    candidate_tokens = set(candidate_norm.split())
    token_overlap = 0.0
    if query_tokens and candidate_tokens:
        token_overlap = len(query_tokens & candidate_tokens) / max(len(query_tokens), len(candidate_tokens))

    score = max(ratio, ratio * 0.75 + token_overlap * 0.25)
    if score <= 0:
        return 0.0, "none"
    return score, "fuzzy"


def resolve_enum_query(
    enum_type: str,
    enum_values: list[dict[str, Any]],
    alias_catalog: dict[str, dict[int, list[str]]],
    lookup_catalog: dict[str, list[dict[str, Any]]],
    game: str | None,
    registry_path: Path | None,
    query: str,
    *,
    limit: int = 10,
    min_score: float = 0.35,
) -> list[dict[str, Any]]:
    query_numeric = try_parse_int_literal(query)
    candidates: list[dict[str, Any]] = []

    for entry in enum_values:
        name = str(entry.get("name", ""))
        value = entry.get("value")
        if not isinstance(value, int):
            continue

        best_score = 0.0
        best_reason = "none"
        matched_text = None

        if query_numeric is not None and query_numeric == value:
            best_score = 1.0
            best_reason = "numeric"
            matched_text = str(value)

        name_score, name_reason = score_candidate_text(query, name)
        if name_score > best_score:
            best_score = name_score
            best_reason = f"{name_reason}_name"
            matched_text = name

        aliases = get_enum_aliases(alias_catalog, enum_type, value)
        for alias in aliases:
            alias_score, alias_reason = score_candidate_text(query, alias)
            if alias_score > best_score:
                best_score = alias_score
                best_reason = f"{alias_reason}_alias"
                matched_text = alias

        lookup_records = get_lookup_name_records(lookup_catalog, game, registry_path, enum_type, value)
        for record in lookup_records:
            lookup_score, lookup_reason = score_candidate_text(query, record["name"])
            if lookup_score > best_score:
                best_score = lookup_score
                best_reason = f"{lookup_reason}_lookup_{record['language']}"
                matched_text = record["name"]

        if best_score < min_score:
            continue

        candidates.append(
            {
                "name": name,
                "value": value,
                "score": round(best_score, 4),
                "reason": best_reason,
                "matched_text": matched_text,
                "aliases": aliases,
                "lookup_matches": summarize_lookup_names(lookup_catalog, game, registry_path, enum_type, value),
            }
        )

    candidates.sort(key=lambda item: (-item["score"], str(item["name"]).lower(), item["value"]))
    return candidates[:limit]


def load_rsz(
    file_path: str,
    registry_path: Path | None,
    *,
    skip_data: bool = False,
) -> tuple[RszFile, bytes, Path]:
    resolved_file = Path(file_path).expanduser().resolve()
    if not resolved_file.is_file():
        raise FileNotFoundError(f"Input file not found: {resolved_file}")

    raw = resolved_file.read_bytes()
    rsz = RszFile()
    rsz.filepath = str(resolved_file)
    if registry_path is not None:
        rsz.type_registry = TypeRegistry(str(registry_path))
    try:
        rsz.read(raw, skip_data=skip_data)
    except AttributeError as exc:
        if "'NoneType' object has no attribute 'get'" in str(exc):
            if registry_path is not None:
                raise RuntimeError(
                    f"Failed to parse {resolved_file.name} with registry {registry_path.name}: "
                    "the registry appears incompatible or incomplete for this file."
                ) from exc
            raise RuntimeError(
                f"Failed to parse {resolved_file.name}: field metadata is missing. "
                "Retry with --registry or --game."
            ) from exc
        raise
    return rsz, raw, resolved_file


def _resolve_type_name(rsz: RszFile, type_id: int) -> str:
    if type_id <= 0:
        return "0x00000000"
    if rsz.type_registry is None:
        return f"0x{type_id:08X}"
    type_info = rsz.type_registry.get_type_info(type_id)
    if type_info and "name" in type_info:
        return type_info["name"]
    return f"0x{type_id:08X}"


def resolve_instance_type_name(rsz: RszFile, instance_id: int) -> str:
    if instance_id < 0 or instance_id >= len(rsz.instance_infos):
        return f"Instance[{instance_id}]"
    return _resolve_type_name(rsz, rsz.instance_infos[instance_id].type_id)


def find_instances_by_type(rsz: RszFile, type_name: str) -> list[int]:
    matched: list[int] = []
    target = type_name.strip()
    for instance_id, inst_info in enumerate(rsz.instance_infos):
        if instance_id == 0 or inst_info.type_id <= 0:
            continue
        if _resolve_type_name(rsz, inst_info.type_id) == target:
            matched.append(instance_id)
    return matched


def _preview_bytes(raw: bytes | bytearray | memoryview, limit: int = 32) -> dict[str, Any]:
    data = bytes(raw)
    return {
        "__class__": "bytes",
        "length": len(data),
        "preview_hex": data[:limit].hex(),
    }


def to_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return _preview_bytes(value)
    if isinstance(value, dict):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(item) for item in value]
    if hasattr(value, "__slots__"):
        payload: dict[str, Any] = {"__class__": value.__class__.__name__}
        for name in value.__slots__:
            if name.startswith("_") or not hasattr(value, name):
                continue
            payload[name] = to_jsonable(getattr(value, name))
        return payload
    if hasattr(value, "__dict__"):
        payload = {"__class__": value.__class__.__name__}
        for name, item in vars(value).items():
            if name.startswith("_"):
                continue
            payload[name] = to_jsonable(item)
        return payload
    return repr(value)


def _collect_main_userdata(rsz: RszFile) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for userdata_info in rsz.userdata_infos:
        items.append(
            {
                "hash": getattr(userdata_info, "hash", 0),
                "string": rsz.get_userdata_string(userdata_info),
            }
        )
    return items


def _collect_rsz_userdata(rsz: RszFile) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for userdata_info in rsz.rsz_userdata_infos:
        entry: dict[str, Any] = {
            "instance_id": getattr(userdata_info, "instance_id", 0),
            "string": rsz.get_rsz_userdata_string(userdata_info),
        }
        for attr_name in ("hash", "type_id", "json_path_hash", "data_size", "rsz_offset"):
            if hasattr(userdata_info, attr_name):
                entry[attr_name] = getattr(userdata_info, attr_name)
        if hasattr(userdata_info, "embedded_instance_infos"):
            entry["embedded_instance_count"] = len(getattr(userdata_info, "embedded_instance_infos", []))
        if hasattr(userdata_info, "embedded_userdata_infos"):
            entry["embedded_userdata_count"] = len(getattr(userdata_info, "embedded_userdata_infos", []))
        items.append(entry)
    return items


def export_instances(
    rsz: RszFile,
    *,
    include_fields: bool,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    instances: list[dict[str, Any]] = []
    for instance_id, inst_info in enumerate(rsz.instance_infos):
        if instance_id == 0:
            continue
        entry: dict[str, Any] = {
            "instance_id": instance_id,
            "type_id": inst_info.type_id,
            "type_name": _resolve_type_name(rsz, inst_info.type_id),
            "crc": inst_info.crc,
            "is_rsz_userdata": instance_id in getattr(rsz, "_rsz_userdata_set", set()),
        }
        fields = rsz.parsed_elements.get(instance_id)
        if fields is not None:
            entry["field_count"] = len(fields)
            entry["field_names"] = list(fields.keys())
            if include_fields:
                entry["fields"] = {name: to_jsonable(item) for name, item in fields.items()}
        instances.append(entry)
        if limit is not None and len(instances) >= limit:
            break
    return instances


def build_summary(
    rsz: RszFile,
    input_file: Path,
    registry_path: Path | None,
    *,
    max_instances: int = 25,
) -> dict[str, Any]:
    type_counts: Counter[str] = Counter()
    for instance_id, inst_info in enumerate(rsz.instance_infos):
        if instance_id == 0 or inst_info.type_id <= 0:
            continue
        type_counts[_resolve_type_name(rsz, inst_info.type_id)] += 1

    return {
        "file": {
            "path": str(input_file),
            "signature": getattr(getattr(rsz, "header", None), "signature", b"").decode("ascii", errors="ignore").rstrip("\x00"),
            "is_usr": rsz.is_usr,
            "is_pfb": rsz.is_pfb,
            "is_scn": rsz.is_scn,
            "is_pfb16": rsz.is_pfb16,
            "has_embedded_rsz": rsz.has_embedded_rsz,
            "game_version": rsz.game_version,
            "registry_json": str(registry_path) if registry_path else None,
        },
        "counts": {
            "gameobjects": len(rsz.gameobjects),
            "folders": len(rsz.folder_infos),
            "resources": len(rsz.resource_infos),
            "prefabs": len(rsz.prefab_infos),
            "main_userdata": len(rsz.userdata_infos),
            "rsz_userdata": len(rsz.rsz_userdata_infos),
            "object_table": len(rsz.object_table),
            "instance_infos": len(rsz.instance_infos),
            "parsed_instances": len([key for key, value in rsz.parsed_elements.items() if key != 0 and value]),
        },
        "resources": [rsz.get_resource_string(item) for item in rsz.resource_infos],
        "prefabs": [rsz.get_prefab_string(item) for item in rsz.prefab_infos],
        "main_userdata": _collect_main_userdata(rsz),
        "rsz_userdata": _collect_rsz_userdata(rsz),
        "instance_type_counts": dict(type_counts.most_common()),
        "instances_preview": export_instances(rsz, include_fields=False, limit=max_instances),
    }


def write_json(payload: dict[str, Any], output_path: str | None) -> None:
    rendered = json.dumps(payload, indent=2, ensure_ascii=False)
    if output_path:
        resolved = Path(output_path).expanduser().resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(rendered + "\n", encoding="utf-8")
        return
    print(rendered)


def build_with_align(
    rsz: RszFile,
    *,
    align_mode: str,
) -> tuple[bool, bytes]:
    if align_mode.lower() in {"true", "false"}:
        selected_align = align_mode.lower() == "true"
        return selected_align, rsz.build(special_align_enabled=selected_align)
    selected_align, built_bytes, _ = choose_build_variant(rsz, original_bytes=None, align_mode=align_mode)
    return selected_align, built_bytes


def choose_build_variant(
    rsz: RszFile,
    *,
    original_bytes: bytes | None,
    align_mode: str = "auto",
) -> tuple[bool, bytes, list[dict[str, Any]]]:
    normalized_mode = align_mode.lower()
    if normalized_mode not in {"auto", "true", "false"}:
        raise ValueError("--align must be one of: auto, true, false")

    if normalized_mode == "auto":
        modes = [True, False]
    else:
        modes = [normalized_mode == "true"]

    attempts: list[dict[str, Any]] = []
    first_success: tuple[bool, bytes] | None = None

    for align in modes:
        try:
            built = rsz.build(special_align_enabled=align)
        except Exception as exc:
            attempts.append({"align": align, "ok": False, "error": str(exc)})
            continue

        matches_original = original_bytes is not None and built == original_bytes
        attempts.append(
            {
                "align": align,
                "ok": True,
                "size": len(built),
                "matches_original": matches_original,
            }
        )
        if first_success is None:
            first_success = (align, built)
        if matches_original:
            return align, built, attempts

    if first_success is None:
        raise RuntimeError("Failed to build file with all attempted alignment modes.")
    return first_success[0], first_success[1], attempts


def build_mutation_helpers(
    rsz: RszFile,
    input_file: Path,
    registry_path: Path | None,
) -> dict[str, Any]:
    editor = HeadlessRszEditor(rsz, rsz.type_registry)
    try:
        enum_catalog, enum_path = load_enum_catalog(PROJECT_ROOT, None, registry_path)
    except Exception:
        enum_catalog, enum_path = {}, None
    alias_catalog, alias_path = load_enum_alias_catalog(PROJECT_ROOT, None, registry_path)
    lookup_catalog, lookup_paths = load_name_lookup_catalog(PROJECT_ROOT, None, registry_path)
    game_key = _infer_game_key(None, registry_path)
    return {
        "build_summary": lambda max_instances=25: build_summary(
            rsz,
            input_file,
            registry_path,
            max_instances=max_instances,
        ),
        "export_instances": lambda include_fields=True, limit=None: export_instances(
            rsz,
            include_fields=include_fields,
            limit=limit,
        ),
        "find_instances_by_type": lambda type_name: find_instances_by_type(rsz, type_name),
        "resolve_instance_type_name": lambda instance_id: resolve_instance_type_name(rsz, instance_id),
        "resolve_field": lambda instance_id, field_path: editor.resolve_field(instance_id, field_path),
        "resolve_field_enum_type": lambda instance_id, field_path: getattr(editor.resolve_field(instance_id, field_path).field_obj, "orig_type", ""),
        "get_enum_values": lambda enum_type: enum_catalog.get(enum_type, []),
        "lookup_enum_entry": lambda enum_type, value: find_enum_entry(enum_catalog.get(enum_type, []), int(value)),
        "search_enum_entries": lambda enum_type, query, limit=None: search_enum_entries(enum_catalog.get(enum_type, []), query, limit=limit),
        "resolve_enum_query": lambda enum_type, query, limit=10, min_score=0.35: resolve_enum_query(
            enum_type,
            enum_catalog.get(enum_type, []),
            alias_catalog,
            lookup_catalog,
            game_key,
            registry_path,
            query,
            limit=limit,
            min_score=min_score,
        ),
        "enum_json_path": str(enum_path) if enum_path else None,
        "enum_alias_path": str(alias_path) if alias_path else None,
        "lookup_paths": [str(path) for path in lookup_paths],
        "set_scalar_field": lambda instance_id, field_path, value: editor.set_scalar_field(instance_id, field_path, value),
        "append_clone_to_object_array": lambda parent_instance_id, field_name, source_instance_id, element_index=None: editor.append_clone_to_object_array(
            parent_instance_id,
            field_name,
            source_instance_id,
            element_index=element_index,
        ),
        "insert_clone_to_object_array": lambda parent_instance_id, field_name, source_instance_id, element_index: editor.append_clone_to_object_array(
            parent_instance_id,
            field_name,
            source_instance_id,
            element_index=element_index,
        ),
        "append_new_object_to_array": lambda parent_instance_id, field_name, type_name=None, element_index=None: editor.append_new_object_to_array(
            parent_instance_id,
            field_name,
            type_name,
            element_index=element_index,
        ),
        "delete_array_element": lambda parent_instance_id, field_name, element_index: editor.delete_array_element(
            parent_instance_id,
            field_name,
            element_index,
        ),
        "to_jsonable": to_jsonable,
    }


def execute_mutation_script(
    script_path: str,
    rsz: RszFile,
    helpers: dict[str, Any],
) -> None:
    resolved = Path(script_path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Mutation script not found: {resolved}")

    namespace = runpy.run_path(str(resolved), init_globals={"rsz": rsz, "helpers": helpers})
    apply_func = namespace.get("apply")
    if not callable(apply_func):
        return

    signature = inspect.signature(apply_func)
    positional = [
        parameter
        for parameter in signature.parameters.values()
        if parameter.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(parameter.kind == inspect.Parameter.VAR_POSITIONAL for parameter in signature.parameters.values())

    if has_varargs or len(positional) >= 2:
        apply_func(rsz, helpers)
    elif len(positional) == 1:
        apply_func(rsz)
    else:
        apply_func()


def command_summary(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=False)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=args.skip_data)
    payload = {
        "ok": True,
        **build_summary(rsz, input_file, registry_path, max_instances=args.max_instances),
    }
    write_json(payload, args.json_output)
    return 0


def command_dump(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    payload = {
        "ok": True,
        "summary": build_summary(rsz, input_file, registry_path, max_instances=args.max_instances),
        "instances": export_instances(rsz, include_fields=True, limit=None),
        "resource_infos": [to_jsonable(item) for item in rsz.resource_infos],
        "prefab_infos": [to_jsonable(item) for item in rsz.prefab_infos],
        "main_userdata_infos": [to_jsonable(item) for item in rsz.userdata_infos],
        "rsz_userdata_infos": [to_jsonable(item) for item in rsz.rsz_userdata_infos],
    }
    write_json(payload, args.json_output)
    return 0


def command_roundtrip(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, original_bytes, input_file = load_rsz(args.input, registry_path, skip_data=False)
    selected_align, built_bytes, attempts = choose_build_variant(
        rsz,
        original_bytes=original_bytes,
        align_mode=args.align,
    )

    if args.output:
        output_path = Path(args.output).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(built_bytes)
    payload = {
        "ok": True,
        "input": str(input_file),
        "output": str(Path(args.output).expanduser().resolve()) if args.output else None,
        "selected_align": selected_align,
        "matched_original": built_bytes == original_bytes,
        "attempts": attempts,
    }
    write_json(payload, args.json_output)
    return 0 if payload["matched_original"] else 1


def command_mutate(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, original_bytes, input_file = load_rsz(args.input, registry_path, skip_data=False)
    helpers = build_mutation_helpers(rsz, input_file, registry_path)

    selected_align, _, preflight_attempts = choose_build_variant(
        rsz,
        original_bytes=original_bytes,
        align_mode=args.align,
    )
    execute_mutation_script(args.script, rsz, helpers)
    final_bytes = rsz.build(special_align_enabled=selected_align)

    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(final_bytes)

    payload = {
        "ok": True,
        "input": str(input_file),
        "output": str(output_path),
        "selected_align": selected_align,
        "preflight_attempts": preflight_attempts,
        "summary_after_mutation": build_summary(rsz, input_file, registry_path, max_instances=args.max_instances),
    }
    write_json(payload, args.json_output)
    return 0


def parse_key_value_assignments(items: list[str]) -> list[tuple[str, str]]:
    parsed: list[tuple[str, str]] = []
    for item in items:
        if "=" not in item:
            raise ValueError(f"Invalid assignment {item!r}; expected path=value.")
        path, value = item.split("=", 1)
        path = path.strip()
        if not path:
            raise ValueError(f"Invalid assignment {item!r}; field path is empty.")
        parsed.append((path, value))
    return parsed


def command_get_field(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    editor = HeadlessRszEditor(rsz, rsz.type_registry)
    resolved = editor.resolve_field(args.instance, args.field)
    payload = {
        "ok": True,
        "input": str(input_file),
        "instance_id": resolved.instance_id,
        "field_name": resolved.field_name,
        "field_path": args.field,
        "value": to_jsonable(resolved.field_obj),
    }
    write_json(payload, args.json_output)
    return 0


def command_set_field(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    editor = HeadlessRszEditor(rsz, rsz.type_registry)
    change = editor.set_scalar_field(args.instance, args.field, args.value)
    selected_align, built_bytes = build_with_align(rsz, align_mode=args.align)
    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(built_bytes)
    payload = {
        "ok": True,
        "input": str(input_file),
        "output": str(output_path),
        "selected_align": selected_align,
        "change": change,
        "changed_instances": [change["instance_id"]],
    }
    write_json(payload, args.json_output)
    return 0


def parse_field_changes(items: list[str]) -> list[tuple[int, str, str]]:
    parsed: list[tuple[int, str, str]] = []
    for item in items:
        if ":" not in item or "=" not in item:
            raise ValueError(f"Invalid change {item!r}; expected <instance>:<path>=<value>.")
        instance_raw, remainder = item.split(":", 1)
        field_path, value = remainder.split("=", 1)
        instance_id = int(instance_raw, 10)
        field_path = field_path.strip()
        if not field_path:
            raise ValueError(f"Invalid change {item!r}; field path is empty.")
        parsed.append((instance_id, field_path, value))
    return parsed


def command_patch_fields(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    editor = HeadlessRszEditor(rsz, rsz.type_registry)

    applied_changes = []
    changed_instances: set[int] = set()
    for instance_id, field_path, value in parse_field_changes(args.change):
        result = editor.set_scalar_field(instance_id, field_path, value)
        applied_changes.append(result)
        changed_instances.add(result["instance_id"])

    selected_align, built_bytes = build_with_align(rsz, align_mode=args.align)
    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(built_bytes)

    payload = {
        "ok": True,
        "input": str(input_file),
        "output": str(output_path),
        "selected_align": selected_align,
        "applied_changes": applied_changes,
        "changed_instances": sorted(changed_instances),
    }
    write_json(payload, args.json_output)
    return 0


def command_enum_lookup(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=False)
    enum_catalog, enum_path = load_enum_catalog(PROJECT_ROOT, args.game, registry_path)
    lookup_catalog, lookup_paths = load_name_lookup_catalog(PROJECT_ROOT, args.game, registry_path)
    enum_values = enum_catalog.get(args.enum_type)
    if enum_values is None:
        raise KeyError(f"Enum type not found: {args.enum_type}")

    value = coerce_int_literal(args.value)
    matched = find_enum_entry(enum_values, value)
    payload = {
        "ok": True,
        "enum_json": str(enum_path),
        "lookup_paths": [str(path) for path in lookup_paths],
        "enum_type": args.enum_type,
        "value": value,
        "matched": matched,
        "lookup_matches": summarize_lookup_names(lookup_catalog, args.game, registry_path, args.enum_type, value),
    }
    write_json(payload, args.json_output)
    return 0 if matched is not None else 1


def command_enum_search(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=False)
    enum_catalog, enum_path = load_enum_catalog(PROJECT_ROOT, args.game, registry_path)
    alias_catalog, alias_path = load_enum_alias_catalog(PROJECT_ROOT, args.game, registry_path)
    lookup_catalog, lookup_paths = load_name_lookup_catalog(PROJECT_ROOT, args.game, registry_path)
    enum_values = enum_catalog.get(args.enum_type)
    if enum_values is None:
        raise KeyError(f"Enum type not found: {args.enum_type}")

    matches = resolve_enum_query(
        args.enum_type,
        enum_values,
        alias_catalog,
        lookup_catalog,
        args.game,
        registry_path,
        args.query,
        limit=args.limit,
        min_score=args.min_score,
    )
    payload = {
        "ok": True,
        "enum_json": str(enum_path),
        "enum_alias_json": str(alias_path) if alias_path else None,
        "lookup_paths": [str(path) for path in lookup_paths],
        "enum_type": args.enum_type,
        "query": args.query,
        "count": len(matches),
        "matches": matches,
    }
    write_json(payload, args.json_output)
    return 0


def command_field_enum(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    enum_catalog, enum_path = load_enum_catalog(PROJECT_ROOT, args.game, registry_path)
    alias_catalog, alias_path = load_enum_alias_catalog(PROJECT_ROOT, args.game, registry_path)
    lookup_catalog, lookup_paths = load_name_lookup_catalog(PROJECT_ROOT, args.game, registry_path)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    editor = HeadlessRszEditor(rsz, rsz.type_registry)
    resolved = editor.resolve_field(args.instance, args.field)
    field_obj = resolved.field_obj
    enum_type = getattr(field_obj, "orig_type", "")
    enum_values = enum_catalog.get(enum_type, []) if enum_type else []
    current_value = getattr(field_obj, "value", None)
    matched = find_enum_entry(enum_values, current_value) if enum_values and isinstance(current_value, int) else None
    payload = {
        "ok": True,
        "input": str(input_file),
        "enum_json": str(enum_path),
        "enum_alias_json": str(alias_path) if alias_path else None,
        "lookup_paths": [str(path) for path in lookup_paths],
        "instance_id": resolved.instance_id,
        "field_name": resolved.field_name,
        "field_path": args.field,
        "value": to_jsonable(field_obj),
        "enum_type": enum_type,
        "enum_entry_count": len(enum_values),
        "matched": matched,
        "aliases": get_enum_aliases(alias_catalog, enum_type, current_value) if matched and isinstance(current_value, int) else [],
        "lookup_matches": summarize_lookup_names(lookup_catalog, args.game, registry_path, enum_type, current_value) if matched and isinstance(current_value, int) else {},
    }
    write_json(payload, args.json_output)
    return 0


def command_resolve_field_query(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    enum_catalog, enum_path = load_enum_catalog(PROJECT_ROOT, args.game, registry_path)
    alias_catalog, alias_path = load_enum_alias_catalog(PROJECT_ROOT, args.game, registry_path)
    lookup_catalog, lookup_paths = load_name_lookup_catalog(PROJECT_ROOT, args.game, registry_path)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    editor = HeadlessRszEditor(rsz, rsz.type_registry)
    resolved = editor.resolve_field(args.instance, args.field)
    field_obj = resolved.field_obj
    enum_type = getattr(field_obj, "orig_type", "")
    if not enum_type:
        raise ValueError(f"Field {args.field!r} does not expose an orig_type for enum resolution.")

    enum_values = enum_catalog.get(enum_type)
    if enum_values is None:
        raise KeyError(f"Enum type not found: {enum_type}")

    candidates = resolve_enum_query(
        enum_type,
        enum_values,
        alias_catalog,
        lookup_catalog,
        args.game,
        registry_path,
        args.query,
        limit=args.limit,
        min_score=args.min_score,
    )

    top_candidate = candidates[0] if candidates else None
    second_candidate = candidates[1] if len(candidates) > 1 else None
    auto_selected = None
    if top_candidate is not None:
        second_score = second_candidate["score"] if second_candidate else 0.0
        if top_candidate["score"] >= args.auto_pick_score and (top_candidate["score"] - second_score) >= args.auto_pick_gap:
            auto_selected = top_candidate

    payload = {
        "ok": True,
        "input": str(input_file),
        "enum_json": str(enum_path),
        "enum_alias_json": str(alias_path) if alias_path else None,
        "lookup_paths": [str(path) for path in lookup_paths],
        "instance_id": resolved.instance_id,
        "field_name": resolved.field_name,
        "field_path": args.field,
        "enum_type": enum_type,
        "query": args.query,
        "current_value": to_jsonable(field_obj),
        "candidate_count": len(candidates),
        "candidates": candidates,
        "auto_selected": auto_selected,
    }
    write_json(payload, args.json_output)
    return 0 if candidates else 1


def command_set_field_by_query(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    enum_catalog, enum_path = load_enum_catalog(PROJECT_ROOT, args.game, registry_path)
    alias_catalog, alias_path = load_enum_alias_catalog(PROJECT_ROOT, args.game, registry_path)
    lookup_catalog, lookup_paths = load_name_lookup_catalog(PROJECT_ROOT, args.game, registry_path)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    editor = HeadlessRszEditor(rsz, rsz.type_registry)
    resolved = editor.resolve_field(args.instance, args.field)
    field_obj = resolved.field_obj
    enum_type = getattr(field_obj, "orig_type", "")
    if not enum_type:
        raise ValueError(f"Field {args.field!r} does not expose an orig_type for enum resolution.")

    enum_values = enum_catalog.get(enum_type)
    if enum_values is None:
        raise KeyError(f"Enum type not found: {enum_type}")

    candidates = resolve_enum_query(
        enum_type,
        enum_values,
        alias_catalog,
        lookup_catalog,
        args.game,
        registry_path,
        args.query,
        limit=max(args.limit, 2),
        min_score=args.min_score,
    )
    if not candidates:
        raise LookupError(f"No enum candidates matched query {args.query!r} for {enum_type}.")

    top_candidate = candidates[0]
    second_score = candidates[1]["score"] if len(candidates) > 1 else 0.0
    confidence_gap = top_candidate["score"] - second_score
    should_write = (
        top_candidate["score"] >= args.auto_pick_score
        and confidence_gap >= args.auto_pick_gap
    ) or args.force_top

    if not should_write:
        raise RuntimeError(
            f"Query {args.query!r} is ambiguous for {enum_type}. "
            f"Top candidate score={top_candidate['score']}, gap={confidence_gap:.4f}. "
            "Retry with a more specific query or pass --force-top."
        )

    change = editor.set_scalar_field(args.instance, args.field, str(top_candidate["value"]))
    selected_align, built_bytes = build_with_align(rsz, align_mode=args.align)
    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(built_bytes)

    payload = {
        "ok": True,
        "input": str(input_file),
        "output": str(output_path),
        "selected_align": selected_align,
        "enum_json": str(enum_path),
        "enum_alias_json": str(alias_path) if alias_path else None,
        "lookup_paths": [str(path) for path in lookup_paths],
        "field_path": args.field,
        "query": args.query,
        "enum_type": enum_type,
        "selected_candidate": top_candidate,
        "candidate_count": len(candidates),
        "top_candidates": candidates[: args.limit],
        "change": change,
        "changed_instances": [change["instance_id"]],
        "forced": args.force_top,
    }
    write_json(payload, args.json_output)
    return 0


def command_find_instances(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    matched_ids = find_instances_by_type(rsz, args.type_name)
    instances = [
        {
            "instance_id": instance_id,
            "type_name": resolve_instance_type_name(rsz, instance_id),
            "field_names": list(rsz.parsed_elements.get(instance_id, {}).keys()),
        }
        for instance_id in matched_ids
    ]
    payload = {
        "ok": True,
        "input": str(input_file),
        "type_name": args.type_name,
        "count": len(instances),
        "instances": instances,
    }
    write_json(payload, args.json_output)
    return 0


def command_inspect_instance(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    if args.instance <= 0 or args.instance >= len(rsz.instance_infos):
        raise ValueError(f"Invalid instance ID: {args.instance}")
    inst_info = rsz.instance_infos[args.instance]
    payload = {
        "ok": True,
        "input": str(input_file),
        "instance": {
            "instance_id": args.instance,
            "type_id": inst_info.type_id,
            "type_name": resolve_instance_type_name(rsz, args.instance),
            "crc": inst_info.crc,
            "is_rsz_userdata": args.instance in getattr(rsz, "_rsz_userdata_set", set()),
            "fields": {
                name: to_jsonable(item)
                for name, item in rsz.parsed_elements.get(args.instance, {}).items()
            },
        }
    }
    payload["instance"]["field_count"] = len(payload["instance"]["fields"])
    payload["instance"]["field_names"] = list(payload["instance"]["fields"].keys())
    write_json(payload, args.json_output)
    return 0


def command_append_clone_object_array(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    editor = HeadlessRszEditor(rsz, rsz.type_registry)
    result = editor.append_clone_to_object_array(
        args.parent_instance,
        args.array_field,
        args.source_instance,
        element_index=args.index,
    )

    applied_changes = []
    for field_path, value in parse_key_value_assignments(args.set):
        applied_changes.append(
            editor.set_scalar_field(result["new_root_instance_id"], field_path, value)
        )

    selected_align, built_bytes = build_with_align(rsz, align_mode=args.align)
    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(built_bytes)

    payload = {
        "ok": True,
        "input": str(input_file),
        "output": str(output_path),
        "selected_align": selected_align,
        "clone": result,
        "applied_changes": applied_changes,
        "changed_instances": sorted(result["mapping"].values()),
    }
    write_json(payload, args.json_output)
    return 0


def command_append_new_object_array(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    editor = HeadlessRszEditor(rsz, rsz.type_registry)
    result = editor.append_new_object_to_array(
        args.parent_instance,
        args.array_field,
        args.type_name,
        element_index=args.index,
    )

    applied_changes = []
    for field_path, value in parse_key_value_assignments(args.set):
        applied_changes.append(
            editor.set_scalar_field(result["root_instance_id"], field_path, value)
        )

    selected_align, built_bytes = build_with_align(rsz, align_mode=args.align)
    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(built_bytes)

    payload = {
        "ok": True,
        "input": str(input_file),
        "output": str(output_path),
        "selected_align": selected_align,
        "creation": result,
        "applied_changes": applied_changes,
        "changed_instances": sorted(result["created_instance_ids"]),
    }
    write_json(payload, args.json_output)
    return 0


def command_delete_array_element(args: argparse.Namespace) -> int:
    registry_path = resolve_registry_path(PROJECT_ROOT, args.registry, args.game, required=True)
    rsz, _, input_file = load_rsz(args.input, registry_path, skip_data=False)
    editor = HeadlessRszEditor(rsz, rsz.type_registry)
    result = editor.delete_array_element(args.parent_instance, args.array_field, args.index)

    selected_align, built_bytes = build_with_align(rsz, align_mode=args.align)
    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(built_bytes)

    payload = {
        "ok": True,
        "input": str(input_file),
        "output": str(output_path),
        "selected_align": selected_align,
        "result": result,
        "changed_instances": result.get("deleted_ids", []),
    }
    write_json(payload, args.json_output)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Parse, inspect, and rebuild REasy RSZ files (.user/.pfb/.scn).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    summary_parser = subparsers.add_parser("summary", help="Parse a file and emit a compact JSON summary.")
    summary_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    summary_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    summary_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    summary_parser.add_argument("--skip-data", action="store_true", help="Skip field parsing for a lighter summary.")
    summary_parser.add_argument("--max-instances", type=int, default=25, help="Maximum instance previews to include.")
    summary_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    summary_parser.set_defaults(func=command_summary)

    dump_parser = subparsers.add_parser("dump", help="Parse a file and emit a detailed JSON dump.")
    dump_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    dump_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    dump_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    dump_parser.add_argument("--max-instances", type=int, default=25, help="Maximum preview instances inside the summary block.")
    dump_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    dump_parser.set_defaults(func=command_dump)

    roundtrip_parser = subparsers.add_parser("roundtrip", help="Parse and rebuild a file, then report byte equality.")
    roundtrip_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    roundtrip_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    roundtrip_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    roundtrip_parser.add_argument("--align", default="auto", help="Build alignment mode: auto, true, false.")
    roundtrip_parser.add_argument("--output", help="Optional path to write the rebuilt binary.")
    roundtrip_parser.add_argument("--json-output", help="Optional path to write the JSON report.")
    roundtrip_parser.set_defaults(func=command_roundtrip)

    mutate_parser = subparsers.add_parser("mutate", help="Apply a Python mutation script, then rebuild the file.")
    mutate_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    mutate_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    mutate_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    mutate_parser.add_argument("--script", required=True, help="Python script path. It may define apply(rsz, helpers).")
    mutate_parser.add_argument("--output", required=True, help="Path to write the rebuilt binary.")
    mutate_parser.add_argument("--align", default="auto", help="Preflight alignment mode: auto, true, false.")
    mutate_parser.add_argument("--max-instances", type=int, default=25, help="Maximum preview instances inside the post-mutation summary.")
    mutate_parser.add_argument("--json-output", help="Optional path to write the JSON report.")
    mutate_parser.set_defaults(func=command_mutate)

    enum_lookup_parser = subparsers.add_parser("enum-lookup", help="Resolve one enum value to its display entry from the repo enum JSON.")
    enum_lookup_parser.add_argument("--registry", help="Optional RSZ registry JSON; used only to infer game when --game is omitted.")
    enum_lookup_parser.add_argument("--game", help="Game shortcut such as re4, re2rt, mhwilds, sf6.")
    enum_lookup_parser.add_argument("--enum-type", required=True, help="Enum type such as chainsaw.ItemID.")
    enum_lookup_parser.add_argument("--value", required=True, help="Enum value in decimal or 0x-prefixed form.")
    enum_lookup_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    enum_lookup_parser.set_defaults(func=command_enum_lookup)

    enum_search_parser = subparsers.add_parser("enum-search", help="Search enum entries by name or value substring.")
    enum_search_parser.add_argument("--registry", help="Optional RSZ registry JSON; used only to infer game when --game is omitted.")
    enum_search_parser.add_argument("--game", help="Game shortcut such as re4, re2rt, mhwilds, sf6.")
    enum_search_parser.add_argument("--enum-type", required=True, help="Enum type such as chainsaw.ItemID.")
    enum_search_parser.add_argument("--query", required=True, help="Case-insensitive name/value substring.")
    enum_search_parser.add_argument("--limit", type=int, default=25, help="Maximum number of matches to return.")
    enum_search_parser.add_argument("--min-score", type=float, default=0.35, help="Minimum candidate score to keep.")
    enum_search_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    enum_search_parser.set_defaults(func=command_enum_search)

    field_enum_parser = subparsers.add_parser("field-enum", help="Resolve a field's orig_type and current enum mapping.")
    field_enum_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    field_enum_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    field_enum_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    field_enum_parser.add_argument("--instance", type=int, required=True, help="Starting instance ID.")
    field_enum_parser.add_argument("--field", required=True, help="Dot path such as _Settings[0]._RewardItemId.")
    field_enum_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    field_enum_parser.set_defaults(func=command_field_enum)

    resolve_field_query_parser = subparsers.add_parser(
        "resolve-field-query",
        help="Resolve natural-language user input to enum candidates for one field.",
    )
    resolve_field_query_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    resolve_field_query_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    resolve_field_query_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    resolve_field_query_parser.add_argument("--instance", type=int, required=True, help="Starting instance ID.")
    resolve_field_query_parser.add_argument("--field", required=True, help="Dot path such as _Settings[0]._RewardItemId.")
    resolve_field_query_parser.add_argument("--query", required=True, help="Natural-language item query such as 绿色草药 or green heart.")
    resolve_field_query_parser.add_argument("--limit", type=int, default=8, help="Maximum number of candidates to return.")
    resolve_field_query_parser.add_argument("--min-score", type=float, default=0.35, help="Minimum candidate score to keep.")
    resolve_field_query_parser.add_argument("--auto-pick-score", type=float, default=0.9, help="Minimum top-candidate score for auto selection.")
    resolve_field_query_parser.add_argument("--auto-pick-gap", type=float, default=0.08, help="Minimum gap between the top two candidates for auto selection.")
    resolve_field_query_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    resolve_field_query_parser.set_defaults(func=command_resolve_field_query)

    set_field_by_query_parser = subparsers.add_parser(
        "set-field-by-query",
        help="Resolve natural-language user input to an enum value and write it into one field.",
    )
    set_field_by_query_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    set_field_by_query_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    set_field_by_query_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    set_field_by_query_parser.add_argument("--instance", type=int, required=True, help="Starting instance ID.")
    set_field_by_query_parser.add_argument("--field", required=True, help="Dot path such as _Settings[0]._RewardItemId.")
    set_field_by_query_parser.add_argument("--query", required=True, help="Natural-language item query such as 绿色草药 or green heart.")
    set_field_by_query_parser.add_argument("--output", required=True, help="Path to write the rebuilt binary.")
    set_field_by_query_parser.add_argument("--align", default="auto", help="Build alignment mode: auto, true, false.")
    set_field_by_query_parser.add_argument("--limit", type=int, default=5, help="Number of top candidates to include in the report.")
    set_field_by_query_parser.add_argument("--min-score", type=float, default=0.35, help="Minimum candidate score to keep during resolution.")
    set_field_by_query_parser.add_argument("--auto-pick-score", type=float, default=0.9, help="Minimum top-candidate score required for automatic write.")
    set_field_by_query_parser.add_argument("--auto-pick-gap", type=float, default=0.08, help="Minimum score gap between the top two candidates required for automatic write.")
    set_field_by_query_parser.add_argument("--force-top", action="store_true", help="Write the top candidate even if the query is ambiguous.")
    set_field_by_query_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    set_field_by_query_parser.set_defaults(func=command_set_field_by_query)

    find_instances_parser = subparsers.add_parser("find-instances", help="Find all instances whose type name exactly matches the target.")
    find_instances_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    find_instances_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    find_instances_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    find_instances_parser.add_argument("--type-name", required=True, help="Exact type name, for example chainsaw.InGameShopRewardSingleSetting.")
    find_instances_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    find_instances_parser.set_defaults(func=command_find_instances)

    inspect_instance_parser = subparsers.add_parser("inspect-instance", help="Dump one parsed instance with all fields.")
    inspect_instance_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    inspect_instance_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    inspect_instance_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    inspect_instance_parser.add_argument("--instance", type=int, required=True, help="Instance ID to inspect.")
    inspect_instance_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    inspect_instance_parser.set_defaults(func=command_inspect_instance)

    get_field_parser = subparsers.add_parser("get-field", help="Resolve and print a field value from an instance path.")
    get_field_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    get_field_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    get_field_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    get_field_parser.add_argument("--instance", type=int, required=True, help="Starting instance ID.")
    get_field_parser.add_argument("--field", required=True, help="Dot path such as _DisplaySetting._Mode or _Settings[0]._RewardId.")
    get_field_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    get_field_parser.set_defaults(func=command_get_field)

    set_field_parser = subparsers.add_parser("set-field", help="Set a scalar field and rebuild to a new file.")
    set_field_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    set_field_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    set_field_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    set_field_parser.add_argument("--instance", type=int, required=True, help="Starting instance ID.")
    set_field_parser.add_argument("--field", required=True, help="Dot path such as _DisplaySetting._Mode or _Settings[0]._RewardId.")
    set_field_parser.add_argument("--value", required=True, help="New scalar value.")
    set_field_parser.add_argument("--output", required=True, help="Path to write the rebuilt binary.")
    set_field_parser.add_argument("--align", default="auto", help="Build alignment mode: auto, true, false.")
    set_field_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    set_field_parser.set_defaults(func=command_set_field)

    patch_fields_parser = subparsers.add_parser("patch-fields", help="Apply multiple scalar field changes in one rebuild.")
    patch_fields_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    patch_fields_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    patch_fields_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    patch_fields_parser.add_argument(
        "--change",
        action="append",
        required=True,
        help="Repeatable change in <instance>:<path>=<value> form.",
    )
    patch_fields_parser.add_argument("--output", required=True, help="Path to write the rebuilt binary.")
    patch_fields_parser.add_argument("--align", default="auto", help="Build alignment mode: auto, true, false.")
    patch_fields_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    patch_fields_parser.set_defaults(func=command_patch_fields)

    append_clone_parser = subparsers.add_parser(
        "append-clone-object-array",
        help="Clone an object graph and insert its root reference into an ObjectData array.",
    )
    append_clone_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    append_clone_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    append_clone_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    append_clone_parser.add_argument("--parent-instance", type=int, required=True, help="Instance containing the target array field.")
    append_clone_parser.add_argument("--array-field", required=True, help="Array field name, for example _Settings.")
    append_clone_parser.add_argument("--source-instance", type=int, required=True, help="Root instance ID to clone.")
    append_clone_parser.add_argument("--index", type=int, help="Optional array index to insert before. Defaults to append.")
    append_clone_parser.add_argument("--set", action="append", default=[], help="Optional patch applied to the new clone, in path=value form.")
    append_clone_parser.add_argument("--output", required=True, help="Path to write the rebuilt binary.")
    append_clone_parser.add_argument("--align", default="auto", help="Build alignment mode: auto, true, false.")
    append_clone_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    append_clone_parser.set_defaults(func=command_append_clone_object_array)

    append_new_parser = subparsers.add_parser(
        "append-new-object-array",
        help="Create a default object graph by type and insert its root reference into an ObjectData array.",
    )
    append_new_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    append_new_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    append_new_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    append_new_parser.add_argument("--parent-instance", type=int, required=True, help="Instance containing the target array field.")
    append_new_parser.add_argument("--array-field", required=True, help="Array field name, for example _Settings.")
    append_new_parser.add_argument("--type-name", help="Element type name. Defaults to the array's orig_type when available.")
    append_new_parser.add_argument("--index", type=int, help="Optional array index to insert before. Defaults to append.")
    append_new_parser.add_argument("--set", action="append", default=[], help="Optional patch applied to the new object, in path=value form.")
    append_new_parser.add_argument("--output", required=True, help="Path to write the rebuilt binary.")
    append_new_parser.add_argument("--align", default="auto", help="Build alignment mode: auto, true, false.")
    append_new_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    append_new_parser.set_defaults(func=command_append_new_object_array)

    delete_array_parser = subparsers.add_parser(
        "delete-array-element",
        help="Delete an array element and, when safe, delete its owned object graph.",
    )
    delete_array_parser.add_argument("input", help="Path to the input .user/.pfb/.scn file.")
    delete_array_parser.add_argument("--registry", help="Absolute or relative path to an RSZ registry JSON.")
    delete_array_parser.add_argument("--game", help="Registry shortcut such as re4, re2rt, mhwilds, sf6.")
    delete_array_parser.add_argument("--parent-instance", type=int, required=True, help="Instance containing the target array field.")
    delete_array_parser.add_argument("--array-field", required=True, help="Array field name.")
    delete_array_parser.add_argument("--index", type=int, required=True, help="Zero-based array index to delete.")
    delete_array_parser.add_argument("--output", required=True, help="Path to write the rebuilt binary.")
    delete_array_parser.add_argument("--align", default="auto", help="Build alignment mode: auto, true, false.")
    delete_array_parser.add_argument("--json-output", help="Optional path to write the JSON payload.")
    delete_array_parser.set_defaults(func=command_delete_array_element)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        payload = {
            "ok": False,
            "command": args.command,
            "error_type": exc.__class__.__name__,
            "error": str(exc),
        }
        write_json(payload, getattr(args, "json_output", None))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
