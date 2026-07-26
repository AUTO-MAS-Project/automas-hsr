# AUTO-MAS HSR Plugins

AUTO-MAS 的崩坏：星穹铁道插件工作区，也是 HSR 插件及其引擎适配器的唯一源码仓库。

主程序不内置本仓库源码，也不把 HSR 脚本随主程序捆绑安装。完整体验可一键安装
`automas-hsr`；只使用单个引擎时，也可在 AUTO-MAS 插件市场单独选择 SRA 或
三月七助手适配器，适配器依赖会自动安装 HSR 核心包。

## Packages

- `automas-hsr`：一键安装 HSR 核心包与两个引擎适配器的 meta-package。
- `automas-script-hsr`：HSR 脚本入口、配置模型、调度和公共契约。
- `automas-hsr-adapter-sra`：StarRailAssistant 适配器。
- `automas-hsr-adapter-m7a`：三月七助手适配器。

每个目录独立构建为一个 Python distribution。`automas-hsr` 不包含运行时代码或
插件 entry point；适配器依赖 `automas-script-hsr`，适配器之间互不依赖。

## External inspection and managed transaction foundation (0.1.5+)

- 能力快照中的适配器 `version` 表示该适配器验证过的上游基线，不代表用户当前
  安装的脚本版本。
- SRA 安装版本从 `SRA-cli.exe` 的 PE fixed-file metadata 读取；M7A 从
  `assets/config/version.txt` 读取。探测过程不启动脚本、游戏或 Agent。
- 默认模式是 External，只读展示路径、可用性和本地版本；源码 fork 可使用
  Custom-fork 语义，MAS 不修改其目录。
- AUTO-MAS 插件版本固定了经 GitHub Release API 观察到的 release ID、asset ID、
  文件大小与 SHA-256 digest；上游 release 可变更，因此运行时必须与固定清单逐项
  一致，不能盲目信任 `latest` 或下载后自算哈希。
- HSR 核心包已提供固定资产校验、安全解压、同卷 staging、跨进程锁、journal、
  崩溃恢复和手动回滚的事务内核；SRA/M7A 适配器也声明了各自的安装布局与配置
  保留边界。
- Managed 下载与覆盖安装仍未对用户开放：宿主鉴权下载/进度接口及真实 Windows
  SRA/M7A 安装测试接通前继续 fail closed。事务内核通过 deterministic 测试不等于
  真实安装链已经验收。

## Cultivation Target (0.1.1+)

培养目标模式让 HSR 双引擎使用各自原生培养目标识别流程，由公共配置
`CultivationTarget.Enabled` 统一开关。默认关闭，旧配置与现有手动副本行为完全不变。

### 公共配置（`HSRConfig.CultivationTarget`）

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `Enabled` | `bool` | `False` | 由当前 `TaskMapping.Daily` 选中的引擎使用其原生培养目标能力 |
| `M7ARecognitionScheme` | `Literal["instance","drop"]` | `"instance"` | M7A 识别方案：instance=按副本名称，drop=按副本素材 |
| `M7AOrnamentWeeklyCount` | `int` | `1` | M7A 饰品提取周次数，范围 0..7 |
| `M7AUseUserStageWhenOnlyRelics` | `bool` | `False` | 仅识别到侵蚀隧洞和饰品提取时是否改用用户手动副本 |

`Enabled` 只表达引擎无关的意图；`M7A*` 前缀字段只由 M7A 适配器解释，SRA 适配器
忽略它们。公共层不传递任何引擎原生键。

### SRA 适配（`automas-hsr-adapter-sra`）

- 参考版本：StarRailAssistant v2.18.3
- 开启时写入 `trailblazePower.useBuildTarget=true`、`tasklist=[]`，由 SRA 原生
  识别流程决定副本；MAS 不向 tasklist 注入手动副本（含 EOW）。
- SRA 原生培养目标可能自行把 EOW 加入计划，且没有“仅排除 EOW”的配置开关；
  因此目标模式下 EOW 的执行时机由 SRA 接管，MAS 只根据真实日志回写完成状态。
- 关闭时显式写入 `useBuildTarget=false`，严格保持现有手动副本/EOW tasklist 行为。
- 目标模式下 `tasklist` 为空不会被判为「无可执行副本」而跳过 Daily。
- 无培养目标、无可执行任务、全部 OCR 为空均按失败处理，不接受退出码 0 的
  空运行作为成功。

### M7A 适配（`automas-hsr-adapter-m7a`）

- 参考版本：March7thAssistant v2026.6.8
- 开启时 MAS 完全接管四个 M7A 原生键：
  `build_target_enable`、`build_target_scheme`、
  `build_target_ornament_weekly_count`、
  `build_target_use_user_instance_when_only_erosion_and_ornament`。
- 有手动 `Stage.ScriptStage` 时保留其回退语义；没有手动主关卡时写入
  `侵蚀隧洞=无` 的安全占位并开启 Power 流程，避免沿用旧关卡。
- 关闭时显式写入 `build_target_enable=false`，其余手动副本行为不变。
- 非法 scheme、越界次数、顶层非对象、写盘失败均 fail closed，不产生半文件。

### 行为差异

| 维度 | SRA | M7A |
| --- | --- | --- |
| 开关字段 | `trailblazePower.useBuildTarget` | `build_target_enable` |
| 识别方案 | 原生流程，无 MAS 侧参数 | `build_target_scheme`（instance/drop） |
| 饰品次数 | 由 SRA 自行决定 | `build_target_ornament_weekly_count` |
| 回退副本 | 不注入（tasklist 为空） | 保留 `Stage.ScriptStage` |
| 完成判定 | 依赖 SRA 日志/退出码 | 依赖 M7A 日志/退出码 |

### 可观测性与已知限制

- 开关切换时 SRA/M7A 适配器均显式重置上一轮脏状态（useBuildTarget /
  build_target_enable），不会跨轮残留。
- 培养目标模式下 MAS 不伪造完成状态：EOW/周常仍依赖
  `detect_echo_of_war_completion` / `detect_weekly_completion` 从原生日志
  中提取证据；SRA 目标模式只是扩大 EOW 日志监测范围，不会无证据写完成。
- SRA 目标模式下若 SRA 本身未返回可判断的完成日志，MAS 不会标记 EOW 完成，
  下次运行会继续尝试。
- `M7AOrnamentWeeklyCount` 的 0..7 边界在公共 schema 中通过 Pydantic
  `Annotated` 约束执行，`PluginField(min=0,max=7)` 同时向 UI 暴露边界；
  M7A 适配器在 `build_m7a_daily_patch` 中再次做整数与范围校验，非法值抛
  `ValueError` 并 fail closed。

## Development

```powershell
uv sync --locked --all-packages --group dev
uv run python -m unittest discover -s tests -v
uv run python scripts/build_all.py
uv run twine check dist/*/*
uv run python scripts/smoke_wheels.py dist --mode local-adapter-resolution
uv run python scripts/smoke_wheels.py dist --mode local-meta-resolution
```

## Publishing

发行只通过 GitHub Actions 和 PyPI Trusted Publishing 完成，不保存长期 PyPI
token，也不从开发机直接上传。完整配置与首发流程见 [docs/release.md](docs/release.md)。
