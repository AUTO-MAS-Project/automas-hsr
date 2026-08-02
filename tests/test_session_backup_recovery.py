"""会话级外部配置备份必须能从崩溃中恢复。

SRA 会话运行期间会改写 %APPDATA%\\SRA（cache.json 的通知开关、configs 下的
MAS 临时任务配置），M7A 会话运行期间会把通知禁用补丁 + 主刷副本/兑换码
merge 进用户的 config.yaml（并被 yaml.safe_dump 抹掉注释）。两者都只在
close() 里恢复，进程被杀 / 断电时 close() 不会执行。

旧实现在开新会话时无条件 rmtree / copy2 覆盖上一轮的残留备份，等于把「已被
MAS 污染的当前状态」固化成新基准，用户原始配置从此不可恢复。现在开会话前
必须先探测并恢复残留备份。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

# 复用已有的宿主 app 包 mock（这两个模块在 import 时即安装 mock）。
import test_m7a_cultivation_target as _mock_host_m7a  # noqa: F401
import test_sra_cultivation_target as _mock_host_sra  # noqa: F401

from automas_hsr_adapter_m7a import runtime as m7a_runtime
from automas_hsr_adapter_m7a.runtime import M7AControllerSessionImpl
from automas_hsr_adapter_sra import runtime as sra_runtime
from automas_hsr_adapter_sra.runtime import (
    SRA_BACKUP_MANIFEST_NAME,
    SRA_BACKUP_MANIFEST_VERSION,
    SRAControllerSessionImpl,
    restore_backup_targets,
)


def _make_sra_session(backup_root: Path) -> SRAControllerSessionImpl:
    """只装配备份/恢复路径所需的属性。

    完整 __init__ 需要 coordinator / SRA 进程注册表，而备份恢复逻辑与它们无关；
    走 create() 还会触碰真实 %APPDATA%\\SRA 并改写用户通知设置。
    """

    session = object.__new__(SRAControllerSessionImpl)
    session._backup_root = backup_root
    session._backup_targets = []
    session._backup_active = False
    session._restored = False
    session._closed = False
    session.log = lambda message: None
    return session


def _make_m7a_session(root: Path, script_root: Path) -> M7AControllerSessionImpl:
    session = object.__new__(M7AControllerSessionImpl)
    session.config_path = script_root / "config.yaml"
    session.backup_path = root / "M7A-session-config.yaml"
    session.state_path = session.backup_path.with_name(
        f"{session.backup_path.name}.state.json"
    )
    session.backup_preparing_path = session.backup_path.with_name(
        f"{session.backup_path.name}.preparing"
    )
    session.state_preparing_path = session.state_path.with_name(
        f"{session.state_path.name}.preparing"
    )
    session._orphan_recovery_aborted = False
    session._backup_active = False
    session._restored = False
    session._closed = False
    session.log = lambda message: None
    return session


class SRAOrphanBackupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="sra_backup_recovery_")
        self.root = Path(self._tmp.name)
        self.app_data = self.root / "AppData" / "SRA"
        self.app_data.mkdir(parents=True)
        self.backup_root = self.root / "Temp" / "SRA-session"
        self.addCleanup(self._tmp.cleanup)

    def _write_app_data(self, settings: str, cache: str, config_file: str) -> None:
        (self.app_data / "settings.json").write_text(settings, encoding="utf-8")
        (self.app_data / "cache.json").write_text(cache, encoding="utf-8")
        configs = self.app_data / "configs"
        configs.mkdir(exist_ok=True)
        (configs / "user.json").write_text(config_file, encoding="utf-8")

    def _backup(self) -> SRAControllerSessionImpl:
        session = _make_sra_session(self.backup_root)
        with patch.object(
            sra_runtime, "get_sra_app_data_dir", return_value=self.app_data
        ):
            session._backup_app_data()
        return session

    def test_backup_writes_manifest_with_existence_flags(self) -> None:
        (self.app_data / "settings.json").write_text("{}", encoding="utf-8")

        self._backup()

        manifest = json.loads(
            (self.backup_root / SRA_BACKUP_MANIFEST_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["schema_version"], SRA_BACKUP_MANIFEST_VERSION)
        self.assertEqual(Path(manifest["app_data"]), self.app_data)
        flags = {item["name"]: item["existed"] for item in manifest["entries"]}
        self.assertEqual(
            flags,
            {"settings.json": True, "cache.json": False, "configs": False},
        )

    def test_orphan_backup_is_restored_instead_of_deleted(self) -> None:
        """崩溃后的下一轮会话必须先把用户原始 AppData 恢复回去。"""

        self._write_app_data("ORIGINAL-SETTINGS", "ORIGINAL-CACHE", "ORIGINAL-USER")
        self._backup()

        # 模拟进程被杀：close() 没跑，AppData 停留在 MAS 改过的状态，
        # 备份目录连同清单一起残留。
        (self.app_data / "cache.json").write_text("MAS-PATCHED", encoding="utf-8")
        (self.app_data / "configs" / "_mas_temp.json").write_text(
            "MAS-TEMP", encoding="utf-8"
        )
        self.assertTrue(self.backup_root.exists())

        session = self._backup()

        self.assertEqual(
            (self.app_data / "cache.json").read_text(encoding="utf-8"),
            "ORIGINAL-CACHE",
        )
        self.assertEqual(
            (self.app_data / "settings.json").read_text(encoding="utf-8"),
            "ORIGINAL-SETTINGS",
        )
        self.assertFalse((self.app_data / "configs" / "_mas_temp.json").exists())
        self.assertEqual(
            (self.app_data / "configs" / "user.json").read_text(encoding="utf-8"),
            "ORIGINAL-USER",
        )

        # 本轮备份基于已恢复的干净状态重新建立
        self.assertEqual(
            (self.backup_root / "cache.json").read_text(encoding="utf-8"),
            "ORIGINAL-CACHE",
        )
        self.assertEqual(len(session._backup_targets), 3)

    def test_orphan_recovery_deletes_files_that_did_not_exist_before(self) -> None:
        """清单记录了「原本不存在」，恢复时必须把 MAS 新建的文件删掉。"""

        (self.app_data / "settings.json").write_text("ORIGINAL", encoding="utf-8")
        self._backup()

        # MAS 运行期间新建了 cache.json，然后进程被杀
        (self.app_data / "cache.json").write_text("MAS-CREATED", encoding="utf-8")

        self._backup()

        self.assertFalse((self.app_data / "cache.json").exists())

    def test_orphan_without_manifest_is_quarantined_without_restore(self) -> None:
        """无清单备份可能只是 copy 中断的半成品，必须隔离并中止。"""

        self._write_app_data("ORIGINAL-SETTINGS", "ORIGINAL-CACHE", "ORIGINAL-USER")
        self._backup()
        (self.backup_root / SRA_BACKUP_MANIFEST_NAME).unlink()
        (self.app_data / "settings.json").write_text("MAS-PATCHED", encoding="utf-8")

        session = _make_sra_session(self.backup_root)
        with patch.object(
            sra_runtime, "get_sra_app_data_dir", return_value=self.app_data
        ):
            with self.assertRaisesRegex(RuntimeError, "缺少完整清单"):
                session._backup_app_data()

        self.assertEqual(
            (self.app_data / "settings.json").read_text(encoding="utf-8"),
            "MAS-PATCHED",
        )
        self.assertFalse(self.backup_root.exists())
        quarantines = list(self.backup_root.parent.glob("SRA-session.orphan-*"))
        self.assertEqual(len(quarantines), 1)
        self.assertEqual(
            (quarantines[0] / "settings.json").read_text(encoding="utf-8"),
            "ORIGINAL-SETTINGS",
        )
        self.assertEqual(session._backup_targets, [])
        self.assertFalse(session._backup_active)

    def test_incomplete_manifest_is_quarantined_without_restore(self) -> None:
        self._write_app_data("ORIGINAL-SETTINGS", "ORIGINAL-CACHE", "ORIGINAL-USER")
        self._backup()
        manifest_path = self.backup_root / SRA_BACKUP_MANIFEST_NAME
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["entries"] = manifest["entries"][:-1]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        (self.app_data / "cache.json").write_text("MAS-PATCHED", encoding="utf-8")

        session = _make_sra_session(self.backup_root)
        with patch.object(
            sra_runtime, "get_sra_app_data_dir", return_value=self.app_data
        ):
            with self.assertRaisesRegex(RuntimeError, "条目不完整"):
                session._backup_app_data()

        self.assertEqual(
            (self.app_data / "cache.json").read_text(encoding="utf-8"),
            "MAS-PATCHED",
        )
        self.assertFalse(self.backup_root.exists())
        self.assertEqual(
            len(list(self.backup_root.parent.glob("SRA-session.orphan-*"))),
            1,
        )

    def test_preflight_missing_backup_does_not_partially_restore(self) -> None:
        source_a = self.app_data / "settings.json"
        source_b = self.app_data / "cache.json"
        source_a.write_text("CURRENT-A", encoding="utf-8")
        source_b.write_text("CURRENT-B", encoding="utf-8")
        backup_a = self.backup_root / "settings.json"
        backup_b = self.backup_root / "cache.json"
        backup_a.parent.mkdir(parents=True)
        backup_a.write_text("ORIGINAL-A", encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "备份不存在"):
            restore_backup_targets(
                [
                    (source_a, backup_a, True),
                    (source_b, backup_b, True),
                ]
            )

        self.assertEqual(source_a.read_text(encoding="utf-8"), "CURRENT-A")
        self.assertEqual(source_b.read_text(encoding="utf-8"), "CURRENT-B")

    def test_failed_backup_does_not_publish_partial_targets(self) -> None:
        self._write_app_data("A", "B", "C")
        session = _make_sra_session(self.backup_root)
        with (
            patch.object(sra_runtime, "get_sra_app_data_dir", return_value=self.app_data),
            patch.object(
                sra_runtime.shutil,
                "copytree",
                side_effect=RuntimeError("simulated copy interruption"),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "本轮备份建立失败"):
                session._backup_app_data()

        self.assertEqual(session._backup_targets, [])
        self.assertFalse(session._backup_active)
        self.assertFalse(self.backup_root.exists())
        self.assertEqual(
            len(list(self.backup_root.parent.glob("SRA-session.orphan-*"))),
            1,
        )

    def test_restore_clears_backup_root(self) -> None:
        """正常收尾后备份目录必须消失，否则下一轮会误判成残留。"""

        self._write_app_data("A", "B", "C")
        session = self._backup()
        session._restore_app_data()

        self.assertFalse(self.backup_root.exists())
        self.assertEqual(session._backup_targets, [])

    async def test_recovery_failure_aborts_session_before_new_backup(self) -> None:
        """恢复失败后必须保留隔离证据并中止，不能用污染态建立新基准。"""

        script_id = "sra-recovery-failure"
        backup_root = self.root / "data" / script_id / "Temp" / "SRA-session"
        backup_root.mkdir(parents=True)
        (backup_root / "settings.json").write_text("ORIGINAL", encoding="utf-8")
        (backup_root / SRA_BACKUP_MANIFEST_NAME).write_text(
            json.dumps(
                {
                    "schema_version": SRA_BACKUP_MANIFEST_VERSION,
                    "app_data": str(self.app_data),
                    "entries": [
                        {"name": "settings.json", "existed": True},
                        {"name": "cache.json", "existed": False},
                        {"name": "configs", "existed": False},
                    ],
                }
            ),
            encoding="utf-8",
        )
        (self.app_data / "settings.json").write_text("MAS-PATCHED", encoding="utf-8")

        coordinator = SimpleNamespace(
            _account_switcher=SimpleNamespace(),
            runtime=SimpleNamespace(sra_process_registry=None),
        )

        def fail_only_orphan_restore(targets) -> None:
            if targets:
                raise RuntimeError("simulated SRA restore failure")

        with (
            patch.object(sra_runtime.Path, "cwd", return_value=self.root),
            patch.object(
                sra_runtime, "get_sra_app_data_dir", return_value=self.app_data
            ),
            patch.object(
                sra_runtime,
                "restore_backup_targets",
                side_effect=fail_only_orphan_restore,
            ),
            patch.object(
                sra_runtime, "disable_sra_windows_notifications"
            ) as disable_notifications,
            patch.object(
                SRAControllerSessionImpl, "cancel", new_callable=AsyncMock
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "SRA 残留备份恢复失败.*simulated SRA restore failure",
            ):
                await SRAControllerSessionImpl.create(
                    script_id=script_id,
                    script_config=Mock(),
                    log=lambda message: None,
                    coordinator=coordinator,
                )

        self.assertFalse(backup_root.exists())
        quarantines = list(backup_root.parent.glob("SRA-session.orphan-*"))
        self.assertEqual(len(quarantines), 1)
        self.assertEqual(
            (quarantines[0] / "settings.json").read_text(encoding="utf-8"),
            "ORIGINAL",
        )
        self.assertEqual(
            (self.app_data / "settings.json").read_text(encoding="utf-8"),
            "MAS-PATCHED",
        )
        disable_notifications.assert_not_called()
        self.assertIsNone(coordinator.runtime.sra_process_registry)


class M7AOrphanBackupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="m7a_backup_recovery_")
        self.root = Path(self._tmp.name)
        self.script_root = self.root / "M7A"
        self.script_root.mkdir(parents=True)
        self.session = _make_m7a_session(self.root, self.script_root)
        self.addCleanup(self._tmp.cleanup)

    def _begin_session(self) -> None:
        """复现 create() 里的备份段（不构造 runner / coordinator）。"""

        self.session.backup_path.parent.mkdir(parents=True, exist_ok=True)
        if self.session._has_backup_evidence():
            self.session._recover_orphan_backup()
        self.session.config_existed = self.session.config_path.exists()
        self.session._prepare_current_backup()

    def test_orphan_backup_restores_user_config_yaml(self) -> None:
        self.session.config_path.write_text(
            "# 用户注释\nnotify_serverchan_enable: true\n", encoding="utf-8"
        )
        self.session.config_existed = True
        self._begin_session()

        # MAS 补丁写入后进程被杀，close() 没跑
        self.session.config_path.write_text(
            "notify_serverchan_enable: false\n", encoding="utf-8"
        )
        self.assertTrue(self.session.backup_path.exists())

        self.session.config_existed = self.session.config_path.exists()
        self._begin_session()

        self.assertEqual(
            self.session.config_path.read_text(encoding="utf-8"),
            "# 用户注释\nnotify_serverchan_enable: true\n",
        )
        self.assertEqual(
            self.session.backup_path.read_text(encoding="utf-8"),
            "# 用户注释\nnotify_serverchan_enable: true\n",
        )

    def test_orphan_recovery_removes_config_that_did_not_exist_before(self) -> None:
        self.session.config_existed = False
        self._begin_session()

        self.assertFalse(self.session.backup_path.exists())
        state = json.loads(self.session.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["schema_version"], m7a_runtime.M7A_BACKUP_STATE_VERSION)
        self.assertTrue(state["backup_complete"])
        self.assertFalse(state["config_existed"])

        # MAS 运行期间生成了 config.yaml，然后进程被杀
        self.session.config_path.write_text("generated: true\n", encoding="utf-8")

        self.session.config_existed = self.session.config_path.exists()
        self._begin_session()

        self.assertFalse(self.session.config_path.exists())

    def test_close_clears_backup_and_state(self) -> None:
        self.session.config_path.write_text("original: 1\n", encoding="utf-8")
        self.session.config_existed = True
        self._begin_session()

        self.session._restore_config(self.session.config_existed)
        self.session.backup_path.unlink()
        self.session.state_path.unlink()

        self.assertFalse(self.session.backup_path.exists())
        self.assertFalse(self.session.state_path.exists())
        self.assertEqual(
            self.session.config_path.read_text(encoding="utf-8"), "original: 1\n"
        )

    def test_orphan_restore_uses_state_config_path_after_script_path_changes(self) -> None:
        old_root = self.root / "M7A-old"
        new_root = self.root / "M7A-new"
        old_root.mkdir()
        new_root.mkdir()
        old_config = old_root / "config.yaml"
        new_config = new_root / "config.yaml"
        old_config.write_text("old_original: true\n", encoding="utf-8")
        new_config.write_text("new_original: true\n", encoding="utf-8")

        self.session.config_path = old_config
        self._begin_session()
        old_config.write_text("old_mas_patched: true\n", encoding="utf-8")

        self.session.config_path = new_config
        self.session._backup_active = False
        self._begin_session()

        self.assertEqual(
            old_config.read_text(encoding="utf-8"),
            "old_original: true\n",
        )
        self.assertEqual(
            new_config.read_text(encoding="utf-8"),
            "new_original: true\n",
        )
        self.assertEqual(
            self.session.backup_path.read_text(encoding="utf-8"),
            "new_original: true\n",
        )
        state = json.loads(self.session.state_path.read_text(encoding="utf-8"))
        self.assertEqual(
            Path(state["config_path"]),
            new_config.resolve(strict=False),
        )

    def test_missing_state_quarantines_backup_without_touching_config(self) -> None:
        self.session.backup_path.write_text("original: true\n", encoding="utf-8")
        self.session.config_path.write_text("mas_patched: true\n", encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "缺少完整 state"):
            self.session._recover_orphan_backup()

        self.assertEqual(
            self.session.config_path.read_text(encoding="utf-8"),
            "mas_patched: true\n",
        )
        quarantines = list(
            self.session.backup_path.parent.glob("M7A-session-config.yaml.orphan-*")
        )
        self.assertEqual(len(quarantines), 1)
        self.assertEqual(
            (quarantines[0] / self.session.backup_path.name).read_text(
                encoding="utf-8"
            ),
            "original: true\n",
        )

    def test_missing_backup_quarantines_state_instead_of_deleting_it(self) -> None:
        self.session.config_path.write_text("mas_patched: true\n", encoding="utf-8")
        self.session.config_existed = True
        self.session._write_state()

        with self.assertRaisesRegex(RuntimeError, "完整备份缺失"):
            self.session._recover_orphan_backup()

        quarantines = list(
            self.session.backup_path.parent.glob("M7A-session-config.yaml.orphan-*")
        )
        self.assertEqual(len(quarantines), 1)
        quarantined_state = quarantines[0] / self.session.state_path.name
        self.assertTrue(quarantined_state.is_file())
        self.assertFalse(self.session.state_path.exists())
        self.assertEqual(
            self.session.config_path.read_text(encoding="utf-8"),
            "mas_patched: true\n",
        )

    def test_corrupt_state_quarantines_all_existing_evidence(self) -> None:
        self.session.backup_path.write_text("original: true\n", encoding="utf-8")
        self.session.state_path.write_text("{broken", encoding="utf-8")
        self.session.config_path.write_text("mas_patched: true\n", encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "state 不可读"):
            self.session._recover_orphan_backup()

        quarantines = list(
            self.session.backup_path.parent.glob("M7A-session-config.yaml.orphan-*")
        )
        self.assertEqual(len(quarantines), 1)
        self.assertTrue((quarantines[0] / self.session.backup_path.name).is_file())
        self.assertTrue((quarantines[0] / self.session.state_path.name).is_file())
        self.assertEqual(
            self.session.config_path.read_text(encoding="utf-8"),
            "mas_patched: true\n",
        )

    async def test_recovery_failure_aborts_session_before_new_backup(self) -> None:
        """M7A 恢复失败后异常清理不能再次覆盖隔离结果或启动会话。"""

        script_id = "m7a-recovery-failure"
        backup_path = (
            self.root / "data" / script_id / "Temp" / "M7A-session-config.yaml"
        )
        backup_path.parent.mkdir(parents=True)
        backup_path.write_text("original: true\n", encoding="utf-8")
        state_path = backup_path.with_name(f"{backup_path.name}.state.json")
        state_path.write_text(
            json.dumps(
                {
                    "schema_version": m7a_runtime.M7A_BACKUP_STATE_VERSION,
                    "backup_complete": True,
                    "config_path": str(self.session.config_path),
                    "config_existed": True,
                }
            ),
            encoding="utf-8",
        )
        self.session.config_path.write_text("mas_patched: true\n", encoding="utf-8")

        account_switcher = SimpleNamespace(
            recover_game_window_if_screenshot_blocked=lambda line: None
        )
        coordinator = SimpleNamespace(
            _account_switcher=account_switcher,
            runtime=SimpleNamespace(m7a_runner=None),
        )
        script_config = Mock()
        script_config.get.return_value = str(self.script_root)

        with (
            patch.object(m7a_runtime.Path, "cwd", return_value=self.root),
            patch.object(
                M7AControllerSessionImpl,
                "_restore_config",
                side_effect=RuntimeError("simulated M7A restore failure"),
            ) as restore_config,
            patch.object(
                M7AControllerSessionImpl, "cancel", new_callable=AsyncMock
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "M7A 残留备份恢复失败.*simulated M7A restore failure",
            ):
                await M7AControllerSessionImpl.create(
                    script_id=script_id,
                    script_config=script_config,
                    log=lambda message: None,
                    coordinator=coordinator,
                )

        restore_config.assert_called_once_with(
            True,
            config_path=self.session.config_path.resolve(strict=False),
        )
        self.assertFalse(backup_path.exists())
        quarantines = list(backup_path.parent.glob("M7A-session-config.yaml.orphan-*"))
        self.assertEqual(len(quarantines), 1)
        self.assertEqual(
            (quarantines[0] / backup_path.name).read_text(encoding="utf-8"),
            "original: true\n",
        )
        self.assertEqual(
            self.session.config_path.read_text(encoding="utf-8"),
            "mas_patched: true\n",
        )
        self.assertFalse(state_path.exists())
        self.assertTrue((quarantines[0] / state_path.name).is_file())
        self.assertIsNone(coordinator.runtime.m7a_runner)


if __name__ == "__main__":
    unittest.main()
