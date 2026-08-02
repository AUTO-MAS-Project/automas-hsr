from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Awaitable,
    Callable,
    Literal,
    Protocol,
    runtime_checkable,
)

if TYPE_CHECKING:
    from .managed_update import HSRManagedUpdateLayout


HSREngine = Literal["SRA", "M7A"]
HSRPhase = Literal["daily", "weekly"]
HSRRunStatus = Literal["completed", "failed", "incomplete", "skipped"]
HSRManagedFieldType = Literal[
    "boolean",
    "integer",
    "number",
    "string",
    "select",
    "json",
    "stage",
]
HSRUpdateMode = Literal["external", "managed", "custom-fork"]
HSRUpdateChannel = Literal["stable", "prerelease"]
HSRBrowserHandoffCompatibility = Literal[
    "unsupported",
    "requires-mas-external-owner-build",
    "requires-mas-external-session-build",
    "supported",
]
HSRLogCallback = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class HSRTaskDescriptor:
    """适配器声明的规范化 HSR 任务。"""

    key: str
    name: str
    phase: HSRPhase
    description: str
    default_enabled: bool = False
    strategy_lines: tuple[str, ...] = ()
    native_tasks: tuple[str, ...] = ()

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRAdapterDescriptor:
    """HSR 引擎适配器的静态能力描述。"""

    engine: HSREngine
    display_name: str
    version: str
    tasks: tuple[HSRTaskDescriptor, ...]
    supported_modes: tuple[str, ...] = ("AutoProxy",)
    capabilities: frozenset[str] = frozenset()
    browser_handoff_compatibility: HSRBrowserHandoffCompatibility = "unsupported"
    browser_handoff_upstream_supported: bool = False

    def asdict(self) -> dict[str, Any]:
        data = asdict(self)
        data["capabilities"] = sorted(self.capabilities)
        return data


@dataclass(frozen=True, slots=True)
class HSRTrustedArtifact:
    """One release asset pinned by an AUTO-MAS plugin release."""

    asset_id: int
    name: str
    download_url: str
    size: int
    sha256: str
    content_type: str = "application/zip"

    def __post_init__(self) -> None:
        if self.asset_id <= 0:
            raise ValueError("asset_id 必须为正整数")
        if not self.name.strip():
            raise ValueError("可信资产名称不能为空")
        if not self.download_url.startswith("https://"):
            raise ValueError("可信资产下载地址必须使用 HTTPS")
        if self.size <= 0:
            raise ValueError("可信资产大小必须为正整数")
        digest = self.sha256.strip().lower()
        if len(digest) != 64 or any(
            character not in "0123456789abcdef" for character in digest
        ):
            raise ValueError("可信资产 SHA-256 必须是 64 位十六进制字符串")
        object.__setattr__(self, "sha256", digest)

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRTrustedRelease:
    """Release metadata pinned in the signed/versioned plugin distribution."""

    engine: HSREngine
    release_id: int
    tag: str
    version: str
    channel: HSRUpdateChannel
    published_at: str
    upstream_immutable: bool
    artifacts: tuple[HSRTrustedArtifact, ...]

    def __post_init__(self) -> None:
        if self.release_id <= 0:
            raise ValueError("release_id 必须为正整数")
        if not self.tag.strip() or not self.version.strip():
            raise ValueError("可信 release 的 tag/version 不能为空")
        if not self.published_at.strip():
            raise ValueError("可信 release 的发布时间不能为空")
        if not self.artifacts:
            raise ValueError("可信 release 至少需要一个固定资产")
        asset_ids = [artifact.asset_id for artifact in self.artifacts]
        if len(asset_ids) != len(set(asset_ids)):
            raise ValueError("可信 release 不能包含重复 asset_id")

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRUpdateDescriptor:
    """Adapter-owned update policy exposed without performing network I/O."""

    engine: HSREngine
    repository_url: str
    default_mode: HSRUpdateMode = "external"
    available_modes: tuple[HSRUpdateMode, ...] = (
        "external",
        "custom-fork",
        "managed",
    )
    default_channel: HSRUpdateChannel = "stable"
    prerelease_opt_in: bool = True
    release_check_enabled: bool = False
    managed_enabled: bool = False
    managed_block_reason: str | None = None
    trusted_asset_metadata: bool = False
    trusted_releases: tuple[HSRTrustedRelease, ...] = ()

    def __post_init__(self) -> None:
        if self.default_mode not in self.available_modes:
            raise ValueError("default_mode 必须包含在 available_modes 中")
        if self.trusted_asset_metadata and not self.trusted_releases:
            raise ValueError("声明可信资产元数据时必须提供固定 release 清单")
        if self.trusted_releases and not self.trusted_asset_metadata:
            raise ValueError("固定 release 清单必须显式声明可信资产元数据")
        release_ids = [release.release_id for release in self.trusted_releases]
        if len(release_ids) != len(set(release_ids)):
            raise ValueError("可信 release 清单不能包含重复 release_id")
        if any(
            release.engine != self.engine for release in self.trusted_releases
        ):
            raise ValueError("可信 release 与更新描述器的引擎不一致")
        if self.managed_enabled and not self.trusted_asset_metadata:
            raise ValueError("启用 Managed 更新前必须具备可信资产元数据")
        if not self.managed_enabled and not str(
            self.managed_block_reason or ""
        ).strip():
            raise ValueError("禁用 Managed 更新时必须声明阻断原因")

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRInstallationSnapshot:
    """Read-only snapshot of one configured external script installation."""

    engine: HSREngine
    installed: bool
    ready: bool
    root_path: str
    executable_path: str
    version: str | None
    version_source: str | None
    message: str

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRNativeConfigOption:
    """One adapter-owned native configuration selectable by stable id."""

    id: str
    label: str
    path: str

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRNativeControlSnapshot:
    """Read-only readiness snapshot for an upstream native-control surface."""

    engine: HSREngine
    configurator_ready: bool
    direct_run_ready: bool
    configurator_reason: str
    direct_run_reason: str
    launcher_path: str
    selected_config: str
    configs: tuple[HSRNativeConfigOption, ...] = ()

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRManagedFieldOption:
    """One value exposed by an adapter-discovered select field."""

    value: Any
    label: str

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRManagedField:
    """A native setting discovered from the configured SRA/M7A installation."""

    key: str
    label: str
    type: HSRManagedFieldType
    value: Any
    description: str = ""
    options: tuple[HSRManagedFieldOption, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    readonly: bool = False

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRManagedModule:
    """Per-engine dynamic form for one canonical managed task."""

    key: str
    engine: HSREngine
    fields: tuple[HSRManagedField, ...]
    source: str
    warnings: tuple[str, ...] = ()

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRStageOption:
    """统一阶段选项。"""

    id: str
    label: str
    detail: str = ""
    cost: int | None = None
    max_count: int | None = None
    native_payload: dict[str, Any] = field(default_factory=dict)

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRStageCategory:
    """统一阶段分类。"""

    key: str
    label: str
    options: tuple[HSRStageOption, ...]

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class HSRRunRequest:
    """控制器执行一个规范任务所需的上下文。"""

    script_id: str
    user_id: str
    user_name: str
    task: HSRTaskDescriptor
    timeout_seconds: int
    script_config: Any
    user_config: Any
    log: HSRLogCallback
    extra: dict[str, Any] = field(default_factory=dict)


class HSRNativeRunResult(Protocol):
    """Minimum result shape returned by an upstream engine runner."""

    success: bool
    output: str
    error: str
    returncode: int


@dataclass(frozen=True, slots=True)
class HSRNativeRunPlan:
    """Adapter-owned native command ready to be executed once."""

    run: Callable[[], Awaitable[HSRNativeRunResult]]


@dataclass(frozen=True, slots=True)
class HSRRunResult:
    """控制器返回的规范化结果。"""

    status: HSRRunStatus
    summary: str = ""
    completion_evidence: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    native_result: Any = field(default=None, repr=False, compare=False)

    @property
    def success(self) -> bool:
        return self.status == "completed"

    @classmethod
    def from_native(
        cls,
        result: HSRNativeRunResult,
        *,
        default_summary: str,
        default_error: str,
    ) -> "HSRRunResult":
        """Normalize a typed upstream result without inventing missing evidence."""

        if result.success:
            return cls(
                status="completed",
                summary=str(result.output or default_summary),
                completion_evidence={"returncode": result.returncode},
                native_result=result,
            )
        return cls(
            status="failed",
            error=str(result.error or default_error),
            native_result=result,
        )

    def asdict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "summary": self.summary,
            "completion_evidence": dict(self.completion_evidence),
            "error": self.error,
        }


@runtime_checkable
class HSRTaskCatalogProvider(Protocol):
    """任务获取服务契约。"""

    descriptor: HSRAdapterDescriptor

    def list_tasks(self) -> tuple[HSRTaskDescriptor, ...]: ...

    def list_stage_options(
        self,
        *,
        script_config: Any,
        user_config: Any | None,
        slot: str,
    ) -> tuple[HSRStageCategory, ...] | Awaitable[tuple[HSRStageCategory, ...]]: ...


@runtime_checkable
class HSRManagedConfigProvider(Protocol):
    """Optional adapter surface that discovers native managed-task fields."""

    def list_managed_modules(
        self,
        *,
        script_config: Any,
        user_config: Any | None,
    ) -> tuple[HSRManagedModule, ...] | Awaitable[tuple[HSRManagedModule, ...]]: ...


@runtime_checkable
class HSRRedeemCodeProvider(Protocol):
    """Optional adapter surface exposing its native redemption-code revision."""

    def redeem_code_fingerprint(self, *, script_config: Any) -> str: ...


@runtime_checkable
class HSRUpdateProvider(Protocol):
    """Read-only installation inspection and update-policy contract."""

    descriptor: HSRUpdateDescriptor
    managed_layout: HSRManagedUpdateLayout

    def inspect(self, script_config: Any) -> HSRInstallationSnapshot: ...


@runtime_checkable
class HSRConfiguratorSession(Protocol):
    """Exact configurator process launched by AUTO-MAS."""

    @property
    def pid(self) -> int | None: ...

    @property
    def running(self) -> bool: ...

    async def wait(self) -> int: ...

    async def close(self) -> None: ...


@runtime_checkable
class HSRDirectControlSession(Protocol):
    """One native full-plan process using a per-user config snapshot."""

    async def run(self, timeout_seconds: int) -> HSRRunResult: ...

    async def cancel(self) -> None: ...

    async def close(self) -> None: ...


@runtime_checkable
class HSRNativeControlProvider(Protocol):
    """Optional adapter surface for native configuration and direct execution."""

    engine: HSREngine

    def inspect(self, script_config: Any) -> HSRNativeControlSnapshot: ...

    async def open_configurator(
        self,
        *,
        script_config: Any,
        log: HSRLogCallback,
    ) -> HSRConfiguratorSession: ...

    async def open_direct_session(
        self,
        *,
        script_config: Any,
        config_content: str,
        session_id: str,
        log: HSRLogCallback,
    ) -> HSRDirectControlSession: ...


@runtime_checkable
class HSRControllerSession(Protocol):
    """单次控制器运行会话。"""

    async def run(self, request: HSRRunRequest) -> HSRRunResult: ...

    async def cancel(self) -> None: ...

    async def close(self) -> None: ...


@runtime_checkable
class HSRController(Protocol):
    """外部脚本控制器契约。"""

    descriptor: HSRAdapterDescriptor

    def probe(self, script_config: Any) -> tuple[bool, str]: ...

    def lock_paths(self, script_config: Any) -> tuple[str, ...]: ...

    async def open_session(
        self,
        *,
        script_id: str,
        script_config: Any,
        log: HSRLogCallback,
        coordinator: Any,
    ) -> HSRControllerSession: ...


@dataclass(frozen=True, slots=True)
class HSRAdapterGroup:
    """同一插件原子提供的任务目录与控制器。"""

    owner: str
    task_catalog: HSRTaskCatalogProvider
    controller: HSRController
    update_provider: HSRUpdateProvider | None = None
    native_control: HSRNativeControlProvider | None = None

    @property
    def descriptor(self) -> HSRAdapterDescriptor:
        return self.task_catalog.descriptor


@dataclass(frozen=True, slots=True)
class HSRCapabilitySnapshot:
    """前端和运行时共享的 HSR 能力快照。"""

    revision: int
    available: bool
    unavailable_reason: str | None
    candidate_engines: tuple[HSREngine, ...]
    configured_engines: tuple[HSREngine, ...]
    effective_engines: tuple[HSREngine, ...]
    supported_modes: tuple[str, ...]
    adapters: tuple[dict[str, Any], ...]
    tasks: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...] = ()

    def asdict(self) -> dict[str, Any]:
        return asdict(self)
