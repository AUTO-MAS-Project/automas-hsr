# Agent Instructions

本仓库维护 AUTO-MAS 的 HSR 插件工作区。

- `packages/` 下每个目录是独立 Python distribution；项目名、公开 entry point 和包路径不得随意变更。
- `automas-hsr` 只负责一键安装核心包与两个引擎适配器，不包含运行时代码或插件 entry point。
- `automas-script-hsr` 是 HSR 编排和契约的唯一拥有者；SRA、三月七适配器只能依赖它，不能互相依赖。
- 插件通过稳定的 DTO 或 JSON 兼容字典跨包协作，不能将某个适配器的内部模型作为另一个包的契约。
- 代码使用 AUTO-MAS 主程序提供的 `app` 插件接口时，应保持与宿主兼容，不把宿主实现复制进本仓库。
- 修改包的代码或发行契约时，同步更新对应测试、版本和内部依赖下限。
- 提交前运行 `uv run python -m unittest discover -s tests -v` 和 `uv run python scripts/build_all.py`。
- 不提交 `dist/`、`build/`、`*.egg-info`、虚拟环境或 Python 缓存。

## 版本号与 PyPI 自动发布

本仓库的 `.github/workflows/publish.yml` 会监视 `main` 上四个 distribution 的
`pyproject.toml`。一旦某个 `[project].version` 相比 push 前的提交发生变化，该包就会
自动测试、构建，并通过 PyPI Trusted Publishing 上传；修改其他字段但不修改版本号
不会发布。

版本文件与 distribution 的对应关系：

- `packages/automas_script_hsr/pyproject.toml` → `automas-script-hsr`
- `packages/automas_hsr_adapter_sra/pyproject.toml` → `automas-hsr-adapter-sra`
- `packages/automas_hsr_adapter_m7a/pyproject.toml` → `automas-hsr-adapter-m7a`
- `packages/automas_hsr/pyproject.toml` → `automas-hsr`

Agent 修改版本时必须遵守：

- 修改版本号等同于安排该版本在合入 `main` 后正式发布；动手前应明确告知维护者这一副作用。
- PyPI 版本和发行文件不可覆盖。不得复用已经发布的版本号，也不得通过降版本来覆盖旧包。
- 同一提交可以提升多个包的版本。工作流会只运行一次全仓测试和构建，再固定按
  `automas-script-hsr` → SRA adapter → M7A adapter → `automas-hsr` 的顺序发布。
- 核心包版本变化时，同步检查两个 adapter 的核心依赖下限；发行契约变化时按需提升
  adapter 和聚合包版本。不要为了“保持一致”无条件提升没有变化的 distribution。
- 自动发布全局串行，失败不会越过前序包继续发布；修复后重新运行原 workflow 即可。
  上传步骤允许跳过同版本的既有文件，仅用于部分成功后的安全重跑，不代表允许复用版本。
- `workflow_dispatch` 和包级 tag 仍作为人工恢复入口。手动发布的版本必须与对应
  `pyproject.toml` 完全一致；tag 必须指向 `main` 历史中的提交。
- GitHub environment 与 PyPI Publisher 名称属于发布契约，不得随意改名：
  `pypi-script-hsr`、`pypi-adapter-sra`、`pypi-adapter-m7a`、`pypi-hsr`。
