from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.utils import get_logger

from automas_script_hsr.contracts import HSRRunRequest, HSRRunResult
from automas_script_hsr.runtime.tasks import get_module

from .control import HSRM7AControl
from .runner import M7ARunner


logger = get_logger("HSR M7A 会话")
M7A_BACKUP_STATE_VERSION = 1


class M7AControllerSessionImpl:
    """M7A controller session with atomic config.yaml restoration."""

    def __init__(self, *, script_id: str, script_config: Any, log, coordinator: Any):
        self.script_id = script_id
        self.script_config = script_config
        self.log = log
        self.coordinator = coordinator
        self.root = Path(str(script_config.get("M7A", "Path") or ""))
        self.config_path = self.root / "config.yaml"
        self.backup_path = (
            Path.cwd() / "data" / script_id / "Temp" / "M7A-session-config.yaml"
        )
        # 记录「备份前 config.yaml 是否存在」，让崩溃后的下一轮会话能精确回滚。
        self.state_path = self.backup_path.with_name(
            f"{self.backup_path.name}.state.json"
        )
        self.backup_preparing_path = self.backup_path.with_name(
            f"{self.backup_path.name}.preparing"
        )
        self.state_preparing_path = self.state_path.with_name(
            f"{self.state_path.name}.preparing"
        )
        self.config_existed = self.config_path.exists()
        self._restored = False
        self._closed = False
        self._orphan_recovery_aborted = False
        self._backup_active = False
        self.runner = M7ARunner(
            self.root,
            log_callback=log,
            output_line_callback=(
                coordinator._account_switcher.recover_game_window_if_screenshot_blocked
            ),
        )
        self.control = HSRM7AControl(
            script_config=script_config,
            account_switcher=coordinator._account_switcher,
            append_log=log,
        )

    @classmethod
    async def create(cls, **kwargs) -> "M7AControllerSessionImpl":
        session = cls(**kwargs)
        try:
            session.backup_path.parent.mkdir(parents=True, exist_ok=True)
            # 先处理上一轮没有正常收尾留下的残留备份，再建立本轮备份。
            # 直接 copy2 覆盖会把唯一一份完好的 config.yaml 冲掉，
            # 并把 MAS 补丁态（通知全关、主刷副本/兑换码被替换、注释被抹掉）
            # 固化成新基准。
            if session._has_backup_evidence():
                session._recover_orphan_backup()
            session.config_existed = session.config_path.exists()
            session._prepare_current_backup()
            session.coordinator.runtime.m7a_runner = session.runner
            return session
        except Exception as setup_error:
            try:
                await session.close()
            except Exception as cleanup_error:
                raise ExceptionGroup(
                    "M7A session setup and cleanup both failed",
                    [setup_error, cleanup_error],
                ) from setup_error
            raise

    async def run(self, request: HSRRunRequest) -> HSRRunResult:
        module = get_module(request.task.key)
        if module is None or not module.m7a_tasks:
            return HSRRunResult(status="skipped", summary="M7A 不提供该任务")
        item = self.control.create_module_item(
            user_cfg=request.user_config,
            user_name=request.user_name,
            module=module,
            timeout_seconds=request.timeout_seconds,
            m7a_path=str(self.root),
            m7a_runner=self.runner,
            daily_eow_enabled=bool(request.extra.get("daily_eow_enabled")),
            redeem_codes_enabled=bool(
                request.extra.get("redeem_codes_enabled", True)
            ),
        )
        if item is None:
            return HSRRunResult(status="skipped", summary="M7A 任务无可执行内容")
        return HSRRunResult.from_native(
            await item.run(),
            default_summary="M7A 任务完成",
            default_error="M7A 任务失败",
        )

    async def cancel(self) -> None:
        await self.runner.terminate_current_process()

    async def close(self) -> None:
        if self._closed:
            return

        errors: list[str] = []
        try:
            await self.cancel()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"停止 M7A 子进程失败: {exc}")

        if (
            self._backup_active
            and not self._restored
            and not self._orphan_recovery_aborted
        ):
            try:
                self._restore_config(self.config_existed)
                if self.backup_path.exists():
                    self.backup_path.unlink()
                if self.state_path.exists():
                    self.state_path.unlink()
                self._restored = True
                self._backup_active = False
            except Exception as exc:  # noqa: BLE001
                errors.append(f"恢复 M7A config.yaml 失败: {exc}")

        if errors:
            raise RuntimeError("；".join(errors))
        self._closed = True

    def _write_state(self) -> None:
        self.state_preparing_path.write_text(
            json.dumps(
                {
                    "schema_version": M7A_BACKUP_STATE_VERSION,
                    "backup_complete": True,
                    "config_path": str(
                        self.config_path.expanduser().resolve(strict=False)
                    ),
                    "config_existed": self.config_existed,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        self.state_preparing_path.replace(self.state_path)

    def _restore_config(
        self,
        config_existed: bool,
        *,
        config_path: Path | None = None,
    ) -> None:
        """按 config_existed 把 config.yaml 原子回滚到备份态。"""

        target_path = config_path or self.config_path
        if config_existed:
            if not self.backup_path.is_file() or self.backup_path.is_symlink():
                raise RuntimeError(f"M7A 配置备份不存在: {self.backup_path}")
            target_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = target_path.with_name(
                f".{target_path.name}.automas-restore-{uuid4().hex}.tmp"
            )
            shutil.copy2(self.backup_path, temp_path)
            temp_path.replace(target_path)
        elif target_path.exists():
            target_path.unlink()

    def _has_backup_evidence(self) -> bool:
        return any(
            path.exists() or path.is_symlink()
            for path in (
                self.backup_path,
                self.state_path,
                self.backup_preparing_path,
                self.state_preparing_path,
            )
        )

    def _quarantine_evidence(self) -> Path | None:
        evidence = [
            path
            for path in (
                self.backup_path,
                self.state_path,
                self.backup_preparing_path,
                self.state_preparing_path,
            )
            if path.exists() or path.is_symlink()
        ]
        if not evidence:
            return None
        quarantine = self.backup_path.with_name(
            f"{self.backup_path.name}.orphan-"
            f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
        )
        quarantine.mkdir(parents=False, exist_ok=False)
        try:
            for path in evidence:
                destination = quarantine / path.name
                path.replace(destination)
        except OSError as exc:
            raise RuntimeError(
                f"M7A 备份证据仅部分隔离到 {quarantine}: {exc}"
            ) from exc
        return quarantine

    def _load_orphan_state(self) -> tuple[Path, bool]:
        if not self.state_path.is_file() or self.state_path.is_symlink():
            raise RuntimeError("M7A 残留备份缺少完整 state")
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError(f"M7A 残留会话 state 不可读: {exc}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("M7A 残留会话 state 必须是对象")
        if payload.get("schema_version") != M7A_BACKUP_STATE_VERSION:
            raise RuntimeError("M7A 残留会话 state 版本不受支持")
        if payload.get("backup_complete") is not True:
            raise RuntimeError("M7A 残留会话备份未标记完成")
        raw_path = payload.get("config_path")
        previous_existed = payload.get("config_existed")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise RuntimeError("M7A 残留会话 state 缺少 config_path")
        stored_path = Path(raw_path).expanduser()
        if not stored_path.is_absolute() or stored_path.name.casefold() != "config.yaml":
            raise RuntimeError("M7A 残留会话 config_path 无效")
        if not isinstance(previous_existed, bool):
            raise RuntimeError("M7A 残留会话 config_existed 无效")
        if (
            self.backup_preparing_path.exists()
            or self.backup_preparing_path.is_symlink()
            or self.state_preparing_path.exists()
            or self.state_preparing_path.is_symlink()
        ):
            raise RuntimeError("M7A 残留会话包含未完成的 preparing 文件")
        if previous_existed:
            if not self.backup_path.is_file() or self.backup_path.is_symlink():
                raise RuntimeError("M7A state 声明原配置存在，但完整备份缺失")
        elif self.backup_path.exists() or self.backup_path.is_symlink():
            raise RuntimeError("M7A state 声明原配置不存在，但发现多余备份")
        return stored_path.resolve(strict=False), previous_existed

    def _prepare_current_backup(self) -> None:
        try:
            if self.config_existed:
                shutil.copy2(self.config_path, self.backup_preparing_path)
                self.backup_preparing_path.replace(self.backup_path)
            self._write_state()
        except Exception as exc:  # noqa: BLE001
            self._orphan_recovery_aborted = True
            try:
                quarantine = self._quarantine_evidence()
            except Exception as quarantine_error:  # noqa: BLE001
                raise RuntimeError(
                    f"M7A 本轮备份建立失败且证据隔离失败: {exc}；{quarantine_error}"
                ) from exc
            suffix = f"，证据已隔离到 {quarantine}" if quarantine else ""
            raise RuntimeError(f"M7A 本轮备份建立失败{suffix}: {exc}") from exc
        self._backup_active = True

    def _recover_orphan_backup(self) -> None:
        """上一轮会话未正常收尾时，先用残留备份把 config.yaml 恢复回去。"""

        logger.warning(
            f"检测到 M7A 会话残留备份：{self.backup_path}，"
            "说明上一轮任务未正常收尾，先执行恢复再建立本轮备份"
        )
        self.log("检测到上一轮 M7A 会话未正常收尾，正在从残留备份恢复 config.yaml")

        try:
            stored_config_path, previous_existed = self._load_orphan_state()
            self._restore_config(
                previous_existed,
                config_path=stored_config_path,
            )
        except Exception as exc:  # noqa: BLE001
            self._orphan_recovery_aborted = True
            try:
                quarantine = self._quarantine_evidence()
            except Exception as move_error:  # noqa: BLE001
                logger.error(f"M7A 残留备份既无法恢复也无法完整隔离：{move_error}")
                raise RuntimeError(
                    f"M7A 残留备份恢复失败且无法完整隔离：{exc}；{move_error}"
                ) from exc
            if quarantine is None:
                raise RuntimeError(
                    f"M7A 残留备份恢复失败，且未找到可隔离证据：{exc}"
                ) from exc
            logger.error(
                f"M7A 残留备份恢复失败：{exc}；已另存到 {quarantine}，请手动核对"
            )
            self.log(
                f"M7A 残留备份恢复失败，已另存到 {quarantine}，请手动核对后再运行"
            )
            raise RuntimeError(
                f"M7A 残留备份恢复失败，已另存到 {quarantine}，"
                f"本轮会话已中止：{exc}"
            ) from exc
        else:
            logger.warning("M7A config.yaml 已从残留备份恢复完成")
            self.log("M7A config.yaml 已从上一轮残留备份恢复完成")

        if self.backup_path.exists():
            self.backup_path.unlink()
        if self.state_path.exists():
            self.state_path.unlink()
