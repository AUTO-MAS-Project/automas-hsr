from __future__ import annotations

import asyncio
import sys
import tempfile
import types
import unittest
from datetime import timezone, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

# ---------------------------------------------------------------------------
# Mock the AUTO-MAS host ``app`` package so that the M7A adapter and its
# import chain (automas_script_hsr.runtime.game, automas_script_hsr.schema,
# automas_hsr_adapter_m7a.runner) can be loaded without the full host runtime.
# The mock mirrors the one in test_sra_cultivation_target.py and additionally
# provides ``Config.config_path`` and ``decode_bytes`` so the runner module
# can be imported.
# ---------------------------------------------------------------------------

from pydantic import Field as _PydField
from pydantic_core import PydanticUndefined

_TEMP_DIR = tempfile.mkdtemp(prefix="m7a_cultivation_test_")


def _install_app_mocks() -> None:
    already_mocked = (
        "app" in sys.modules
        and getattr(sys.modules["app"], "__hsr_test_mock__", False)
    )

    if not already_mocked:
        # -- app.utils.constants ------------------------------------------------
        _constants = types.ModuleType("app.utils.constants")
        _constants.UTC4 = timezone(timedelta(hours=4))
        _constants.UTC8 = timezone(timedelta(hours=8))
        sys.modules["app.utils.constants"] = _constants

        # -- app.utils ----------------------------------------------------------
        _utils = types.ModuleType("app.utils")

        class _ProcessManager:  # minimal stub
            def __init__(self, *args, **kwargs) -> None:
                pass

        class _MockLogger:
            def info(self, msg: str) -> None:
                pass

            def warning(self, msg: str) -> None:
                pass

            def exception(self, msg: str) -> None:
                pass

            def error(self, msg: str) -> None:
                pass

            def debug(self, msg: str) -> None:
                pass

        class _ProcessInfo:
            def __init__(self, *args, **kwargs) -> None:
                pass

        _utils.ProcessManager = _ProcessManager
        _utils.ProcessInfo = _ProcessInfo
        _utils.ProcessRunner = type("_ProcessRunner", (), {})
        _utils.ProcessResult = type("_ProcessResult", (), {})
        _utils.get_logger = lambda name=None: _MockLogger()
        _utils.is_process_running = lambda name: False
        _utils.UTC4 = _constants.UTC4
        _utils.UTC8 = _constants.UTC8
        _utils.decode_bytes = lambda raw: (
            raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        )
        sys.modules["app.utils"] = _utils

        # -- app.plugins.fields -------------------------------------------------
        _fields = types.ModuleType("app.plugins.fields")

        class _PluginFieldFactory:
            _PASSTHROUGH = frozenset({
                "title", "description", "default_factory",
            })

            def __call__(
                self,
                default: Any = PydanticUndefined,
                *,
                min: int | float | None = None,
                max: int | float | None = None,
                **kwargs: Any,
            ) -> Any:
                field_kwargs: dict[str, Any] = {}
                for key in self._PASSTHROUGH:
                    if key in kwargs:
                        field_kwargs[key] = kwargs.pop(key)
                extra = dict(kwargs)
                if min is not None:
                    extra["min"] = min
                if max is not None:
                    extra["max"] = max
                if extra:
                    field_kwargs["json_schema_extra"] = extra
                if default is PydanticUndefined:
                    return _PydField(**field_kwargs)
                return _PydField(default, **field_kwargs)

        _fields.PluginField = _PluginFieldFactory()
        sys.modules["app.plugins.fields"] = _fields

        # -- app.plugins (parent package) ---------------------------------------
        _plugins = types.ModuleType("app.plugins")
        _plugins.fields = _fields
        sys.modules["app.plugins"] = _plugins

        # -- app.core -----------------------------------------------------------
        _core = types.ModuleType("app.core")

        class _Config:
            config_path = Path(_TEMP_DIR) / "config.json"

            @staticmethod
            async def send_websocket_message(**kwargs):
                pass

        _core.Config = _Config
        sys.modules["app.core"] = _core

        # -- app.models ---------------------------------------------------------
        _models = types.ModuleType("app.models")
        sys.modules["app.models"] = _models

        # -- app.models.ConfigBase ----------------------------------------------
        _config_base = types.ModuleType("app.models.ConfigBase")

        class _MultipleConfig(dict):
            pass

        _config_base.MultipleConfig = _MultipleConfig
        sys.modules["app.models.ConfigBase"] = _config_base

        # -- app.models.config --------------------------------------------------
        _config_model = types.ModuleType("app.models.config")

        class _Webhook:
            pass

        _config_model.Webhook = _Webhook
        sys.modules["app.models.config"] = _config_model

        # -- app.models.task ----------------------------------------------------
        _task = types.ModuleType("app.models.task")

        class _LogRecord:
            def __init__(self, status: str = "") -> None:
                self.status = status
                self.content: list[str] = []

        class _ScriptItem:
            def __init__(self) -> None:
                self.script_id = ""
                self.task_info = None
                self.log = ""

        class _TaskExecuteBase:
            def __init__(self) -> None:
                pass

        class _UserItem:
            def __init__(self) -> None:
                self.user_id = ""
                self.name = ""
                self.status = ""
                self.result = ""
                self.log_record: dict = {}

        _task.LogRecord = _LogRecord
        _task.ScriptItem = _ScriptItem
        _task.TaskExecuteBase = _TaskExecuteBase
        _task.UserItem = _UserItem
        sys.modules["app.models.task"] = _task

        # -- app.services -------------------------------------------------------
        _services = types.ModuleType("app.services")

        class _Notify:
            pass

        _services.Notify = _Notify
        sys.modules["app.services"] = _services

        # -- app.services.system ------------------------------------------------
        _system = types.ModuleType("app.services.system")

        class _System:
            @staticmethod
            async def kill_process(path: str) -> None:
                pass

        _system.System = _System
        sys.modules["app.services.system"] = _system

        # -- app (root) ---------------------------------------------------------
        _app = types.ModuleType("app")
        _app.__hsr_test_mock__ = True
        _app.core = _core
        _app.models = _models
        _app.plugins = _plugins
        _app.services = _services
        _app.utils = _utils
        sys.modules["app"] = _app

    # Always ensure decode_bytes is available on app.utils — runner.py imports
    # it alongside ProcessManager/get_logger. If another test installed the
    # mock first (without decode_bytes), patch it in here.
    _utils_mod = sys.modules.get("app.utils")
    if _utils_mod is not None and not hasattr(_utils_mod, "decode_bytes"):
        _utils_mod.decode_bytes = lambda raw: (  # type: ignore[attr-defined]
            raw.decode("utf-8", errors="replace")
            if isinstance(raw, bytes)
            else str(raw)
        )

    # Always replace get_logger with one that returns a logger with debug()
    # (runner.py / game.py call logger.debug at module and function level).
    if _utils_mod is not None:

        class _FullMockLogger:
            def info(self, msg: str) -> None:
                pass

            def warning(self, msg: str) -> None:
                pass

            def exception(self, msg: str) -> None:
                pass

            def error(self, msg: str) -> None:
                pass

            def debug(self, msg: str) -> None:
                pass

        _utils_mod.get_logger = lambda name=None: _FullMockLogger()  # type: ignore[attr-defined]


_install_app_mocks()

# ---------------------------------------------------------------------------
# Now safe to import the modules under test.
# ---------------------------------------------------------------------------
import yaml  # noqa: E402

from automas_script_hsr.runtime.tasks import get_module  # noqa: E402

from automas_hsr_adapter_m7a.control import (  # noqa: E402
    HSRM7AControl,
    _read_cultivation_target,
)
from automas_hsr_adapter_m7a import config as m7a  # noqa: E402
from automas_script_hsr.contracts import HSRNativeRunPlan  # noqa: E402

# If runner was already imported by another test module using the incomplete
# mock logger (without debug()), re-create its module-level logger now that
# get_logger has been replaced to return a full logger.
_runner_mod = sys.modules.get("automas_hsr_adapter_m7a.runner")
if _runner_mod is not None and not hasattr(_runner_mod.logger, "debug"):
    from app.utils import get_logger as _get_logger  # noqa: E402
    _runner_mod.logger = _get_logger("HSR M7A 运行器")


# ---------------------------------------------------------------------------
# Fake configuration objects
# ---------------------------------------------------------------------------


class _ScriptConfig:
    """支持 .get(section, key) 的轻量配置替身。"""

    def __init__(self, data: dict[str, dict[str, Any]] | None = None) -> None:
        self._data = data or {}

    def get(self, section: str, key: str) -> Any:
        return self._data.get(section, {}).get(key)


def _m7a_stage_payload(
    *,
    instance_type: str = "拟造花萼（金）",
    instance_name: str = "Test Stage",
    label: str = "Test Stage",
    category_label: str = "Test Category",
) -> dict[str, Any]:
    """构造一个 M7A 原生副本字段载荷（engine=M7A）。"""

    return {
        "engine": "M7A",
        "label": label,
        "categoryLabel": category_label,
        "m7a": {
            "instanceType": instance_type,
            "instanceName": instance_name,
        },
    }


def _m7a_eow_payload(
    *,
    instance_name: str = "历战余响：Test",
    label: str = "Test EOW",
    category_label: str = "EOW Category",
) -> dict[str, Any]:
    return {
        "engine": "M7A",
        "label": label,
        "categoryLabel": category_label,
        "m7a": {
            "instanceType": "历战余响",
            "instanceName": instance_name,
        },
    }


class _EmptyStageUserConfig(_ScriptConfig):
    """没有配置任何原生副本的用户配置替身。"""

    def __init__(self) -> None:
        super().__init__(
            {
                "Stage": {
                    "Channel": "CalyxGolden",
                    "ScriptStage": {},
                    "ScriptEchoOfWar": {},
                },
                "TaskOpt": {"EchoOfWarWeekday": "Monday"},
                "Info": {"Name": "test-user"},
            }
        )


class _ConfiguredStageUserConfig(_ScriptConfig):
    """已配置有效 M7A 原生主副本的用户配置替身。"""

    def __init__(self) -> None:
        super().__init__(
            {
                "Stage": {
                    "Channel": "CalyxGolden",
                    "ScriptStage": {
                        "stages": {
                            "CalyxGolden": _m7a_stage_payload(),
                        }
                    },
                    "ScriptEchoOfWar": {},
                },
                "TaskOpt": {"EchoOfWarWeekday": "Monday"},
                "Info": {"Name": "test-user"},
            }
        )


class _ConfiguredEowUserConfig(_ScriptConfig):
    """已配置有效 M7A 主副本和历战余响副本的用户配置替身。"""

    def __init__(self) -> None:
        super().__init__(
            {
                "Stage": {
                    "Channel": "CalyxGolden",
                    "ScriptStage": {
                        "stages": {
                            "CalyxGolden": _m7a_stage_payload(),
                        }
                    },
                    "ScriptEchoOfWar": _m7a_eow_payload(),
                },
                "TaskOpt": {"EchoOfWarWeekday": "Monday"},
                "Info": {"Name": "test-user"},
            }
        )


def _cultivation(
    *,
    enabled: bool = True,
    scheme: str | None = "instance",
    ornament_count: int | None = 1,
    use_user: bool | None = False,
) -> dict:
    """构造一个 cultivation_target 字典（模拟 HSRCultivationTargetConfig 序列化）。"""

    return {
        "Enabled": enabled,
        "M7ARecognitionScheme": scheme,
        "M7AOrnamentWeeklyCount": ornament_count,
        "M7AUseUserStageWhenOnlyRelics": use_user,
    }


# ---------------------------------------------------------------------------
# build_m7a_daily_patch: 培养目标四键精确 patch
# ---------------------------------------------------------------------------


class BuildDailyPatchCultivationOnTests(unittest.TestCase):
    """Enabled=true 时 build_m7a_daily_patch 输出四个正确的 build_target_* 键。"""

    def test_full_patch_instance_scheme_count_zero_use_user_false(self) -> None:
        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(
                enabled=True,
                scheme="instance",
                ornament_count=0,
                use_user=False,
            ),
        )
        self.assertTrue(patch["build_target_enable"])
        self.assertEqual(patch["build_target_scheme"], "instance")
        self.assertEqual(patch["build_target_ornament_weekly_count"], 0)
        self.assertFalse(patch["build_target_use_user_instance_when_only_erosion_and_ornament"])

    def test_full_patch_drop_scheme_count_seven_use_user_true(self) -> None:
        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(
                enabled=True,
                scheme="drop",
                ornament_count=7,
                use_user=True,
            ),
        )
        self.assertTrue(patch["build_target_enable"])
        self.assertEqual(patch["build_target_scheme"], "drop")
        self.assertEqual(patch["build_target_ornament_weekly_count"], 7)
        self.assertTrue(patch["build_target_use_user_instance_when_only_erosion_and_ornament"])

    def test_scheme_instance_written_correctly(self) -> None:
        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(scheme="instance"),
        )
        self.assertEqual(patch["build_target_scheme"], "instance")

    def test_scheme_drop_written_correctly(self) -> None:
        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(scheme="drop"),
        )
        self.assertEqual(patch["build_target_scheme"], "drop")

    def test_scheme_none_falls_back_to_instance(self) -> None:
        """scheme 缺省（None）时使用默认 'instance'。"""

        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(scheme=None),
        )
        self.assertEqual(patch["build_target_scheme"], "instance")

    def test_count_boundary_zero(self) -> None:
        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(ornament_count=0),
        )
        self.assertEqual(patch["build_target_ornament_weekly_count"], 0)

    def test_count_boundary_seven(self) -> None:
        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(ornament_count=7),
        )
        self.assertEqual(patch["build_target_ornament_weekly_count"], 7)

    def test_use_user_true_and_false_both_written(self) -> None:
        for use_user in (True, False):
            with self.subTest(use_user=use_user):
                patch = m7a.build_m7a_daily_patch(
                    _EmptyStageUserConfig(),
                    daily_eow_enabled=False,
                    cultivation_target=_cultivation(use_user=use_user),
                )
                self.assertEqual(
                    patch["build_target_use_user_instance_when_only_erosion_and_ornament"],
                    use_user,
                )


class BuildDailyPatchCultivationOnOffSwitchTests(unittest.TestCase):
    """开/关切换无 stale 状态：连续两次调用（先开后关）第二次 build_target_enable=False。"""

    def test_off_after_on_resets_build_target_enable(self) -> None:
        # 第一次：开启
        first = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(enabled=True, ornament_count=3),
        )
        self.assertTrue(first["build_target_enable"])
        self.assertEqual(first["build_target_ornament_weekly_count"], 3)

        # 第二次：关闭
        second = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(enabled=False, ornament_count=3),
        )
        self.assertFalse(second["build_target_enable"])
        # 关闭时不写入其他三个键（enable=false 时 M7A 不读取）
        self.assertNotIn("build_target_scheme", second)
        self.assertNotIn("build_target_ornament_weekly_count", second)
        self.assertNotIn(
            "build_target_use_user_instance_when_only_erosion_and_ornament", second
        )

    def test_cultivation_none_treated_as_disabled(self) -> None:
        """cultivation_target=None 时显式写入 build_target_enable=False。"""

        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=None,
        )
        self.assertFalse(patch["build_target_enable"])
        self.assertNotIn("build_target_scheme", patch)
        self.assertNotIn("build_target_ornament_weekly_count", patch)
        self.assertNotIn(
            "build_target_use_user_instance_when_only_erosion_and_ornament", patch
        )

    def test_cultivation_absent_equivalent_to_disabled(self) -> None:
        """不传 cultivation_target 时行为与 Enabled=False 一致。"""

        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
        )
        self.assertFalse(patch["build_target_enable"])


# ---------------------------------------------------------------------------
# build_m7a_daily_patch: 非法值 fail-closed
# ---------------------------------------------------------------------------


class BuildDailyPatchFailClosedTests(unittest.TestCase):
    """非法 ornament_count / scheme 必须抛 ValueError，不写脏 patch。"""

    def test_count_below_zero_raises(self) -> None:
        with self.assertRaises(ValueError):
            m7a.build_m7a_daily_patch(
                _EmptyStageUserConfig(),
                daily_eow_enabled=False,
                cultivation_target=_cultivation(ornament_count=-1),
            )

    def test_count_above_seven_raises(self) -> None:
        with self.assertRaises(ValueError):
            m7a.build_m7a_daily_patch(
                _EmptyStageUserConfig(),
                daily_eow_enabled=False,
                cultivation_target=_cultivation(ornament_count=8),
            )

    def test_count_string_raises(self) -> None:
        with self.assertRaises(ValueError):
            m7a.build_m7a_daily_patch(
                _EmptyStageUserConfig(),
                daily_eow_enabled=False,
                cultivation_target=_cultivation(ornament_count="abc"),  # type: ignore[arg-type]
            )

    def test_count_none_raises(self) -> None:
        with self.assertRaises(ValueError):
            m7a.build_m7a_daily_patch(
                _EmptyStageUserConfig(),
                daily_eow_enabled=False,
                cultivation_target=_cultivation(ornament_count=None),
            )

    def test_count_bool_raises(self) -> None:
        """True/False 是 int 的子类但不应被当作合法计数。"""

        with self.assertRaises(ValueError):
            m7a.build_m7a_daily_patch(
                _EmptyStageUserConfig(),
                daily_eow_enabled=False,
                cultivation_target=_cultivation(ornament_count=True),  # type: ignore[arg-type]
            )

    def test_invalid_scheme_raises(self) -> None:
        with self.assertRaises(ValueError):
            m7a.build_m7a_daily_patch(
                _EmptyStageUserConfig(),
                daily_eow_enabled=False,
                cultivation_target=_cultivation(scheme="invalid"),  # type: ignore[arg-type]
            )

    def test_failure_does_not_produce_partial_patch(self) -> None:
        """raise 前没有写入部分 build_target 键到 patch（因为异常向上传播）。"""

        # 用 try/except 验证异常时不返回半成品 dict
        try:
            m7a.build_m7a_daily_patch(
                _EmptyStageUserConfig(),
                daily_eow_enabled=False,
                cultivation_target=_cultivation(ornament_count=99),
            )
            self.fail("应当 raise ValueError")
        except ValueError:
            pass


# ---------------------------------------------------------------------------
# build_m7a_daily_patch: EOW + 主副本 + 培养目标组合
# ---------------------------------------------------------------------------


class BuildDailyPatchComboTests(unittest.TestCase):
    """Enabled=true + eow_enabled=true + main_stage 存在时 patch 同时包含所有字段。"""

    def test_combo_main_stage_eow_and_cultivation(self) -> None:
        main_stage = ("拟造花萼（金）", "Calyx Golden Stage")
        patch = m7a.build_m7a_daily_patch(
            _ConfiguredEowUserConfig(),
            daily_eow_enabled=True,
            main_stage=main_stage,
            eow_name="历战余响：Test",
            cultivation_target=_cultivation(
                enabled=True,
                scheme="drop",
                ornament_count=5,
                use_user=True,
            ),
        )
        # build_target 四键
        self.assertTrue(patch["build_target_enable"])
        self.assertEqual(patch["build_target_scheme"], "drop")
        self.assertEqual(patch["build_target_ornament_weekly_count"], 5)
        self.assertTrue(patch["build_target_use_user_instance_when_only_erosion_and_ornament"])
        # EOW
        self.assertTrue(patch["echo_of_war_enable"])
        self.assertEqual(patch["echo_of_war_timestamp"], 0)
        # 主副本回退
        self.assertEqual(patch["instance_type"], "拟造花萼（金）")
        self.assertIn("拟造花萼（金）", patch["instance_names"])
        self.assertEqual(patch["instance_names"]["拟造花萼（金）"], "Calyx Golden Stage")
        self.assertIn("历战余响", patch["instance_names"])
        self.assertTrue(patch["power_enable"])
        # 现有契约不变
        self.assertFalse(patch["use_fuel"])
        self.assertFalse(patch["use_reserved_trailblaze_power"])

    def test_cultivation_on_without_manual_stage_enables_safe_no_op_fallback(self) -> None:
        """培养目标必须进入 M7A Power 流程，同时用“无”覆盖旧手动副本。"""

        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(enabled=True),
        )
        self.assertTrue(patch["build_target_enable"])
        self.assertTrue(patch["power_enable"])
        self.assertEqual(patch["instance_type"], m7a.M7A_NO_OP_INSTANCE_TYPE)
        self.assertEqual(
            patch["instance_names"][m7a.M7A_NO_OP_INSTANCE_TYPE],
            m7a.M7A_NO_OP_INSTANCE_NAME,
        )

    def test_cultivation_on_does_not_change_eow_handling(self) -> None:
        """培养目标开启时不改变 EOW 完成判定口径。"""

        patch = m7a.build_m7a_daily_patch(
            _ConfiguredEowUserConfig(),
            daily_eow_enabled=True,
            main_stage=("拟造花萼（金）", "Stage"),
            eow_name="历战余响：Test",
            cultivation_target=_cultivation(enabled=True),
        )
        self.assertTrue(patch["echo_of_war_enable"])
        self.assertEqual(patch["echo_of_war_timestamp"], 0)

    def test_cultivation_on_eow_enabled_but_eow_name_missing_raises(self) -> None:
        """Enabled=true + eow_enabled=true + eow_name=None 仍按现有契约 raise。"""

        with self.assertRaises(RuntimeError):
            m7a.build_m7a_daily_patch(
                _ConfiguredEowUserConfig(),
                daily_eow_enabled=True,
                main_stage=None,
                eow_name=None,
                cultivation_target=_cultivation(enabled=True),
            )


# ---------------------------------------------------------------------------
# merge_whitelist: 白名单外字段保留，build_target 四键被接管
# ---------------------------------------------------------------------------


class MergeWhitelistCultivationTests(unittest.TestCase):
    """merge_whitelist 处理后白名单外字段保留，build_target_* 被整体替换。"""

    def test_build_target_keys_replaced_not_deep_merged(self) -> None:
        """build_target_* 不在 deep_merge_keys 中，应整体替换。"""

        current = {
            "build_target_enable": False,
            "build_target_scheme": "instance",
            "build_target_ornament_weekly_count": 1,
            "build_target_use_user_instance_when_only_erosion_and_ornament": False,
            "user_keep_field": "should_remain",
        }
        patch = {
            "build_target_enable": True,
            "build_target_scheme": "drop",
            "build_target_ornament_weekly_count": 4,
            "build_target_use_user_instance_when_only_erosion_and_ornament": True,
        }
        merged = m7a.merge_whitelist(current, patch)

        self.assertTrue(merged["build_target_enable"])
        self.assertEqual(merged["build_target_scheme"], "drop")
        self.assertEqual(merged["build_target_ornament_weekly_count"], 4)
        self.assertTrue(merged["build_target_use_user_instance_when_only_erosion_and_ornament"])
        # 白名单外字段保留
        self.assertEqual(merged["user_keep_field"], "should_remain")

    def test_build_target_keys_in_whitelist(self) -> None:
        """四个 build_target_* 键都在 M7A_DAILY_PATCH_WHITELIST 中。"""

        for key in (
            "build_target_enable",
            "build_target_scheme",
            "build_target_ornament_weekly_count",
            "build_target_use_user_instance_when_only_erosion_and_ornament",
        ):
            with self.subTest(key=key):
                self.assertIn(key, m7a.M7A_DAILY_PATCH_WHITELIST)

    def test_build_target_keys_not_in_deep_merge_keys(self) -> None:
        """build_target_* 不在 deep_merge_keys 中，保证整体替换语义。"""

        for key in (
            "build_target_enable",
            "build_target_scheme",
            "build_target_ornament_weekly_count",
            "build_target_use_user_instance_when_only_erosion_and_ornament",
        ):
            with self.subTest(key=key):
                self.assertNotIn(key, m7a.M7A_DAILY_DEEP_MERGE_KEYS)

    def test_non_whitelisted_user_keys_preserved(self) -> None:
        """白名单外用户配置（如自定义 instance_names 子键）保留。"""

        current = {
            "instance_names": {
                "拟造花萼（金）": "UserCustomStage",
                "侵蚀隧洞": "UserRelicStage",
            },
            "user_extra_setting": 42,
        }
        patch = {
            "instance_names": {"拟造花萼（金）": "MAS Stage"},
            "build_target_enable": True,
        }
        merged = m7a.merge_whitelist(current, patch)
        # instance_names 是 deep_merge_key，子键合并：MAS 覆盖拟造花萼，但用户侵蚀隧洞保留
        self.assertEqual(merged["instance_names"]["拟造花萼（金）"], "MAS Stage")
        self.assertEqual(merged["instance_names"]["侵蚀隧洞"], "UserRelicStage")
        # 白名单外字段保留
        self.assertEqual(merged["user_extra_setting"], 42)
        # build_target 被接管
        self.assertTrue(merged["build_target_enable"])

    def test_cultivation_no_op_overwrites_stale_selected_instance(self) -> None:
        current = {
            "instance_type": "拟造花萼（金）",
            "instance_names": {
                "拟造花萼（金）": "Stale User Stage",
                m7a.M7A_NO_OP_INSTANCE_TYPE: "Stale Relic Stage",
            },
        }
        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_cultivation(enabled=True),
        )
        merged = m7a.merge_whitelist(current, patch)
        self.assertEqual(merged["instance_type"], m7a.M7A_NO_OP_INSTANCE_TYPE)
        self.assertEqual(
            merged["instance_names"][m7a.M7A_NO_OP_INSTANCE_TYPE],
            m7a.M7A_NO_OP_INSTANCE_NAME,
        )


# ---------------------------------------------------------------------------
# write_m7a_patch: 原子写入与 fail-closed
# ---------------------------------------------------------------------------


class WriteM7aPatchAtomicityTests(unittest.TestCase):
    """write_m7a_patch 的 .tmp + replace 原子写入语义。"""

    def _make_control(self) -> HSRM7AControl:
        script_config = _ScriptConfig({})
        logs: list[str] = []
        return HSRM7AControl(
            script_config=script_config,
            account_switcher=None,  # write_m7a_patch 不使用 account_switcher
            append_log=logs.append,
        )

    def test_writes_full_patch_to_config_yaml(self) -> None:
        control = self._make_control()
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text(
                yaml.safe_dump(
                    {"existing_key": "kept", "build_target_enable": False},
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )

            control.write_m7a_patch(
                config_path,
                {
                    "build_target_enable": True,
                    "build_target_scheme": "drop",
                    "build_target_ornament_weekly_count": 3,
                },
            )

            written = yaml.safe_load(config_path.read_text(encoding="utf-8-sig"))
            # 白名单内字段被覆盖
            self.assertTrue(written["build_target_enable"])
            self.assertEqual(written["build_target_scheme"], "drop")
            self.assertEqual(written["build_target_ornament_weekly_count"], 3)
            # 白名单外字段保留
            self.assertEqual(written["existing_key"], "kept")

    def test_top_level_non_dict_raises_and_file_unchanged(self) -> None:
        """上游 config.yaml 顶层非对象时 raise ValueError，且原文件不被破坏。"""

        control = self._make_control()
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            original_content = "- not_a_dict\n- also_not_a_dict\n"
            config_path.write_text(original_content, encoding="utf-8")

            with self.assertRaises(ValueError):
                control.write_m7a_patch(config_path, {"build_target_enable": True})

            # 文件未被改动
            self.assertEqual(
                config_path.read_text(encoding="utf-8-sig"), original_content
            )

    def test_yaml_dump_failure_does_not_corrupt_config(self) -> None:
        """yaml.safe_dump 抛异常时 config.yaml 不被破坏（.tmp + replace）。"""

        control = self._make_control()
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            original_content = yaml.safe_dump(
                {"existing_key": "kept"}, allow_unicode=True
            )
            config_path.write_text(original_content, encoding="utf-8")

            with patch("yaml.safe_dump", side_effect=RuntimeError("dump failed")):
                with self.assertRaises(RuntimeError):
                    control.write_m7a_patch(
                        config_path, {"build_target_enable": True}
                    )

            # 原文件未被破坏
            self.assertEqual(
                config_path.read_text(encoding="utf-8-sig"), original_content
            )
            # .tmp 残留文件不应存在（write_m7a_patch 写到一半失败，但 replace 未执行）
            # 注：write_m7a_patch 会先 write_text 到 .tmp 再 replace，失败时 .tmp 可能残留
            # 但 config.yaml 本身未被替换，这是原子性的核心保证

    def test_no_tmp_file_left_after_success(self) -> None:
        """成功写入后 .tmp 文件不应残留（已被 replace 替换）。"""

        control = self._make_control()
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text("existing_key: kept\n", encoding="utf-8")

            control.write_m7a_patch(config_path, {"build_target_enable": True})

            tmp_path = config_path.with_name(f"{config_path.name}.tmp")
            self.assertFalse(tmp_path.exists())


# ---------------------------------------------------------------------------
# 非 Daily 模块不被污染
# ---------------------------------------------------------------------------


class NonDailyModuleIsolationTests(unittest.TestCase):
    """ReceiveRewards/DivergentUniverse/CurrencyWars 不写入 build_target 键。"""

    def test_receive_rewards_patch_has_no_build_target_scheme(self) -> None:
        patch = m7a.build_receive_rewards_patch()
        # receive_rewards 仍显式关闭 build_target_enable（现有行为）
        self.assertFalse(patch["build_target_enable"])
        # 但不写入其他三个 build_target 键
        self.assertNotIn("build_target_scheme", patch)
        self.assertNotIn("build_target_ornament_weekly_count", patch)
        self.assertNotIn(
            "build_target_use_user_instance_when_only_erosion_and_ornament", patch
        )

    def test_divergent_universe_patch_has_no_build_target_keys(self) -> None:
        script_config = _ScriptConfig({"M7A": {"LowPerformanceMode": False}})
        patch = m7a.build_divergent_universe_patch(
            script_config, _EmptyStageUserConfig()
        )
        self.assertNotIn("build_target_enable", patch)
        self.assertNotIn("build_target_scheme", patch)
        self.assertNotIn("build_target_ornament_weekly_count", patch)
        self.assertNotIn(
            "build_target_use_user_instance_when_only_erosion_and_ornament", patch
        )

    def test_currency_wars_patch_has_no_build_target_keys(self) -> None:
        patch = m7a.build_currency_wars_patch(_EmptyStageUserConfig())
        self.assertNotIn("build_target_enable", patch)
        self.assertNotIn("build_target_scheme", patch)
        self.assertNotIn("build_target_ornament_weekly_count", patch)
        self.assertNotIn(
            "build_target_use_user_instance_when_only_erosion_and_ornament", patch
        )


class ManagedTaskDetailPatchTests(unittest.TestCase):
    """M7A 托管模块使用脚本级详细配置。"""

    def test_receive_rewards_uses_individual_switches(self) -> None:
        script_config = _ScriptConfig(
            {
                "M7AReceiveRewards": {
                    "RunDailyTraining": False,
                    "DailyCheckIn": False,
                    "Dispatch": True,
                    "Mail": False,
                    "Support": False,
                    "DailyTrainingReward": False,
                    "NamelessHonor": False,
                    "RedeemCode": False,
                    "Achievement": True,
                    "Messages": False,
                }
            }
        )
        patch = m7a.build_receive_rewards_patch(script_config=script_config)

        self.assertFalse(patch["daily_enable"])
        self.assertFalse(patch["activity_enable"])
        self.assertTrue(patch["reward_enable"])
        self.assertTrue(patch["reward_dispatch_enable"])
        self.assertFalse(patch["reward_mail_enable"])
        self.assertFalse(patch["reward_redemption_code_enable"])
        self.assertTrue(patch["reward_achievement_enable"])

    def test_receive_rewards_can_skip_only_redeem_codes(self) -> None:
        patch = m7a.build_receive_rewards_patch(redeem_codes_enabled=False)

        self.assertFalse(patch["reward_redemption_code_enable"])
        self.assertTrue(patch["reward_dispatch_enable"])
        self.assertTrue(patch["reward_mail_enable"])
        self.assertTrue(patch["reward_enable"])

    def test_divergent_universe_uses_detail_options(self) -> None:
        script_config = _ScriptConfig(
            {
                "M7A": {"LowPerformanceMode": True},
                "M7ADivergentUniverse": {
                    "Mode": "normal",
                    "Level": 6,
                    "BonusEnabled": False,
                },
            }
        )
        patch = m7a.build_divergent_universe_patch(
            script_config,
            _EmptyStageUserConfig(),
            ornament_stage_name="饰品副本",
        )

        self.assertEqual(patch["weekly_divergent_type"], "normal")
        self.assertEqual(patch["weekly_divergent_level"], 6)
        self.assertFalse(patch["weekly_divergent_bonus_enable"])
        self.assertTrue(patch["weekly_divergent_stable_mode"])
        self.assertNotIn("instance_names", patch)

    def test_currency_wars_uses_detail_options(self) -> None:
        script_config = _ScriptConfig(
            {
                "M7ACurrencyWars": {
                    "Mode": "overclock",
                    "RankDifficulty": "highest",
                    "Strategy": "seele",
                    "RestartOnSpecialTags": False,
                    "FastMode": True,
                    "BonusEnabled": False,
                }
            }
        )
        patch = m7a.build_currency_wars_patch(
            _ScriptConfig({"Info": {"Name": "test"}}),
            ornament_stage_name="饰品副本",
            script_config=script_config,
        )

        self.assertEqual(patch["currencywars_type"], "overclock")
        self.assertEqual(patch["currencywars_rank_difficulty"], "highest")
        self.assertEqual(patch["currencywars_strategy"], "seele")
        self.assertFalse(patch["currencywars_strategy_restart_on_special_tags"])
        self.assertTrue(patch["currencywars_fast_mode"])
        self.assertFalse(patch["currencywars_bonus_enable"])
        self.assertNotIn("instance_names", patch)


# ---------------------------------------------------------------------------
# create_module_item: Daily 分支跳过逻辑
# ---------------------------------------------------------------------------


def _make_control(script_config: _ScriptConfig) -> tuple[HSRM7AControl, list[str]]:
    """构造 HSRM7AControl 替身，返回 (control, log_lines)。"""

    logs: list[str] = []
    control = HSRM7AControl(
        script_config=script_config,
        account_switcher=None,  # create_module_item Daily 分支不使用 account_switcher
        append_log=logs.append,
    )
    return control, logs


class CreateModuleItemDailyBranchTests(unittest.TestCase):
    """create_module_item Daily 分支在培养目标开关下的跳过逻辑。"""

    def test_cultivation_on_empty_stage_eow_off_does_not_return_none(self) -> None:
        """Enabled=true + main_stage=None + eow=false：不返回 None。"""

        script_config = _ScriptConfig(
            {
                "CultivationTarget": {"Enabled": True},
                "M7A": {"Path": "/fake/m7a"},
            }
        )
        control, logs = _make_control(script_config)
        module = get_module("Daily")

        item = control.create_module_item(
            user_cfg=_EmptyStageUserConfig(),
            user_name="test-user",
            module=module,
            timeout_seconds=600,
            m7a_path="/fake/m7a",
            m7a_runner=None,  # Daily 分支不立即使用 runner
            daily_eow_enabled=False,
        )

        self.assertIsNotNone(item)
        self.assertIsInstance(item, HSRNativeRunPlan)
        self.assertTrue(
            any("培养目标已启用" in line for line in logs),
            f"expected cultivation log, got: {logs}",
        )

    def test_cultivation_off_empty_stage_eow_off_returns_none(self) -> None:
        """Enabled=false + main_stage=None + eow=false：返回 None（现有行为）。"""

        script_config = _ScriptConfig(
            {
                "CultivationTarget": {"Enabled": False},
                "M7A": {"Path": "/fake/m7a"},
            }
        )
        control, logs = _make_control(script_config)
        module = get_module("Daily")

        item = control.create_module_item(
            user_cfg=_EmptyStageUserConfig(),
            user_name="test-user",
            module=module,
            timeout_seconds=600,
            m7a_path="/fake/m7a",
            m7a_runner=None,
            daily_eow_enabled=False,
        )

        self.assertIsNone(item)
        self.assertTrue(
            any("无可执行副本" in line for line in logs),
            f"expected skip log, got: {logs}",
        )

    def test_cultivation_absent_empty_stage_eow_off_returns_none(self) -> None:
        """script_config 完全没有 CultivationTarget 段：等同 Enabled=false。"""

        script_config = _ScriptConfig({"M7A": {"Path": "/fake/m7a"}})
        control, _ = _make_control(script_config)
        module = get_module("Daily")

        item = control.create_module_item(
            user_cfg=_EmptyStageUserConfig(),
            user_name="test-user",
            module=module,
            timeout_seconds=600,
            m7a_path="/fake/m7a",
            m7a_runner=None,
            daily_eow_enabled=False,
        )

        self.assertIsNone(item)

    def test_cultivation_off_with_stage_does_not_skip(self) -> None:
        """Enabled=false + 有配置副本：不跳过。"""

        script_config = _ScriptConfig(
            {
                "CultivationTarget": {"Enabled": False},
                "M7A": {"Path": "/fake/m7a"},
            }
        )
        control, _ = _make_control(script_config)
        module = get_module("Daily")

        item = control.create_module_item(
            user_cfg=_ConfiguredStageUserConfig(),
            user_name="test-user",
            module=module,
            timeout_seconds=600,
            m7a_path="/fake/m7a",
            m7a_runner=None,
            daily_eow_enabled=False,
        )

        self.assertIsNotNone(item)

    def test_cultivation_on_with_stage_still_uses_build_target(self) -> None:
        """Enabled=true + 有配置副本：仍创建执行项（main_stage 作为回退副本）。"""

        script_config = _ScriptConfig(
            {
                "CultivationTarget": {"Enabled": True},
                "M7A": {"Path": "/fake/m7a"},
            }
        )
        control, _ = _make_control(script_config)
        module = get_module("Daily")

        item = control.create_module_item(
            user_cfg=_ConfiguredStageUserConfig(),
            user_name="test-user",
            module=module,
            timeout_seconds=600,
            m7a_path="/fake/m7a",
            m7a_runner=None,
            daily_eow_enabled=False,
        )

        self.assertIsNotNone(item)


class CreateModuleItemNonDailyBranchTests(unittest.TestCase):
    """非 Daily 模块保持 patch 隔离并正确传递脚本级超时。"""

    def test_all_non_daily_plans_forward_timeout_to_runner(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m7a_non_daily_plan_") as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text("{}\n", encoding="utf-8")

            for module_key in (
                "ReceiveRewards",
                "DivergentUniverse",
                "CurrencyWars",
            ):
                with self.subTest(module=module_key):
                    control, _ = _make_control(
                        _ScriptConfig({"M7A": {"LowPerformanceMode": False}})
                    )
                    observed_timeouts: list[int | None] = []

                    async def run_m7a_command(
                        m7a_runner,
                        user_name,
                        module_name,
                        command,
                        timeout_seconds=None,
                    ):
                        del m7a_runner, user_name, module_name, command
                        observed_timeouts.append(timeout_seconds)
                        return types.SimpleNamespace(
                            success=True,
                            output="",
                            error="",
                            returncode=0,
                        )

                    control.run_m7a_command = run_m7a_command
                    plan = control.create_module_item(
                        user_cfg=_EmptyStageUserConfig(),
                        user_name="test-user",
                        module=get_module(module_key),
                        timeout_seconds=321,
                        m7a_path=temp_dir,
                        m7a_runner=object(),
                        daily_eow_enabled=False,
                    )

                    self.assertIsNotNone(plan)
                    result = asyncio.run(plan.run())
                    self.assertTrue(result.success)
                    self.assertEqual(observed_timeouts, [321])

    def test_all_non_daily_patch_builders_have_no_build_target_scheme(self) -> None:
        for patch in (
            m7a.build_receive_rewards_patch(),
            m7a.build_divergent_universe_patch(
                _ScriptConfig({"M7A": {"LowPerformanceMode": False}}),
                _EmptyStageUserConfig(),
            ),
            m7a.build_currency_wars_patch(_EmptyStageUserConfig()),
        ):
            with self.subTest(patch_keys=sorted(patch.keys())):
                self.assertNotIn("build_target_scheme", patch)
                self.assertNotIn("build_target_ornament_weekly_count", patch)
                self.assertNotIn(
                    "build_target_use_user_instance_when_only_erosion_and_ornament",
                    patch,
                )


# ---------------------------------------------------------------------------
# _read_cultivation_target: script_config 提取
# ---------------------------------------------------------------------------


class ReadCultivationTargetTests(unittest.TestCase):
    """_read_cultivation_target 从 script_config 提取 CultivationTarget 字典。"""

    def test_returns_none_when_section_missing(self) -> None:
        script_config = _ScriptConfig({"M7A": {"Path": "/fake"}})
        self.assertIsNone(_read_cultivation_target(script_config))

    def test_returns_dict_when_enabled_true(self) -> None:
        script_config = _ScriptConfig(
            {
                "CultivationTarget": {
                    "Enabled": True,
                    "M7ARecognitionScheme": "drop",
                    "M7AOrnamentWeeklyCount": 4,
                    "M7AUseUserStageWhenOnlyRelics": True,
                }
            }
        )
        result = _read_cultivation_target(script_config)
        self.assertIsNotNone(result)
        self.assertTrue(result["Enabled"])
        self.assertEqual(result["M7ARecognitionScheme"], "drop")
        self.assertEqual(result["M7AOrnamentWeeklyCount"], 4)
        self.assertTrue(result["M7AUseUserStageWhenOnlyRelics"])

    def test_returns_dict_when_enabled_false(self) -> None:
        script_config = _ScriptConfig(
            {"CultivationTarget": {"Enabled": False}}
        )
        result = _read_cultivation_target(script_config)
        self.assertIsNotNone(result)
        self.assertFalse(result["Enabled"])

    def test_preserves_none_for_missing_fields(self) -> None:
        """缺失字段保留为 None（由 build_m7a_daily_patch fail-closed）。"""

        script_config = _ScriptConfig(
            {"CultivationTarget": {"Enabled": True}}
        )
        result = _read_cultivation_target(script_config)
        self.assertIsNotNone(result)
        self.assertTrue(result["Enabled"])
        self.assertIsNone(result["M7ARecognitionScheme"])
        self.assertIsNone(result["M7AOrnamentWeeklyCount"])
        self.assertIsNone(result["M7AUseUserStageWhenOnlyRelics"])

    def test_end_to_end_with_build_m7a_daily_patch(self) -> None:
        """_read_cultivation_target 输出可直接喂给 build_m7a_daily_patch。"""

        script_config = _ScriptConfig(
            {
                "CultivationTarget": {
                    "Enabled": True,
                    "M7ARecognitionScheme": "drop",
                    "M7AOrnamentWeeklyCount": 2,
                    "M7AUseUserStageWhenOnlyRelics": True,
                }
            }
        )
        patch = m7a.build_m7a_daily_patch(
            _EmptyStageUserConfig(),
            daily_eow_enabled=False,
            cultivation_target=_read_cultivation_target(script_config),
        )
        self.assertTrue(patch["build_target_enable"])
        self.assertEqual(patch["build_target_scheme"], "drop")
        self.assertEqual(patch["build_target_ornament_weekly_count"], 2)
        self.assertTrue(patch["build_target_use_user_instance_when_only_erosion_and_ornament"])

    def test_end_to_end_missing_ornament_count_raises(self) -> None:
        """用户开启 Enabled=True 但未配置 ornament_count：fail-closed raise。"""

        script_config = _ScriptConfig(
            {"CultivationTarget": {"Enabled": True}}
        )
        with self.assertRaises(ValueError):
            m7a.build_m7a_daily_patch(
                _EmptyStageUserConfig(),
                daily_eow_enabled=False,
                cultivation_target=_read_cultivation_target(script_config),
            )


if __name__ == "__main__":
    unittest.main()
