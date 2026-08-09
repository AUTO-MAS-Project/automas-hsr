#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.
#
#   Contact: DLmaster_361@163.com


import json
from collections.abc import Mapping
from typing import Any

from app.core import Config
from app.services import Notify
from app.utils import get_logger
from jinja2 import Environment, PackageLoader, select_autoescape
from .config_access import StructuredConfigMapping, load_structured_collection

logger = get_logger("HSR 通知工具")
_TEMPLATE_ENV = Environment(
    loader=PackageLoader("automas_script_hsr", "templates"),
    autoescape=select_autoescape(("html", "xml")),
)

_NOTIFY_V2_FIELDS = {
    "SendTaskResultTime": "send_task_result_time",
    "IfSendStatistic": "if_send_statistic",
    "IfSendMail": "if_send_mail",
    "ToAddress": "to_address",
    "IfServerChan": "if_server_chan",
    "ServerChanKey": "server_chan_key",
    "IfKoishiSupport": "if_koishi_support",
}


def _global_notify_value(key: str, default: Any = None) -> Any:
    """Read Config V2 notification fields, then the legacy Config wire."""

    setting = getattr(Config, "setting", None)
    notify = getattr(setting, "notify", None)
    v2_name = _NOTIFY_V2_FIELDS.get(key)
    if notify is not None and v2_name is not None:
        value = getattr(notify, v2_name, None)
        if value is not None:
            return value

    getter = getattr(Config, "get", None)
    if callable(getter):
        try:
            return getter("Notify", key)
        except Exception:
            pass
    return default


def _global_custom_webhooks() -> list[Any]:
    """Return Config V2 custom webhooks, with a legacy collection fallback."""

    setting = getattr(Config, "setting", None)
    collection = getattr(setting, "custom_webhooks", None)
    values = getattr(collection, "values", None)
    if callable(values):
        try:
            return list(values())
        except Exception:
            pass

    legacy_collection = getattr(Config, "Notify_CustomWebhooks", None)
    values = getattr(legacy_collection, "values", None)
    if callable(values):
        try:
            return list(values())
        except Exception:
            pass
    return []


def render_hsr_mail_template(name: str, context: dict[str, Any]) -> str:
    """渲染 HSR 插件随包分发的邮件模板。"""

    return _TEMPLATE_ENV.get_template(name).render(context)


async def load_user_custom_webhooks(
    user_config: Any,
) -> list[StructuredConfigMapping]:
    """把插件 JSON 字段恢复为不依赖宿主旧模型的结构化 Webhook 映射。"""

    raw = user_config.get("Notify", "CustomWebhooks")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("HSR 用户自定义 Webhook 配置不是有效 JSON，已跳过")
            return []
    if not isinstance(raw, Mapping):
        return []
    return list(load_structured_collection(raw))


async def push_notification(
    mode: str, title: str, message: dict, user_config: object | None
) -> None:
    """通过所有渠道推送 HSR 通知。"""

    logger.info(f"开始推送通知, 模式: {mode}, 标题: {title}")

    if mode == "代理结果" and (
        _global_notify_value("SendTaskResultTime") == "任何时刻"
        or (
            _global_notify_value("SendTaskResultTime") == "仅失败时"
            and message["uncompleted_count"] != 0
        )
    ):
        message_text = (
            f"任务开始时间: {message['start_time']}, 结束时间: {message['end_time']}\n"
            f"已完成数: {message['completed_count']}, 未完成数: {message['uncompleted_count']}\n\n"
            f"{message['result']}"
        )
        message_html = render_hsr_mail_template("result.html", message)
        serverchan_message = message_text.replace("\n", "\n\n")

        to_address = _global_notify_value("ToAddress")
        if _global_notify_value("IfSendMail") and to_address:
            await Notify.send_mail("网页", title, message_html, to_address)

        server_chan_key = _global_notify_value("ServerChanKey")
        if _global_notify_value("IfServerChan") and server_chan_key:
            await Notify.ServerChanPush(
                title,
                f"{serverchan_message}\n\nAUTO-MAS 敬上",
                server_chan_key,
            )

        for webhook in _global_custom_webhooks():
            await Notify.WebhookPush(title, f"{message_text}\n\nAUTO-MAS 敬上", webhook)

        if _global_notify_value("IfKoishiSupport"):
            await Notify.send_koishi(f"{title}\n\n{message_text}\n\nAUTO-MAS 敬上")

    elif mode == "统计信息":
        message_text = (
            f"开始时间: {message['start_time']}\n"
            f"结束时间: {message['end_time']}\n"
            f"HSR执行结果: {message['user_result']}\n\n"
        )
        message_html = render_hsr_mail_template("statistics.html", message)
        serverchan_message = message_text.replace("\n", "\n\n")

        if _global_notify_value("IfSendStatistic"):
            to_address = _global_notify_value("ToAddress")
            if _global_notify_value("IfSendMail") and to_address:
                await Notify.send_mail("网页", title, message_html, to_address)

            server_chan_key = _global_notify_value("ServerChanKey")
            if _global_notify_value("IfServerChan") and server_chan_key:
                await Notify.ServerChanPush(
                    title,
                    f"{serverchan_message}\n\nAUTO-MAS 敬上",
                    server_chan_key,
                )

            for webhook in _global_custom_webhooks():
                await Notify.WebhookPush(
                    title, f"{message_text}\n\nAUTO-MAS 敬上", webhook
                )

            if _global_notify_value("IfKoishiSupport"):
                await Notify.send_koishi(f"{title}\n\n{message_text}\n\nAUTO-MAS 敬上")

        if (
            user_config is not None
            and user_config.get("Notify", "Enabled")
            and user_config.get("Notify", "IfSendStatistic")
        ):
            if user_config.get("Notify", "IfSendMail"):
                if user_config.get("Notify", "ToAddress"):
                    await Notify.send_mail(
                        "网页",
                        title,
                        message_html,
                        user_config.get("Notify", "ToAddress"),
                    )
                else:
                    logger.error("用户邮箱地址为空, 无法发送用户单独的邮件通知")

            if user_config.get("Notify", "IfServerChan"):
                if user_config.get("Notify", "ServerChanKey"):
                    await Notify.ServerChanPush(
                        title,
                        f"{serverchan_message}\n\nAUTO-MAS 敬上",
                        user_config.get("Notify", "ServerChanKey"),
                    )
                else:
                    logger.error("用户ServerChan密钥为空, 无法发送用户单独的ServerChan通知")

            for webhook in await load_user_custom_webhooks(user_config):
                await Notify.WebhookPush(
                    title, f"{message_text}\n\nAUTO-MAS 敬上", webhook
                )
