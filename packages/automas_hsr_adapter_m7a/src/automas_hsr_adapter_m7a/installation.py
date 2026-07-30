from __future__ import annotations

from pathlib import Path
from typing import Any

from automas_script_hsr import (
    HSRInstallationSnapshot,
    HSRManagedUpdateLayout,
    HSRPreservationRule,
    HSRTrustedArtifact,
    HSRTrustedRelease,
    HSRUpdateDescriptor,
)


M7A_EXECUTABLE = "March7th Assistant.exe"
M7A_VERSION_PATH = Path("assets") / "config" / "version.txt"

M7A_MANAGED_LAYOUT = HSRManagedUpdateLayout(
    engine="M7A",
    required_paths=(
        M7A_EXECUTABLE,
        M7A_VERSION_PATH.as_posix(),
        "assets/app/images/sponsor.jpg",
        "module/config/__init__.py",
    ),
    preserved_paths=(
        HSRPreservationRule("config.yaml"),
        HSRPreservationRule("config"),
        HSRPreservationRule("warp.json"),
        HSRPreservationRule("logs"),
        HSRPreservationRule("screenshots"),
        HSRPreservationRule("settings"),
        HSRPreservationRule("smtp_temp.bin"),
    ),
)

M7A_TRUSTED_RELEASE = HSRTrustedRelease(
    engine="M7A",
    release_id=336015716,
    tag="v2026.6.8",
    version="2026.6.8",
    channel="stable",
    published_at="2026-06-08T14:48:28Z",
    upstream_immutable=False,
    artifacts=(
        HSRTrustedArtifact(
            asset_id=441830058,
            name="March7thAssistant_full.zip",
            download_url=(
                "https://github.com/moesnow/March7thAssistant/releases/"
                "download/v2026.6.8/March7thAssistant_full.zip"
            ),
            size=747724694,
            sha256=(
                "6bb1f9a599f94603cddfbc01e0cdd7d4"
                "705ba19516027c950bf8067627fcabd9"
            ),
        ),
    ),
)

M7A_UPDATE_DESCRIPTOR = HSRUpdateDescriptor(
    engine="M7A",
    repository_url="https://github.com/moesnow/March7thAssistant",
    release_check_enabled=False,
    managed_enabled=False,
    managed_block_reason=(
        "插件已具备固定资产、事务内核与 sponsor/checker 成对布局，但宿主"
        "鉴权下载/进度接口及真实 Windows M7A 迁移与回滚手测尚未闭合"
    ),
    trusted_asset_metadata=True,
    trusted_releases=(M7A_TRUSTED_RELEASE,),
)


def _configured_root(script_config: Any) -> str:
    if isinstance(script_config, dict):
        group = script_config.get("M7A")
        return str((group.get("Path") or "") if isinstance(group, dict) else "")
    try:
        return str(script_config.get("M7A", "Path") or "")
    except (AttributeError, TypeError):
        group = getattr(script_config, "M7A", None)
        return str(getattr(group, "Path", "") or "")


def _read_version(version_path: Path) -> str | None:
    try:
        lines = version_path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return None
    for line in lines:
        version = line.strip()
        if version:
            return version[:128]
    return None


class M7AUpdateProvider:
    descriptor = M7A_UPDATE_DESCRIPTOR
    managed_layout = M7A_MANAGED_LAYOUT

    def inspect(self, script_config: Any) -> HSRInstallationSnapshot:
        raw_root = _configured_root(script_config).strip()
        if not raw_root:
            return HSRInstallationSnapshot(
                engine="M7A",
                installed=False,
                ready=False,
                root_path="",
                executable_path="",
                version=None,
                version_source=None,
                message="未配置三月七助手安装目录",
            )

        root = Path(raw_root).expanduser()
        executable = root / M7A_EXECUTABLE
        if not executable.is_file():
            return HSRInstallationSnapshot(
                engine="M7A",
                installed=False,
                ready=False,
                root_path=str(root),
                executable_path=str(executable),
                version=None,
                version_source=None,
                message=f"未找到 {M7A_EXECUTABLE}",
            )

        version = _read_version(root / M7A_VERSION_PATH)
        return HSRInstallationSnapshot(
            engine="M7A",
            installed=True,
            ready=True,
            root_path=str(root),
            executable_path=str(executable),
            version=version,
            version_source=(
                M7A_VERSION_PATH.as_posix()
                if version
                else None
            ),
            message=(
                "已检测到三月七助手安装"
                if version
                else "已检测到三月七助手安装，但无法读取版本文件"
            ),
        )
