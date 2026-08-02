# Changelog

## 0.1.9 — 用户级动态配置与脚本直控

### 新增

- HSR 用户页新增 `MAS 管控` / `脚本直控` 选项卡。MAS 管控使用用户级双栏任务
  编辑器；体力副本、历战余响和培养目标统一收进“体力与培养目标”。
- SRA 与三月七助手的托管字段改为从当前安装脚本的原生 JSON/YAML 动态发现，
  再叠加当前用户覆盖值。字段发现、类型校验和运行时写入共用同一分类规则，
  包括三月七的体力活动检测和上游后续新增的同类字段。
- 脚本直控改为用户级。每个用户可分别启用 SRA、三月七助手或同时启用两者，
  并从脚本现有原生配置导入加密快照；原配置只读，不创建备份也不被直控修改。

### 调整与修复

- 直控时由 MAS 先启动 `StarRail.exe`，并跟踪、取消脚本进程及执行最终游戏
  清理；导入的 SRA/M7A 配置在隔离副本中原样执行，不再改写登录、任务、
  兑换码、云游戏或完成后动作。
- 脚本页仅保留 SRA/三月七/游戏路径、原生配置器入口和公共运行限制；旧的脚本级
  任务字段继续作为迁移回退，但不再作为新 UI 的配置来源。
- 浏览器协调能力固定报告本地 MAS 游戏后端；旧配置中的浏览器/原生托管选择仅
  作为请求记录保留，不再绕过本地生命周期契约。
- 本地游戏可在 MAS 启动前临时切换为 1920×1080 窗口模式，解决高分辨率屏幕下
  SRA 仍按桌面原生尺寸截图的问题；游戏关闭后恢复任务开始前的注册表原值。
- SRA 直控导入在未显式保存配置名时自动读取 `Default.json`，与当前用户页无需
  额外选择原生配置的交互保持一致。
- SRA/M7A 托管奖励恢复原生的“兑换码奖励”开关，但继续隐藏兑换码文本；
  用户开启后才应用“首次或源配置变化时执行”的去重策略。
- 修复宿主新版核心不再从 `app.core` 导出 `Broadcast` 后造成的 HSR 任务导入失败，
  改用当前 WebSocket 发布接口。

### 发行

- `automas-script-hsr` 升级到 `0.1.8`；`automas-hsr-adapter-sra`、
  `automas-hsr-adapter-m7a` 与一键安装元包 `automas-hsr` 升级到 `0.1.9`。
- 适配器最低依赖提升为 core `0.1.8`；元包最低版本锁定为 core `0.1.8`、
  SRA/M7A `0.1.9`。

## 0.1.8 — 双栏任务详细配置

### 新增

- 新增 SRA/M7A 托管任务详细配置。领取奖励可逐项选择；差分宇宙可配置
  运行次数、难度、演算类别、秘技、积分奖励和饰品提取；货币战争可配置
  博弈类别、难度/职级、策略、重开、速通、运行次数和饰品提取。
- 新增 HSR 脚本页主从双栏任务编辑器。左栏选择固定模块并展示当前引擎与摘要，
  右栏只编辑当前模块实际使用的引擎配置；脚本直控继续完全使用原生配置，不读取
  这些托管任务字段。

### 兼容

- 六个新增配置组均为加法变更，缺失时采用 0.1.7 的固定运行策略作为默认值，
  旧脚本无需迁移。
- `M7A.LowPerformanceMode` 仍是差分宇宙稳定模式的唯一来源，避免为同一选择
  新增重复字段；详细配置页只是把它移动到对应任务上下文展示。

### 发行

- `automas-script-hsr` 与 `automas-hsr-adapter-sra` 升级到 `0.1.7`。
- `automas-hsr-adapter-m7a` 与一键安装元包 `automas-hsr` 升级到 `0.1.8`。
- 元包最低版本锁定为 core/SRA `0.1.7`、M7A `0.1.8`。

## 0.1.7 — 脚本直控与 Config v2 运行安全修复

### 新增

- 新增脚本级 `Control.Direct` 直控模式。用户可明确选择 SRA 或 M7A：
  SRA 直接执行所选原生配置的完整计划，M7A 直接执行原生 `main` 计划；MAS
  不再按用户、模块或任务映射改写配置，也不产生模块完成态写回。
- 新增原生配置入口和进程生命周期接口，可从 HSR 脚本页打开/停止
  `SRA.exe` 或 `March7th Launcher.exe`。配置器与任务运行共用外部路径锁，
  禁止同时改写同一安装目录或 SRA AppData。
- 新增游戏后端与 `browser.runtime.v1` 协调能力快照。当前上游 SRA/M7A
  缺少安全的 external-session/external-owner 交接能力，因此 MAS 托管云星铁
  保持 fail-closed；原生脚本自行托管云游戏仅允许配合脚本直控。

### 修复

- SRA 权威配置切换账号时只调用公开的 `get(section, key)` 接口，不再访问宿主
  Config v2 已移除的 `_config_item_index` 私有字段。
- 周常、历战余响及状态标签统一使用 UTC+4 游戏日口径；北京时间周一
  00:00–04:00 仍属于上一游戏周，不再提前翻周或把完成状态写到下一周。
- SRA 与 M7A 会话配置备份增加带版本的完整状态、路径身份校验、孤儿备份恢复和
  证据隔离。只有完整备份才允许恢复；缺失、损坏或半写状态会整体隔离并中止，
  禁止把半成品当原配置，也禁止在已知缺项时边恢复边建立新基准。
- 配置检查阶段只把 Pydantic `ValidationError` 归一为脱敏的字段位置/错误类型；
  其他 `ValueError` 继续上抛，账号、密码和通知密钥不随原始 input 回显。

### 发行

- `automas-script-hsr` 升级到 `0.1.6`。
- `automas-hsr-adapter-sra` 升级到 `0.1.6`，要求核心
  `>=0.1.6,<0.2.0`。
- `automas-hsr-adapter-m7a` 升级到 `0.1.7`，要求核心
  `>=0.1.6,<0.2.0`。
- 一键安装元包 `automas-hsr` 升级到 `0.1.7`，并将 core/SRA/M7A 最低版本
  分别锁定为 `0.1.6` / `0.1.6` / `0.1.7`，避免旧 wheel 与新契约混装。

### 边界

- Managed 下载、覆盖安装和网络 release check 仍保持 fail-closed。
- 自动化测试不替代真实 SRA/M7A、游戏、断电/强杀及 AUTO-MAS GUI 联调；
  SRA 多文件恢复不宣称跨文件系统事务原子性。

## 0.1.5 — 托管更新事务内核（默认仍关闭）

- 新增 HSR 插件自有的事务更新内核：固定 release/asset 身份、大小与
  SHA-256 校验，安全 ZIP 解压、同卷 staging、跨进程锁、journal、崩溃
  恢复及保留上一版本的手动回滚。
- 新增 SRA/M7A Managed 布局声明。SRA 安装目录整体由发布包管理且不触碰
  `%APPDATA%\SRA`；M7A 仅迁移 `config.yaml`、用户 YAML、日志和截图，
  `sponsor.jpg` 与其检查器始终作为同一 release 成对更新。
- 增加 17 项 deterministic 事务/安全测试；真实下载、真实进程占用和真实
  Windows 安装仍未手测，因此 `managed_enabled` 继续 fail-closed。
- `automas-script-hsr` 升级到 `0.1.4`；
  `automas-hsr-adapter-sra` 升级到 `0.1.4`；
  `automas-hsr-adapter-m7a` 与一键安装元包升级到 `0.1.5`。
- SRA/M7A 能力描述版本更新为已固定 release 的 `2.18.3` / `2026.6.8`。

## 0.1.4 — 外部安装版本与更新策略契约

### 新增

- HSR 核心新增稳定的安装快照与更新策略 DTO；适配器版本和用户安装的脚本版本
  不再混为同一字段。
- SRA 适配器通过 `SRA-cli.exe` 的 PE fixed-file metadata 只读探测已安装版本，
  不增加 pywin32 依赖。
- M7A 适配器从上游真实路径 `assets/config/version.txt` 只读探测版本。
- 能力快照向已认证前端暴露各引擎的 update policy 与 installation snapshot。
- 固定 SRA v2.18.3 与 M7A v2026.6.8 的 GitHub release ID、asset ID、文件大小
  和 GitHub 计算的 SHA-256 digest，供后续更新器严格比对。

### 安全边界

- 默认模式为 External；Custom-fork 仅只读探测。
- Managed 与网络 release check 仍 fail closed。固定清单随 AUTO-MAS 插件版本发布，
  可检测上游可变 release 的资产漂移；事务安装、配置迁移和回滚接通前不得因为已有
  digest 就宣称 Managed 可用。

### 发行

- `automas-script-hsr` 升级到 `0.1.3`。
- `automas-hsr-adapter-sra` 升级到 `0.1.3`，要求核心 `>=0.1.3`。
- `automas-hsr-adapter-m7a` 升级到 `0.1.4`，要求核心 `>=0.1.3`。
- 一键安装元包 `automas-hsr` 升级到 `0.1.4` 并锁定上述最低兼容版本。

## 0.1.3 — 培养目标执行闭环修复

### 修复

- M7A 在启用培养目标且未配置手动主关卡时，仍开启 `power_enable` 进入原生
  Power 流程，并用 `侵蚀隧洞=无` 覆盖旧的手动副本选择，避免静默跳过或误刷
  上一轮残留关卡。
- 移除“清体力未开启，跳过历战余响和清体力”这一伪成功标记；该输出不再能让
  Daily 被错误判定为成功。
- SRA 培养目标模式明确由 SRA 原生逻辑接管历战余响是否进入执行计划。MAS
  不再因缺少手动 EOW 关卡记录跳过，而是始终监测真实日志，仅在确认完成后回写。
- SRA 输出“未找到任何培养目标任务”“未识别到可执行任务”，或全部目标 OCR
  均为空时，即使进程退出码为 0 也按失败处理；部分 OCR 为空但至少一个目标识别
  成功时不误判。
- `M7AOrnamentWeeklyCount` 的 0..7 限制改为 Pydantic `Annotated` 运行时
  约束；`PluginField(min/max)` 仅保留为宿主 UI 元数据，测试替身与真实宿主一致。

### 发行

- `automas-script-hsr` 升级到 `0.1.2`。
- `automas-hsr-adapter-sra` 升级到 `0.1.2`，要求核心 `>=0.1.2`。
- `automas-hsr-adapter-m7a` 升级到 `0.1.3`，要求核心 `>=0.1.2`。
- 一键安装元包 `automas-hsr` 升级到 `0.1.3` 并锁定上述最低兼容版本。

## 0.1.2 — M7A 非 Daily 超时传递修复

### 修复

- `ReceiveRewards`、`DivergentUniverse` 与 `CurrencyWars` 创建原生运行计划时，
  将脚本级 `timeout_seconds` 显式传入共用的 patch 运行闭包，避免计划创建阶段
  因未知关键字参数抛出 `TypeError`。
- 新增三个非 Daily 模块的运行计划回归测试，验证计划可执行并将超时值原样传递
  给 M7A runner。

### 发行

- `automas-hsr-adapter-m7a` 升级到 `0.1.2`。
- 一键安装元包 `automas-hsr` 升级到 `0.1.2`，并要求
  `automas-hsr-adapter-m7a>=0.1.2,<0.2.0`。
- `automas-script-hsr` 与 `automas-hsr-adapter-sra` 保持 `0.1.1`。

## 0.1.1 — 培养目标双引擎支持

### 新增

- 公共配置 `HSRConfig.CultivationTarget`，包含四个引擎无关字段：
  - `Enabled: bool = False`
  - `M7ARecognitionScheme: Literal["instance","drop"] = "instance"`
  - `M7AOrnamentWeeklyCount: int = 1`（0..7）
  - `M7AUseUserStageWhenOnlyRelics: bool = False`
- SRA 适配器：Daily 模块开启培养目标时写入
  `trailblazePower.useBuildTarget=true`、`tasklist=[]`，由 SRA 原生识别流程
  决定副本；关闭时显式重置 `useBuildTarget=false`，保持手动副本行为。
  目标模式下 `tasklist` 为空不再被判为「无可执行副本」而跳过 Daily。
- M7A 适配器：Daily 模块开启培养目标时 MAS 完全接管四个 M7A 原生键
  (`build_target_enable` / `build_target_scheme` /
  `build_target_ornament_weekly_count` /
  `build_target_use_user_instance_when_only_erosion_and_ornament`)；
  关闭时显式写入 `build_target_enable=false`。
  非法 scheme、越界次数、顶层非对象、写盘失败均 fail closed。
- 公共编排层 `_resolve_daily_runnable_parts`：培养目标启用时即使
  `main_configured` 为 false 也不跳过 Daily。
- 测试：新增 `test_cultivation_target_contract.py`（21 例）、
  `test_sra_cultivation_target.py`（23 例）、
  `test_m7a_cultivation_target.py`（45 例）。

### 变更

- 四个 distribution 版本从 `0.1.0` 升至 `0.1.1`。
- 内部依赖下限从 `>=0.1.0,<0.2.0` 升至 `>=0.1.1,<0.2.0`。
- `M7A_DAILY_PATCH_WHITELIST` 新增三个键：`build_target_scheme`、
  `build_target_ornament_weekly_count`、
  `build_target_use_user_instance_when_only_erosion_and_ornament`。
- `build_m7a_daily_patch` 新增 `cultivation_target` 参数。

### 兼容性

- 默认关闭，旧配置无需迁移。
- 关闭时 SRA/M7A 适配器严格保持 0.1.0 的手动副本/EOW 行为。
- 开关切换时显式重置上一轮脏状态，不跨轮残留。
- 失败、超时、取消不产生伪完成状态或半写配置。

### 参考版本

- StarRailAssistant v2.16.1
- March7thAssistant v2026.4.27

## 0.1.0 — 首次发布

四个 distribution 的初始版本。
