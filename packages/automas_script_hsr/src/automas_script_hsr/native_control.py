from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .contracts import HSRConfiguratorSession, HSREngine


@dataclass(frozen=True, slots=True)
class HSRDirectControlSettings:
    enabled: bool
    engine: HSREngine
    timeout_seconds: int


@dataclass(frozen=True, slots=True)
class HSRUserControlSettings:
    """Resolved control mode for one HSR user."""

    mode: Literal["managed", "direct"]
    engines: tuple[HSREngine, ...]
    timeout_seconds: int


def _config_value(config: Any, group: str, key: str, default: Any) -> Any:
    if isinstance(config, dict):
        section = config.get(group)
        if isinstance(section, dict):
            return section.get(key, default)
        return default
    try:
        value = config.get(group, key)
    except (AttributeError, KeyError, TypeError):
        section = getattr(config, group, None)
        value = getattr(section, key, default)
    return default if value is None else value


def resolve_direct_control(config: Any) -> HSRDirectControlSettings:
    raw_engine = str(_config_value(config, "Control", "Engine", "SRA")).upper()
    engine: HSREngine = "M7A" if raw_engine == "M7A" else "SRA"
    try:
        timeout_minutes = int(
            _config_value(config, "Control", "TimeoutMinutes", 120)
        )
    except (TypeError, ValueError):
        timeout_minutes = 120
    timeout_minutes = max(1, min(timeout_minutes, 1440))
    return HSRDirectControlSettings(
        enabled=bool(_config_value(config, "Control", "Direct", False)),
        engine=engine,
        timeout_seconds=timeout_minutes * 60,
    )


def resolve_user_control(
    user_config: Any,
    *,
    script_config: Any | None = None,
) -> HSRUserControlSettings:
    """Resolve per-user managed/direct mode and selected native engines."""

    raw_mode = str(_config_value(user_config, "Control", "Mode", "managed"))
    mode: Literal["managed", "direct"] = (
        "direct" if raw_mode.strip().lower() == "direct" else "managed"
    )
    engines = tuple(
        engine
        for engine in ("SRA", "M7A")
        if bool(_config_value(user_config, "Control", engine, False))
    )
    try:
        timeout_minutes = int(
            _config_value(script_config, "Control", "TimeoutMinutes", 120)
            if script_config is not None
            else 120
        )
    except (TypeError, ValueError):
        timeout_minutes = 120
    timeout_minutes = max(1, min(timeout_minutes, 1440))
    return HSRUserControlSettings(
        mode=mode,
        engines=engines,  # type: ignore[arg-type]
        timeout_seconds=timeout_minutes * 60,
    )


def get_user_direct_config(user_config: Any, engine: HSREngine) -> str:
    """Read one decrypted per-user native snapshot without logging its content."""

    value = _config_value(user_config, "Direct", f"{engine}Config", "")
    return str(value or "")


class HSRConfiguratorProcessSession(HSRConfiguratorSession):
    """Own exactly one configurator process started by AUTO-MAS."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process
        self._closed = False

    @property
    def pid(self) -> int | None:
        return self._process.pid

    @property
    def running(self) -> bool:
        return self._process.returncode is None

    async def wait(self) -> int:
        return int(await self._process.wait())

    async def close(self) -> None:
        if self._closed:
            return
        if self.running:
            try:
                self._process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(self._process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                try:
                    self._process.kill()
                except ProcessLookupError:
                    pass
                await self._process.wait()
        self._closed = True


async def open_configurator_process(
    executable: str | Path,
    *,
    cwd: str | Path,
) -> HSRConfiguratorProcessSession:
    executable_path = Path(executable)
    if not executable_path.is_file():
        raise FileNotFoundError(f"原生配置器不存在：{executable_path}")
    process = await asyncio.create_subprocess_exec(
        str(executable_path),
        cwd=str(Path(cwd)),
    )
    return HSRConfiguratorProcessSession(process)


__all__ = [
    "HSRConfiguratorProcessSession",
    "HSRDirectControlSettings",
    "HSRUserControlSettings",
    "get_user_direct_config",
    "open_configurator_process",
    "resolve_direct_control",
    "resolve_user_control",
]
