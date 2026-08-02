from __future__ import annotations

import json
from copy import deepcopy
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field as PydanticField

from app.plugins.fields import PluginField
from app.utils.constants import UTC4


class Config(BaseModel):
    """Plugin-level config entrypoint; HSR settings belong to script records."""

    model_config = ConfigDict(extra="forbid")


class HSRModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def get(self, group: str, field: str | None = None) -> Any:
        """Provide the grouped ConfigBase read contract to runtime adapters."""

        value = getattr(self, group, None)
        if field is None:
            return deepcopy(value)
        if isinstance(value, BaseModel):
            return deepcopy(getattr(value, field, None))
        if isinstance(value, Mapping):
            return deepcopy(value.get(field))
        return None


class HSRInfoConfig(HSRModel):
    Name: str = PluginField(default="新 HSR 脚本", title="脚本名称")


class HSRControlConfig(HSRModel):
    Direct: bool = PluginField(
        default=False,
        title="脚本直控",
        help=(
            "启用后跳过 MAS 的按用户、按模块配置接管，"
            "直接运行所选引擎保存的原生配置。"
        ),
    )
    Engine: Literal["SRA", "M7A"] = PluginField(
        default="SRA",
        title="直控引擎",
        help="脚本直控一次只运行一个原生引擎，不根据任务映射自动猜测。",
    )
    TimeoutMinutes: Annotated[int, PydanticField(ge=1, le=1440)] = PluginField(
        default=120,
        title="直控超时（分钟）",
        min=1,
        max=1440,
    )


class HSRSRAConfig(HSRModel):
    Path: str = PluginField(
        default="",
        title="SRA 路径",
        ui_type="path",
        path_kind="folder",
    )
    Config: str = PluginField(
        default="",
        title="SRA 原生配置",
        help="脚本直控时运行的 SRA 原生配置名称。",
    )


class HSRM7AConfig(HSRModel):
    Path: str = PluginField(
        default="",
        title="三月七助手路径",
        ui_type="path",
        path_kind="folder",
    )
    LowPerformanceMode: bool = PluginField(
        default=False,
        title="低性能兼容模式",
        help="仅用于三月七助手差分宇宙稳定模式。",
    )


class HSRGameConfig(HSRModel):
    Backend: Literal["local", "mas_cloud", "native_owned"] = PluginField(
        default="local",
        title="游戏后端",
        help=(
            "local=本地 StarRail.exe；mas_cloud=由 MAS 浏览器插件托管云星铁；"
            "native_owned=由直控脚本自己的原生云游戏实现托管。"
        ),
    )
    Path: str = PluginField(
        default="",
        title="游戏路径",
        ui_type="path",
        path_kind="file",
    )
    Arguments: str = PluginField(default="", title="游戏启动参数")
    WaitTime: int = PluginField(
        default=60,
        title="等待启动时间（秒）",
        min=0,
        max=9999,
    )
    ForceResolution1920x1080: bool = PluginField(
        default=False,
        title="运行时设为 1920×1080",
        help=(
            "MAS 启动本地游戏前临时修改当前用户的星铁分辨率注册表，"
            "并以 1920×1080 窗口模式启动；"
            "任务完成、失败或手动停止并关闭游戏后恢复原值。"
        ),
    )
    RedeemCodesOnlyWhenChanged: bool = PluginField(
        default=True,
        title="兑换码仅在变化时执行",
        help=(
            "仅用于 MAS 管控模式。每个用户在每个引擎上首次执行一次；"
            "此后仅当 SRA / 三月七助手原生配置中的兑换码变化时再次执行。"
        ),
    )


class HSRRunConfig(HSRModel):
    RunTimesLimit: int = PluginField(
        default=3,
        title="失败任务最大尝试次数",
        min=1,
        max=9999,
    )
    DailyTimeLimit: int = PluginField(
        default=20,
        title="日常任务超时（分钟）",
        min=1,
        max=9999,
    )
    WeeklyTimeLimit: int = PluginField(
        default=60,
        title="周常任务超时（分钟）",
        min=1,
        max=9999,
    )


class HSRTaskMappingConfig(HSRModel):
    Daily: Literal["SRA", "M7A"] = PluginField(default="SRA", title="日常")
    ReceiveRewards: Literal["SRA", "M7A"] = PluginField(
        default="SRA",
        title="领取奖励",
    )
    DivergentUniverse: Literal["SRA", "M7A"] = PluginField(
        default="SRA",
        title="差分宇宙",
    )
    CurrencyWars: Literal["SRA", "M7A"] = PluginField(
        default="SRA",
        title="货币战争",
    )


class HSRSRAReceiveRewardsConfig(HSRModel):
    TrailblazerProfile: bool = PluginField(
        default=True,
        title="签证（支援）奖励",
    )
    Assignments: bool = PluginField(default=True, title="委托奖励")
    Mail: bool = PluginField(default=True, title="邮件奖励")
    DailyTraining: bool = PluginField(default=True, title="每日实训奖励")
    NamelessHonor: bool = PluginField(default=True, title="无名勋礼奖励")
    GiftOfOdyssey: bool = PluginField(default=True, title="巡星之礼")
    RedeemCode: bool = PluginField(
        default=True,
        title="兑换码",
        help="只决定是否执行兑换；兑换码内容仍由 SRA 原生配置维护。",
    )


class HSRSRADivergentUniverseConfig(HSRModel):
    RunTimes: Annotated[int, PydanticField(ge=1, le=999)] = PluginField(
        default=20,
        title="运行次数",
        min=1,
        max=999,
    )
    UseTechnique: bool = PluginField(default=False, title="使用秘技")
    PointRewards: bool = PluginField(default=True, title="领取积分奖励")


class HSRSRACurrencyWarsConfig(HSRModel):
    Mode: Literal["normal", "overclock"] = PluginField(
        default="normal",
        title="博弈类别",
    )
    Difficulty: Literal["lowest", "highest"] = PluginField(
        default="lowest",
        title="难度",
    )
    RunTimes: Annotated[int, PydanticField(ge=1, le=999)] = PluginField(
        default=1,
        title="运行次数",
        min=1,
        max=999,
    )


class HSRM7AReceiveRewardsConfig(HSRModel):
    RunDailyTraining: bool = PluginField(default=True, title="完成每日实训")
    UseSynthesis: bool = PluginField(default=True, title="使用合成材料")
    UseHimekoTrial: bool = PluginField(default=False, title="使用姬子试用")
    UseMemoryOne: bool = PluginField(default=False, title="使用回忆一")
    DailyCheckIn: bool = PluginField(default=True, title="活动每日签到")
    Dispatch: bool = PluginField(default=True, title="委托奖励")
    Mail: bool = PluginField(default=True, title="邮件奖励")
    Support: bool = PluginField(default=True, title="支援奖励")
    DailyTrainingReward: bool = PluginField(default=True, title="每日实训奖励")
    NamelessHonor: bool = PluginField(default=True, title="无名勋礼奖励")
    RedeemCode: bool = PluginField(default=True, title="兑换码奖励")
    Achievement: bool = PluginField(default=False, title="成就奖励")
    Messages: bool = PluginField(default=False, title="短信奖励")


class HSRM7ADivergentUniverseConfig(HSRModel):
    Mode: Literal["normal", "cycle"] = PluginField(
        default="cycle",
        title="演算类别",
    )
    Level: Annotated[int, PydanticField(ge=1, le=6)] = PluginField(
        default=5,
        title="难度等级",
        min=1,
        max=6,
    )
    BonusEnabled: bool = PluginField(
        default=True,
        title="自动饰品提取",
        help="领取积分奖励后，使用沉浸器执行饰品提取。",
    )


class HSRM7ACurrencyWarsConfig(HSRModel):
    Mode: Literal["normal", "overclock"] = PluginField(
        default="normal",
        title="博弈类别",
    )
    RankDifficulty: Literal["lowest", "current", "highest"] = PluginField(
        default="lowest",
        title="职级难度",
    )
    Strategy: Literal["default", "aglaea", "seele"] = PluginField(
        default="aglaea",
        title="货币战争策略",
    )
    RestartOnSpecialTags: bool = PluginField(
        default=True,
        title="特定词条接受重开",
    )
    FastMode: bool = PluginField(default=False, title="速通模式")
    BonusEnabled: bool = PluginField(
        default=True,
        title="自动位面饰品提取",
        help="领取积分奖励后，使用深度沉浸器执行位面饰品提取。",
    )


class HSRCultivationTargetConfig(HSRModel):
    Enabled: bool = PluginField(
        default=False,
        title="启用培养目标",
        help=(
            "由当前 TaskMapping.Daily 选中的引擎使用其原生培养目标能力。"
            "SRA 模式下历战余响也由 SRA 培养目标决定，MAS 仅按实际日志回写完成状态"
        ),
    )
    M7ARecognitionScheme: Literal["instance", "drop"] = PluginField(
        default="instance",
        title="M7A 识别方案",
        help="instance=按副本名称识别，drop=按副本素材识别",
    )
    M7AOrnamentWeeklyCount: Annotated[int, PydanticField(ge=0, le=7)] = PluginField(
        default=1,
        title="M7A 饰品提取周次数",
        min=0,
        max=7,
    )
    M7AUseUserStageWhenOnlyRelics: bool = PluginField(
        default=False,
        title="M7A 仅遗器时使用手动副本",
        help="当培养目标只识别到侵蚀隧洞和饰品提取时，是否改用用户手动配置的副本",
    )


class HSRConfig(HSRModel):
    Info: HSRInfoConfig = PluginField(default_factory=HSRInfoConfig, title="基础信息")
    Control: HSRControlConfig = PluginField(
        default_factory=HSRControlConfig,
        title="脚本直控",
    )
    SRA: HSRSRAConfig = PluginField(default_factory=HSRSRAConfig, title="SRA")
    M7A: HSRM7AConfig = PluginField(default_factory=HSRM7AConfig, title="三月七助手")
    Game: HSRGameConfig = PluginField(default_factory=HSRGameConfig, title="游戏配置")
    Run: HSRRunConfig = PluginField(default_factory=HSRRunConfig, title="运行配置")
    TaskMapping: HSRTaskMappingConfig = PluginField(
        default_factory=HSRTaskMappingConfig,
        title="任务引擎映射",
    )
    SRAReceiveRewards: HSRSRAReceiveRewardsConfig = PluginField(
        default_factory=HSRSRAReceiveRewardsConfig,
        title="SRA 领取奖励",
    )
    SRADivergentUniverse: HSRSRADivergentUniverseConfig = PluginField(
        default_factory=HSRSRADivergentUniverseConfig,
        title="SRA 差分宇宙",
    )
    SRACurrencyWars: HSRSRACurrencyWarsConfig = PluginField(
        default_factory=HSRSRACurrencyWarsConfig,
        title="SRA 货币战争",
    )
    M7AReceiveRewards: HSRM7AReceiveRewardsConfig = PluginField(
        default_factory=HSRM7AReceiveRewardsConfig,
        title="三月七领取奖励",
    )
    M7ADivergentUniverse: HSRM7ADivergentUniverseConfig = PluginField(
        default_factory=HSRM7ADivergentUniverseConfig,
        title="三月七差分宇宙",
    )
    M7ACurrencyWars: HSRM7ACurrencyWarsConfig = PluginField(
        default_factory=HSRM7ACurrencyWarsConfig,
        title="三月七货币战争",
    )
    CultivationTarget: HSRCultivationTargetConfig = PluginField(
        default_factory=HSRCultivationTargetConfig,
        title="培养目标",
    )


def build_hsr_tags(config: Any) -> str:
    """根据 HSR 用户配置生成列表标签。"""

    tags: list[dict[str, str]] = []
    if not bool(config.get("Data", "IfPassCheck")):
        tags.append({"text": "人工排查未通过", "color": "red"})

    tags.append({"text": "服务器：官服", "color": "blue"})
    try:
        proxied_today = (
            datetime.strptime(config.get("Data", "LastProxyDate"), "%Y-%m-%d").date()
            == datetime.now(tz=UTC4).date()
        )
    except (TypeError, ValueError):
        proxied_today = False
    tags.append(
        {
            "text": (
                f"日常：已代理{config.get('Data', 'ProxyTimes')}次"
                if proxied_today
                else "日常：未代理"
            ),
            "color": "green" if proxied_today else "orange",
        }
    )

    remained_day = int(config.get("Info", "RemainedDay") or 0)
    if remained_day == -1:
        remained_color = "gold"
    elif remained_day == 0:
        remained_color = "red"
    elif remained_day <= 3:
        remained_color = "orange"
    elif remained_day <= 7:
        remained_color = "yellow"
    elif remained_day <= 30:
        remained_color = "blue"
    else:
        remained_color = "green"
    tags.append(
        {
            "text": (
                f"剩余天数：{remained_day}天"
                if remained_day >= 0
                else "剩余天数：无期限"
            ),
            "color": remained_color,
        }
    )

    # 周标记必须与 autoproxy._game_now() 一致，用 UTC+4 游戏日口径；
    # 用 UTC+8 会让周一 00:00-04:00 的标签比写入方提前一周翻转。
    now = datetime.now(tz=UTC4)
    iso_year, iso_week, _ = now.isocalendar()
    current_week = f"{iso_year:04d}-W{iso_week:02d}"
    eow_done = bool(config.get("Data", "EchoOfWarCompletedThisWeek")) and (
        config.get("Data", "EchoOfWarLastResetWeek") == current_week
    )
    weekly_done = bool(config.get("Data", "WeeklyCompletedThisWeek")) and (
        config.get("Data", "WeeklyLastResetWeek") == current_week
    )
    if weekly_done:
        if bool(config.get("TaskSwitch", "DivergentUniverse")):
            weekly_text = "差分宇宙 已完成"
        elif bool(config.get("TaskSwitch", "CurrencyWars")):
            weekly_text = "货币战争 已完成"
        else:
            weekly_text = "周常 已完成"
        weekly_color = "green"
    else:
        weekly_text = "周常：未完成"
        weekly_color = "orange"
    tags.extend(
        [
            {
                "text": "历战余响：已完成" if eow_done else "历战余响：未完成",
                "color": "green" if eow_done else "orange",
            },
            {
                "text": weekly_text,
                "color": weekly_color,
            },
        ]
    )
    notes = str(config.get("Info", "Notes") or "")
    tags.append(
        {
            "text": f"备注：{notes}" if len(notes) <= 20 else f"备注：{notes[:20]}...",
            "color": "pink",
        }
    )
    return json.dumps(tags, ensure_ascii=False)


class HSRUserInfoConfig(HSRModel):
    Name: str = PluginField(default="新用户", title="用户名称", validator="username")
    Status: bool = PluginField(default=True, title="启用用户")
    Server: Literal["CN-Official"] = PluginField(default="CN-Official", title="服务器")
    RemainedDay: int = PluginField(default=-1, title="剩余天数", min=-1, max=9999)
    Notes: str = PluginField(default="无", title="备注", format="textarea", rows=3)
    Tag: str = PluginField(
        default="[]",
        title="用户标签",
        readonly=True,
        hidden=True,
        virtual_handler=build_hsr_tags,
    )


class HSRUserSRAConfig(HSRModel):
    Id: str = PluginField(
        default="",
        title="账号",
        format="password",
        sensitive=True,
    )
    Password: str = PluginField(
        default="",
        title="密码",
        format="password",
        sensitive=True,
    )


class HSRUserDataConfig(HSRModel):
    LastProxyDate: str = PluginField(default="2000-01-01", title="上次代理日期")
    ProxyTimes: int = PluginField(default=0, title="今日代理次数", min=0, max=9999)
    IfPassCheck: bool = PluginField(default=True, title="人工排查是否通过")
    EchoOfWarCompletedThisWeek: bool = PluginField(default=False, title="历战余响本周完成")
    EchoOfWarLastResetWeek: str = PluginField(default="2000-W01", title="历战余响重置周")
    EchoOfWarLastCompletionDate: str = PluginField(default="2000-01-01", title="历战余响完成日期")
    WeeklyLastCompletionDate: str = PluginField(default="2000-01-01", title="周常完成日期")
    WeeklyCompletedThisWeek: bool = PluginField(default=False, title="周常本周完成")
    WeeklyLastResetWeek: str = PluginField(default="2000-W01", title="周常重置周")
    SRARedeemCodeFingerprint: str = PluginField(
        default="",
        title="SRA 兑换码指纹",
        readonly=True,
        hidden=True,
    )
    M7ARedeemCodeFingerprint: str = PluginField(
        default="",
        title="三月七助手兑换码指纹",
        readonly=True,
        hidden=True,
    )


class HSRUserTaskSwitchConfig(HSRModel):
    Daily: bool = PluginField(default=True, title="日常")
    ReceiveRewards: bool = PluginField(default=True, title="领取奖励")
    DivergentUniverse: bool = PluginField(default=False, title="差分宇宙")
    CurrencyWars: bool = PluginField(default=False, title="货币战争")


class HSRUserStageConfig(HSRModel):
    Channel: Literal["CalyxGolden", "CalyxCrimson", "Relic", "Ornament"] = PluginField(
        default="CalyxGolden",
        title="关卡通道",
    )
    ScriptStage: dict[str, Any] = PluginField(
        default_factory=dict,
        title="主刷关卡",
        ui_type="json",
        json_type="object",
    )
    ScriptEchoOfWar: dict[str, Any] = PluginField(
        default_factory=dict,
        title="历战余响关卡",
        ui_type="json",
        json_type="object",
    )


class HSRUserTaskOptConfig(HSRModel):
    EchoOfWarWeekday: Literal[
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ] = PluginField(default="Monday", title="历战余响开始星期")


class HSRUserControlConfig(HSRModel):
    Mode: Literal["managed", "direct"] = PluginField(
        default="managed",
        title="控制方式",
        help="managed=MAS 管控；direct=把该用户的原生配置交给脚本 CLI 执行",
    )
    SRA: bool = PluginField(default=False, title="直控 SRA")
    M7A: bool = PluginField(default=False, title="直控三月七助手")


class HSRUserManagedConfig(HSRModel):
    TaskMapping: dict[str, str] = PluginField(
        default_factory=dict,
        title="用户任务引擎映射",
        ui_type="json",
        json_type="object",
    )
    Options: dict[str, Any] = PluginField(
        default_factory=dict,
        title="动态原生任务选项",
        ui_type="json",
        json_type="object",
    )


class HSRUserDirectConfig(HSRModel):
    SRAConfig: str = PluginField(
        default="",
        title="SRA 直控配置快照",
        sensitive=True,
        hidden=True,
    )
    M7AConfig: str = PluginField(
        default="",
        title="三月七助手直控配置快照",
        sensitive=True,
        hidden=True,
    )
    SRAImportedAt: str = PluginField(default="", title="SRA 配置导入时间")
    M7AImportedAt: str = PluginField(default="", title="三月七配置导入时间")
    SRASource: str = PluginField(default="", title="SRA 配置来源")
    M7ASource: str = PluginField(default="", title="三月七配置来源")


class HSRUserNotifyConfig(HSRModel):
    Enabled: bool = PluginField(default=False, title="启用通知")
    IfSendStatistic: bool = PluginField(default=False, title="发送统计")
    IfSendMail: bool = PluginField(default=False, title="发送邮件")
    ToAddress: str = PluginField(default="", title="收件地址")
    IfServerChan: bool = PluginField(default=False, title="启用 ServerChan")
    ServerChanKey: str = PluginField(default="", title="ServerChan Key", sensitive=True)
    CustomWebhooks: dict[str, Any] = PluginField(
        default_factory=dict,
        title="自定义 Webhook",
        ui_type="json",
        json_type="object",
    )


class HSRUserConfig(HSRModel):
    Info: HSRUserInfoConfig = PluginField(default_factory=HSRUserInfoConfig, title="基础信息")
    SRA: HSRUserSRAConfig = PluginField(default_factory=HSRUserSRAConfig, title="SRA 账号")
    Data: HSRUserDataConfig = PluginField(default_factory=HSRUserDataConfig, title="运行状态")
    TaskSwitch: HSRUserTaskSwitchConfig = PluginField(
        default_factory=HSRUserTaskSwitchConfig,
        title="任务开关",
    )
    Stage: HSRUserStageConfig = PluginField(default_factory=HSRUserStageConfig, title="关卡配置")
    TaskOpt: HSRUserTaskOptConfig = PluginField(default_factory=HSRUserTaskOptConfig, title="任务选项")
    Control: HSRUserControlConfig = PluginField(
        default_factory=HSRUserControlConfig,
        title="控制方式",
    )
    Managed: HSRUserManagedConfig = PluginField(
        default_factory=HSRUserManagedConfig,
        title="MAS 管控配置",
    )
    Direct: HSRUserDirectConfig = PluginField(
        default_factory=HSRUserDirectConfig,
        title="脚本直控配置",
    )
    Notify: HSRUserNotifyConfig = PluginField(default_factory=HSRUserNotifyConfig, title="通知")
