from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

# 安装测试用宿主 app 替身；这些模块导入时只注册 mock，不运行测试。
import test_m7a_cultivation_target as _mock_host_m7a  # noqa: F401
import test_manager_check_failure as _mock_host_manager  # noqa: F401
import test_sra_cultivation_target as _mock_host_sra  # noqa: F401

from automas_hsr_adapter_m7a import native_control as m7a_native
from automas_hsr_adapter_sra import native_control as sra_native
from automas_hsr_adapter_sra import runner as sra_runner
from automas_script_hsr import HSRRunResult
from automas_script_hsr.browser_compat import build_browser_capability
from automas_script_hsr.native_control import resolve_user_control
from automas_script_hsr.runtime.locks import (
    HSRExternalPathBusyError,
    acquire_external_path_locks,
    release_external_path_locks,
)
from automas_script_hsr.runtime.manager import HSRManager


class _Config:
    def __init__(self, data: dict[str, dict[str, object]]) -> None:
        self.data = data

    def get(self, group: str, key: str):
        return self.data.get(group, {}).get(key)


class DirectControlSettingsTests(unittest.TestCase):
    def test_defaults_are_managed_and_timeout_is_bounded(self) -> None:
        defaults = resolve_user_control({})
        self.assertEqual(defaults.mode, "managed")
        self.assertEqual(defaults.engines, ())
        self.assertEqual(defaults.timeout_seconds, 120 * 60)

        bounded = resolve_user_control(
            {
                "Control": {
                    "Mode": "direct",
                    "SRA": True,
                    "M7A": True,
                }
            },
            script_config={"Control": {"TimeoutMinutes": 99999}},
        )
        self.assertEqual(bounded.mode, "direct")
        self.assertEqual(bounded.engines, ("SRA", "M7A"))
        self.assertEqual(bounded.timeout_seconds, 1440 * 60)


class NativeProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hsr_native_control_")
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_sra_lists_and_selects_saved_native_config(self) -> None:
        sra_root = self.root / "SRA"
        app_data = self.root / "AppData" / "SRA"
        config_path = app_data / "configs" / "daily.json"
        sra_root.mkdir()
        config_path.parent.mkdir(parents=True)
        (sra_root / "SRA.exe").write_bytes(b"gui")
        (sra_root / "SRA-cli.exe").write_bytes(b"cli")
        config_path.write_text('{"tasks": []}', encoding="utf-8")
        config = _Config(
            {
                "SRA": {
                    "Path": str(sra_root),
                    "Config": "daily",
                }
            }
        )

        with patch.object(
            sra_native, "get_sra_app_data_dir", return_value=app_data
        ):
            snapshot = sra_native.SRANativeControlProvider().inspect(config)

        self.assertTrue(snapshot.configurator_ready)
        self.assertTrue(snapshot.direct_run_ready)
        self.assertEqual(snapshot.selected_config, "daily")
        self.assertEqual([item.id for item in snapshot.configs], ["daily"])
        self.assertEqual(Path(snapshot.configs[0].path), config_path)

    def test_sra_defaults_to_default_saved_config_selection(self) -> None:
        sra_root = self.root / "SRA"
        app_data = self.root / "AppData" / "SRA"
        config_path = app_data / "configs" / "Default.json"
        sra_root.mkdir()
        config_path.parent.mkdir(parents=True)
        (sra_root / "SRA.exe").write_bytes(b"gui")
        (sra_root / "SRA-cli.exe").write_bytes(b"cli")
        config_path.write_text('{"tasks": []}', encoding="utf-8")
        config = _Config({"SRA": {"Path": str(sra_root), "Config": ""}})

        with patch.object(
            sra_native, "get_sra_app_data_dir", return_value=app_data
        ):
            provider = sra_native.SRANativeControlProvider()
            snapshot = provider.inspect(config)
            source, content = provider.export_config(config)

        self.assertTrue(snapshot.direct_run_ready)
        self.assertEqual(snapshot.selected_config, "Default")
        self.assertEqual(source, config_path)
        self.assertEqual(content, '{"tasks": []}')

    def test_m7a_uses_launcher_for_config_and_main_for_direct_run(self) -> None:
        m7a_root = self.root / "M7A"
        m7a_root.mkdir()
        launcher = m7a_root / "March7th Launcher.exe"
        assistant = m7a_root / "March7th Assistant.exe"
        config_path = m7a_root / "config.yaml"
        launcher.write_bytes(b"launcher")
        assistant.write_bytes(b"assistant")
        config_path.write_text("task_enabled: true\n", encoding="utf-8")
        config = _Config({"M7A": {"Path": str(m7a_root)}})

        snapshot = m7a_native.M7ANativeControlProvider().inspect(config)

        self.assertTrue(snapshot.configurator_ready)
        self.assertTrue(snapshot.direct_run_ready)
        self.assertEqual(Path(snapshot.launcher_path), launcher)
        self.assertEqual(snapshot.selected_config, "config.yaml")


class NativeCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_sra_full_plan_uses_run_command_with_selected_config(self) -> None:
        executable = Path("C:/SRA/SRA-cli.exe")
        config_path = Path("C:/Users/example/AppData/Roaming/SRA/configs/daily.json")
        native_result = SimpleNamespace(
            success=True,
            output="done",
            error="",
            returncode=0,
        )

        with patch.object(
            sra_runner,
            "_run_sra_inline_command",
            new_callable=AsyncMock,
            return_value=native_result,
        ) as run_inline:
            result = await sra_runner.run_sra_config(
                executable,
                config_path,
                timeout=321,
            )

        self.assertIs(result, native_result)
        run_inline.assert_awaited_once()
        kwargs = run_inline.await_args.kwargs
        self.assertEqual(kwargs["command_text"], f'run "{config_path}"')
        self.assertEqual(kwargs["module_key"], "DirectControl")
        self.assertEqual(kwargs["timeout"], 321)

    async def test_sra_direct_session_preserves_imported_config(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sra_direct_") as temp_dir:
            root = Path(temp_dir)
            (root / "SRA-cli.exe").write_bytes(b"cli")
            imported = (
                "{\n"
                '  "general": {"cloudGame.enabled": true},\n'
                '  "startGame": {"enabled": true},\n'
                '  "missionAccomplished": {"enabled": true, "exitGame": true}\n'
                "}\n"
            )
            session = await sra_native.SRANativeControlProvider().open_direct_session(
                script_config=_Config({"SRA": {"Path": str(root)}}),
                config_content=imported,
                session_id="user-1",
                log=lambda message: None,
            )
            isolated = session._config_path.read_text(encoding="utf-8")
            with (
                patch.object(session, "cancel", new_callable=AsyncMock),
                patch.object(
                    session._process_registry,
                    "clear",
                    new_callable=AsyncMock,
                ),
            ):
                await session.close()

            self.assertEqual(isolated, imported)

    async def test_m7a_direct_session_runs_native_main_without_rewriting_config(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="m7a_direct_") as temp_dir:
            root = Path(temp_dir)
            config_path = root / "config.yaml"
            original = "# user comment\ntask_enabled: true\n"
            config_path.write_text(original, encoding="utf-8")
            (root / "March7th Assistant.exe").write_bytes(b"assistant")
            native_result = SimpleNamespace(
                success=True,
                output="done",
                error="",
                returncode=0,
            )

            with patch.object(
                m7a_native.M7ARunner,
                "run_task",
                new_callable=AsyncMock,
                return_value=native_result,
            ) as run_task:
                imported = (
                    "# imported user config\n"
                    "task_enabled: false\n"
                    "cloud_game_enable: true\n"
                    "after_finish: Shutdown\n"
                    "pause_after_success: true\n"
                    "exit_after_failure: false\n"
                )
                session = m7a_native.M7ADirectControlSession(
                    root=root,
                    config_content=imported,
                    session_id="user-1",
                    log=lambda message: None,
                )
                result = await session.run(654)
                isolated_config = session._runner.root_path / "config.yaml"
                isolated = isolated_config.read_text(encoding="utf-8")
                with patch.object(session, "cancel", new_callable=AsyncMock):
                    await session.close()

            self.assertTrue(result.success)
            run_task.assert_awaited_once_with("main", timeout=654)
            self.assertEqual(config_path.read_text(encoding="utf-8"), original)
            self.assertEqual(isolated, imported)


class ExternalPathLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_configurator_and_task_cannot_share_external_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hsr_path_lock_") as temp_dir:
            first = await acquire_external_path_locks([temp_dir], wait=False)
            try:
                with self.assertRaises(HSRExternalPathBusyError):
                    await acquire_external_path_locks([temp_dir], wait=False)
            finally:
                release_external_path_locks(first)

            second = await acquire_external_path_locks([temp_dir], wait=False)
            release_external_path_locks(second)


class _BrowserDescriptor:
    version = "test"
    browser_handoff_compatibility = "requires-mas-external-session-build"
    browser_handoff_upstream_supported = False


class _BrowserRegistry:
    def get_group(self, engine: str):
        return SimpleNamespace(descriptor=_BrowserDescriptor())


class BrowserCompatibilityTests(unittest.TestCase):
    def test_legacy_mas_cloud_selection_is_ignored(self) -> None:
        capability = build_browser_capability(
            registry=_BrowserRegistry(),
            script_config={
                "SRA": {"Path": "C:/SRA"},
                "Game": {"Backend": "mas_cloud"},
            },
            browser_runtime=object(),
        )

        self.assertTrue(capability["ready"])
        self.assertTrue(capability["service_available"])
        self.assertEqual(capability["backend"], "local")
        self.assertEqual(capability["requested_backend"], "mas_cloud")
        self.assertEqual(capability["blockers"], [])

    def test_legacy_native_owned_selection_is_also_ignored(self) -> None:
        common = {
            "SRA": {"Path": "C:/SRA"},
            "Game": {"Backend": "native_owned"},
        }
        capability = build_browser_capability(
            registry=_BrowserRegistry(),
            script_config=common,
            browser_runtime=None,
        )
        self.assertTrue(capability["ready"])
        self.assertEqual(capability["backend"], "local")
        self.assertEqual(capability["requested_backend"], "native_owned")


class ManagerDirectControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_control_runs_selected_snapshots_for_one_user(self) -> None:
        session = SimpleNamespace(
            run=AsyncMock(
                return_value=HSRRunResult(
                    status="completed",
                    summary="native plan completed",
                )
            ),
            cancel=AsyncMock(),
            close=AsyncMock(),
        )
        provider = SimpleNamespace(
            open_direct_session=AsyncMock(return_value=session),
        )
        registry = SimpleNamespace(
            get_group=Mock(return_value=SimpleNamespace(native_control=provider)),
            track_session=Mock(),
            release_session=Mock(),
        )
        manager = object.__new__(HSRManager)
        manager.script_config = _Config(
            {
                "SRA": {"Path": "C:/SRA"},
                "Control": {"TimeoutMinutes": 7},
            }
        )
        manager.registry = registry
        manager._runtime = SimpleNamespace(
            sessions={},
            game_launch_checked=False,
        )
        manager._completion_writebacks = []
        manager._log_lines = []
        manager.script_info = SimpleNamespace(status="等待", log="")
        messages: list[str] = []
        manager._append_log = messages.append
        user_item = SimpleNamespace(
            user_id="00000000-0000-4000-8000-000000000001",
            name="main",
            status="等待",
            result="",
            log_record={},
        )
        user_config = _Config(
            {
                "Info": {"Name": "main"},
                "Control": {"Mode": "direct", "SRA": True, "M7A": False},
                "Direct": {"SRAConfig": "{\"name\": \"main\"}"},
            }
        )
        switcher = SimpleNamespace(
            ensure_game_started_by_mas=AsyncMock(),
            wait_before_external_script=AsyncMock(),
        )

        with patch(
            "automas_script_hsr.runtime.manager.HSRAccountSwitcher",
            return_value=switcher,
        ):
            steps = await manager._run_direct_user(user_item, user_config)

        provider.open_direct_session.assert_awaited_once()
        self.assertEqual(
            provider.open_direct_session.await_args.kwargs["config_content"],
            '{"name": "main"}',
        )
        session.run.assert_awaited_once_with(7 * 60)
        registry.track_session.assert_called_once_with("SRA", session)
        self.assertEqual(manager._completion_writebacks, [])
        self.assertEqual(user_item.status, "完成")
        self.assertEqual(steps, 1)
        self.assertTrue(
            any("MAS 负责先启动游戏并跟踪脚本进程" in message for message in messages)
        )

    async def test_direct_cleanup_only_cancels_owned_session(self) -> None:
        session = SimpleNamespace(cancel=AsyncMock())
        manager = object.__new__(HSRManager)
        manager._runtime = SimpleNamespace(sessions={"M7A": session})
        manager.script_config = _Config({"M7A": {"Path": "C:/M7A"}})
        manager._append_log = Mock()

        with patch(
            "automas_script_hsr.runtime.manager.stop_external_processes",
            new_callable=AsyncMock,
        ) as legacy_cleanup:
            await manager._stop_external_processes()

        session.cancel.assert_awaited_once_with()
        legacy_cleanup.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
