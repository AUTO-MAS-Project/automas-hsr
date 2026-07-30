from __future__ import annotations

import copy
import uuid
from collections.abc import Iterator, Mapping
from typing import Any


def get_config_value(
    config: object,
    group: str,
    field: str,
    default: Any = None,
) -> Any:
    """Read one grouped field from a runtime model or a JSON-compatible mapping."""

    if isinstance(config, Mapping):
        group_data = config.get(group)
        if isinstance(group_data, Mapping):
            return copy.deepcopy(group_data.get(field, default))
        return default

    getter = getattr(config, "get", None)
    if not callable(getter):
        return default
    try:
        return getter(group, field)
    except (AttributeError, KeyError, TypeError):
        return default


def resolve_script_storage(
    config_api: object,
    script_id: str | uuid.UUID,
    *,
    expected_type_key: str,
) -> Any:
    """Resolve one authoritative script record without importing storage classes."""

    uid = script_id if isinstance(script_id, uuid.UUID) else uuid.UUID(str(script_id))
    scripts = getattr(config_api, "ScriptConfig", None)
    if scripts is None:
        raise LookupError("宿主未提供脚本配置集合")
    try:
        storage = scripts[uid]
    except (KeyError, TypeError) as exc:
        raise LookupError("脚本配置不存在，可能已被删除") from exc

    resolver = getattr(config_api, "get_script_type_key", None)
    if callable(resolver):
        try:
            type_key = str(resolver(uid) or "").strip()
        except (KeyError, TypeError, ValueError) as exc:
            raise LookupError("无法解析脚本类型") from exc
    else:
        type_key = str(
            get_config_value(storage, "Meta", "PluginTypeKey", "") or ""
        ).strip()

    if type_key != expected_type_key:
        raise ValueError(f"脚本不是 {expected_type_key} 插件配置")
    return storage


class StructuredConfigMapping(Mapping[str, Any]):
    """Immutable JSON-style config view with grouped ``get(group, field)``."""

    def __init__(self, payload: Mapping[str, Any]) -> None:
        self._payload = copy.deepcopy(dict(payload))

    def __getitem__(self, key: str) -> Any:
        return copy.deepcopy(self._payload[key])

    def __iter__(self) -> Iterator[str]:
        return iter(self._payload)

    def __len__(self) -> int:
        return len(self._payload)

    def get(  # type: ignore[override]
        self,
        group: str,
        field: str | None = None,
    ) -> Any:
        if field is None:
            return copy.deepcopy(self._payload.get(group))
        return get_config_value(self._payload, group, field)

    def asdict(self) -> dict[str, Any]:
        return copy.deepcopy(self._payload)


def load_structured_collection(
    payload: Mapping[str, Any],
) -> tuple[StructuredConfigMapping, ...]:
    """Normalize one wire-format config collection into ordered mapping views."""

    if "Info" in payload or "Data" in payload:
        return (StructuredConfigMapping(payload),)

    raw_order = payload.get("instances", payload.get("order", ()))
    ordered_keys: list[str] = []
    if isinstance(raw_order, (list, tuple)):
        for item in raw_order:
            raw_uid = item.get("uid") if isinstance(item, Mapping) else item
            if raw_uid not in (None, ""):
                ordered_keys.append(str(raw_uid))

    result: list[StructuredConfigMapping] = []
    seen: set[str] = set()
    for key in ordered_keys:
        item = payload.get(key)
        if isinstance(item, Mapping):
            result.append(StructuredConfigMapping(item))
            seen.add(key)

    for raw_key, item in payload.items():
        key = str(raw_key)
        if key in {"instances", "order"} or key in seen:
            continue
        if isinstance(item, Mapping):
            result.append(StructuredConfigMapping(item))
    return tuple(result)
