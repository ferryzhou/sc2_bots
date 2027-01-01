"""Config loader, preset registry, pure-Python YAML fallback, and CLI overrides."""

from __future__ import annotations

import copy
import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any, Sequence

from .schema import StrategyConfig

CONFIGS_DIR = Path(__file__).resolve().parent.parent / "configs"
_SUPPORTED_SUFFIXES = (".yml", ".yaml", ".json", ".toml")
_INDEX_PART_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\[(\d+)\]$")


# ---------------------------------------------------------------------------
# Pure-Python YAML subset parser (fallback when PyYAML is not installed)
# ---------------------------------------------------------------------------


def _strip_yaml_comment(line: str) -> str:
    """Strip an unquoted trailing ``# ...`` comment from a YAML line."""
    in_single = False
    in_double = False
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if in_double and ch == "\\":
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or line[i - 1].isspace():
                return line[:i].rstrip()
    return line.rstrip()


def _split_flow_items(inner: str) -> list[str]:
    """Split top-level comma-separated entries inside ``[...]`` or ``{...}``."""
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    in_single = False
    in_double = False
    escaped = False
    for ch in inner:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if in_double and ch == "\\":
            buf.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            elif ch == "," and depth == 0:
                items.append("".join(buf).strip())
                buf = []
                continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _find_mapping_colon(text: str) -> int:
    """Return index of the first top-level ``:`` separating key and value, or -1."""
    in_single = False
    in_double = False
    depth = 0
    escaped = False
    for i, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if in_double and ch == "\\":
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            elif ch == ":" and depth == 0:
                if i + 1 == len(text) or text[i + 1].isspace():
                    return i
    return -1


def _parse_scalar(token: str) -> Any:
    text = token.strip()
    if text == "":
        return None
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return json.loads(text)
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in _split_flow_items(inner)]
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1].strip()
        if not inner:
            return {}
        out: dict[str, Any] = {}
        for item in _split_flow_items(inner):
            colon = _find_mapping_colon(item)
            if colon == -1:
                raise ValueError(f"Invalid flow mapping entry in YAML: {item!r}")
            k = _parse_scalar(item[:colon])
            v = _parse_scalar(item[colon + 1 :])
            out[str(k)] = v
        return out
    low = text.lower()
    if low in ("null", "~", "none"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?\d+[eE][+-]?\d+", text):
        return float(text)
    return text


def parse_simple_yaml(text: str) -> Any:
    """Parse a clean subset of YAML using only the Python standard library.

    Supports comments, nested block mappings, block sequences (including
    list-of-dict entries ``- key: value``), flow lists/dicts, quoted strings,
    booleans, nulls, ints, and floats.
    """
    lines: list[tuple[int, str]] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = _strip_yaml_comment(raw)
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        if "\t" in stripped[:indent]:
            raise ValueError(f"Tabs are not supported for indentation (line {lineno})")
        lines.append((indent, stripped.lstrip(" ")))

    if not lines:
        return {}

    pos = 0

    def parse_block(expected_indent: int) -> Any:
        nonlocal pos
        if pos >= len(lines):
            return None
        cur_indent, content = lines[pos]
        if cur_indent < expected_indent:
            return None
        if content == "-" or content.startswith("- "):
            return parse_list(cur_indent)
        return parse_dict(cur_indent)

    def parse_list(list_indent: int) -> list[Any]:
        nonlocal pos
        items: list[Any] = []
        while pos < len(lines):
            indent, content = lines[pos]
            if indent < list_indent:
                break
            if indent > list_indent:
                raise ValueError(f"Unexpected indentation at line: {content!r}")
            if not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:].lstrip(" ") if len(content) > 1 else ""
            pos += 1
            if rest == "":
                if pos < len(lines) and lines[pos][0] > list_indent:
                    items.append(parse_block(lines[pos][0]))
                else:
                    items.append(None)
                continue

            colon = _find_mapping_colon(rest)
            if colon != -1 and not rest.startswith(("{", "[", '"', "'")):
                item_dict: dict[str, Any] = {}
                key = str(_parse_scalar(rest[:colon]))
                val_str = rest[colon + 1 :].strip()
                item_indent = list_indent + (len(content) - len(rest))
                if val_str == "":
                    if pos < len(lines) and lines[pos][0] > list_indent:
                        item_dict[key] = parse_block(lines[pos][0])
                    else:
                        item_dict[key] = None
                else:
                    item_dict[key] = _parse_scalar(val_str)

                # Parse sibling keys belonging to this list-item mapping.
                if pos < len(lines) and lines[pos][0] >= item_indent:
                    extra = parse_dict(lines[pos][0])
                    if not isinstance(extra, dict):
                        raise ValueError(f"Expected mapping continuation under {key!r}")
                    item_dict.update(extra)
                elif pos < len(lines) and lines[pos][0] > list_indent:
                    extra = parse_dict(lines[pos][0])
                    if not isinstance(extra, dict):
                        raise ValueError(f"Expected mapping continuation under {key!r}")
                    item_dict.update(extra)
                items.append(item_dict)
            else:
                items.append(_parse_scalar(rest))
        return items

    def parse_dict(dict_indent: int) -> dict[str, Any]:
        nonlocal pos
        mapping: dict[str, Any] = {}
        while pos < len(lines):
            indent, content = lines[pos]
            if indent < dict_indent:
                break
            if indent > dict_indent:
                raise ValueError(f"Unexpected indentation at line: {content!r}")
            if content == "-" or content.startswith("- "):
                break
            colon = _find_mapping_colon(content)
            if colon == -1:
                raise ValueError(f"Expected 'key: value' mapping entry, got: {content!r}")
            key = str(_parse_scalar(content[:colon]))
            val_str = content[colon + 1 :].strip()
            pos += 1
            if val_str == "":
                if pos < len(lines) and lines[pos][0] > dict_indent:
                    mapping[key] = parse_block(lines[pos][0])
                elif (
                    pos < len(lines)
                    and lines[pos][0] == dict_indent
                    and (lines[pos][1] == "-" or lines[pos][1].startswith("- "))
                ):
                    mapping[key] = parse_list(dict_indent)
                else:
                    mapping[key] = None
            else:
                mapping[key] = _parse_scalar(val_str)
        return mapping

    return parse_block(lines[0][0])


def _load_yaml_text(text: str) -> Any:
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return parse_simple_yaml(text)
    return yaml.safe_load(text)


def load_raw_config_file(path: Path) -> dict[str, Any]:
    """Load a YAML, JSON, or TOML file into a plain dict."""
    suffix = path.suffix.lower()
    raw_text = path.read_text(encoding="utf-8")
    if suffix in (".yml", ".yaml"):
        data = _load_yaml_text(raw_text)
    elif suffix == ".json":
        data = json.loads(raw_text)
    elif suffix == ".toml":
        data = tomllib.loads(raw_text)
    else:
        raise ValueError(
            f"Unsupported config format {suffix!r} for {path}. "
            f"Supported: {', '.join(_SUPPORTED_SUFFIXES)}"
        )
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a top-level mapping/object.")
    return data


# ---------------------------------------------------------------------------
# Override engine (--set a.b.c=val and phases[0].economy.target_workers=60)
# ---------------------------------------------------------------------------


def _coerce_override_value(raw_val: str) -> Any:
    text = raw_val.strip()
    if text == "":
        return ""
    low = text.lower()
    if low in ("null", "none"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?\d+[eE][+-]?\d+", text):
        return float(text)
    if (text.startswith("[") and text.endswith("]")) or (
        text.startswith("{") and text.endswith("}")
    ):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return _parse_scalar(text)
    if (text.startswith('"') and text.endswith('"')) or (
        text.startswith("'") and text.endswith("'")
    ):
        return _parse_scalar(text)
    return text


def _parse_override_path(path_expr: str) -> list[str | int]:
    tokens: list[str | int] = []
    for part in path_expr.split("."):
        if not part:
            raise ValueError(f"Invalid empty segment in override path {path_expr!r}")
        m = _INDEX_PART_RE.match(part)
        if m:
            tokens.append(m.group(1))
            tokens.append(int(m.group(2)))
        else:
            tokens.append(part)
    return tokens


def apply_overrides(raw: dict[str, Any], overrides: Sequence[str]) -> dict[str, Any]:
    """Return a deep-copied dict with ``key.path=value`` overrides applied."""
    result = copy.deepcopy(raw)
    for expr in overrides:
        if "=" not in expr:
            raise ValueError(f"Invalid override {expr!r}: expected 'path=value'.")
        path_str, raw_val = expr.split("=", 1)
        path_str = path_str.strip()
        if not path_str:
            raise ValueError(f"Invalid override {expr!r}: empty key path.")
        tokens = _parse_override_path(path_str)
        value = _coerce_override_value(raw_val)

        cur: Any = result
        for idx, tok in enumerate(tokens[:-1]):
            nxt = tokens[idx + 1]
            if isinstance(tok, int):
                if not isinstance(cur, list):
                    raise ValueError(
                        f"Override {expr!r}: expected list before index [{tok}]"
                    )
                if tok < 0 or tok >= len(cur):
                    raise IndexError(
                        f"Override {expr!r}: index [{tok}] out of range (len={len(cur)})"
                    )
                cur = cur[tok]
            else:
                if not isinstance(cur, dict):
                    raise ValueError(f"Override {expr!r}: expected mapping before {tok!r}")
                if tok not in cur or cur[tok] is None:
                    cur[tok] = [] if isinstance(nxt, int) else {}
                cur = cur[tok]

        last = tokens[-1]
        if isinstance(last, int):
            if not isinstance(cur, list):
                raise ValueError(f"Override {expr!r}: expected list for index [{last}]")
            if last < 0 or last >= len(cur):
                raise IndexError(
                    f"Override {expr!r}: index [{last}] out of range (len={len(cur)})"
                )
            cur[last] = value
        else:
            if not isinstance(cur, dict):
                raise ValueError(f"Override {expr!r}: expected mapping for key {last!r}")
            cur[last] = value
    return result


def parse_env_overrides(raw: str | None = None) -> list[str]:
    """Parse semicolon-separated ``k=v`` overrides from ``SPARRING_SET``."""
    text = os.environ.get("SPARRING_SET", "") if raw is None else raw
    return [item.strip() for item in text.split(";") if item.strip()]


# ---------------------------------------------------------------------------
# Preset discovery & strategy loading
# ---------------------------------------------------------------------------


LEGACY_BOT_PRESETS: dict[str, str] = {
    "banshee": "terran_cloaked_banshee",
    "fourgate": "protoss_proxy_4gate",
    "macroprotoss": "protoss_macro_immortal",
    "macroroach": "zerg_macro_roach_hydra",
    "macroterran": "terran_2base_bio_stim",
    "massling": "zerg_mass_ling_bane",
    "stalker": "protoss_1base_stalker",
    "tanklib": "terran_tank_lib_push",
    "twelvepool": "zerg_12pool_rush",
    "voidray": "protoss_2base_voidray",
}


def list_presets(configs_dir: Path | None = None) -> dict[str, Path]:
    """Return a sorted mapping of preset stem name -> config file path."""
    root = CONFIGS_DIR if configs_dir is None else Path(configs_dir)
    if not root.is_dir():
        return {}
    presets: dict[str, Path] = {}
    for entry in sorted(root.iterdir()):
        if entry.is_file() and entry.suffix.lower() in _SUPPORTED_SUFFIXES:
            presets[entry.stem] = entry
    return presets


def load_preset_summaries(configs_dir: Path | None = None) -> list[dict[str, str]]:
    """Load concise metadata rows for every built-in strategy preset."""
    rows: list[dict[str, str]] = []
    for key, path in list_presets(configs_dir).items():
        cfg = load_strategy(path)
        rows.append(
            {
                "key": key,
                "name": cfg.name,
                "display_name": cfg.display_name,
                "race": cfg.race.value,
                "archetype": cfg.archetype.value,
                "description": cfg.description,
                "path": str(path),
            }
        )
    return rows


def load_strategy(
    source: str | Path | dict[str, Any] | StrategyConfig,
    overrides: Sequence[str] | None = None,
    configs_dir: Path | None = None,
) -> StrategyConfig:
    """Load, apply optional ``k=v`` overrides, and validate a ``StrategyConfig``."""
    if isinstance(source, StrategyConfig):
        raw = source.model_dump(mode="python")
    elif isinstance(source, dict):
        raw = copy.deepcopy(source)
    else:
        candidate = Path(source)
        if candidate.is_file():
            raw = load_raw_config_file(candidate)
        else:
            presets = list_presets(configs_dir)
            key = str(source).strip()
            alias = LEGACY_BOT_PRESETS.get(key.lower())
            if key in presets:
                raw = load_raw_config_file(presets[key])
            elif alias and alias in presets:
                raw = load_raw_config_file(presets[alias])
            else:
                # Allow passing stem with suffix stripped or relative to configs dir
                alt = (CONFIGS_DIR if configs_dir is None else Path(configs_dir)) / key
                if alt.is_file():
                    raw = load_raw_config_file(alt)
                else:
                    raise FileNotFoundError(
                        f"Unknown sparring preset or config file: {source!r}. "
                        f"Available presets: {', '.join(sorted(presets))}"
                    )

    if overrides:
        raw = apply_overrides(raw, overrides)

    return StrategyConfig.model_validate(raw)


__all__ = [
    "CONFIGS_DIR",
    "LEGACY_BOT_PRESETS",
    "apply_overrides",
    "list_presets",
    "load_preset_summaries",
    "load_raw_config_file",
    "load_strategy",
    "parse_env_overrides",
    "parse_simple_yaml",
]
