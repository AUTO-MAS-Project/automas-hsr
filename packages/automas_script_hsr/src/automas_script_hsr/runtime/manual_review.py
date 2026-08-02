#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


import uuid
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core import Config
from app.models.task import LogRecord, ScriptItem, TaskExecuteBase, UserItem
from app.utils import get_logger
from app.utils.constants import UTC8
from ..contracts import HSRRunRequest, HSRTaskDescriptor
from .models import HSRRuntimeState
from .game import HSRAccountSwitcher, check_user_credentials


logger = get_logger("HSR 人工排查")


class HSRManualReviewTask(TaskExecuteBase):
    """HSR 人工检查模式：只启动游戏并通过 SRA StartGame 切号。"""

    def __init__(
        self,
        script_info: ScriptItem,
        script_config,
        user_config: Mapping[uuid.UUID, Any],
        user_item: UserItem,
        runtime: HSRRuntimeState,
    ) -> None:
        super().__init__()

        if script_info.task_info is None:
            raise RuntimeError("ScriptItem 未绑定到 TaskItem")

        self.task_info = script_info.task_info
        self.script_info = script_info
        self.script_config = script_config
        self.user_config = user_config
        self.cur_user_item = user_item
        self.cur_user_uid: uuid.UUID = uuid.UUID(user_item.user_id)
        self.cur_user_config: Any = self.user_config[self.cur_user_uid]
        self.runtime = runtime
        self._log_lines: list[str] = runtime.log_lines
        self._account_switcher = HSRAccountSwitcher(
            script_config=self.script_config,
            runtime=self.runtime,
            append_log=self._append_log,
        )
        self._current_user_log: LogRecord | None = None
        self._sra_session: Any | None = None
        self.check_result: str = "-"
        self.run_book: dict[str, bool] = {"SignIn": False, "PassCheck": False}
        self.crashed: bool = False
        self.error_message: str = ""

    def _append_log(self, message: str, *, max_lines: int = 500) -> None:
        """向脚本日志和当前用户日志追加人工检查信息。"""

        text = str(message).strip()
        if not text:
            return

        now_text = datetime.now(tz=UTC8).strftime("%H:%M:%S")
        appended_lines: list[str] = []
        for line in text.splitlines():
            line = line.strip()
            if line:
                formatted = f"[{now_text}] {line}"
                self._log_lines.append(formatted)
                appended_lines.append(formatted)

        if len(self._log_lines) > max_lines:
            del self._log_lines[:-max_lines]
        self.script_info.log = "\n".join(self._log_lines)

        if self._current_user_log is not None:
            self._current_user_log.content.extend(
                f"{line}\n" for line in appended_lines
            )

    def _start_user_log(self) -> None:
        self._current_user_log = LogRecord(status="HSR 人工排查中")
        self.cur_user_item.log_record[datetime.now()] = self._current_user_log
        self.cur_user_item.status = "运行"
        self._append_log(f"开始人工排查用户「{self.cur_user_item.name}」")

    def _finish_user_log(self, log_status: str, user_status: str) -> None:
        if self._current_user_log is not None:
            self._current_user_log.status = log_status
        self.cur_user_item.status = user_status
        self._current_user_log = None

    def _start_game_timeout_seconds(self) -> int:
        minutes = int(self.script_config.get("Run", "DailyTimeLimit") or 20)
        return max(1, minutes) * 60

    async def check(self) -> str:
        """校验当前用户是否可以执行 SRA 登录/切号。"""

        sra_path = self.script_config.get("SRA", "Path")
        if not sra_path:
            return "人工排查需要先设置 SRA 路径"

        sra_exe = Path(sra_path) / "SRA-cli.exe"
        if not sra_exe.exists():
            return f"SRA 路径中未找到 SRA-cli.exe：{sra_exe}"

        return check_user_credentials(self.cur_user_config, self.cur_user_item.name)

    async def prepare(self) -> None:
        if self.runtime.registry is None:
            raise RuntimeError("hsr.registry.v1 当前不可用")
        group = self.runtime.registry.get_group("SRA")
        session = await group.controller.open_session(
            script_id=self.script_info.script_id,
            script_config=self.script_config,
            log=self._append_log,
            coordinator=self,
        )
        self._sra_session = session
        self.runtime.sessions["SRA"] = session
        try:
            self.runtime.registry.track_session("SRA", session)
        except Exception as setup_error:
            try:
                await session.close()
            except Exception as cleanup_error:
                raise ExceptionGroup(
                    "HSR 人工排查 SRA 会话注册与清理均失败",
                    [setup_error, cleanup_error],
                ) from setup_error
            self._sra_session = None
            self.runtime.sessions.pop("SRA", None)
            raise

    async def _close_sra_session(self) -> str:
        session = self._sra_session
        if session is None:
            return ""
        try:
            await session.close()
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"关闭 HSR 人工排查 SRA 会话失败: {exc}")
            return str(exc)
        self._sra_session = None
        if self.runtime.sessions.get("SRA") is session:
            self.runtime.sessions.pop("SRA", None)
        if self.runtime.registry is not None:
            self.runtime.registry.release_session("SRA", session)
        return ""

    async def _ask_question(self, message: str) -> bool:
        """通过宿主稳定的 Dialogs 请求-响应服务等待人工确认。"""

        from app.core.ws import Dialogs

        return await Dialogs.ask(
            title="操作提示",
            message=message,
            options=["是", "否"],
            task_id=self.task_info.task_id,
        )

    async def _send_error_notice(self, message: str) -> None:
        """通过当前宿主的任务通知协议发送错误提示。"""

        from app.core.ws import Publisher, protocol
        from app.models.schema import WSTaskNoticeData

        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level="error", message=message),
        )

    async def main_task(self) -> None:
        """执行当前用户的 HSR 人工排查流程。"""

        self.check_result = await self.check()
        if self.check_result != "Pass":
            self.cur_user_item.status = "异常"
            await self._send_error_notice(
                f"用户 {self.cur_user_item.name} 检查未通过: "
                f"{self.check_result}"
            )
            return

        await self.prepare()
        self._start_user_log()

        if self._sra_session is None:
            raise RuntimeError("HSR 人工排查 SRA 会话未初始化")
        while True:
            self._append_log(f"正在启动游戏并切换到用户「{self.cur_user_item.name}」")
            await self._account_switcher.prepare_game_for_account_switch(
                self.cur_user_item.name
            )
            result = await self._sra_session.run(
                HSRRunRequest(
                    script_id=self.script_info.script_id,
                    user_id=self.cur_user_item.user_id,
                    user_name=self.cur_user_item.name,
                    task=HSRTaskDescriptor(
                        key="StartGame",
                        name="SRA 登录/切号",
                        phase="daily",
                        description="人工排查前登录/切号",
                        native_tasks=("StartGameTask",),
                    ),
                    timeout_seconds=self._start_game_timeout_seconds(),
                    script_config=self.script_config,
                    user_config=self.cur_user_config,
                    log=self._append_log,
                )
            )
            if result.success:
                self.run_book["SignIn"] = True
                self._append_log(f"用户「{self.cur_user_item.name}」登录/切号完成")
                break

            reason = result.error or result.summary or "SRA 未返回失败摘要"
            self._append_log(
                f"用户「{self.cur_user_item.name}」登录/切号失败：{reason}"
            )
            if not await self._ask_question("HSR 登录/切号失败，是否重试？"):
                return

        if await self._ask_question(
            f"请检查当前 HSR 账号是否为「{self.cur_user_item.name}」，是否通过人工排查？"
        ):
            self.run_book["PassCheck"] = True
            self._append_log(f"用户「{self.cur_user_item.name}」已通过人工排查")
        else:
            self._append_log(f"用户「{self.cur_user_item.name}」未通过人工排查")

    async def final_task(self) -> str | None:
        """写回人工检查结果并清理临时 SRA 配置。"""

        result: str | None = None
        try:
            if self.check_result != "Pass":
                await self.cur_user_config.set("Data", "IfPassCheck", False)
                self._finish_user_log(self.check_result, "异常")
                result = self.check_result
            elif self.run_book["SignIn"] and self.run_book["PassCheck"]:
                await self.cur_user_config.set("Data", "IfPassCheck", True)
                self._finish_user_log("HSR 人工排查通过", "完成")
            else:
                await self.cur_user_config.set("Data", "IfPassCheck", False)
                self._finish_user_log("HSR 人工排查未通过", "异常")
        finally:
            cleanup_error = await self._close_sra_session()
        if cleanup_error:
            raise RuntimeError(f"HSR 人工排查 SRA 会话清理失败: {cleanup_error}")
        return result

    async def on_crash(self, e: Exception) -> None:
        self.crashed = True
        self.error_message = str(e)
        self.cur_user_item.status = "异常"
        if self._current_user_log is not None:
            self._current_user_log.status = f"HSR 人工排查异常: {e}"
        logger.exception(f"HSR 用户「{self.cur_user_item.name}」人工排查异常：{e}")

        try:
            await self.cur_user_config.set("Data", "IfPassCheck", False)
        except Exception as write_error:  # noqa: BLE001
            logger.warning(f"HSR 人工排查异常状态写回失败：{write_error}")

        try:
            await self._send_error_notice(
                f"HSR 用户「{self.cur_user_item.name}」人工排查异常：{e}"
            )
        except Exception as notify_error:  # noqa: BLE001
            logger.warning(f"发送 HSR 人工排查异常提示失败：{notify_error}")
        finally:
            await self._close_sra_session()
