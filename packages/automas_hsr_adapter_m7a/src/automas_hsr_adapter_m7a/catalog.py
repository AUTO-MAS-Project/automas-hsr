from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from automas_script_hsr import (
    HSRAdapterDescriptor,
    HSRManagedField,
    HSRManagedFieldOption,
    HSRManagedModule,
    HSRStageCategory,
    HSRTaskDescriptor,
    fingerprint_redeem_codes,
)

from . import config as m7a


M7A_TASKS = (
    HSRTaskDescriptor(
        key="Daily",
        name="体力与培养目标",
        phase="daily",
        description="清体力、历战余响",
        default_enabled=True,
        strategy_lines=("白名单补丁 M7A config.yaml", "调用 routine 并按日志确认完成"),
        native_tasks=("routine",),
    ),
    HSRTaskDescriptor(
        key="ReceiveRewards",
        name="日常与奖励",
        phase="daily",
        description="每日实训、活动检测、奖励领取、兑换码",
        default_enabled=True,
        strategy_lines=("仅打开奖励相关白名单字段", "调用 M7A routine"),
        native_tasks=("routine",),
    ),
    HSRTaskDescriptor(
        key="DivergentUniverse",
        name="差分宇宙",
        phase="weekly",
        description="差分宇宙周期/常规演算",
        strategy_lines=("应用差分宇宙白名单补丁", "调用 M7A divergent"),
        native_tasks=("divergent",),
    ),
    HSRTaskDescriptor(
        key="CurrencyWars",
        name="货币战争",
        phase="weekly",
        description="货币战争标准博弈",
        strategy_lines=("应用货币战争白名单补丁", "调用 M7A currencywars"),
        native_tasks=("currencywars",),
    ),
)

M7A_DESCRIPTOR = HSRAdapterDescriptor(
    engine="M7A",
    display_name="March7thAssistant",
    version="2026.6.8",
    tasks=M7A_TASKS,
    supported_modes=("AutoProxy",),
    capabilities=frozenset(
        {
            "direct_control",
            "native_configurator",
            "stage_catalog",
        }
    ),
    browser_handoff_compatibility="requires-mas-external-owner-build",
    browser_handoff_upstream_supported=False,
)


_LABELS = {
    "power_enable": "清体力总开关",
    "power_plan": "体力计划",
    "instance_type": "副本类型",
    "instance_names": "各类副本",
    "instance_names_challenge_count": "连续挑战次数",
    "build_target_enable": "启用培养目标",
    "build_target_scheme": "培养目标识别方案",
    "build_target_ornament_weekly_count": "饰品提取周次数",
    "build_target_use_user_instance_when_only_erosion_and_ornament": (
        "仅遗器目标时使用手动副本"
    ),
    "activity_enable": "活动检测总开关",
    "activity_dailycheckin_enable": "活动每日签到",
    "activity_gardenofplenty_enable": "花藏繁生体力活动",
    "activity_gardenofplenty_instance_type": "花藏繁生副本类型",
    "activity_realmofthestrange_enable": "异器盈界体力活动",
    "activity_planarfissure_enable": "位面分裂体力活动",
    "reward_enable": "奖励领取总开关",
    "reward_redemption_code_enable": "兑换码奖励",
    "weekly_divergent_type": "演算类别",
    "weekly_divergent_level": "难度等级",
    "weekly_divergent_bonus_enable": "自动饰品提取",
    "weekly_divergent_stable_mode": "低性能兼容模式",
    "currencywars_type": "博弈类别",
    "currencywars_rank_difficulty": "职级难度",
    "currencywars_bonus_enable": "自动位面饰品提取",
    "currencywars_fast_mode": "速通模式",
    "currencywars_strategy": "货币战争策略",
    "currencywars_remembrance_trailblazer_name": "开拓者·记忆名称",
    "currencywars_strategy_restart_on_special_tags": "特定词条接受重开",
}

_SELECT_OPTIONS: dict[str, tuple[HSRManagedFieldOption, ...]] = {
    "build_target_scheme": (
        HSRManagedFieldOption("instance", "按副本名称识别"),
        HSRManagedFieldOption("drop", "按副本素材识别"),
    ),
    "weekly_divergent_type": (
        HSRManagedFieldOption("normal", "常规演算"),
        HSRManagedFieldOption("cycle", "周期演算"),
    ),
    "currencywars_type": (
        HSRManagedFieldOption("normal", "标准博弈"),
        HSRManagedFieldOption("overclock", "超频博弈"),
    ),
    "currencywars_rank_difficulty": (
        HSRManagedFieldOption("lowest", "最低职级"),
        HSRManagedFieldOption("current", "当前职级"),
        HSRManagedFieldOption("highest", "最高职级"),
    ),
    "currencywars_strategy": (
        HSRManagedFieldOption("default", "默认策略"),
        HSRManagedFieldOption("aglaea", "阿格莱雅策略"),
        HSRManagedFieldOption("seele", "希儿策略"),
    ),
}

_RANGES: dict[str, tuple[float | None, float | None]] = {
    "build_target_ornament_weekly_count": (0, 7),
    "weekly_divergent_level": (1, 6),
}


def _field_type(key: str, value: Any) -> str:
    if key in _SELECT_OPTIONS:
        return "select"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, (dict, list)):
        return "json"
    return "string"


def _load_comments(path: Path) -> dict[str, str]:
    comments: dict[str, str] = {}
    if not path.is_file():
        return comments
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = re.match(r"^([A-Za-z][A-Za-z0-9_]*):.*?#\s*(.+)$", line)
        if match:
            comments[match.group(1)] = match.group(2).strip()
    return comments


def _label(key: str, comment: str) -> str:
    if key in _LABELS:
        return _LABELS[key]
    first = re.split(r"[。；]", comment, maxsplit=1)[0].strip()
    first = re.sub(r"^是否", "", first)
    return first or key


def _field(
    key: str,
    value: Any,
    comments: dict[str, str],
) -> HSRManagedField:
    minimum, maximum = _RANGES.get(key, (None, None))
    comment = comments.get(key, "")
    return HSRManagedField(
        key=key,
        label=_label(key, comment),
        type=_field_type(key, value),
        value=value,
        description=comment,
        options=_SELECT_OPTIONS.get(key, ()),
        minimum=minimum,
        maximum=maximum,
    )


def _load_native_config(
    script_config: Any,
) -> tuple[Path, dict[str, Any], dict[str, str]]:
    root = Path(str(script_config.get("M7A", "Path") or ""))
    config_path = root / "config.yaml"
    if not config_path.is_file():
        raise FileNotFoundError(f"三月七助手原生配置不存在：{config_path}")
    data = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"三月七助手 config.yaml 顶层必须是对象：{config_path}")
    example_path = root / "assets" / "config" / "config.example.yaml"
    return config_path, data, _load_comments(example_path)


class M7ATaskCatalog:
    descriptor = M7A_DESCRIPTOR

    def list_tasks(self) -> tuple[HSRTaskDescriptor, ...]:
        return self.descriptor.tasks

    def list_stage_options(
        self,
        *,
        script_config: Any,
        user_config: Any | None,
        slot: str,
    ) -> tuple[HSRStageCategory, ...]:
        _ = user_config, slot
        from .stages import load_m7a_stage_options

        return load_m7a_stage_options(script_config)

    def redeem_code_fingerprint(self, *, script_config: Any) -> str:
        """Fingerprint M7A's native redemption_code list."""

        _source, config, _comments = _load_native_config(script_config)
        return fingerprint_redeem_codes(config.get("redemption_code"))

    def list_managed_modules(
        self,
        *,
        script_config: Any,
        user_config: Any | None,
    ) -> tuple[HSRManagedModule, ...]:
        """Build the user form from the installed M7A config and its comments."""

        source, config, comments = _load_native_config(script_config)
        fields_by_module: dict[str, list[HSRManagedField]] = {
            task.key: [] for task in M7A_TASKS
        }
        effective = {
            key: m7a.resolve_managed_options(config, user_config, key)
            for key in fields_by_module
        }
        for key, value in config.items():
            native_key = str(key)
            for module_key in m7a.managed_modules_for_key(native_key):
                fields_by_module[module_key].append(
                    _field(native_key, effective[module_key][native_key], comments)
                )

        return tuple(
            HSRManagedModule(
                key=task.key,
                engine="M7A",
                fields=tuple(fields_by_module[task.key]),
                source=str(source),
            )
            for task in M7A_TASKS
        )
