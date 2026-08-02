from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Iterable


_PATH_LOCKS: dict[str, asyncio.Lock] = {}


class HSRExternalPathBusyError(RuntimeError):
    """Raised when an upstream installation is already in use."""


def _normalized_path_keys(paths: Iterable[str | Path]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                str(Path(path).expanduser().resolve()).casefold()
                for path in paths
                if str(path).strip()
            }
        )
    )


async def acquire_external_path_locks(
    paths: Iterable[str | Path],
    *,
    wait: bool = True,
) -> list[asyncio.Lock]:
    """Acquire deterministic per-upstream-root locks for one HSR run."""

    keys = _normalized_path_keys(paths)
    locks = [_PATH_LOCKS.setdefault(key, asyncio.Lock()) for key in keys]
    if not wait:
        busy = [key for key, lock in zip(keys, locks, strict=True) if lock.locked()]
        if busy:
            raise HSRExternalPathBusyError(
                "HSR 原生配置器或任务正在使用外部脚本目录，请先结束当前会话"
            )

    acquired: list[asyncio.Lock] = []
    try:
        for lock in locks:
            await lock.acquire()
            acquired.append(lock)
        return acquired
    except BaseException:
        release_external_path_locks(acquired)
        raise


def release_external_path_locks(locks: Iterable[asyncio.Lock]) -> None:
    for lock in reversed(tuple(locks)):
        if lock.locked():
            lock.release()
