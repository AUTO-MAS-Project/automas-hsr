from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from app.utils import get_logger

from automas_script_hsr.contracts import HSRRunRequest, HSRRunResult
from automas_script_hsr.runtime.tasks import get_module

from .control import HSRSRAControl
from .runner import (
    SRAProcessRegistry,
    cleanup_sra_temp_config,
    disable_sra_windows_notifications,
    get_sra_app_data_dir,
)


logger = get_logger("HSR SRA 会话")

SRA_BACKUP_ENTRY_NAMES = ("settings.json", "cache.json", "configs")
SRA_BACKUP_MANIFEST_NAME = "_mas-session-manifest.json"
SRA_BACKUP_MANIFEST_VERSION = 1


def _canonical_path(path: Path) -> str:
    return os.path.normcase(str(path.expanduser().resolve(strict=False)))


def _sra_quarantine_path(backup_root: Path) -> Path:
    return backup_root.with_name(
        f"{backup_root.name}.orphan-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    )


def _preflight_backup_targets(targets: list[tuple[Path, Path, bool]]) -> None:
    """在改动任何 AppData 前验证整组备份，拒绝已知缺项和不一致状态。"""

    seen_sources: set[str] = set()
    seen_backups: set[str] = set()
    errors: list[str] = []
    for source, backup, existed in targets:
        source_key = _canonical_path(source)
        backup_key = _canonical_path(backup)
        if source_key in seen_sources:
            errors.append(f"重复恢复目标: {source}")
        if backup_key in seen_backups:
            errors.append(f"重复备份来源: {backup}")
        seen_sources.add(source_key)
        seen_backups.add(backup_key)

        if source_key == backup_key:
            errors.append(f"恢复目标与备份路径相同: {source}")
            continue
        if backup.is_symlink():
            errors.append(f"备份不能是符号链接: {backup}")
            continue
        if existed:
            if not backup.exists():
                errors.append(f"SRA AppData 备份不存在: {backup}")
            elif not (backup.is_file() or backup.is_dir()):
                errors.append(f"SRA AppData 备份类型无效: {backup}")
        elif backup.exists():
            errors.append(f"清单声明原项不存在，但发现多余备份: {backup}")

    if errors:
        raise RuntimeError("；".join(errors))


def restore_backup_targets(targets: list[tuple[Path, Path, bool]]) -> None:
    """完整预检后按 (源, 备份, 原本是否存在) 三元组回滚 SRA AppData。"""

    _preflight_backup_targets(targets)
    errors: list[str] = []
    for source, backup, existed in reversed(targets):
        try:
            if not existed:
                if source.is_dir():
                    shutil.rmtree(source)
                elif source.exists():
                    source.unlink()
                continue

            if not backup.exists():
                raise RuntimeError(f"SRA AppData 备份不存在: {backup}")
            source.parent.mkdir(parents=True, exist_ok=True)
            temp_path = source.with_name(f"{source.name}.restore.tmp")
            if temp_path.is_dir():
                shutil.rmtree(temp_path)
            elif temp_path.exists():
                temp_path.unlink()
            if backup.is_dir():
                shutil.copytree(backup, temp_path)
            else:
                shutil.copy2(backup, temp_path)
            if source.is_dir():
                shutil.rmtree(source)
            elif source.exists():
                source.unlink()
            temp_path.replace(source)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{source}: {exc}")

    if errors:
        raise RuntimeError("；".join(errors))


def write_sra_backup_manifest(
    backup_root: Path,
    app_data: Path,
    entries: list[tuple[str, bool]],
) -> None:
    """记录本轮备份覆盖了哪些条目、这些条目备份前是否存在。

    没有这份清单，崩溃后重启就无法区分「该条目原本不存在」和「备份不完整」，
    也就无法把 MAS 运行期新建出来的文件删回去。
    """

    backup_root.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": SRA_BACKUP_MANIFEST_VERSION,
        "app_data": str(app_data),
        "entries": [{"name": name, "existed": existed} for name, existed in entries],
    }
    manifest_path = backup_root / SRA_BACKUP_MANIFEST_NAME
    preparing_path = manifest_path.with_name(f"{manifest_path.name}.preparing")
    preparing_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    preparing_path.replace(manifest_path)


def load_orphan_backup_targets(
    backup_root: Path,
    app_data: Path,
) -> list[tuple[Path, Path, bool]]:
    """从残留备份目录还原出可回滚的目标列表。

    只有完整、版本正确且路径身份一致的清单才允许恢复。
    缺失、损坏或不完整清单由调用方整体隔离并中止，不能猜测恢复。
    """

    manifest_path = backup_root / SRA_BACKUP_MANIFEST_NAME
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise RuntimeError("SRA 残留备份缺少完整清单")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError(f"SRA 残留备份清单不可读: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("SRA 残留备份清单必须是对象")
    if payload.get("schema_version") != SRA_BACKUP_MANIFEST_VERSION:
        raise RuntimeError("SRA 残留备份清单版本不受支持")
    raw_app_data = payload.get("app_data")
    if not isinstance(raw_app_data, str) or not raw_app_data.strip():
        raise RuntimeError("SRA 残留备份清单缺少 AppData 路径")
    if _canonical_path(Path(raw_app_data)) != _canonical_path(app_data):
        raise RuntimeError(f"SRA 残留备份属于其他 AppData 路径: {raw_app_data}")

    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list):
        raise RuntimeError("SRA 残留备份清单 entries 必须是列表")
    entries: dict[str, bool] = {}
    for item in raw_entries:
        if not isinstance(item, dict):
            raise RuntimeError("SRA 残留备份清单 entry 必须是对象")
        name = item.get("name")
        existed = item.get("existed")
        if name not in SRA_BACKUP_ENTRY_NAMES or not isinstance(existed, bool):
            raise RuntimeError("SRA 残留备份清单 entry 无效")
        if name in entries:
            raise RuntimeError(f"SRA 残留备份清单包含重复条目: {name}")
        entries[name] = existed
    if set(entries) != set(SRA_BACKUP_ENTRY_NAMES):
        raise RuntimeError("SRA 残留备份清单条目不完整")

    targets = [
        (app_data / name, backup_root / name, entries[name])
        for name in SRA_BACKUP_ENTRY_NAMES
    ]
    _preflight_backup_targets(targets)
    return targets


class SRAControllerSessionImpl:
    """Isolated SRA controller session used by the HSR orchestrator."""

    def __init__(self, *, script_id: str, script_config: Any, log, coordinator: Any):
        self.script_id = script_id
        self.script_config = script_config
        self.log = log
        self.coordinator = coordinator
        self.process_registry = SRAProcessRegistry()
        self.temp_files: list[Path] = []
        self._backup_root = Path.cwd() / "data" / script_id / "Temp" / "SRA-session"
        self._backup_targets: list[tuple[Path, Path, bool]] = []
        self._backup_active = False
        self._restored = False
        self._closed = False
        self.control = HSRSRAControl(
            script_config=script_config,
            account_switcher=coordinator._account_switcher,
            process_registry=self.process_registry,
            append_log=log,
        )

    @classmethod
    async def create(cls, **kwargs) -> "SRAControllerSessionImpl":
        session = cls(**kwargs)
        try:
            session._backup_app_data()
            disable_sra_windows_notifications()
            coordinator = session.coordinator
            coordinator.runtime.sra_process_registry = session.process_registry
            return session
        except Exception as setup_error:
            try:
                await session.close()
            except Exception as cleanup_error:
                raise ExceptionGroup(
                    "SRA session setup and cleanup both failed",
                    [setup_error, cleanup_error],
                ) from setup_error
            raise

    async def run(self, request: HSRRunRequest) -> HSRRunResult:
        root = Path(str(self.script_config.get("SRA", "Path") or ""))
        if request.task.key == "StartGame":
            item = self.control.create_start_item(
                user_cfg=request.user_config,
                user_name=request.user_name,
                uid=request.user_id,
                phase=request.task.phase,
                timeout_seconds=request.timeout_seconds,
                sra_exe_path=root / "SRA-cli.exe",
                script_id=request.script_id,
                temp_files=self.temp_files,
            )
            return HSRRunResult.from_native(
                await item.run(),
                default_summary="SRA 登录/切号完成",
                default_error="SRA 登录/切号失败",
            )

        module = get_module(request.task.key)
        if module is None or module.sra_task is None:
            return HSRRunResult(status="skipped", summary="SRA 不提供该任务")
        item = self.control.create_module_item(
            user_cfg=request.user_config,
            user_name=request.user_name,
            uid=request.user_id,
            module=module,
            timeout_seconds=request.timeout_seconds,
            sra_exe_path=root / "SRA-cli.exe",
            script_id=request.script_id,
            temp_files=self.temp_files,
            daily_eow_enabled=bool(request.extra.get("daily_eow_enabled")),
            redeem_codes_enabled=bool(
                request.extra.get("redeem_codes_enabled", True)
            ),
        )
        if item is None:
            return HSRRunResult(status="skipped", summary="SRA 任务无可执行内容")
        return HSRRunResult.from_native(
            await item.run(),
            default_summary="SRA 任务完成",
            default_error="SRA 任务失败",
        )

    async def cancel(self) -> None:
        await self.process_registry.terminate_current_process()

    async def close(self) -> None:
        if self._closed:
            return

        errors: list[str] = []
        try:
            await self.cancel()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"停止 SRA 子进程失败: {exc}")
        for path in self.temp_files:
            try:
                cleanup_sra_temp_config(path)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"清理 SRA 临时配置失败({path}): {exc}")
        if self._backup_active and not self._restored:
            try:
                self._restore_app_data()
                self._restored = True
            except Exception as exc:  # noqa: BLE001
                errors.append(f"恢复 SRA AppData 失败: {exc}")

        if errors:
            raise RuntimeError("；".join(errors))
        self._closed = True

    def _recover_orphan_backup(self, app_data: Path) -> None:
        """上一轮会话没有正常收尾（进程被杀 / 断电）时，先把残留备份恢复回去。

        绝不能像以前那样直接 rmtree：那会把唯一一份完好的用户配置删掉，
        并把 MAS 改过的污染状态固化成新基准，用户再也拿不回原始配置。
        """

        logger.warning(
            f"检测到 SRA 会话残留备份：{self._backup_root}，"
            "说明上一轮任务未正常收尾，先执行恢复再建立本轮备份"
        )
        self.log(
            "检测到上一轮 SRA 会话未正常收尾，正在从残留备份恢复 SRA AppData"
        )
        try:
            restore_backup_targets(
                load_orphan_backup_targets(self._backup_root, app_data)
            )
        except Exception as exc:  # noqa: BLE001
            quarantine = _sra_quarantine_path(self._backup_root)
            try:
                self._backup_root.replace(quarantine)
            except OSError as move_error:  # noqa: BLE001
                logger.error(f"SRA 残留备份既无法恢复也无法另存：{move_error}")
                raise RuntimeError(
                    f"SRA 残留备份恢复失败且无法隔离：{exc}；{move_error}"
                ) from exc
            logger.error(
                f"SRA 残留备份恢复失败：{exc}；已另存到 {quarantine}，请手动核对"
            )
            self.log(
                f"SRA 残留备份恢复失败，已另存到 {quarantine}，请手动核对后再运行"
            )
            raise RuntimeError(
                f"SRA 残留备份恢复失败，已另存到 {quarantine}，"
                f"本轮会话已中止：{exc}"
            ) from exc

        shutil.rmtree(self._backup_root, ignore_errors=True)
        logger.warning("SRA AppData 已从残留备份恢复完成")
        self.log("SRA AppData 已从上一轮残留备份恢复完成")

    def _backup_app_data(self) -> None:
        app_data = get_sra_app_data_dir()
        if self._backup_root.exists():
            self._recover_orphan_backup(app_data)

        pending_targets: list[tuple[Path, Path, bool]] = []
        manifest_entries: list[tuple[str, bool]] = []
        try:
            for name in SRA_BACKUP_ENTRY_NAMES:
                source = app_data / name
                backup = self._backup_root / name
                existed = source.exists()
                pending_targets.append((source, backup, existed))
                manifest_entries.append((name, existed))
                if not existed:
                    continue
                backup.parent.mkdir(parents=True, exist_ok=True)
                if source.is_dir():
                    shutil.copytree(source, backup)
                else:
                    shutil.copy2(source, backup)
            write_sra_backup_manifest(self._backup_root, app_data, manifest_entries)
            _preflight_backup_targets(pending_targets)
        except Exception as exc:  # noqa: BLE001
            quarantine: Path | None = None
            if self._backup_root.exists():
                quarantine = _sra_quarantine_path(self._backup_root)
                try:
                    self._backup_root.replace(quarantine)
                except OSError as move_error:
                    raise RuntimeError(
                        f"SRA 本轮备份建立失败且无法隔离: {exc}；{move_error}"
                    ) from exc
            suffix = f"，证据已隔离到 {quarantine}" if quarantine else ""
            raise RuntimeError(f"SRA 本轮备份建立失败{suffix}: {exc}") from exc

        self._backup_targets = pending_targets
        self._backup_active = True

    def _restore_app_data(self) -> None:
        if not self._backup_active:
            return
        restore_backup_targets(self._backup_targets)
        if self._backup_root.exists():
            shutil.rmtree(self._backup_root)
        self._backup_targets.clear()
        self._backup_active = False
