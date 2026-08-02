"""HSRManager.check() 必须把配置结构不匹配转成可读失败，而不是抛到 on_crash。

HSR 的所有配置模型是 extra="forbid"，存储里出现当前版本不认识的键
（典型场景：插件被回退到旧版本后读到新版本写下的配置，例如 0.1.6 新增的
CultivationTarget 组）会让 model_validate 抛 pydantic.ValidationError。

宿主 app/plugins/script_adapter.py 的 ScriptAdapterTask.main_task 里
``result = await self.hooks.check(self.runtime)`` 没有 try/except：异常会绕过
_report_check_failure 直接落到 on_crash，用户只看到一个与配置毫无关联的崩溃。
check() 返回字符串才会走 _report_check_failure 的可读提示。
"""

from __future__ import annotations

import asyncio
import sys
import types
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

# 复用已有的宿主 app 包 mock（该模块在 import 时即安装 mock）。
import test_sra_cultivation_target as _mock_host  # noqa: F401

from pydantic import BaseModel, ConfigDict, ValidationError


def _install_manager_mocks() -> None:
    """manager.py 比 adapter 侧多依赖两个宿主符号，这里补齐。"""

    plugins = sys.modules["app.plugins"]
    if not hasattr(plugins, "script_config_store"):
        plugins.__path__ = []  # type: ignore[attr-defined]
        store_mod = types.ModuleType("app.plugins.script_config_store")

        class _ScriptConfigStore:
            def __init__(self, **kwargs: object) -> None:
                self.kwargs = kwargs

        store_mod.ScriptConfigStore = _ScriptConfigStore
        sys.modules["app.plugins.script_config_store"] = store_mod
        plugins.script_config_store = store_mod  # type: ignore[attr-defined]

    constants = sys.modules["app.utils.constants"]
    if not hasattr(constants, "TASK_MODE_ZH"):
        constants.TASK_MODE_ZH = {  # type: ignore[attr-defined]
            "AutoProxy": "自动代理",
            "ManualReview": "人工排查",
        }

    core = sys.modules["app.core"]
    if not hasattr(core, "Broadcast"):

        class _Broadcast:
            @staticmethod
            def subscribe(*args: object, **kwargs: object) -> None:
                pass

            @staticmethod
            def unsubscribe(*args: object, **kwargs: object) -> None:
                pass

        core.Broadcast = _Broadcast  # type: ignore[attr-defined]


_install_manager_mocks()

from automas_script_hsr.runtime import manager as manager_mod  # noqa: E402
from automas_script_hsr.runtime.manager import HSRManager  # noqa: E402


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    Enabled: bool = False


class _SecretModel(BaseModel):
    Password: str


def _unknown_key_validation_error() -> ValidationError:
    """构造一个与真实回退场景同形状的 ValidationError。"""

    try:
        _StrictModel.model_validate({"Enabled": True, "CultivationTarget": {}})
    except ValidationError as exc:
        return exc
    raise AssertionError("extra=forbid 未按预期拒绝未知键")


def _secret_validation_error() -> ValidationError:
    try:
        _SecretModel.model_validate(
            {"Password": {"plain_text_secret": "DO_NOT_LEAK_123"}}
        )
    except ValidationError as exc:
        return exc
    raise AssertionError("非法密码结构未按预期触发 ValidationError")


class _ExplodingStore:
    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs

    async def load_script_model(self):
        raise _unknown_key_validation_error()

    async def load_user_collection(self):  # pragma: no cover - 不应到达
        raise AssertionError("load_script_model 已失败，不应继续加载用户配置")


class _SecretExplodingStore(_ExplodingStore):
    async def load_script_model(self):
        raise _secret_validation_error()


class _GenericValueErrorStore(_ExplodingStore):
    async def load_script_model(self):
        raise ValueError("generic provider value error")


def _make_manager() -> HSRManager:
    """只装配 check() 前半段需要的属性。"""

    manager = object.__new__(HSRManager)
    manager.task_info = SimpleNamespace(mode="AutoProxy")
    manager.script_info = SimpleNamespace(script_id=str(uuid.uuid4()))
    manager.provider = object()
    manager.registry = object()
    manager.store = None
    manager.script_config = None
    manager.user_config = None
    return manager


class CheckConfigLoadFailureTests(unittest.TestCase):
    def test_unknown_config_key_becomes_readable_check_failure(self) -> None:
        manager = _make_manager()

        with (
            patch.object(
                manager_mod, "resolve_script_storage", return_value=object()
            ),
            patch.object(manager_mod, "ScriptConfigStore", _ExplodingStore),
        ):
            result = asyncio.run(manager.check())

        self.assertIsInstance(result, str)
        self.assertNotEqual(result, "Pass")
        self.assertIn("HSR 配置加载失败", result)
        self.assertIn("CultivationTarget", result)
        self.assertIn("extra_forbidden", result)
        self.assertNotIn("input_value", result)

    def test_validation_error_does_not_echo_sensitive_input_to_ui_or_log(self) -> None:
        manager = _make_manager()

        with (
            patch.object(
                manager_mod, "resolve_script_storage", return_value=object()
            ),
            patch.object(manager_mod, "ScriptConfigStore", _SecretExplodingStore),
            patch.object(manager_mod.logger, "error") as log_error,
        ):
            result = asyncio.run(manager.check())

        self.assertIn("Password", result)
        self.assertIn("string_type", result)
        self.assertNotIn("DO_NOT_LEAK_123", result)
        self.assertNotIn("plain_text_secret", result)
        logged = " ".join(str(call) for call in log_error.call_args_list)
        self.assertNotIn("DO_NOT_LEAK_123", logged)
        self.assertNotIn("plain_text_secret", logged)

    def test_non_validation_value_error_is_not_misdiagnosed(self) -> None:
        manager = _make_manager()

        with (
            patch.object(
                manager_mod, "resolve_script_storage", return_value=object()
            ),
            patch.object(manager_mod, "ScriptConfigStore", _GenericValueErrorStore),
        ):
            with self.assertRaisesRegex(ValueError, "generic provider value error"):
                asyncio.run(manager.check())


if __name__ == "__main__":
    unittest.main()
