# Changelog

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
