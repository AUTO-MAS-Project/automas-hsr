from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import types
import unittest
from datetime import timezone, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

# ---------------------------------------------------------------------------
# Mock the AUTO-MAS host ``app`` package so that the SRA adapter and its
# import chain (automas_script_hsr.runtime.game, automas_script_hsr.schema)
# can be loaded without the full host runtime. The mock mirrors the one in
# test_cultivation_target_contract.py and additionally provides
# ``Config.config_path`` so that ``write_sra_temp_config`` can write to a
# real temp directory.
# ---------------------------------------------------------------------------

from pydantic import Field as _PydField
from pydantic_core import PydanticUndefined

_TEMP_DIR = tempfile.mkdtemp(prefix="sra_cultivation_test_")
_CONFIG_PATH = Path(_TEMP_DIR) / "config.json"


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
            config_path = _CONFIG_PATH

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

    # Always ensure Config.config_path is set (for write_sra_temp_config).
    from app.core import Config  # noqa: E402
    Config.config_path = _CONFIG_PATH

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
from automas_script_hsr.runtime.tasks import get_module
from automas_script_hsr.runtime.log_detect import has_failure_output

from automas_hsr_adapter_sra.runner import (
    SRACommandResult,
    build_sra_module_config,
    build_sra_start_game_config,
    run_sra_single_task,
)
from automas_hsr_adapter_sra.control import HSRSRAControl
from automas_script_hsr.runtime.game import resolve_sra_start_mode
from automas_script_hsr.contracts import HSRRunResult, HSRNativeRunPlan

# If runner was already imported by another test module using the incomplete
# mock logger (without debug()), re-create its module-level logger now that
# get_logger has been replaced to return a full logger.
_runner_mod = sys.modules.get("automas_hsr_adapter_sra.runner")
if _runner_mod is not None and not hasattr(_runner_mod.logger, "debug"):
    from app.utils import get_logger as _get_logger  # noqa: E402
    _runner_mod.logger = _get_logger("HSR SRA 运行器")
if _runner_mod is not None:
    # Unit tests must never inherit the developer machine's real SRA config.
    _runner_mod.get_sra_app_data_dir = lambda: Path(_TEMP_DIR) / "empty-sra-appdata"


# ---------------------------------------------------------------------------
# Fake configuration objects
# ---------------------------------------------------------------------------


class _ScriptConfig:
    """支持 .get(section, key) 的轻量配置替身。"""

    def __init__(self, data: dict[str, dict[str, Any]] | None = None) -> None:
        self._data = data or {}

    def get(self, section: str, key: str) -> Any:
        return self._data.get(section, {}).get(key)


def _sra_stage_payload(
    *,
    stage_id: str = "calyx_golden",
    level: int = 1,
    label: str = "Test Stage",
    category_label: str = "Test Category",
) -> dict[str, Any]:
    """构造一个 SRA 原生副本字段载荷（engine=SRA）。"""

    return {
        "engine": "SRA",
        "label": label,
        "categoryLabel": category_label,
        "sra": {"id": stage_id, "level": level},
    }


def _sra_eow_payload(
    *,
    stage_id: str = "echo_of_war",
    level: int = 1,
    label: str = "Test EOW",
    category_label: str = "EOW Category",
) -> dict[str, Any]:
    return _sra_stage_payload(
        stage_id=stage_id,
        level=level,
        label=label,
        category_label=category_label,
    )


class _ConfiguredStageUserConfig(_ScriptConfig):
    """已配置有效 SRA 原生主副本的用户配置替身。"""

    def __init__(self) -> None:
        super().__init__(
            {
                "Stage": {
                    "Channel": "CalyxGolden",
                    "ScriptStage": {
                        "stages": {
                            "CalyxGolden": _sra_stage_payload(),
                        }
                    },
                    "ScriptEchoOfWar": {},
                }
            }
        )


class _ConfiguredEowUserConfig(_ScriptConfig):
    """已配置有效 SRA 主副本和历战余响副本的用户配置替身。"""

    def __init__(self) -> None:
        super().__init__(
            {
                "Stage": {
                    "Channel": "CalyxGolden",
                    "ScriptStage": {
                        "stages": {
                            "CalyxGolden": _sra_stage_payload(),
                        }
                    },
                    "ScriptEchoOfWar": _sra_eow_payload(),
                }
            }
        )


class _EmptyStageUserConfig(_ScriptConfig):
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


class _RuntimeUserConfig(_ScriptConfig):
    """RuntimeConfigModel 语义的用户配置替身（用于 build_sra_start_game_config）。

    宿主 Config v2 authoritative 下 ScriptConfigStore.load_user_model 返回的是
    app.plugins.script_config_store.RuntimeConfigModel：只有 get(group, field)
    这一个公开读取面，且 read_user_data(if_decrypt=True) 已解密，拿到的是明文；
    任何未知属性都会经 __getattr__ 转发给 pydantic 模型并抛 AttributeError
    （例如已废弃的 ConfigBase 内部结构 _config_item_index）。
    """

    def __init__(self) -> None:
        super().__init__(
            {
                "Info": {"Name": "runtime-user"},
                "SRA": {"Id": "plain_id_SECRET_123", "Password": "plain_pw_SECRET_456"},
            }
        )

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"'HSRUserConfig' object has no attribute {name!r}")


# ---------------------------------------------------------------------------
# build_sra_module_config tests
# ---------------------------------------------------------------------------


class BuildModuleConfigCultivationOnTests(unittest.TestCase):
    """培养目标开关开启时的 build_sra_module_config 行为。"""

    def test_cultivation_on_sets_use_build_target_true_and_empty_tasklist(self) -> None:
        script_config = _ScriptConfig({"CultivationTarget": {"Enabled": True}})
        module = get_module("Daily")
        cfg = build_sra_module_config(module, script_config, _EmptyStageUserConfig())

        tp = cfg["trailblazePower"]
        self.assertTrue(tp["enabled"])
        self.assertTrue(tp["useBuildTarget"])
        self.assertEqual(tp["tasklist"], [])
        self.assertFalse(tp["replenish.enabled"])

    def test_cultivation_on_does_not_inject_manual_stage_even_when_configured(
        self,
    ) -> None:
        """即使用户配置了 ScriptStage，培养目标模式仍清空 tasklist。"""

        script_config = _ScriptConfig({"CultivationTarget": {"Enabled": True}})
        module = get_module("Daily")
        cfg = build_sra_module_config(
            module, script_config, _ConfiguredStageUserConfig()
        )

        tp = cfg["trailblazePower"]
        self.assertTrue(tp["useBuildTarget"])
        self.assertEqual(tp["tasklist"], [])

    def test_cultivation_on_with_eow_enabled_keeps_empty_tasklist(self) -> None:
        """培养目标开启 + EOW 启用：tasklist 仍为空，不注入手动 EOW 项。"""

        script_config = _ScriptConfig({"CultivationTarget": {"Enabled": True}})
        module = get_module("Daily")
        cfg = build_sra_module_config(
            module,
            script_config,
            _ConfiguredEowUserConfig(),
            daily_eow_enabled=True,
        )

        tp = cfg["trailblazePower"]
        self.assertTrue(tp["useBuildTarget"])
        self.assertEqual(tp["tasklist"], [])
        self.assertFalse(tp["replenish.enabled"])
        self.assertEqual(tp["replenish.way"], 0)
        self.assertEqual(tp["replenish.times"], 0)


class BuildModuleConfigCultivationOffTests(unittest.TestCase):
    """培养目标开关关闭时的 build_sra_module_config 行为（现有行为不变）。"""

    def test_cultivation_off_with_configured_stage_builds_manual_tasklist(self) -> None:
        script_config = _ScriptConfig({"CultivationTarget": {"Enabled": False}})
        module = get_module("Daily")
        cfg = build_sra_module_config(
            module, script_config, _ConfiguredStageUserConfig()
        )

        tp = cfg["trailblazePower"]
        self.assertTrue(tp["enabled"])
        self.assertFalse(tp["useBuildTarget"])
        tasklist = tp["tasklist"]
        self.assertEqual(len(tasklist), 1)
        item = tasklist[0]
        self.assertEqual(item["id"], "calyx_golden")
        self.assertEqual(item["level"], 1)
        self.assertTrue(item["autoDetect"])

    def test_cultivation_off_with_eow_enabled_includes_eow_item(self) -> None:
        """培养目标关闭 + EOW 启用：tasklist 包含 EOW 项（现有行为）。"""

        script_config = _ScriptConfig({"CultivationTarget": {"Enabled": False}})
        module = get_module("Daily")
        cfg = build_sra_module_config(
            module,
            script_config,
            _ConfiguredEowUserConfig(),
            daily_eow_enabled=True,
        )

        tp = cfg["trailblazePower"]
        self.assertFalse(tp["useBuildTarget"])
        tasklist = tp["tasklist"]
        self.assertEqual(len(tasklist), 2)
        ids = {item["id"] for item in tasklist}
        self.assertIn("echo_of_war", ids)
        self.assertIn("calyx_golden", ids)

    def test_cultivation_off_with_empty_stage_produces_empty_tasklist(self) -> None:
        script_config = _ScriptConfig({"CultivationTarget": {"Enabled": False}})
        module = get_module("Daily")
        cfg = build_sra_module_config(
            module, script_config, _EmptyStageUserConfig()
        )

        tp = cfg["trailblazePower"]
        self.assertFalse(tp["useBuildTarget"])
        self.assertEqual(tp["tasklist"], [])

    def test_use_build_target_explicitly_false_to_avoid_dirty_state(self) -> None:
        """关闭时显式重置 useBuildTarget=False，不残留上一轮脏状态。"""

        script_config = _ScriptConfig({"CultivationTarget": {"Enabled": False}})
        module = get_module("Daily")
        cfg = build_sra_module_config(
            module, script_config, _ConfiguredStageUserConfig()
        )
        self.assertFalse(cfg["trailblazePower"]["useBuildTarget"])


class BuildModuleConfigCultivationAbsentTests(unittest.TestCase):
    """旧配置（无 CultivationTarget 段）完全兼容。"""

    def test_cultivation_absent_behaves_like_disabled(self) -> None:
        script_config = _ScriptConfig({})
        module = get_module("Daily")
        cfg = build_sra_module_config(
            module, script_config, _ConfiguredStageUserConfig()
        )

        tp = cfg["trailblazePower"]
        self.assertFalse(tp["useBuildTarget"])
        self.assertEqual(len(tp["tasklist"]), 1)

    def test_cultivation_absent_empty_stage_empty_tasklist(self) -> None:
        script_config = _ScriptConfig({})
        module = get_module("Daily")
        cfg = build_sra_module_config(
            module, script_config, _EmptyStageUserConfig()
        )

        tp = cfg["trailblazePower"]
        self.assertFalse(tp["useBuildTarget"])
        self.assertEqual(tp["tasklist"], [])


class BuildModuleConfigNonDailyTests(unittest.TestCase):
    """非 Daily 模块不被培养目标开关污染。"""

    def test_receive_rewards_not_affected_by_cultivation(self) -> None:
        script_config = _ScriptConfig({"CultivationTarget": {"Enabled": True}})
        module = get_module("ReceiveRewards")
        cfg = build_sra_module_config(module, script_config, _EmptyStageUserConfig())

        tp = cfg["trailblazePower"]
        # useBuildTarget 保持默认 False，不被开关改为 True
        self.assertFalse(tp["useBuildTarget"])
        self.assertFalse(tp["enabled"])
        # receiveRewards 正常启用
        self.assertTrue(cfg["receiveRewards"]["enabled"])

    def test_divergent_universe_not_affected_by_cultivation(self) -> None:
        script_config = _ScriptConfig({"CultivationTarget": {"Enabled": True}})
        module = get_module("DivergentUniverse")
        cfg = build_sra_module_config(module, script_config, _EmptyStageUserConfig())

        tp = cfg["trailblazePower"]
        self.assertFalse(tp["useBuildTarget"])
        self.assertTrue(cfg["cosmicStrife"]["divergentUniverse.enabled"])

    def test_currency_wars_not_affected_by_cultivation(self) -> None:
        script_config = _ScriptConfig(
            {"CultivationTarget": {"Enabled": True}, "SRA": {"Path": ""}}
        )
        module = get_module("CurrencyWars")
        cfg = build_sra_module_config(
            module, script_config, _ScriptConfig({"Info": {"Name": "test"}})
        )

        tp = cfg["trailblazePower"]
        self.assertFalse(tp["useBuildTarget"])
        self.assertTrue(cfg["cosmicStrife"]["currencyWars.enabled"])


class BuildModuleConfigTaskDetailTests(unittest.TestCase):
    """SRA 托管模块使用脚本级详细配置。"""

    def test_receive_rewards_uses_individual_switches(self) -> None:
        script_config = _ScriptConfig(
            {
                "SRAReceiveRewards": {
                    "TrailblazerProfile": False,
                    "Assignments": True,
                    "Mail": False,
                    "DailyTraining": True,
                    "NamelessHonor": False,
                    "GiftOfOdyssey": True,
                    "RedeemCode": False,
                }
            }
        )
        cfg = build_sra_module_config(
            get_module("ReceiveRewards"),
            script_config,
            _EmptyStageUserConfig(),
        )

        self.assertEqual(
            cfg["receiveRewards"]["rewards"],
            [False, True, False, True, False, True, False],
        )

    def test_receive_rewards_can_skip_only_redeem_codes(self) -> None:
        cfg = build_sra_module_config(
            get_module("ReceiveRewards"),
            _ScriptConfig(),
            _EmptyStageUserConfig(),
            redeem_codes_enabled=False,
        )

        self.assertTrue(cfg["receiveRewards"]["enabled"])
        self.assertEqual(
            cfg["receiveRewards"]["rewards"],
            [True, True, True, True, True, True, False],
        )
        self.assertEqual(cfg["receiveRewards"]["redeemCodes"], "")

    def test_divergent_universe_uses_detail_options(self) -> None:
        script_config = _ScriptConfig(
            {
                "SRADivergentUniverse": {
                    "RunTimes": 7,
                    "UseTechnique": True,
                    "PointRewards": False,
                }
            }
        )
        cfg = build_sra_module_config(
            get_module("DivergentUniverse"),
            script_config,
            _EmptyStageUserConfig(),
        )

        cosmic = cfg["cosmicStrife"]
        self.assertEqual(cosmic["divergentUniverse.runtimes"], 7)
        self.assertTrue(cosmic["divergentUniverse.useTechnique"])
        self.assertFalse(cosmic["pointRewards.enabled"])

    def test_currency_wars_uses_detail_options(self) -> None:
        script_config = _ScriptConfig(
            {
                "SRA": {"Path": ""},
                "SRACurrencyWars": {
                    "Mode": "overclock",
                    "Difficulty": "highest",
                    "RunTimes": 3,
                },
            }
        )
        cfg = build_sra_module_config(
            get_module("CurrencyWars"),
            script_config,
            _ScriptConfig({"Info": {"Name": "test"}}),
        )

        cosmic = cfg["cosmicStrife"]
        self.assertEqual(cosmic["currencyWars.mode"], 1)
        self.assertEqual(cosmic["currencyWars.difficulty"], 1)
        self.assertEqual(cosmic["currencyWars.runtimes"], 3)


class CultivationTargetFailureOutputTests(unittest.TestCase):
    """SRA 可能以退出码 0 返回的空培养目标仍必须判定为失败。"""

    def test_no_build_target_is_failure(self) -> None:
        self.assertTrue(has_failure_output("未找到任何培养目标任务"))

    def test_no_executable_task_is_failure(self) -> None:
        self.assertTrue(has_failure_output("未识别到可执行任务"))

    def test_only_empty_ocr_is_failure(self) -> None:
        self.assertTrue(has_failure_output("培养目标OCR识别为空，跳过当前目标"))

    def test_empty_ocr_with_another_recognized_target_is_not_failure(self) -> None:
        output = "\n".join(
            (
                "培养目标OCR识别为空，跳过当前目标",
                "识别到所需物品: 信用点",
            )
        )
        self.assertFalse(has_failure_output(output))


# ---------------------------------------------------------------------------
# Sensitive field / repr tests
# ---------------------------------------------------------------------------


class SensitiveFieldReprTests(unittest.TestCase):
    """敏感字段（username/password）不进入 SRACommandResult 或 HSRRunResult 的 repr。"""

    def test_start_game_config_contains_credentials_but_result_repr_does_not(
        self,
    ) -> None:
        script_config = _ScriptConfig({"Game": {"Path": "C:/Game"}})
        user_config = _RuntimeUserConfig()

        cfg = build_sra_start_game_config(script_config, user_config, mode="switch")

        # 配置字典中确实包含账号密码（写入文件供 SRA 读取）
        self.assertEqual(cfg["startGame"]["username"], "plain_id_SECRET_123")
        self.assertEqual(cfg["startGame"]["password"], "plain_pw_SECRET_456")

        # SRACommandResult 不持有 config 内容，repr 不应包含账号密码
        result = SRACommandResult(
            task_class="StartGameTask",
            config_path="/tmp/fake.json",
            module_key="daily_StartGame",
            success=True,
            output="done",
        )
        repr_text = repr(result)
        self.assertNotIn("plain_id_SECRET_123", repr_text)
        self.assertNotIn("plain_pw_SECRET_456", repr_text)
        self.assertNotIn("SECRET", repr_text)

    def test_hsr_run_result_repr_hides_native_result(self) -> None:
        """HSRRunResult 的 native_result=field(repr=False) 不暴露原始结果对象。"""

        native = SRACommandResult(
            task_class="StartGameTask",
            config_path="/tmp/fake.json",
            success=True,
            output="done",
        )
        run_result = HSRRunResult.from_native(
            native,
            default_summary="fallback",
            default_error="failed",
        )
        repr_text = repr(run_result)
        # native_result 被 repr=False 隐藏：SRACommandResult 对象不出现在 repr 中
        self.assertNotIn("SRACommandResult", repr_text)
        self.assertNotIn("native_result", repr_text)
        # summary 来自 output（正常日志），但 native_result 本身被隐藏
        self.assertIn("done", repr_text)

    def test_start_game_remembered_mode_has_no_credentials(self) -> None:
        script_config = _ScriptConfig({"Game": {"Path": "C:/Game"}})
        user_config = _RuntimeUserConfig()

        cfg = build_sra_start_game_config(
            script_config, user_config, mode="remembered"
        )

        # 基础配置始终包含 username/password 键，但 remembered 模式
        # 不写入账号密码，保持为空字符串
        self.assertEqual(cfg["startGame"]["username"], "")
        self.assertEqual(cfg["startGame"]["password"], "")
        self.assertNotIn("plain_id_SECRET_123", json.dumps(cfg))
        self.assertNotIn("plain_pw_SECRET_456", json.dumps(cfg))
        self.assertFalse(cfg["startGame"]["relogin"])
        self.assertFalse(cfg["startGame"]["autologin"])


class StartGameRuntimeConfigModelTests(unittest.TestCase):
    """回归：switch 模式只能走 RuntimeConfigModel 公开读取面。"""

    def test_switch_mode_does_not_touch_legacy_config_item_index(self) -> None:
        """用户配置没有 _config_item_index 时也必须能构造 switch 配置。

        宿主 Config v2 authoritative 下 user_config 是 RuntimeConfigModel，
        访问 _config_item_index 会抛 AttributeError；旧实现在这里必崩。
        """

        script_config = _ScriptConfig({"Game": {"Path": "C:/Game"}})
        user_config = _RuntimeUserConfig()

        with self.assertRaises(AttributeError):
            _ = user_config._config_item_index

        cfg = build_sra_start_game_config(script_config, user_config, mode="switch")

        self.assertTrue(cfg["startGame"]["relogin"])
        self.assertTrue(cfg["startGame"]["autologin"])
        self.assertEqual(cfg["startGame"]["username"], "plain_id_SECRET_123")
        self.assertEqual(cfg["startGame"]["password"], "plain_pw_SECRET_456")

    def test_switch_mode_rejects_empty_credentials(self) -> None:
        """账号或密码为空时给出可读错误，而不是把空串塞给 SRA 自动登录。"""

        script_config = _ScriptConfig({"Game": {"Path": "C:/Game"}})
        empty_user = _ScriptConfig(
            {"Info": {"Name": "empty"}, "SRA": {"Id": "", "Password": ""}}
        )

        with self.assertRaises(ValueError) as ctx:
            build_sra_start_game_config(script_config, empty_user, mode="switch")
        self.assertIn("账号与密码均非空", str(ctx.exception))

    def test_start_game_switch_matches_resolve_sra_start_mode(self) -> None:
        """resolve_sra_start_mode 判定 switch 的用户，必须能构造出 switch 配置。"""

        script_config = _ScriptConfig({"Game": {"Path": "C:/Game"}})
        user_config = _RuntimeUserConfig()

        mode = resolve_sra_start_mode(user_config, "runtime-user")
        self.assertEqual(mode, "switch")

        cfg = build_sra_start_game_config(script_config, user_config, mode=mode)
        self.assertEqual(cfg["startGame"]["username"], "plain_id_SECRET_123")


# ---------------------------------------------------------------------------
# create_module_item tests
# ---------------------------------------------------------------------------


def _make_control(script_config: _ScriptConfig) -> tuple[HSRSRAControl, list[str]]:
    """构造 HSRSRAControl 替身，返回 (control, log_lines)。"""

    logs: list[str] = []

    control = HSRSRAControl(
        script_config=script_config,
        account_switcher=None,  # create_module_item 不使用 account_switcher
        process_registry=None,
        append_log=logs.append,
    )
    return control, logs


class CreateModuleItemCultivationTests(unittest.TestCase):
    """create_module_item 在培养目标开关下的跳过逻辑。"""

    def test_cultivation_on_empty_tasklist_does_not_return_none(self) -> None:
        """开关开 + tasklist 空：不返回 None，创建执行项。"""

        script_config = _ScriptConfig(
            {"CultivationTarget": {"Enabled": True}, "Game": {"Path": "C:/Game"}}
        )
        control, logs = _make_control(script_config)
        module = get_module("Daily")

        item = control.create_module_item(
            user_cfg=_EmptyStageUserConfig(),
            user_name="test-user",
            uid="uid-1",
            module=module,
            timeout_seconds=600,
            sra_exe_path=Path("/fake/SRA-cli.exe"),
            script_id="script-1",
            temp_files=[],
            daily_eow_enabled=False,
        )

        self.assertIsNotNone(item)
        self.assertIsInstance(item, HSRNativeRunPlan)
        self.assertTrue(
            any("培养目标已启用" in line for line in logs),
            f"expected cultivation log, got: {logs}",
        )

    def test_cultivation_off_empty_tasklist_returns_none(self) -> None:
        """开关关 + tasklist 空：返回 None（现有行为不变）。"""

        script_config = _ScriptConfig(
            {"CultivationTarget": {"Enabled": False}, "Game": {"Path": "C:/Game"}}
        )
        control, logs = _make_control(script_config)
        module = get_module("Daily")

        item = control.create_module_item(
            user_cfg=_EmptyStageUserConfig(),
            user_name="test-user",
            uid="uid-1",
            module=module,
            timeout_seconds=600,
            sra_exe_path=Path("/fake/SRA-cli.exe"),
            script_id="script-1",
            temp_files=[],
            daily_eow_enabled=False,
        )

        self.assertIsNone(item)
        self.assertTrue(
            any("无可执行副本" in line for line in logs),
            f"expected skip log, got: {logs}",
        )

    def test_cultivation_off_with_stage_does_not_skip(self) -> None:
        """开关关 + 有配置副本：不跳过，创建执行项。"""

        script_config = _ScriptConfig(
            {"CultivationTarget": {"Enabled": False}, "Game": {"Path": "C:/Game"}}
        )
        control, _ = _make_control(script_config)
        module = get_module("Daily")

        item = control.create_module_item(
            user_cfg=_ConfiguredStageUserConfig(),
            user_name="test-user",
            uid="uid-1",
            module=module,
            timeout_seconds=600,
            sra_exe_path=Path("/fake/SRA-cli.exe"),
            script_id="script-1",
            temp_files=[],
            daily_eow_enabled=False,
        )

        self.assertIsNotNone(item)

    def test_cultivation_on_with_stage_still_uses_build_target(self) -> None:
        """开关开 + 有配置副本：仍设 useBuildTarget=True，tasklist 为空。"""

        script_config = _ScriptConfig(
            {"CultivationTarget": {"Enabled": True}, "Game": {"Path": "C:/Game"}}
        )
        control, _ = _make_control(script_config)
        module = get_module("Daily")

        temp_files: list[Path] = []
        item = control.create_module_item(
            user_cfg=_ConfiguredStageUserConfig(),
            user_name="test-user",
            uid="uid-1",
            module=module,
            timeout_seconds=600,
            sra_exe_path=Path("/fake/SRA-cli.exe"),
            script_id="script-1",
            temp_files=temp_files,
            daily_eow_enabled=False,
        )

        self.assertIsNotNone(item)
        # 验证写入的临时配置确实用了 useBuildTarget=True
        self.assertEqual(len(temp_files), 1)
        written = json.loads(temp_files[0].read_text(encoding="utf-8"))
        self.assertTrue(written["trailblazePower"]["useBuildTarget"])
        self.assertEqual(written["trailblazePower"]["tasklist"], [])


# ---------------------------------------------------------------------------
# run_sra_single_task error path tests
# ---------------------------------------------------------------------------


class _FakeProcessRegistry:
    """模拟 SRAProcessRegistry，不真正启动子进程。"""

    def __init__(self) -> None:
        self.terminated = False
        self.cleared = False
        self._proc = None

    async def open_process(self, *args, **kwargs):
        return self._proc

    async def clear(self) -> None:
        self.cleared = True

    async def terminate_current_process(self) -> bool:
        self.terminated = True
        return True


class RunSraSingleTaskErrorTests(unittest.IsolatedAsyncioTestCase):
    """run_sra_single_task 的错误路径不错误标记完成。"""

    async def test_exe_not_found_returns_failure(self) -> None:
        result = await run_sra_single_task(
            sra_exe_path=Path("/nonexistent/SRA-cli.exe"),
            task_class="TrailblazePowerTask",
            config_path=Path("/tmp/fake.json"),
            module_key="Daily",
        )

        self.assertFalse(result.success)
        self.assertIn("does not exist", result.error)

    async def test_timeout_returns_failure(self) -> None:
        """TimeoutError 路径返回 success=False，不标记完成。"""

        # 需要一个存在的 exe 路径才能通过 exe 检查
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as tmp_exe:
            exe_path = Path(tmp_exe.name)

        try:
            registry = _FakeProcessRegistry()

            async def _fake_communicate(*args, **kwargs):
                raise asyncio.TimeoutError()

            with patch(
                "automas_hsr_adapter_sra.runner._communicate_sra_with_live_output",
                _fake_communicate,
            ):
                result = await run_sra_single_task(
                    sra_exe_path=exe_path,
                    task_class="TrailblazePowerTask",
                    config_path=Path("/tmp/fake.json"),
                    timeout=1,
                    process_registry=registry,
                    module_key="Daily",
                )

            self.assertFalse(result.success)
            self.assertIn("timeout", result.error)
            self.assertTrue(registry.terminated)
            self.assertTrue(registry.cleared)
        finally:
            exe_path.unlink(missing_ok=True)

    async def test_general_exception_returns_failure(self) -> None:
        """非超时异常路径返回 success=False。"""

        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as tmp_exe:
            exe_path = Path(tmp_exe.name)

        try:
            registry = _FakeProcessRegistry()

            async def _fake_communicate(*args, **kwargs):
                raise RuntimeError("simulated crash")

            with patch(
                "automas_hsr_adapter_sra.runner._communicate_sra_with_live_output",
                _fake_communicate,
            ):
                result = await run_sra_single_task(
                    sra_exe_path=exe_path,
                    task_class="TrailblazePowerTask",
                    config_path=Path("/tmp/fake.json"),
                    timeout=1,
                    process_registry=registry,
                    module_key="Daily",
                )

            self.assertFalse(result.success)
            self.assertIn("simulated crash", result.error)
        finally:
            exe_path.unlink(missing_ok=True)

    async def test_cancelled_error_propagates(self) -> None:
        """CancelledError 被重新抛出，不被吞掉或标记完成。"""

        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as tmp_exe:
            exe_path = Path(tmp_exe.name)

        try:
            registry = _FakeProcessRegistry()

            async def _fake_communicate(*args, **kwargs):
                raise asyncio.CancelledError()

            with patch(
                "automas_hsr_adapter_sra.runner._communicate_sra_with_live_output",
                _fake_communicate,
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await run_sra_single_task(
                        sra_exe_path=exe_path,
                        task_class="TrailblazePowerTask",
                        config_path=Path("/tmp/fake.json"),
                        timeout=1,
                        process_registry=registry,
                        module_key="Daily",
                    )

            self.assertTrue(registry.terminated)
        finally:
            exe_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
