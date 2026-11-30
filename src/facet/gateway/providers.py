"""Built-in registry of mainstream LLM vendors and their billing modes.

The package ships ``providers.json`` with well-known vendors (volcengine,
zhipu, deepseek, ...). Each vendor lists only the modes it actually offers (coding / agent /
payg, plus *_enterprise seat-based variants of the subscription modes)
with label, protocol, base_url, docs_url and tier.
A user overlay file ``<config_dir>/providers.json`` may override whole
vendor entries by id; the daily maintenance task updates the ``models``
field of modes that expose a ``docs_url`` / ``models_url`` and persists
them there.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

from .core import PROTOCOLS, parse_free_quota
from .mode_meta import FREE_KINDS

# Package copy of the registry; the config dir may hold a user overlay.
BUILTIN_PATH = Path(__file__).parent / "providers.json"

# Name of the user overlay file, resolved inside the config directory.
OVERLAY_NAME = "providers.json"

# Every vendor entry must only use these mode keys.
MODE_KEYS = ("coding", "coding_enterprise", "agent", "agent_enterprise",
             "token_plan_enterprise", "payg")


def _read_entries(path: Path) -> list:
    """Read a providers JSON file and return the providers list."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("providers"), list):
        raise ValueError(f"{path}: 需要包含 providers 数组的 JSON 对象")
    return data["providers"]


# Curated URL fields fall back to the builtin entry when the overlay leaves
# them empty: the daily maintenance task rewrites whole vendor entries and
# must not erase the 获取 Key / 使用文档 links shipped in the package registry.
INHERIT_IF_EMPTY = ("keys_url", "docs_url", "free_kind")

# List-valued fields inherit the same way: the free-quota alignment command
# and the credential-env declarations ship with the package registry (vendor
# CLI knowledge), so an older overlay entry written before the field existed
# must not erase it. credential_help is the vendor-level AK/SK walkthrough.
INHERIT_LISTS = ("free_quota_cmd", "credential_envs", "credential_help",
                 "free_quota", "free_limits", "free_limit_presets",
                 "free_models")


def _credential_help(value, where: str) -> dict | None:
    """Validate one credential_help block (steps / permissions / note)."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{where} 的 credential_help 必须是 JSON 对象")
    steps = value.get("steps")
    if (not isinstance(steps, list) or not steps
            or not all(isinstance(s, str) and s.strip() for s in steps)):
        raise ValueError(f"{where} 的 credential_help.steps 必须是非空字符串数组")
    out: dict = {"steps": [str(s).strip() for s in steps]}
    for key in ("permissions", "note"):
        raw = value.get(key)
        if raw is None:
            continue
        if not isinstance(raw, str):
            raise ValueError(f"{where} 的 credential_help.{key} 必须是字符串")
        raw = raw.strip()
        if raw:
            out[key] = raw
    return out


def _expand_help(entries: list) -> list:
    """Copy vendor-level credential_help into modes that lack their own.

    The registry declares the AK/SK acquisition guide once per vendor; the
    console editor reads it from the mode being configured, so after loading
    every mode carries the block (unless it declares its own).
    """
    expanded = []
    for entry in entries:
        block = entry.get("credential_help") if isinstance(entry, dict) else None
        if not isinstance(block, dict):
            expanded.append(entry)
            continue
        entry = copy.deepcopy(entry)
        for mode in (entry.get("modes") or {}).values():
            if isinstance(mode, dict) and not mode.get("credential_help"):
                mode["credential_help"] = copy.deepcopy(block)
        expanded.append(entry)
    return expanded


FREE_LIMIT_KEYS = ("rpm", "rpd", "tpm", "tpd")


def _merge(builtin: list, overlay: list) -> list:
    """Overlay whole vendor entries by id, keeping builtin order first.

    Modes keep the overlay's values, but keys_url / docs_url inherit from
    the builtin entry when the overlay leaves them empty.
    """
    builtin_by_id: dict[str, dict] = {}
    for entry in builtin:
        if isinstance(entry, dict) and entry.get("id"):
            builtin_by_id[str(entry["id"])] = entry
    merged: dict[str, dict] = dict(builtin_by_id)
    for entry in overlay:
        if isinstance(entry, dict) and entry.get("id"):
            base = builtin_by_id.get(str(entry["id"]))
            merged[str(entry["id"])] = _fill_links(entry, base) if base else entry
    return list(merged.values())


def _fill_links(entry: dict, base: dict) -> dict:
    """Copy an overlay entry, backfilling empty link fields from builtin."""
    entry = copy.deepcopy(entry)
    # Vendor-level credential help ships with the package registry; an
    # overlay entry written before the field existed must not erase it.
    if not entry.get("credential_help") and isinstance(base, dict):
        inherited = base.get("credential_help")
        if inherited:
            entry["credential_help"] = copy.deepcopy(inherited)
    base_modes = base.get("modes") if isinstance(base, dict) else None
    for key, mode in (entry.get("modes") or {}).items():
        if not isinstance(mode, dict):
            continue
        base_mode = (base_modes or {}).get(key)
        if not isinstance(base_mode, dict):
            continue
        for field in INHERIT_IF_EMPTY:
            if not mode.get(field):
                mode[field] = base_mode.get(field) or ""
        for field in INHERIT_LISTS:
            if not mode.get(field):
                inherited = base_mode.get(field)
                if inherited:
                    mode[field] = copy.deepcopy(inherited)
        # requires_checkin=False is a meaningful explicit value, so the
        # "empty means inherit" trick above would be wrong for it: inherit
        # only when the overlay entry does not declare the field at all.
        if mode.get("requires_checkin") is None \
                and base_mode.get("requires_checkin") is not None:
            mode["requires_checkin"] = base_mode["requires_checkin"]
    return entry


def load_providers(config_dir=None) -> list[dict]:
    """Load the builtin registry merged with the user overlay file.

    The overlay file lives next to config.json and is optional; a missing
    file simply yields the builtin list while a broken one raises
    ValueError (JSONDecodeError is a ValueError subclass). Vendor-level
    credential_help blocks are expanded into the modes before returning.
    """
    builtin = _expand_help(_read_entries(BUILTIN_PATH))
    if not config_dir:
        return [dict(entry) if isinstance(entry, dict) else entry for entry in builtin]
    overlay_path = Path(config_dir) / OVERLAY_NAME
    if not overlay_path.is_file():
        return [dict(entry) if isinstance(entry, dict) else entry for entry in builtin]
    return _expand_help(_merge(builtin, _read_entries(overlay_path)))


def normalize_vendor(entry) -> dict:
    """Validate and normalize one vendor entry.

    Raises ValueError with a Chinese message when a required field is
    missing or malformed; otherwise returns a fresh normalized dict with
    the canonical key set (id / name / modes). Mode keys outside
    MODE_KEYS are rejected and every mode is reduced to label, protocol,
    base_url, tier, docs_url, models_url and a cleaned models list.
    """
    if not isinstance(entry, dict):
        raise ValueError("厂家条目必须是 JSON 对象")
    raw_id = entry.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise ValueError("厂家 id 必填")
    vendor_id = raw_id.strip()
    if not re.fullmatch(r"[a-z0-9-]+", vendor_id):
        raise ValueError("厂家 id 只能包含小写字母、数字和连字符")
    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("厂家名称必填")
    modes_raw = entry.get("modes")
    if not isinstance(modes_raw, dict) or not modes_raw:
        raise ValueError("厂家至少需要配置一个模式")
    modes: dict[str, dict] = {}
    for key, mode in modes_raw.items():
        if key not in MODE_KEYS:
            raise ValueError(f"不支持的模式 {key}，只能使用 {'/'.join(MODE_KEYS)}")
        if not isinstance(mode, dict):
            raise ValueError(f"模式 {key} 必须是 JSON 对象")
        label = mode.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(f"模式 {key} 的显示名必填")
        protocol = mode.get("protocol")
        if protocol not in PROTOCOLS:
            raise ValueError(f"模式 {key} 的协议必须是 {'/'.join(PROTOCOLS)}")
        base_url = mode.get("base_url")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError(f"模式 {key} 的 base_url 必填")
        base_url = base_url.strip()
        if not base_url.startswith(("http://", "https://")):
            raise ValueError(f"模式 {key} 的 base_url 必须以 http(s):// 开头")
        tier = mode.get("tier") or ""
        if tier not in ("", "free", "paid"):
            raise ValueError(f"模式 {key} 的档位只能是 空、free 或 paid")
        kind_raw = mode.get("free_kind")
        free_kind: str | None = None
        if kind_raw is not None:
            free_kind = str(kind_raw).strip().lower()
            if free_kind not in FREE_KINDS:
                raise ValueError(
                    f"模式 {key} 的 free_kind 只能是 {'/'.join(FREE_KINDS)}")
        checkin_raw = mode.get("requires_checkin")
        if checkin_raw is not None and not isinstance(checkin_raw, bool):
            raise ValueError(f"模式 {key} 的 requires_checkin 必须是布尔值")
        docs_url = _optional_url(mode, "docs_url", key)
        keys_url = _optional_url(mode, "keys_url", key)
        models_url = _optional_url(mode, "models_url", key)
        models_raw = mode.get("models")
        if models_raw is None:
            models_raw = []
        if not isinstance(models_raw, list):
            raise ValueError(f"模式 {key} 的模型清单必须是字符串数组")
        models = [str(item).strip() for item in models_raw if str(item).strip()]
        free_models_raw = mode.get("free_models")
        free_models: list[str] | None = None
        if free_models_raw is not None:
            if not isinstance(free_models_raw, list):
                raise ValueError(f"模式 {key} 的 free_models 必须是字符串数组")
            free_models = [str(item).strip() for item in free_models_raw
                           if str(item).strip()]
        cmd_raw = mode.get("free_quota_cmd")
        quota_cmd: list[str] = []
        if cmd_raw:
            if (not isinstance(cmd_raw, list)
                    or not all(isinstance(x, str) and x.strip() for x in cmd_raw)):
                raise ValueError(
                    f"模式 {key} 的 free_quota_cmd 必须是非空字符串数组")
            quota_cmd = [x.strip() for x in cmd_raw]
        envs_raw = mode.get("credential_envs")
        credential_envs: list[dict] = []
        if envs_raw:
            if not isinstance(envs_raw, list):
                raise ValueError(f"模式 {key} 的 credential_envs 必须是对象数组")
            for item in envs_raw:
                if not isinstance(item, dict) or not str(item.get("env") or "").strip():
                    raise ValueError(
                        f"模式 {key} 的 credential_envs 条目必须包含 env 字段")
                env_name = str(item["env"]).strip()
                credential_envs.append({
                    "env": env_name,
                    "label": str(item.get("label") or "").strip() or env_name,
                })
        try:
            quota = parse_free_quota(mode.get("free_quota"))
        except ValueError as exc:
            raise ValueError(f"模式 {key} 的 {exc}") from None
        free_quota = ({"tokens": quota.tokens, "requests": quota.requests,
                       "period": quota.period} if quota else None)
        limits = _optional_limits(mode, "free_limits", key)
        presets = _limit_presets(mode, "free_limit_presets")
        mode_help = _credential_help(mode.get("credential_help"), f"模式 {key}")
        modes[key] = {
            "label": label.strip(),
            "protocol": protocol,
            "base_url": base_url,
            "tier": tier,
            "keys_url": keys_url,
            "docs_url": docs_url,
            "models_url": models_url,
            "free_quota_cmd": quota_cmd,
            "free_quota": free_quota,
            "free_limits": limits,
            "free_limit_presets": presets,
            "credential_envs": credential_envs,
            "credential_help": mode_help,
            "models": models,
        }
        if free_models is not None:
            modes[key]["free_models"] = free_models
        if free_kind is not None:
            modes[key]["free_kind"] = free_kind
        if checkin_raw is not None:
            modes[key]["requires_checkin"] = checkin_raw
    # Vendor-level walkthrough (declared once) expands into modes that lack
    # their own, so overlay entries saved after a console edit stay
    # self-contained.
    vendor_help = _credential_help(entry.get("credential_help"),
                                   f"厂家 {vendor_id}")
    if vendor_help:
        for mode in modes.values():
            if not mode.get("credential_help"):
                mode["credential_help"] = copy.deepcopy(vendor_help)
    out = {"id": vendor_id, "name": name.strip(), "modes": modes}
    if vendor_help:
        out["credential_help"] = vendor_help
    return out


def _optional_limits(mode: dict, key: str, mode_key: str) -> dict | None:
    """Read the vendor's free-tier rate limits (rpm / rpd / tpm / tpd + note).

    These are reference numbers documented by the vendor, not enforcement
    settings — the channel's own ``rate`` object is what the gateway enforces.
    Each cap must be a positive integer; a mode without any cap and without
    a note yields None so the console can say "未收录".
    """
    value = mode.get(key)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"模式 {mode_key} 的 {key} 必须是 JSON 对象")
    out: dict = {}
    for cap in FREE_LIMIT_KEYS:
        raw = value.get(cap)
        if raw is None or raw == "":
            continue
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            raise ValueError(f"模式 {mode_key} 的 {key}.{cap} 必须是正整数")
        out[cap] = raw
    note = value.get("note")
    if note is not None:
        if not isinstance(note, str):
            raise ValueError(f"模式 {mode_key} 的 {key}.note 必须是字符串")
        note = note.strip()
        if note:
            out["note"] = note
    return out or None


def _limit_presets(mode: dict, key: str) -> list[dict]:
    """Read the vendor's documented free-tier rate presets, [] when absent.

    Some vendors gate their free tier behind account state the user controls
    (OpenRouter: topping up $10 lifts the :free models cap from 50 to 1,000
    requests/day). Presets turn that choice into console buttons instead of
    asking the user to hand-edit rate numbers they have never heard of.
    Each preset needs a label; its rate carries the same positive-integer
    caps as ``free_limits`` and an optional explanatory note.
    """
    value = mode.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or not value:
        raise ValueError(f"模式 {key} 的 {key} 必须是非空对象数组")
    out: list[dict] = []
    for preset in value:
        if not isinstance(preset, dict):
            raise ValueError(f"模式 {key} 的 {key} 条目必须是 JSON 对象")
        label = str(preset.get("label") or "").strip()
        if not label:
            raise ValueError(f"模式 {key} 的 {key} 条目必须包含 label")
        rate = _optional_limits(preset, "rate", key) or {}
        rate.pop("note", None)
        item: dict = {"label": label, "rate": rate}
        note = preset.get("note")
        if note is not None:
            if not isinstance(note, str):
                raise ValueError(f"模式 {key} 的 {key}.note 必须是字符串")
            note = note.strip()
            if note:
                item["note"] = note
        out.append(item)
    return out


def _optional_url(mode: dict, key: str, mode_key: str) -> str:
    """Read an optional http(s) URL field, raising ValueError otherwise."""
    value = mode.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"模式 {mode_key} 的 {key} 必须是字符串")
    value = value.strip()
    if value and not value.startswith(("http://", "https://")):
        raise ValueError(f"模式 {mode_key} 的 {key} 必须以 http(s):// 开头")
    return value


def save_overlay(config_dir, providers: list) -> Path:
    """Persist agent-updated vendor entries into the user overlay file.

    Existing overlay entries are merged (whole entries replaced by id) so
    unrelated vendors keep their overlay state. Before writing, the current
    file is backed up as ``<file>.bak`` following the config backup style.
    Writes go through a temp file plus os.replace for atomicity.
    """
    target = Path(config_dir) / OVERLAY_NAME
    current: dict[str, dict] = {}
    if target.is_file():
        try:
            for entry in _read_entries(target):
                if isinstance(entry, dict) and entry.get("id"):
                    current[str(entry["id"])] = entry
        except ValueError:
            # A broken overlay is replaced, not trusted.
            current = {}
    for entry in providers or []:
        if isinstance(entry, dict) and entry.get("id"):
            current[str(entry["id"])] = entry
    payload = {"providers": list(current.values())}
    if target.is_file():
        target.with_name(target.name + ".bak").write_bytes(target.read_bytes())
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, target)
    return target


def overlay_ids(config_dir) -> set[str]:
    """Ids of vendor entries currently present in the user overlay file."""
    if not config_dir:
        return set()
    target = Path(config_dir) / OVERLAY_NAME
    if not target.is_file():
        return set()
    try:
        entries = _read_entries(target)
    except ValueError:
        return set()
    return {str(e["id"]) for e in entries
            if isinstance(e, dict) and e.get("id")}


def delete_overlay_entry(config_dir, provider_id: str) -> bool:
    """Remove one vendor entry from the overlay file by id.

    Returns True when the entry existed and was removed; False when the
    overlay file is missing or does not contain the id. The write back
    follows the save_overlay style: .bak backup plus atomic replace.
    """
    target = Path(config_dir) / OVERLAY_NAME
    if not target.is_file():
        return False
    try:
        entries = _read_entries(target)
    except ValueError as exc:
        raise ValueError(f"覆盖层文件损坏：{exc}") from exc
    kept = []
    found = False
    for entry in entries:
        if isinstance(entry, dict) and str(entry.get("id") or "") == provider_id:
            found = True
            continue
        kept.append(entry)
    if not found:
        return False
    target.with_name(target.name + ".bak").write_bytes(target.read_bytes())
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(
        json.dumps({"providers": kept}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, target)
    return True
