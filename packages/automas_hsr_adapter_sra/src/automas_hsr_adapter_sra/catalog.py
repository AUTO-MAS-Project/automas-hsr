from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from automas_script_hsr import (
    HSRAdapterDescriptor,
    HSRManagedField,
    HSRManagedFieldOption,
    HSRManagedModule,
    HSRStageCategory,
    HSRTaskDescriptor,
    fingerprint_redeem_codes,
)

from .runner import get_sra_app_data_dir


SRA_TASKS = (
    HSRTaskDescriptor(
        key="Daily",
        name="体力与培养目标",
        phase="daily",
        description="清体力、历战余响",
        default_enabled=True,
        strategy_lines=("使用脚本所选 SRA 原生关卡", "按配置决定是否执行历战余响"),
        native_tasks=("TrailblazePowerTask",),
    ),
    HSRTaskDescriptor(
        key="ReceiveRewards",
        name="日常与奖励",
        phase="daily",
        description="每日实训、活动检测、奖励领取、兑换码",
        default_enabled=True,
        strategy_lines=("调用 SRA ReceiveRewardsTask", "仅启用现有奖励领取能力"),
        native_tasks=("ReceiveRewardsTask",),
    ),
    HSRTaskDescriptor(
        key="DivergentUniverse",
        name="差分宇宙",
        phase="weekly",
        description="差分宇宙周期/常规演算",
        strategy_lines=("调用 SRA CosmicStrifeTask", "启用差分宇宙并关闭货币战争"),
        native_tasks=("CosmicStrifeTask",),
    ),
    HSRTaskDescriptor(
        key="CurrencyWars",
        name="货币战争",
        phase="weekly",
        description="货币战争标准博弈",
        strategy_lines=("调用 SRA CosmicStrifeTask", "启用货币战争并关闭差分宇宙"),
        native_tasks=("CosmicStrifeTask",),
    ),
)

SRA_DESCRIPTOR = HSRAdapterDescriptor(
    engine="SRA",
    display_name="StarRailAssistant",
    version="2.18.3",
    tasks=SRA_TASKS,
    supported_modes=("AutoProxy", "ManualReview"),
    capabilities=frozenset(
        {
            "account_login",
            "direct_control",
            "manual_review",
            "native_configurator",
            "stage_catalog",
        }
    ),
    browser_handoff_compatibility="requires-mas-external-session-build",
    browser_handoff_upstream_supported=False,
)


_FIELD_LABELS = {
    "replenish.enabled": "使用开拓力补充",
    "replenish.times": "补充次数",
    "replenish.way": "补充方式",
    "useAssistant": "使用支援角色",
    "useBuildTarget": "使用培养目标",
    "activity.enabled": "体力活动检测",
    "activity.gardenOfPlenty.level1": "花藏繁生：拟造花萼（金）",
    "activity.gardenOfPlenty.level2": "花藏繁生：拟造花萼（赤）",
    "activity.planarFissure.level": "位面分裂：饰品提取",
    "activity.realmOfTheStrange.level": "异器盈界：侵蚀隧洞",
    "redeemCodes": "兑换码",
    "pointRewards.enabled": "领取积分奖励",
    "divergentUniverse.mode": "演算类别",
    "divergentUniverse.runtimes": "运行次数",
    "divergentUniverse.useTechnique": "使用秘技",
    "currencyWars.mode": "博弈类别",
    "currencyWars.difficulty": "难度",
    "currencyWars.policy": "策略来源",
    "currencyWars.reroll.bossAffixes": "首领词条重开条件",
    "currencyWars.reroll.bossNames": "首领名称重开条件",
    "currencyWars.reroll.investEnvironments": "投资环境重开条件",
    "currencyWars.reroll.investStrategies": "投资策略重开条件",
    "currencyWars.runtimes": "运行次数",
    "currencyWars.strategy": "策略文件",
    "currencyWars.strategyIndex": "策略序号",
    "currencyWars.username": "开拓者名称",
}

_ACTIVITY_STAGE_CATEGORIES = {
    "activity.gardenOfPlenty.level1": "calyx_golden",
    "activity.gardenOfPlenty.level2": "calyx_crimson",
    "activity.planarFissure.level": "ornament_extraction",
    "activity.realmOfTheStrange.level": "caver_of_corrosion",
}

_ACTIVITY_STAGE_DESCRIPTION = (
    "检测到对应双倍活动时使用的 SRA 原生关卡；选择“不刷”则跳过这一类活动副本。"
)

_REWARD_LABELS = (
    "签证（支援）奖励",
    "委托奖励",
    "邮件奖励",
    "每日实训奖励",
    "无名勋礼奖励",
    "巡星之礼",
    "兑换码奖励",
)

_SELECT_OPTIONS: dict[str, tuple[HSRManagedFieldOption, ...]] = {
    "replenish.way": (
        HSRManagedFieldOption(0, "燃料"),
        HSRManagedFieldOption(1, "星琼"),
    ),
    "divergentUniverse.mode": (
        HSRManagedFieldOption(0, "常规演算"),
        HSRManagedFieldOption(1, "周期演算"),
    ),
    "currencyWars.mode": (
        HSRManagedFieldOption(0, "标准博弈"),
        HSRManagedFieldOption(1, "超频博弈"),
    ),
    "currencyWars.difficulty": (
        HSRManagedFieldOption(0, "最低难度"),
        HSRManagedFieldOption(1, "最高难度"),
    ),
}


def _managed_overrides(user_config: Any | None, module_key: str) -> dict[str, Any]:
    if user_config is None:
        return {}
    value = user_config.get("Managed", "Options")
    if not isinstance(value, dict):
        return {}
    engine = value.get("SRA")
    if not isinstance(engine, dict):
        return {}
    module = engine.get(module_key)
    return module if isinstance(module, dict) else {}


def _field_type(
    key: str,
    value: Any,
    options: tuple[HSRManagedFieldOption, ...] | None = None,
) -> str:
    if options is not None or key in _SELECT_OPTIONS:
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


def _field(
    key: str,
    native_value: Any,
    overrides: dict[str, Any],
    *,
    label: str | None = None,
    description: str = "",
    options: tuple[HSRManagedFieldOption, ...] | None = None,
) -> HSRManagedField:
    effective_options = _SELECT_OPTIONS.get(key, ()) if options is None else options
    return HSRManagedField(
        key=key,
        label=label or _FIELD_LABELS.get(key, key),
        type=_field_type(key, native_value, options),
        value=overrides.get(key, native_value),
        description=description,
        options=effective_options,
    )


def _activity_stage_options(
    script_config: Any,
) -> dict[str, tuple[HSRManagedFieldOption, ...]]:
    """把当前 SRA 的关卡表转成活动配置下拉，避免复制固定关卡编号。"""

    from .stages import load_sra_stage_options

    try:
        categories = {
            category.key: category
            for category in load_sra_stage_options(script_config)
        }
    except (FileNotFoundError, RuntimeError, ValueError):
        return {}
    result: dict[str, tuple[HSRManagedFieldOption, ...]] = {}
    for field_key, category_key in _ACTIVITY_STAGE_CATEGORIES.items():
        options = [HSRManagedFieldOption(0, "不刷")]
        category = categories.get(category_key)
        if category is not None:
            for option in category.options:
                native = option.native_payload.get("sra")
                if not isinstance(native, dict):
                    continue
                try:
                    level = int(native.get("level"))
                except (TypeError, ValueError):
                    continue
                label = option.label
                if option.detail:
                    label = f"{label}｜{option.detail}"
                options.append(HSRManagedFieldOption(level, label))
        result[field_key] = tuple(options)
    return result


def _load_native_config(script_config: Any) -> tuple[Path, dict[str, Any]]:
    config_root = get_sra_app_data_dir() / "configs"
    selected = str(script_config.get("SRA", "Config") or "").strip()
    candidates = sorted(config_root.glob("*.json"), key=lambda item: item.name.casefold())
    if selected:
        selected_name = selected if selected.lower().endswith(".json") else f"{selected}.json"
        selected_path = config_root / selected_name
    elif candidates:
        selected_path = candidates[0]
    else:
        raise FileNotFoundError(f"SRA 尚无可读取的原生配置：{config_root}")
    if not selected_path.is_file():
        raise FileNotFoundError(f"SRA 原生配置不存在：{selected_path}")
    data = json.loads(selected_path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"SRA 原生配置顶层必须是对象：{selected_path}")
    return selected_path, data


class SRATaskCatalog:
    descriptor = SRA_DESCRIPTOR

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
        from .stages import load_sra_stage_options

        return load_sra_stage_options(script_config)

    def redeem_code_fingerprint(self, *, script_config: Any) -> str:
        """Fingerprint the SRA-owned redeemCodes field without exposing codes."""

        _source, config = _load_native_config(script_config)
        rewards = config.get("receiveRewards")
        rewards = rewards if isinstance(rewards, dict) else {}
        return fingerprint_redeem_codes(rewards.get("redeemCodes"))

    def list_managed_modules(
        self,
        *,
        script_config: Any,
        user_config: Any | None,
    ) -> tuple[HSRManagedModule, ...]:
        """Read SRA's current JSON instead of duplicating its form in the host UI."""

        source, config = _load_native_config(script_config)
        trailblaze = config.get("trailblazePower")
        rewards = config.get("receiveRewards")
        cosmic = config.get("cosmicStrife")
        trailblaze = trailblaze if isinstance(trailblaze, dict) else {}
        rewards = rewards if isinstance(rewards, dict) else {}
        cosmic = cosmic if isinstance(cosmic, dict) else {}

        daily_overrides = _managed_overrides(user_config, "Daily")
        activity_stage_options = _activity_stage_options(script_config)
        daily_fields = tuple(
            _field(
                key,
                value,
                daily_overrides,
                description=(
                    _ACTIVITY_STAGE_DESCRIPTION
                    if key in _ACTIVITY_STAGE_CATEGORIES
                    else ""
                ),
                options=activity_stage_options.get(key),
            )
            for key, value in trailblaze.items()
            if key not in {"enabled", "tasklist"}
        )

        reward_overrides = _managed_overrides(user_config, "ReceiveRewards")
        reward_fields: list[HSRManagedField] = []
        raw_reward_values = rewards.get("rewards")
        if isinstance(raw_reward_values, list):
            reward_fields.extend(
                _field(
                    f"rewards.{index}",
                    bool(value),
                    reward_overrides,
                    label=(
                        _REWARD_LABELS[index]
                        if index < len(_REWARD_LABELS)
                        else f"奖励项 {index + 1}"
                    ),
                )
                for index, value in enumerate(raw_reward_values)
            )
        reward_fields.extend(
            _field(key, value, reward_overrides)
            for key, value in rewards.items()
            if key not in {"enabled", "rewards", "redeemCodes"}
        )

        divergent_overrides = _managed_overrides(user_config, "DivergentUniverse")
        divergent_fields = tuple(
            _field(key, value, divergent_overrides)
            for key, value in cosmic.items()
            if key == "pointRewards.enabled" or key.startswith("divergentUniverse.")
            if key != "divergentUniverse.enabled"
        )

        currency_overrides = _managed_overrides(user_config, "CurrencyWars")
        currency_fields = tuple(
            _field(key, value, currency_overrides)
            for key, value in cosmic.items()
            if key.startswith("currencyWars.") and key != "currencyWars.enabled"
        )

        return (
            HSRManagedModule(
                key="Daily",
                engine="SRA",
                fields=daily_fields,
                source=str(source),
            ),
            HSRManagedModule(
                key="ReceiveRewards",
                engine="SRA",
                fields=tuple(reward_fields),
                source=str(source),
            ),
            HSRManagedModule(
                key="DivergentUniverse",
                engine="SRA",
                fields=divergent_fields,
                source=str(source),
            ),
            HSRManagedModule(
                key="CurrencyWars",
                engine="SRA",
                fields=currency_fields,
                source=str(source),
            ),
        )
