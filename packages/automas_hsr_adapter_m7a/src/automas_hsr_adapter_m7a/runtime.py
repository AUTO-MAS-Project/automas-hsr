from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from app.utils import get_logger

from automas_script_hsr.contracts import HSRRunRequest, HSRRunResult
from automas_script_hsr.runtime.tasks import get_module

from .control import HSRM7AControl
from .runner import M7ARunner


logger = get_logger("HSR M7A 会话")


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
        self.config_existed = self.config_path.exists()
        self._restored = False
        self._closed = False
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
            if session.state_path.exists() or session.backup_path.exists():
                session._recover_orphan_backup()
                session.config_existed = session.config_path.exists()
            if session.config_existed:
                shutil.copy2(session.config_path, session.backup_path)
            elif session.backup_path.exists():
                session.backup_path.unlink()
            session._write_state()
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

        if not self._restored:
            try:
                self._restore_config(self.config_existed)
                if self.backup_path.exists():
                    self.backup_path.unlink()
                if self.state_path.exists():
                    self.state_path.unlink()
                self._restored = True
            except Exception as exc:  # noqa: BLE001
                errors.append(f"恢复 M7A config.yaml 失败: {exc}")

        if errors:
            raise RuntimeError("；".join(errors))
        self._closed = True

    def _write_state(self) -> None:
        self.state_path.write_text(
            json.dumps(
                {
                    "config_path": str(self.config_path),
                    "config_existed": self.config_existed,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def _restore_config(self, config_existed: bool) -> None:
        """按 config_existed 把 config.yaml 原子回滚到备份态。"""

        if config_existed:
            if not self.backup_path.exists():
                raise RuntimeError(f"M7A 配置备份不存在: {self.backup_path}")
            temp_path = self.config_path.with_name(
                f"{self.config_path.name}.restore.tmp"
            )
            shutil.copy2(self.backup_path, temp_path)
            temp_path.replace(self.config_path)
        elif self.config_path.exists():
            self.config_path.unlink()

    def _recover_orphan_backup(self) -> None:
        """上一轮会话未正常收尾时，先用残留备份把 config.yaml 恢复回去。"""

        logger.warning(
            f"检测到 M7A 会话残留备份：{self.backup_path}，"
            "说明上一轮任务未正常收尾，先执行恢复再建立本轮备份"
        )
        self.log("检测到上一轮 M7A 会话未正常收尾，正在从残留备份恢复 config.yaml")

        previous_existed = self.backup_path.exists()
        if self.state_path.is_file():
            try:
                payload = json.loads(self.state_path.read_text(encoding="utf-8"))
                previous_existed = bool(payload["config_existed"])
            except (OSError, ValueError, KeyError, TypeError) as exc:
                logger.warning(
                    f"M7A 残留会话状态不可读，退化为按备份文件是否存在恢复：{exc}"
                )

        try:
            self._restore_config(previous_existed)
        except Exception as exc:  # noqa: BLE001
            quarantine = self.backup_path.with_name(
                f"{self.backup_path.name}.orphan-"
                f"{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            )
            try:
                if self.backup_path.exists():
                    self.backup_path.replace(quarantine)
            except OSError as move_error:  # noqa: BLE001
                logger.error(f"M7A 残留备份既无法恢复也无法另存：{move_error}")
                raise RuntimeError(
                    f"M7A 残留备份恢复失败且无法隔离：{exc}；{move_error}"
                ) from exc
            logger.error(
                f"M7A 残留备份恢复失败：{exc}；已另存到 {quarantine}，请手动核对"
            )
            self.log(
                f"M7A 残留备份恢复失败，已另存到 {quarantine}，请手动核对后再运行"
            )
        else:
            logger.warning("M7A config.yaml 已从残留备份恢复完成")
            self.log("M7A config.yaml 已从上一轮残留备份恢复完成")

        if self.state_path.exists():
            self.state_path.unlink()
