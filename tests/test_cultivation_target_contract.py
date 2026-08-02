from __future__ import annotations

import sys
import types
import unittest
from datetime import timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# ---------------------------------------------------------------------------
# Mock the AUTO-MAS host ``app`` package so that schema.py and autoproxy.py
# can be imported without the full host runtime (loguru, ImageUtils, …).
# The mock PluginField mirrors the real host: plugin-specific ``min``/``max``
# are UI metadata only. Runtime validation must come from the field annotation.
# ---------------------------------------------------------------------------

from pydantic import Field as _PydField
from pydantic_core import PydanticUndefined


def _install_app_mocks() -> None:
    if "app" in sys.modules and getattr(sys.modules["app"], "__hsr_test_mock__", False):
        return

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

    class _ProcessInfo:  # minimal stub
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
    sys.modules["app.utils"] = _utils

    # -- app.plugins.fields -------------------------------------------------
    _fields = types.ModuleType("app.plugins.fields")

    class _PluginFieldFactory:
        """Mock PluginField that wraps pydantic.Field like the real host."""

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

            # Remaining plugin-specific kwargs go into json_schema_extra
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


_install_app_mocks()

# ---------------------------------------------------------------------------
# Now safe to import the modules under test.
# ---------------------------------------------------------------------------
from pydantic import ValidationError

from automas_script_hsr.schema import (
    HSRConfig,
    HSRCultivationTargetConfig,
    HSRUserConfig,
)
from automas_script_hsr.runtime.autoproxy import HSRAutoProxyTask
from automas_script_hsr.runtime.tasks import get_assigned_script, get_module


class _FakeConfig:
    """支持 .get(section, key) 的轻量配置替身。"""

    def __init__(self, data: dict[str, dict[str, Any]] | None = None) -> None:
        self._data = data or {}

    def get(self, section: str, key: str) -> Any:
        return self._data.get(section, {}).get(key)


class _StubAutoProxy:
    """暴露 _resolve_daily_runnable_parts 所需 self 表面的最小替身。"""

    def __init__(self, script_config: _FakeConfig) -> None:
        self.script_config = script_config
        self.log_lines: list[str] = []
        self.recorded_module_results: list[dict[str, Any]] = []
        self.queued_writebacks: list[dict[str, Any]] = []

    def _append_log(self, message: str) -> None:
        self.log_lines.append(message)

    def _record_module_result(
        self,
        *,
        user_id: str,
        user_name: str,
        module_key: str,
        module_name: str,
        script: str,
        status: str,
        reason: str = "",
    ) -> None:
        self.recorded_module_results.append(
            {
                "user_id": user_id,
                "user_name": user_name,
                "module_key": module_key,
                "module_name": module_name,
                "script": script,
                "status": status,
                "reason": reason,
            }
        )

    @staticmethod
    def _period_markers() -> tuple[str, str]:
        return "2026-07-23", "2026-W30"

    def _queue_data_writeback(self, **kwargs: Any) -> None:
        self.queued_writebacks.append(kwargs)


class CultivationTargetDefaultsTests(unittest.TestCase):
    """HSRCultivationTargetConfig 默认值与边界校验。"""

    def test_default_values(self) -> None:
        cfg = HSRCultivationTargetConfig()
        self.assertFalse(cfg.Enabled)
        self.assertEqual(cfg.M7ARecognitionScheme, "instance")
        self.assertEqual(cfg.M7AOrnamentWeeklyCount, 1)
        self.assertFalse(cfg.M7AUseUserStageWhenOnlyRelics)

    def test_hsr_config_default_includes_cultivation_target(self) -> None:
        cfg = HSRConfig()
        self.assertIsInstance(cfg.CultivationTarget, HSRCultivationTargetConfig)
        self.assertFalse(cfg.CultivationTarget.Enabled)
        self.assertTrue(cfg.Game.RedeemCodesOnlyWhenChanged)

    def test_user_redeem_fingerprints_start_empty(self) -> None:
        cfg = HSRUserConfig()
        self.assertEqual(cfg.Data.SRARedeemCodeFingerprint, "")
        self.assertEqual(cfg.Data.M7ARedeemCodeFingerprint, "")

    def test_extra_forbid_still_enforced(self) -> None:
        with self.assertRaises(ValidationError):
            HSRCultivationTargetConfig(Enabled=True, UnknownField="x")  # type: ignore[call-arg]

    def test_hsr_config_extra_forbid_still_enforced(self) -> None:
        with self.assertRaises(ValidationError):
            HSRConfig(NotAField=1)  # type: ignore[call-arg]


class CultivationTargetBackwardCompatTests(unittest.TestCase):
    """旧配置（无 CultivationTarget 字段）加载后向后兼容。"""

    def test_old_config_without_cultivation_target_loads_with_defaults(
        self,
    ) -> None:
        cfg = HSRConfig(
            Info={},
            SRA={},
            M7A={},
            Game={},
            Run={},
            TaskMapping={},
        )
        self.assertFalse(cfg.CultivationTarget.Enabled)
        self.assertEqual(cfg.CultivationTarget.M7ARecognitionScheme, "instance")
        self.assertEqual(cfg.CultivationTarget.M7AOrnamentWeeklyCount, 1)
        self.assertFalse(cfg.CultivationTarget.M7AUseUserStageWhenOnlyRelics)

    def test_empty_config_loads_with_defaults(self) -> None:
        cfg = HSRConfig()
        self.assertFalse(cfg.CultivationTarget.Enabled)


class ManagedTaskDetailConfigTests(unittest.TestCase):
    """旧配置自动补齐任务详细配置，且默认行为与 0.1.7 一致。"""

    def test_old_config_loads_all_engine_task_defaults(self) -> None:
        cfg = HSRConfig(
            Info={},
            SRA={},
            M7A={},
            Game={},
            Run={},
            TaskMapping={},
        )

        self.assertTrue(cfg.SRAReceiveRewards.TrailblazerProfile)
        self.assertTrue(cfg.SRAReceiveRewards.RedeemCode)
        self.assertEqual(cfg.SRADivergentUniverse.RunTimes, 20)
        self.assertTrue(cfg.SRADivergentUniverse.PointRewards)
        self.assertEqual(cfg.SRACurrencyWars.Mode, "normal")
        self.assertEqual(cfg.SRACurrencyWars.Difficulty, "lowest")
        self.assertEqual(cfg.SRACurrencyWars.RunTimes, 1)

        self.assertTrue(cfg.M7AReceiveRewards.RunDailyTraining)
        self.assertTrue(cfg.M7AReceiveRewards.Dispatch)
        self.assertFalse(cfg.M7AReceiveRewards.Achievement)
        self.assertEqual(cfg.M7ADivergentUniverse.Mode, "cycle")
        self.assertEqual(cfg.M7ADivergentUniverse.Level, 5)
        self.assertTrue(cfg.M7ADivergentUniverse.BonusEnabled)
        self.assertEqual(cfg.M7ACurrencyWars.Strategy, "aglaea")
        self.assertTrue(cfg.M7ACurrencyWars.RestartOnSpecialTags)
        self.assertFalse(cfg.M7ACurrencyWars.FastMode)

    def test_task_detail_numeric_bounds_are_enforced(self) -> None:
        with self.assertRaises(ValidationError):
            HSRConfig(SRADivergentUniverse={"RunTimes": 0})
        with self.assertRaises(ValidationError):
            HSRConfig(M7ADivergentUniverse={"Level": 7})
        with self.assertRaises(ValidationError):
            HSRConfig(SRACurrencyWars={"RunTimes": 1000})


class CultivationTargetValidationTests(unittest.TestCase):
    """HSRCultivationTargetConfig 非法值被拒绝。"""

    def test_ornament_weekly_count_below_min_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            HSRCultivationTargetConfig(M7AOrnamentWeeklyCount=-1)

    def test_ornament_weekly_count_above_max_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            HSRCultivationTargetConfig(M7AOrnamentWeeklyCount=8)

    def test_ornament_weekly_count_boundary_values_accepted(self) -> None:
        self.assertEqual(
            HSRCultivationTargetConfig(M7AOrnamentWeeklyCount=0).M7AOrnamentWeeklyCount, 0
        )
        self.assertEqual(
            HSRCultivationTargetConfig(M7AOrnamentWeeklyCount=7).M7AOrnamentWeeklyCount, 7
        )

    def test_ornament_weekly_count_schema_preserves_runtime_and_ui_bounds(self) -> None:
        schema = HSRCultivationTargetConfig.model_json_schema()
        field_schema = schema["properties"]["M7AOrnamentWeeklyCount"]
        self.assertEqual(field_schema["minimum"], 0)
        self.assertEqual(field_schema["maximum"], 7)
        self.assertEqual(field_schema["min"], 0)
        self.assertEqual(field_schema["max"], 7)

    def test_invalid_recognition_scheme_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            HSRCultivationTargetConfig(M7ARecognitionScheme="invalid")  # type: ignore[arg-type]

    def test_valid_recognition_schemes_accepted(self) -> None:
        self.assertEqual(
            HSRCultivationTargetConfig(M7ARecognitionScheme="instance").M7ARecognitionScheme,
            "instance",
        )
        self.assertEqual(
            HSRCultivationTargetConfig(M7ARecognitionScheme="drop").M7ARecognitionScheme,
            "drop",
        )


class _EmptyStageUserConfig(_FakeConfig):
    """没有配置任何原生副本的用户配置替身。"""

    def __init__(self) -> None:
        super().__init__(
            {
                "Stage": {
                    "Channel": "CalyxGolden",
                    "ScriptStage": {},
                    "ScriptEchoOfWar": {},
                }
            }
        )


class RedeemCodePolicyTests(unittest.TestCase):
    class _Provider:
        def __init__(self, fingerprint: str) -> None:
            self.fingerprint = fingerprint

        def redeem_code_fingerprint(self, *, script_config: Any) -> str:
            _ = script_config
            return self.fingerprint

    @staticmethod
    def _stub(
        *,
        fingerprint: str,
        only_when_changed: bool = True,
    ) -> _StubAutoProxy:
        stub = _StubAutoProxy(
            _FakeConfig(
                {
                    "Game": {
                        "RedeemCodesOnlyWhenChanged": only_when_changed,
                    }
                }
            )
        )
        provider = RedeemCodePolicyTests._Provider(fingerprint)
        stub.runtime = SimpleNamespace(
            registry=SimpleNamespace(
                get_group=lambda _engine: SimpleNamespace(task_catalog=provider)
            )
        )
        return stub

    def test_new_user_runs_then_unchanged_user_skips(self) -> None:
        fingerprint = "a" * 64
        stub = self._stub(fingerprint=fingerprint)

        enabled, current = HSRAutoProxyTask._resolve_redeem_code_policy(
            stub,
            engine="SRA",
            user_cfg=_FakeConfig({"Data": {}}),
            user_name="new-user",
        )
        self.assertTrue(enabled)
        self.assertEqual(current, fingerprint)

        enabled, current = HSRAutoProxyTask._resolve_redeem_code_policy(
            stub,
            engine="SRA",
            user_cfg=_FakeConfig(
                {"Data": {"SRARedeemCodeFingerprint": fingerprint}}
            ),
            user_name="existing-user",
        )
        self.assertFalse(enabled)
        self.assertEqual(current, fingerprint)

    def test_success_callback_writes_engine_specific_fingerprint(self) -> None:
        fingerprint = "b" * 64
        stub = self._stub(fingerprint=fingerprint)
        callback = HSRAutoProxyTask._build_module_success_callback(
            stub,
            module_key="ReceiveRewards",
            module_name="日常与奖励",
            engine="M7A",
            user_id="uid-1",
            user_name="user-1",
            daily_eow_enabled=False,
            redeem_codes_enabled=True,
            redeem_code_fingerprint=fingerprint,
        )

        self.assertIsNotNone(callback)
        assert callback is not None
        callback(SimpleNamespace())
        self.assertEqual(
            stub.queued_writebacks[0]["fields"],
            [("Data", "M7ARedeemCodeFingerprint", fingerprint)],
        )

    def test_disabled_policy_always_runs_without_writeback_fingerprint(self) -> None:
        stub = self._stub(fingerprint="c" * 64, only_when_changed=False)
        enabled, current = HSRAutoProxyTask._resolve_redeem_code_policy(
            stub,
            engine="M7A",
            user_cfg=_FakeConfig(
                {"Data": {"M7ARedeemCodeFingerprint": "c" * 64}}
            ),
            user_name="user-1",
        )
        self.assertTrue(enabled)
        self.assertIsNone(current)

    def test_user_switch_off_wins_over_always_run_policy(self) -> None:
        stub = self._stub(fingerprint="d" * 64, only_when_changed=False)
        enabled, current = HSRAutoProxyTask._resolve_redeem_code_policy(
            stub,
            engine="SRA",
            user_cfg=_FakeConfig(
                {
                    "Managed": {
                        "Options": {
                            "SRA": {
                                "ReceiveRewards": {"rewards.6": False}
                            }
                        }
                    },
                    "Data": {},
                }
            ),
            user_name="user-1",
        )
        self.assertFalse(enabled)
        self.assertIsNone(current)
        self.assertIn("已关闭 SRA 兑换码奖励", stub.log_lines[-1])


class ResolveDailyRunnablePartsTests(unittest.TestCase):
    """_resolve_daily_runnable_parts 在培养目标模式下的编排语义。"""

    @staticmethod
    def _call_resolve(
        script_config: _FakeConfig,
        assigned_script: str,
        user_cfg: _FakeConfig | None = None,
        daily_eow_enabled: bool = False,
    ) -> tuple[bool, bool, _StubAutoProxy]:
        stub = _StubAutoProxy(script_config)
        main_configured, effective_eow = HSRAutoProxyTask._resolve_daily_runnable_parts(
            stub,
            assigned_script=assigned_script,
            user_cfg=user_cfg or _EmptyStageUserConfig(),
            user_name="test-user",
            uid="uid-1",
            daily_eow_enabled=daily_eow_enabled,
        )
        return main_configured, effective_eow, stub

    def test_cultivation_enabled_does_not_skip_daily_when_main_not_configured_sra(
        self,
    ) -> None:
        """SRA 引擎下培养目标启用时不因 main_configured=False 跳过 Daily。"""

        script_config = _FakeConfig({"CultivationTarget": {"Enabled": True}})
        main_configured, effective_eow, _ = self._call_resolve(
            script_config, assigned_script="SRA"
        )
        self.assertTrue(main_configured)
        self.assertFalse(effective_eow)

    def test_cultivation_enabled_does_not_skip_daily_when_main_not_configured_m7a(
        self,
    ) -> None:
        """M7A 引擎下培养目标启用时不因 main_configured=False 跳过 Daily。"""

        script_config = _FakeConfig({"CultivationTarget": {"Enabled": True}})
        main_configured, effective_eow, _ = self._call_resolve(
            script_config, assigned_script="M7A"
        )
        self.assertTrue(main_configured)
        self.assertFalse(effective_eow)

    def test_cultivation_disabled_skips_daily_when_main_not_configured_sra(
        self,
    ) -> None:
        """培养目标关闭时，main_configured=False 且无 EOW 仍跳过（与现有逻辑一致）。"""

        script_config = _FakeConfig({"CultivationTarget": {"Enabled": False}})
        main_configured, effective_eow, _ = self._call_resolve(
            script_config, assigned_script="SRA"
        )
        self.assertFalse(main_configured)
        self.assertFalse(effective_eow)

    def test_cultivation_disabled_skips_daily_when_main_not_configured_m7a(
        self,
    ) -> None:
        script_config = _FakeConfig({"CultivationTarget": {"Enabled": False}})
        main_configured, effective_eow, _ = self._call_resolve(
            script_config, assigned_script="M7A"
        )
        self.assertFalse(main_configured)
        self.assertFalse(effective_eow)

    def test_cultivation_absent_behaves_like_disabled(self) -> None:
        """script_config 完全没有 CultivationTarget 段时，等同 Enabled=False。"""

        script_config = _FakeConfig({})
        main_configured, effective_eow, _ = self._call_resolve(
            script_config, assigned_script="SRA"
        )
        self.assertFalse(main_configured)
        self.assertFalse(effective_eow)

    def test_sra_cultivation_delegates_eow_and_enables_log_monitoring(self) -> None:
        """SRA 培养目标接管 EOW；无手动关卡时仍监测真实完成日志。"""

        script_config = _FakeConfig({"CultivationTarget": {"Enabled": True}})
        main_configured, effective_eow, stub = self._call_resolve(
            script_config,
            assigned_script="SRA",
            daily_eow_enabled=True,
        )
        self.assertTrue(main_configured)
        self.assertTrue(effective_eow)
        eow_skips = [
            r
            for r in stub.recorded_module_results
            if r["module_key"] == "EchoOfWar" and r["status"] == "skipped"
        ]
        self.assertEqual(eow_skips, [])
        self.assertTrue(any("SRA 原生培养目标" in line for line in stub.log_lines))

    def test_sra_cultivation_before_mas_start_day_does_not_require_eow(self) -> None:
        """监测与要求分离：MAS 未到开始日时不制造“EOW 未完成”。"""

        script_config = _FakeConfig({"CultivationTarget": {"Enabled": True}})
        _, effective_eow, stub = self._call_resolve(
            script_config,
            assigned_script="SRA",
            daily_eow_enabled=False,
        )
        self.assertFalse(effective_eow)
        self.assertEqual(stub.recorded_module_results, [])
        self.assertTrue(any("SRA 原生培养目标" in line for line in stub.log_lines))

    def test_m7a_cultivation_keeps_mas_eow_ownership(self) -> None:
        script_config = _FakeConfig({"CultivationTarget": {"Enabled": True}})
        _, effective_eow, stub = self._call_resolve(
            script_config,
            assigned_script="M7A",
            daily_eow_enabled=True,
        )
        self.assertFalse(effective_eow)
        self.assertEqual(
            len(
                [
                    result
                    for result in stub.recorded_module_results
                    if result["module_key"] == "EchoOfWar"
                    and result["status"] == "skipped"
                ]
            ),
            1,
        )


class SraCultivationEowMonitoringTests(unittest.TestCase):
    """SRA 培养目标在 MAS 非 EOW 周期内只采集证据，不制造失败噪声。"""

    @staticmethod
    def _result(output: str) -> SimpleNamespace:
        return SimpleNamespace(
            success=True,
            output=output,
            error="",
            returncode=0,
        )

    def test_monitor_only_without_eow_evidence_is_neutral(self) -> None:
        stub = _StubAutoProxy(_FakeConfig({}))
        HSRAutoProxyTask._queue_eow_completion_if_confirmed(
            stub,
            "uid-1",
            "test-user",
            False,
            self._result("SRA Daily finished without EOW"),
            "SRA",
            monitor_eow_completion=True,
        )
        self.assertEqual(stub.recorded_module_results, [])
        self.assertEqual(stub.queued_writebacks, [])
        self.assertEqual(stub.log_lines, [])

    def test_monitor_only_with_eow_evidence_writes_completion(self) -> None:
        stub = _StubAutoProxy(_FakeConfig({}))
        HSRAutoProxyTask._queue_eow_completion_if_confirmed(
            stub,
            "uid-1",
            "test-user",
            False,
            self._result("本周「历战余响」剩余次数: 0/3"),
            "SRA",
            monitor_eow_completion=True,
        )
        self.assertEqual(
            [result["status"] for result in stub.recorded_module_results],
            ["completed"],
        )
        self.assertEqual(len(stub.queued_writebacks), 1)

    def test_required_eow_without_evidence_remains_incomplete(self) -> None:
        stub = _StubAutoProxy(_FakeConfig({}))
        HSRAutoProxyTask._queue_eow_completion_if_confirmed(
            stub,
            "uid-1",
            "test-user",
            True,
            self._result("SRA Daily finished without EOW"),
            "SRA",
        )
        self.assertEqual(
            [result["status"] for result in stub.recorded_module_results],
            ["incomplete"],
        )
        self.assertEqual(stub.queued_writebacks, [])


class TaskMappingDailySwitchTests(unittest.TestCase):
    """TaskMapping.Daily 切换 SRA↔M7A 时培养目标意图正确跟随当前引擎。"""

    def test_daily_assigned_to_sra_when_taskmapping_sra(self) -> None:
        daily_module = get_module("Daily")
        self.assertIsNotNone(daily_module)
        script_config = _FakeConfig(
            {
                "TaskMapping": {"Daily": "SRA"},
                "CultivationTarget": {"Enabled": True},
            }
        )
        assigned = get_assigned_script(
            daily_module,
            script_config,
            effective_engines=("SRA", "M7A"),
        )
        self.assertEqual(assigned, "SRA")

        stub = _StubAutoProxy(script_config)
        main_configured, _ = HSRAutoProxyTask._resolve_daily_runnable_parts(
            stub,
            assigned_script=assigned,
            user_cfg=_EmptyStageUserConfig(),
            user_name="test",
            uid="u",
            daily_eow_enabled=False,
        )
        self.assertTrue(main_configured)

    def test_daily_assigned_to_m7a_when_taskmapping_m7a(self) -> None:
        daily_module = get_module("Daily")
        self.assertIsNotNone(daily_module)
        script_config = _FakeConfig(
            {
                "TaskMapping": {"Daily": "M7A"},
                "CultivationTarget": {"Enabled": True},
            }
        )
        assigned = get_assigned_script(
            daily_module,
            script_config,
            effective_engines=("SRA", "M7A"),
        )
        self.assertEqual(assigned, "M7A")

        stub = _StubAutoProxy(script_config)
        main_configured, _ = HSRAutoProxyTask._resolve_daily_runnable_parts(
            stub,
            assigned_script=assigned,
            user_cfg=_EmptyStageUserConfig(),
            user_name="test",
            uid="u",
            daily_eow_enabled=False,
        )
        self.assertTrue(main_configured)

    def test_cultivation_disabled_under_both_engines(self) -> None:
        """培养目标关闭时，无论 Daily 映射到哪个引擎都保持 main_configured=False。"""

        daily_module = get_module("Daily")
        for engine in ("SRA", "M7A"):
            with self.subTest(engine=engine):
                script_config = _FakeConfig(
                    {
                        "TaskMapping": {"Daily": engine},
                        "CultivationTarget": {"Enabled": False},
                    }
                )
                assigned = get_assigned_script(
                    daily_module,
                    script_config,
                    effective_engines=("SRA", "M7A"),
                )
                self.assertEqual(assigned, engine)

                stub = _StubAutoProxy(script_config)
                main_configured, _ = HSRAutoProxyTask._resolve_daily_runnable_parts(
                    stub,
                    assigned_script=assigned,
                    user_cfg=_EmptyStageUserConfig(),
                    user_name="test",
                    uid="u",
                    daily_eow_enabled=False,
                )
                self.assertFalse(main_configured)


if __name__ == "__main__":
    unittest.main()
