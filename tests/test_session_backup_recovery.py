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
from unittest.mock import patch

# 复用已有的宿主 app 包 mock（这两个模块在 import 时即安装 mock）。
import test_m7a_cultivation_target as _mock_host_m7a  # noqa: F401
import test_sra_cultivation_target as _mock_host_sra  # noqa: F401

from automas_hsr_adapter_m7a.runtime import M7AControllerSessionImpl
from automas_hsr_adapter_sra import runtime as sra_runtime
from automas_hsr_adapter_sra.runtime import (
    SRA_BACKUP_MANIFEST_NAME,
    SRAControllerSessionImpl,
)


def _make_sra_session(backup_root: Path) -> SRAControllerSessionImpl:
    """只装配备份/恢复路径所需的属性。

    完整 __init__ 需要 coordinator / SRA 进程注册表，而备份恢复逻辑与它们无关；
    走 create() 还会触碰真实 %APPDATA%\\SRA 并改写用户通知设置。
    """

    session = object.__new__(SRAControllerSessionImpl)
    session._backup_root = backup_root
    session._backup_targets = []
    session.log = lambda message: None
    return session


def _make_m7a_session(root: Path, script_root: Path) -> M7AControllerSessionImpl:
    session = object.__new__(M7AControllerSessionImpl)
    session.config_path = script_root / "config.yaml"
    session.backup_path = root / "M7A-session-config.yaml"
    session.state_path = session.backup_path.with_name(
        f"{session.backup_path.name}.state.json"
    )
    session.log = lambda message: None
    return session


class SRAOrphanBackupTests(unittest.TestCase):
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

    def test_orphan_without_manifest_is_best_effort_restored(self) -> None:
        """更早版本留下的、没有清单的残留备份也要尽力恢复，不能直接删。"""

        self._write_app_data("ORIGINAL-SETTINGS", "ORIGINAL-CACHE", "ORIGINAL-USER")
        self._backup()
        (self.backup_root / SRA_BACKUP_MANIFEST_NAME).unlink()
        (self.app_data / "settings.json").write_text("MAS-PATCHED", encoding="utf-8")

        self._backup()

        self.assertEqual(
            (self.app_data / "settings.json").read_text(encoding="utf-8"),
            "ORIGINAL-SETTINGS",
        )

    def test_restore_clears_backup_root(self) -> None:
        """正常收尾后备份目录必须消失，否则下一轮会误判成残留。"""

        self._write_app_data("A", "B", "C")
        session = self._backup()
        session._restore_app_data()

        self.assertFalse(self.backup_root.exists())
        self.assertEqual(session._backup_targets, [])


class M7AOrphanBackupTests(unittest.TestCase):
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
        if self.session.state_path.exists() or self.session.backup_path.exists():
            self.session._recover_orphan_backup()
            self.session.config_existed = self.session.config_path.exists()
        if self.session.config_existed:
            import shutil

            shutil.copy2(self.session.config_path, self.session.backup_path)
        elif self.session.backup_path.exists():
            self.session.backup_path.unlink()
        self.session._write_state()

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


if __name__ == "__main__":
    unittest.main()
