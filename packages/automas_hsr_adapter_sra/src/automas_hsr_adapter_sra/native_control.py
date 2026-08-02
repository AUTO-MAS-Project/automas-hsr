from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any

from automas_script_hsr import (
    HSRNativeConfigOption,
    HSRNativeControlSnapshot,
    HSRRunResult,
)
from automas_script_hsr.native_control import open_configurator_process

from .runner import SRAProcessRegistry, get_sra_app_data_dir, run_sra_config


DEFAULT_SRA_CONFIG = "Default"


def _sra_path_text(script_config: Any) -> str:
    return str(script_config.get("SRA", "Path") or "").strip()


def _sra_root(script_config: Any) -> Path:
    return Path(_sra_path_text(script_config))


def _selected_config(script_config: Any) -> str:
    return str(script_config.get("SRA", "Config") or "").strip() or DEFAULT_SRA_CONFIG


def _native_configs() -> tuple[HSRNativeConfigOption, ...]:
    config_root = get_sra_app_data_dir() / "configs"
    if not config_root.is_dir():
        return ()
    return tuple(
        HSRNativeConfigOption(
            id=path.stem,
            label=path.stem,
            path=str(path),
        )
        for path in sorted(config_root.glob("*.json"), key=lambda item: item.name.casefold())
        if path.is_file()
    )


class SRADirectControlSession:
    def __init__(
        self,
        *,
        executable: Path,
        config_path: Path,
        temporary: tempfile.TemporaryDirectory[str] | None,
        log,
    ) -> None:
        self._executable = executable
        self._config_path = config_path
        self._temporary = temporary
        self._log = log
        self._process_registry = SRAProcessRegistry()
        self._closed = False

    async def run(self, timeout_seconds: int) -> HSRRunResult:
        result = await run_sra_config(
            self._executable,
            self._config_path,
            timeout=timeout_seconds,
            process_registry=self._process_registry,
            log_callback=self._log,
        )
        return HSRRunResult.from_native(
            result,
            default_summary="SRA 原生配置执行完成",
            default_error="SRA 原生配置执行失败",
        )

    async def cancel(self) -> None:
        await self._process_registry.terminate_current_process()

    async def close(self) -> None:
        if self._closed:
            return
        await self.cancel()
        await self._process_registry.clear()
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None
        self._closed = True


def _validate_direct_config(config_content: str) -> None:
    try:
        config = json.loads(config_content)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"SRA 用户快照不是有效 JSON：{exc}") from exc
    if not isinstance(config, dict):
        raise ValueError("SRA 用户快照顶层必须是对象")


class SRANativeControlProvider:
    engine = "SRA"

    def export_config(self, script_config: Any) -> tuple[Path, str]:
        """Return the selected native JSON for encrypted per-user import."""

        snapshot = self.inspect(script_config)
        if not snapshot.direct_run_ready:
            raise RuntimeError(snapshot.direct_run_reason)
        selected_path = next(
            Path(item.path)
            for item in snapshot.configs
            if item.id == snapshot.selected_config
        )
        content = selected_path.read_text(encoding="utf-8-sig")
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            raise ValueError(f"SRA 原生配置顶层必须是对象：{selected_path}")
        return selected_path, content

    def inspect(self, script_config: Any) -> HSRNativeControlSnapshot:
        root = _sra_root(script_config)
        launcher = root / "SRA.exe"
        cli = root / "SRA-cli.exe"
        configs = _native_configs()
        selected = _selected_config(script_config)
        selected_path = next(
            (Path(item.path) for item in configs if item.id == selected),
            None,
        )

        if not _sra_path_text(script_config):
            configurator_reason = "请先设置 SRA 路径"
            direct_run_reason = configurator_reason
        else:
            configurator_reason = (
                "" if launcher.is_file() else f"SRA 路径中未找到 SRA.exe：{launcher}"
            )
            if not cli.is_file():
                direct_run_reason = f"SRA 路径中未找到 SRA-cli.exe：{cli}"
            elif not configs:
                direct_run_reason = "SRA 尚无原生配置，请先打开 SRA 完成配置"
            elif selected_path is None or not selected_path.is_file():
                direct_run_reason = f"SRA 原生配置不存在或已更名：{selected}"
            else:
                direct_run_reason = ""

        return HSRNativeControlSnapshot(
            engine="SRA",
            configurator_ready=not configurator_reason,
            direct_run_ready=not direct_run_reason,
            configurator_reason=configurator_reason,
            direct_run_reason=direct_run_reason,
            launcher_path=str(launcher),
            selected_config=selected,
            configs=configs,
        )

    async def open_configurator(self, *, script_config: Any, log):
        snapshot = self.inspect(script_config)
        if not snapshot.configurator_ready:
            raise RuntimeError(snapshot.configurator_reason)
        log("正在打开 SRA 原生配置器")
        root = _sra_root(script_config)
        return await open_configurator_process(root / "SRA.exe", cwd=root)

    async def open_direct_session(
        self,
        *,
        script_config: Any,
        config_content: str,
        session_id: str,
        log,
    ):
        root = _sra_root(script_config)
        executable = root / "SRA-cli.exe"
        if not executable.is_file():
            raise FileNotFoundError(f"SRA 路径中未找到 SRA-cli.exe：{executable}")

        _validate_direct_config(config_content)
        safe_id = re.sub(r"[^A-Za-z0-9_-]+", "-", session_id).strip("-") or "user"
        temporary = tempfile.TemporaryDirectory(prefix=f"automas-sra-{safe_id[:32]}-")
        config_path = Path(temporary.name) / "config.json"
        try:
            config_path.write_bytes(config_content.encode("utf-8"))
        except Exception:
            temporary.cleanup()
            raise
        log(
            "SRA 将原样执行当前用户导入的隔离配置快照；"
            "MAS 只负责外部游戏与脚本进程生命周期"
        )
        return SRADirectControlSession(
            executable=executable,
            config_path=config_path,
            temporary=temporary,
            log=log,
        )


__all__ = ["SRANativeControlProvider"]
