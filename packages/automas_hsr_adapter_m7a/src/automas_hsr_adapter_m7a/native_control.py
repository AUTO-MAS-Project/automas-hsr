from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import yaml

from automas_script_hsr import (
    HSRNativeConfigOption,
    HSRNativeControlSnapshot,
    HSRRunResult,
)
from automas_script_hsr.native_control import open_configurator_process

from .runner import M7ARunner


def _m7a_path_text(script_config: Any) -> str:
    return str(script_config.get("M7A", "Path") or "").strip()


def _m7a_root(script_config: Any) -> Path:
    return Path(_m7a_path_text(script_config))


class M7ADirectControlSession:
    def __init__(
        self,
        *,
        root: Path,
        config_content: str,
        session_id: str,
        log,
    ) -> None:
        self._source_root = root
        self._config_content = config_content
        self._session_id = session_id
        self._log = log
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self._runner: M7ARunner | None = None
        self._closed = False

    def _create_isolated_root(self) -> Path:
        """Create an overlay that gives M7A its own config.yaml without a backup."""

        try:
            config = yaml.safe_load(self._config_content) or {}
        except yaml.YAMLError as exc:
            raise ValueError(f"三月七助手用户快照不是有效 YAML：{exc}") from exc
        if not isinstance(config, dict):
            raise ValueError("三月七助手用户快照顶层必须是对象")

        safe_id = re.sub(r"[^A-Za-z0-9_-]+", "-", self._session_id).strip("-")
        self._temporary = tempfile.TemporaryDirectory(
            prefix=f"automas-m7a-{(safe_id or 'user')[:32]}-"
        )
        isolated_root = Path(self._temporary.name)
        try:
            for source in self._source_root.iterdir():
                if source.name.casefold() == "config.yaml":
                    continue
                target = isolated_root / source.name
                if source.is_dir():
                    target.symlink_to(source.resolve(), target_is_directory=True)
                elif source.is_file():
                    # The system temp directory may live on another volume, so
                    # a hard link is not portable here.  Root files are small
                    # enough to copy; large asset trees remain directory links.
                    shutil.copy2(source, target)
            (isolated_root / "config.yaml").write_bytes(
                self._config_content.encode("utf-8")
            )
        except OSError as exc:
            self._temporary.cleanup()
            self._temporary = None
            raise RuntimeError(
                "无法为三月七助手建立隔离配置目录；Windows 需要允许创建目录符号链接"
            ) from exc
        except Exception:
            self._temporary.cleanup()
            self._temporary = None
            raise
        return isolated_root

    async def run(self, timeout_seconds: int) -> HSRRunResult:
        isolated_root = self._create_isolated_root()
        self._runner = M7ARunner(isolated_root, log_callback=self._log)
        self._log(
            "三月七助手将从隔离启动目录原样读取当前用户 config.yaml；"
            "MAS 只负责外部游戏与脚本进程生命周期"
        )
        result = await self._runner.run_task("main", timeout=timeout_seconds)
        return HSRRunResult.from_native(
            result,
            default_summary="三月七助手原生配置执行完成",
            default_error="三月七助手原生配置执行失败",
        )

    async def cancel(self) -> None:
        if self._runner is not None:
            await self._runner.terminate_current_process()

    async def close(self) -> None:
        if self._closed:
            return
        await self.cancel()
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None
        self._closed = True


class M7ANativeControlProvider:
    engine = "M7A"

    def export_config(self, script_config: Any) -> tuple[Path, str]:
        """Return config.yaml for encrypted per-user import."""

        snapshot = self.inspect(script_config)
        if not snapshot.direct_run_ready:
            raise RuntimeError(snapshot.direct_run_reason)
        config_path = _m7a_root(script_config) / "config.yaml"
        content = config_path.read_text(encoding="utf-8-sig")
        parsed = yaml.safe_load(content) or {}
        if not isinstance(parsed, dict):
            raise ValueError(f"三月七助手 config.yaml 顶层必须是对象：{config_path}")
        return config_path, content

    def inspect(self, script_config: Any) -> HSRNativeControlSnapshot:
        root = _m7a_root(script_config)
        launcher = root / "March7th Launcher.exe"
        executable = root / "March7th Assistant.exe"
        config_path = root / "config.yaml"

        if not _m7a_path_text(script_config):
            configurator_reason = "请先设置三月七助手路径"
            direct_run_reason = configurator_reason
        else:
            configurator_reason = (
                ""
                if launcher.is_file()
                else f"三月七助手路径中未找到 March7th Launcher.exe：{launcher}"
            )
            if not executable.is_file():
                direct_run_reason = (
                    "三月七助手路径中未找到 March7th Assistant.exe："
                    f"{executable}"
                )
            elif not config_path.is_file():
                direct_run_reason = (
                    f"三月七助手原生配置不存在：{config_path}，请先打开配置器"
                )
            else:
                direct_run_reason = ""

        configs = (
            (
                HSRNativeConfigOption(
                    id="config.yaml",
                    label="config.yaml",
                    path=str(config_path),
                ),
            )
            if config_path.is_file()
            else ()
        )
        return HSRNativeControlSnapshot(
            engine="M7A",
            configurator_ready=not configurator_reason,
            direct_run_ready=not direct_run_reason,
            configurator_reason=configurator_reason,
            direct_run_reason=direct_run_reason,
            launcher_path=str(launcher),
            selected_config="config.yaml" if configs else "",
            configs=configs,
        )

    async def open_configurator(self, *, script_config: Any, log):
        snapshot = self.inspect(script_config)
        if not snapshot.configurator_ready:
            raise RuntimeError(snapshot.configurator_reason)
        log("正在打开三月七助手原生配置器")
        root = _m7a_root(script_config)
        return await open_configurator_process(
            root / "March7th Launcher.exe",
            cwd=root,
        )

    async def open_direct_session(
        self,
        *,
        script_config: Any,
        config_content: str,
        session_id: str,
        log,
    ):
        root = _m7a_root(script_config)
        executable = root / "March7th Assistant.exe"
        if not executable.is_file():
            raise FileNotFoundError(
                f"三月七助手路径中未找到 March7th Assistant.exe：{executable}"
            )
        if not config_content.strip():
            raise ValueError("当前用户尚未导入三月七助手 config.yaml 快照")
        return M7ADirectControlSession(
            root=root,
            config_content=config_content,
            session_id=session_id,
            log=log,
        )


__all__ = ["M7ANativeControlProvider"]
