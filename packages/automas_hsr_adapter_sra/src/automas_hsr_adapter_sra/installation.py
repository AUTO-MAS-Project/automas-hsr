from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from pathlib import Path
from typing import Any

from automas_script_hsr import (
    HSRInstallationSnapshot,
    HSRManagedUpdateLayout,
    HSRTrustedArtifact,
    HSRTrustedRelease,
    HSRUpdateDescriptor,
)


SRA_EXECUTABLE = "SRA-cli.exe"

SRA_MANAGED_LAYOUT = HSRManagedUpdateLayout(
    engine="SRA",
    required_paths=(
        SRA_EXECUTABLE,
        "SRA.exe",
    ),
)

SRA_TRUSTED_RELEASE = HSRTrustedRelease(
    engine="SRA",
    release_id=356763543,
    tag="v2.18.3",
    version="2.18.3",
    channel="stable",
    published_at="2026-07-20T14:04:49Z",
    upstream_immutable=False,
    artifacts=(
        HSRTrustedArtifact(
            asset_id=483523868,
            name="StarRailAssistant_Full_v2.18.3.zip",
            download_url=(
                "https://github.com/Shasnow/StarRailAssistant/releases/"
                "download/v2.18.3/StarRailAssistant_Full_v2.18.3.zip"
            ),
            size=174872014,
            sha256=(
                "4ee5a9c407e418c0c5fc5b0b6fbba80"
                "c7c0c28ea0e0051ea31e7eddd85e4dd86"
            ),
        ),
    ),
)

SRA_UPDATE_DESCRIPTOR = HSRUpdateDescriptor(
    engine="SRA",
    repository_url="https://github.com/Shasnow/StarRailAssistant",
    release_check_enabled=False,
    managed_enabled=False,
    managed_block_reason=(
        "插件已具备固定资产与事务安装内核，但宿主鉴权下载/进度接口及真实"
        "Windows SRA 安装、占用与回滚手测尚未闭合"
    ),
    trusted_asset_metadata=True,
    trusted_releases=(SRA_TRUSTED_RELEASE,),
)


class _VSFixedFileInfo(ctypes.Structure):
    _fields_ = [
        ("signature", wintypes.DWORD),
        ("structure_version", wintypes.DWORD),
        ("file_version_ms", wintypes.DWORD),
        ("file_version_ls", wintypes.DWORD),
        ("product_version_ms", wintypes.DWORD),
        ("product_version_ls", wintypes.DWORD),
        ("file_flags_mask", wintypes.DWORD),
        ("file_flags", wintypes.DWORD),
        ("file_os", wintypes.DWORD),
        ("file_type", wintypes.DWORD),
        ("file_subtype", wintypes.DWORD),
        ("file_date_ms", wintypes.DWORD),
        ("file_date_ls", wintypes.DWORD),
    ]


def _configured_root(script_config: Any) -> str:
    if isinstance(script_config, dict):
        group = script_config.get("SRA")
        return str((group.get("Path") or "") if isinstance(group, dict) else "")
    try:
        return str(script_config.get("SRA", "Path") or "")
    except (AttributeError, TypeError):
        group = getattr(script_config, "SRA", None)
        return str(getattr(group, "Path", "") or "")


def _read_windows_file_version(executable: Path) -> str | None:
    """Read PE fixed-file version without introducing a pywin32 dependency."""

    if os.name != "nt":
        return None

    version_api = ctypes.windll.version
    handle = wintypes.DWORD()
    size = version_api.GetFileVersionInfoSizeW(
        str(executable),
        ctypes.byref(handle),
    )
    if not size:
        return None

    buffer = ctypes.create_string_buffer(size)
    if not version_api.GetFileVersionInfoW(
        str(executable),
        0,
        size,
        buffer,
    ):
        return None

    value_pointer = ctypes.c_void_p()
    value_length = wintypes.UINT()
    if not version_api.VerQueryValueW(
        buffer,
        "\\",
        ctypes.byref(value_pointer),
        ctypes.byref(value_length),
    ):
        return None
    if value_length.value < ctypes.sizeof(_VSFixedFileInfo):
        return None

    info = ctypes.cast(
        value_pointer,
        ctypes.POINTER(_VSFixedFileInfo),
    ).contents
    if info.signature != 0xFEEF04BD:
        return None

    parts = (
        info.file_version_ms >> 16,
        info.file_version_ms & 0xFFFF,
        info.file_version_ls >> 16,
        info.file_version_ls & 0xFFFF,
    )
    return ".".join(str(part) for part in parts)


class SRAUpdateProvider:
    descriptor = SRA_UPDATE_DESCRIPTOR
    managed_layout = SRA_MANAGED_LAYOUT

    def inspect(self, script_config: Any) -> HSRInstallationSnapshot:
        raw_root = _configured_root(script_config).strip()
        if not raw_root:
            return HSRInstallationSnapshot(
                engine="SRA",
                installed=False,
                ready=False,
                root_path="",
                executable_path="",
                version=None,
                version_source=None,
                message="未配置 SRA 安装目录",
            )

        root = Path(raw_root).expanduser()
        executable = root / SRA_EXECUTABLE
        if not executable.is_file():
            return HSRInstallationSnapshot(
                engine="SRA",
                installed=False,
                ready=False,
                root_path=str(root),
                executable_path=str(executable),
                version=None,
                version_source=None,
                message=f"未找到 {SRA_EXECUTABLE}",
            )

        version = _read_windows_file_version(executable)
        return HSRInstallationSnapshot(
            engine="SRA",
            installed=True,
            ready=True,
            root_path=str(root),
            executable_path=str(executable),
            version=version,
            version_source="pe.fixed_file_info" if version else None,
            message=(
                "已检测到 SRA 安装"
                if version
                else "已检测到 SRA 安装，但无法读取 PE 版本信息"
            ),
        )
