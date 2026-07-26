from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import shutil
import stat
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal
from uuid import uuid4

from packaging.version import InvalidVersion, Version

from .contracts import (
    HSREngine,
    HSRTrustedArtifact,
    HSRTrustedRelease,
)


HSRManagedUpdateState = Literal[
    "committed",
    "failed",
    "rolled_back",
    "rollback_failed",
    "recovered_aborted",
]
HSRDownloadCallback = Callable[[HSRTrustedArtifact, Path], None]
HSRProcessGuard = Callable[[Path], bool]
HSRInstallValidator = Callable[[Path, HSRTrustedRelease], None]
HSRPhaseHook = Callable[[str], None]

_TERMINAL_PHASES = {
    "committed",
    "failed",
    "rolled_back",
    "recovered_aborted",
}
_PRE_SWITCH_PHASES = {
    "created",
    "cache_publish_intent",
    "verified",
    "staged",
    "ready",
}
_UPDATE_INSTALL_PHASES = {
    "switch_new_intent",
    "installed",
    "commit_intent",
    "current_published",
}
_UPDATE_ROLLBACK_PHASES = {
    "failure_isolate_intent",
    "failure_candidate_isolated",
    "failure_restore_intent",
    "rollback_applied",
    "rollback_failed",
}
_MANUAL_ROLLBACK_PHASES = {
    "manual_rollback_move_current_intent",
    "manual_rollback_current_moved",
    "manual_rollback_restore_intent",
    "manual_rollback_restored",
    "manual_rollback_pointer_intent",
}
_CURRENT_POINTER_NAME = "CURRENT.json"
_CURRENT_POINTER_KEYS = {
    "schema_version",
    "generation",
    "state",
    "active_transaction",
    "engine",
    "release_id",
    "version",
    "install_root",
}
_TREE_IDENTITY_KEYS = {
    "schema_version",
    "device",
    "inode",
}
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


class HSRManagedUpdateError(RuntimeError):
    """Fail-closed managed update error with a stable machine code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class HSRManagedUpdateCrash(BaseException):
    """Test hook that models process death without running rollback code."""


@dataclass(frozen=True, slots=True)
class HSRPreservationRule:
    """One user-owned relative path copied into the staged release."""

    path: str
    patterns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", _validate_relative_path(self.path))
        if any(
            not str(pattern).strip()
            or PureWindowsPath(str(pattern)).drive
            or ".." in PurePosixPath(str(pattern).replace("\\", "/")).parts
            for pattern in self.patterns
        ):
            raise ValueError("保留规则 pattern 必须是安全的相对 glob")

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRManagedUpdateLayout:
    """Adapter-owned release layout and user-data preservation boundary."""

    engine: HSREngine
    required_paths: tuple[str, ...]
    preserved_paths: tuple[HSRPreservationRule, ...] = ()

    def __post_init__(self) -> None:
        if not self.required_paths:
            raise ValueError("Managed 更新布局至少需要一个必需路径")
        normalized_required = tuple(
            _validate_relative_path(path) for path in self.required_paths
        )
        required_keys = tuple(path.casefold() for path in normalized_required)
        if len(required_keys) != len(set(required_keys)):
            raise ValueError("Managed 更新布局不能包含重复必需路径")
        normalized_preserved = tuple(rule.path for rule in self.preserved_paths)
        preserved_keys = tuple(path.casefold() for path in normalized_preserved)
        if len(preserved_keys) != len(set(preserved_keys)):
            raise ValueError("Managed 更新布局不能包含重复保留路径")
        for required in normalized_required:
            required_parts = tuple(
                part.casefold() for part in PurePosixPath(required).parts
            )
            for preserved in normalized_preserved:
                preserved_parts = tuple(
                    part.casefold() for part in PurePosixPath(preserved).parts
                )
                shared = min(len(required_parts), len(preserved_parts))
                if required_parts[:shared] == preserved_parts[:shared]:
                    raise ValueError(
                        "Managed 更新布局的必需路径与保留路径"
                        f"不能重叠: {required!r} / {preserved!r}"
                    )
        object.__setattr__(self, "required_paths", normalized_required)

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRManagedUpdateResult:
    transaction_id: str
    engine: HSREngine
    from_version: str | None
    to_version: str
    state: HSRManagedUpdateState
    installation_path: str
    journal_path: str
    backup_path: str | None
    error_code: str | None = None
    error: str | None = None

    @property
    def success(self) -> bool:
        return self.state == "committed"

    @property
    def rollback_available(self) -> bool:
        return bool(self.backup_path)

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class _Journal:
    path: Path
    payload: dict[str, Any]

    @classmethod
    def create(
        cls,
        path: Path,
        *,
        transaction_id: str,
        install_root: Path,
        release: HSRTrustedRelease,
        artifact: HSRTrustedArtifact,
        from_version: str | None,
        had_existing: bool,
        previous_current: dict[str, Any] | None,
    ) -> "_Journal":
        journal = cls(
            path=path,
            payload={
                "schema_version": 2,
                "transaction_id": transaction_id,
                "engine": release.engine,
                "release_id": release.release_id,
                "asset_id": artifact.asset_id,
                "from_version": from_version,
                "to_version": release.version,
                "install_root": str(install_root),
                "had_existing": had_existing,
                "previous_current": previous_current,
                "expected_generation": _current_generation(previous_current),
                "phase": "created",
                "events": [],
            },
        )
        journal.transition("created")
        return journal

    @classmethod
    def load(cls, path: Path) -> "_Journal":
        if _is_reparse_point(path) or not path.is_file():
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "更新 journal 必须是非 reparse 的普通文件",
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                f"无法读取更新 journal: {exc}",
            ) from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") not in (1, 2)
        ):
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "更新 journal 版本无效",
            )
        return cls(path=path, payload=payload)

    @property
    def phase(self) -> str:
        return str(self.payload.get("phase") or "")

    def transition(self, phase: str, **details: Any) -> None:
        event = {"phase": phase, **details}
        events = self.payload.setdefault("events", [])
        if not isinstance(events, list):
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "更新 journal events 无效",
            )
        events.append(event)
        self.payload.update(details)
        self.payload["phase"] = phase
        _atomic_write_json(self.path, self.payload)


class _TransactionLock:
    """Cross-process lock whose OS lock is released automatically on crash."""

    def __init__(self, path: Path, transaction_id: str) -> None:
        self.path = path
        self.transaction_id = transaction_id
        self._file: Any = None

    def __enter__(self) -> "_TransactionLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if _path_lexically_exists(self.path) and _is_reparse_point(self.path):
            raise HSRManagedUpdateError(
                "UNSAFE_LOCK_PATH",
                "更新锁文件不能是符号链接、junction 或其他 reparse point",
            )
        handle = self.path.open("a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _is_reparse_point(self.path):
                raise HSRManagedUpdateError(
                    "UNSAFE_LOCK_PATH",
                    "更新锁文件在打开期间变成了 reparse point",
                )
        except (OSError, BlockingIOError) as exc:
            handle.close()
            raise HSRManagedUpdateError(
                "LOCK_HELD",
                "该脚本目录已有更新事务正在执行",
            ) from exc
        except Exception:
            handle.close()
            raise
        handle.seek(0)
        handle.truncate()
        handle.write(
            json.dumps(
                {
                    "transaction_id": self.transaction_id,
                    "pid": os.getpid(),
                },
                ensure_ascii=False,
            ).encode("utf-8")
        )
        handle.flush()
        os.fsync(handle.fileno())
        handle.seek(0)
        self._file = handle
        return self

    def __exit__(self, *args: Any) -> None:
        handle = self._file
        self._file = None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


class HSRManagedUpdater:
    """Transactional script installer; adapters own layout and validation."""

    def __init__(
        self,
        *,
        cache_root: Path,
        download: HSRDownloadCallback,
        process_guard: HSRProcessGuard,
        validator: HSRInstallValidator | None = None,
        phase_hook: HSRPhaseHook | None = None,
    ) -> None:
        if download is None:
            raise ValueError("Managed 更新必须提供 downloader")
        if process_guard is None:
            raise ValueError("Managed 更新必须提供进程占用检查器")
        self.cache_root = Path(cache_root)
        self.download = download
        self.process_guard = process_guard
        self.validator = validator
        self.phase_hook = phase_hook

    def execute(
        self,
        *,
        install_root: Path,
        layout: HSRManagedUpdateLayout,
        release: HSRTrustedRelease,
        artifact: HSRTrustedArtifact,
        current_version: str | None,
        allow_downgrade: bool = False,
    ) -> HSRManagedUpdateResult:
        install_root = _validate_install_root(install_root)
        self._validate_release(layout, release, artifact)
        had_existing = _path_lexically_exists(install_root)
        self._validate_installation_state(
            install_root=install_root,
            had_existing=had_existing,
            current_version=current_version,
        )
        transaction_id = uuid4().hex
        workspace = _workspace_root(install_root)

        with _TransactionLock(workspace / "active.lock", transaction_id):
            locked_had_existing = _path_lexically_exists(install_root)
            if locked_had_existing != had_existing:
                raise HSRManagedUpdateError(
                    "INSTALLATION_CHANGED",
                    "获取更新锁前后安装目录状态发生变化",
                )
            self._validate_installation_state(
                install_root=install_root,
                had_existing=had_existing,
                current_version=current_version,
            )
            previous_current = _read_current_pointer(
                workspace,
                install_root=install_root,
            )
            if previous_current is None:
                _assert_missing_current_is_pristine(workspace)
            self._validate_current_binding(
                previous_current=previous_current,
                install_root=install_root,
                current_version=current_version,
                had_existing=had_existing,
            )
            self._validate_version(
                current_version,
                release.version,
                allow_downgrade=allow_downgrade,
            )
            self._assert_process_stopped(install_root)

            tx_root = _transaction_root(
                workspace,
                transaction_id=transaction_id,
                create_parent=True,
            )
            tx_root.mkdir(parents=False, exist_ok=False)
            journal = _Journal.create(
                tx_root / "journal.json",
                transaction_id=transaction_id,
                install_root=install_root,
                release=release,
                artifact=artifact,
                from_version=current_version,
                had_existing=had_existing,
                previous_current=previous_current,
            )
            backup = tx_root / "previous"
            failed_candidate = tx_root / "failed-candidate"
            payload_root: Path | None = None
            try:
                archive = self._obtain_artifact(
                    artifact=artifact,
                    journal=journal,
                )
                unpacked = tx_root / "unpacked"
                safe_extract_hsr_archive(archive, unpacked)
                payload_root = _select_payload_root(unpacked, layout)
                journal.transition(
                    "staged",
                    payload_root=str(payload_root),
                )
                self._call_hook("staged")

                if install_root.exists():
                    _apply_preservation_rules(
                        install_root,
                        payload_root,
                        layout.preserved_paths,
                    )
                self._validate_candidate(payload_root, layout, release)
                candidate_identity = _capture_tree_identity(payload_root)
                journal.transition(
                    "ready",
                    candidate_identity=candidate_identity,
                )
                self._call_hook("ready")

                self._assert_process_stopped(install_root)
                _assert_current_pointer(
                    workspace,
                    install_root=install_root,
                    expected=previous_current,
                )
                if had_existing:
                    backup_identity = _capture_tree_identity(install_root)
                    journal.transition(
                        "switch_old_intent",
                        backup_path=str(backup),
                        backup_identity=backup_identity,
                    )
                    self._call_hook("switch_old_intent")
                    _rename(install_root, backup)
                    _assert_tree_identity(
                        backup,
                        backup_identity,
                        role="previous",
                    )
                    self._call_hook("after_old_move_rename")
                    journal.transition(
                        "old_moved",
                        backup_path=str(backup),
                    )
                    self._call_hook("old_moved")

                journal.transition(
                    "switch_new_intent",
                    payload_root=str(payload_root),
                )
                self._call_hook("switch_new_intent")
                _assert_tree_identity(
                    payload_root,
                    candidate_identity,
                    role="candidate",
                )
                _rename(payload_root, install_root)
                payload_root = None
                _assert_tree_identity(
                    install_root,
                    candidate_identity,
                    role="active",
                )
                self._call_hook("after_new_install_rename")
                journal.transition("installed")
                self._call_hook("installed")

                self._validate_candidate(install_root, layout, release)
                current_pointer = _managed_current_pointer(
                    journal=journal,
                    install_root=install_root,
                    release=release,
                )
                journal.transition(
                    "commit_intent",
                    current_pointer=current_pointer,
                )
                self._call_hook("commit_intent")
                _write_current_pointer(
                    workspace,
                    current_pointer,
                    install_root=install_root,
                )
                self._call_hook("after_current_publish")
                journal.transition("current_published")
                self._call_hook("current_published")
                journal.transition("committed")
                self._call_hook("committed")
                return self._result(
                    journal=journal,
                    layout=layout,
                    current_version=current_version,
                    release=release,
                    state="committed",
                    install_root=install_root,
                    backup=backup,
                )
            except HSRManagedUpdateCrash:
                raise
            except Exception as exc:  # noqa: BLE001
                error = _coerce_update_error(exc)
                if self._finalize_published_commit_after_error(
                    install_root=install_root,
                    layout=layout,
                    release=release,
                    journal=journal,
                    workspace=workspace,
                    error=error,
                ):
                    return self._result(
                        journal=journal,
                        layout=layout,
                        current_version=current_version,
                        release=release,
                        state="committed",
                        install_root=install_root,
                        backup=backup,
                    )
                try:
                    rolled_back = self._rollback_failed_update_locked(
                        install_root=install_root,
                        backup=backup,
                        failed_candidate=failed_candidate,
                        journal=journal,
                        workspace=workspace,
                    )
                except Exception as rollback_exc:  # noqa: BLE001
                    rollback_error = _coerce_update_error(rollback_exc)
                    journal.transition(
                        "rollback_failed",
                        error_code=rollback_error.code,
                        error=str(rollback_error),
                        original_error_code=error.code,
                    )
                    return self._result(
                        journal=journal,
                        layout=layout,
                        current_version=current_version,
                        release=release,
                        state="rollback_failed",
                        install_root=install_root,
                        backup=backup,
                        error=error,
                    )

                terminal_state: HSRManagedUpdateState = (
                    "rolled_back" if rolled_back else "failed"
                )
                journal.transition(
                    terminal_state,
                    error_code=error.code,
                    error=str(error),
                )
                return self._result(
                    journal=journal,
                    layout=layout,
                    current_version=current_version,
                    release=release,
                    state=terminal_state,
                    install_root=install_root,
                    backup=backup,
                    error=error,
                )

    def recover(
        self,
        *,
        install_root: Path,
        layout: HSRManagedUpdateLayout,
        transaction_id: str,
        release: HSRTrustedRelease,
    ) -> HSRManagedUpdateResult:
        install_root = _validate_install_root(install_root)
        transaction_id = _validate_transaction_id(transaction_id)
        workspace = _workspace_root(install_root)

        with _TransactionLock(workspace / "active.lock", transaction_id):
            tx_root = _transaction_root(
                workspace,
                transaction_id=transaction_id,
                create_parent=False,
            )
            journal = _Journal.load(tx_root / "journal.json")
            self._validate_recovery_identity(
                journal=journal,
                install_root=install_root,
                layout=layout,
                release=release,
                transaction_id=transaction_id,
            )
            backup = tx_root / "previous"
            failed_candidate = tx_root / "failed-candidate"
            current_version = _optional_string(
                journal.payload.get("from_version")
            )
            phase = journal.phase
            if phase in _TERMINAL_PHASES:
                self._validate_terminal_recovery(
                    install_root=install_root,
                    layout=layout,
                    release=release,
                    journal=journal,
                    workspace=workspace,
                )
                return self._result(
                    journal=journal,
                    layout=layout,
                    current_version=current_version,
                    release=release,
                    state=phase,  # type: ignore[arg-type]
                    install_root=install_root,
                    backup=backup,
                )

            self._assert_process_stopped(install_root)
            if phase in _MANUAL_ROLLBACK_PHASES:
                return self._recover_manual_rollback_locked(
                    install_root=install_root,
                    layout=layout,
                    release=release,
                    journal=journal,
                    workspace=workspace,
                    backup=backup,
                )

            previous_current = _journal_previous_current(journal)
            actual_current = _read_current_pointer(
                workspace,
                install_root=install_root,
            )
            transaction_pointer = _managed_current_pointer(
                journal=journal,
                install_root=install_root,
                release=release,
            )
            if actual_current == transaction_pointer:
                _assert_tree_identity(
                    install_root,
                    _journal_tree_identity(
                        journal,
                        "candidate_identity",
                    ),
                    role="active",
                )
                self._validate_candidate(install_root, layout, release)
                journal.transition("committed", recovered=True)
                return self._result(
                    journal=journal,
                    layout=layout,
                    current_version=current_version,
                    release=release,
                    state="committed",
                    install_root=install_root,
                    backup=backup,
                )
            if actual_current != previous_current:
                raise HSRManagedUpdateError(
                    "STALE_TRANSACTION",
                    "CURRENT 已指向其他事务，拒绝旧事务覆盖较新安装",
                )

            if phase in _PRE_SWITCH_PHASES:
                self._validate_pre_switch_state(
                    install_root=install_root,
                    journal=journal,
                )
                journal.transition("recovered_aborted", recovered=True)
                return self._result(
                    journal=journal,
                    layout=layout,
                    current_version=current_version,
                    release=release,
                    state="recovered_aborted",
                    install_root=install_root,
                    backup=backup,
                )

            if phase in {"switch_old_intent", "old_moved"}:
                rolled_back = self._restore_previous_locked(
                    install_root=install_root,
                    backup=backup,
                    failed_candidate=failed_candidate,
                    journal=journal,
                )
                state: HSRManagedUpdateState = (
                    "rolled_back" if rolled_back else "recovered_aborted"
                )
                journal.transition(state, recovered=True)
                return self._result(
                    journal=journal,
                    layout=layout,
                    current_version=current_version,
                    release=release,
                    state=state,
                    install_root=install_root,
                    backup=backup,
                )

            if phase in _UPDATE_INSTALL_PHASES:
                if _path_lexically_exists(install_root):
                    _assert_tree_identity(
                        install_root,
                        _journal_tree_identity(
                            journal,
                            "candidate_identity",
                        ),
                        role="active",
                    )
                    try:
                        self._validate_candidate(
                            install_root,
                            layout,
                            release,
                        )
                    except Exception:
                        rolled_back = self._restore_previous_locked(
                            install_root=install_root,
                            backup=backup,
                            failed_candidate=failed_candidate,
                            journal=journal,
                        )
                        state = "rolled_back" if rolled_back else "failed"
                        journal.transition(state, recovered=True)
                        return self._result(
                            journal=journal,
                            layout=layout,
                            current_version=current_version,
                            release=release,
                            state=state,
                            install_root=install_root,
                            backup=backup,
                        )
                    journal.transition(
                        "commit_intent",
                        current_pointer=transaction_pointer,
                        recovered=True,
                    )
                    _write_current_pointer(
                        workspace,
                        transaction_pointer,
                        install_root=install_root,
                    )
                    self._call_hook("after_current_publish")
                    journal.transition("current_published", recovered=True)
                    journal.transition("committed", recovered=True)
                    return self._result(
                        journal=journal,
                        layout=layout,
                        current_version=current_version,
                        release=release,
                        state="committed",
                        install_root=install_root,
                        backup=backup,
                    )
                rolled_back = self._restore_previous_locked(
                    install_root=install_root,
                    backup=backup,
                    failed_candidate=failed_candidate,
                    journal=journal,
                )
                state = "rolled_back" if rolled_back else "failed"
                journal.transition(state, recovered=True)
                return self._result(
                    journal=journal,
                    layout=layout,
                    current_version=current_version,
                    release=release,
                    state=state,
                    install_root=install_root,
                    backup=backup,
                )

            if phase in _UPDATE_ROLLBACK_PHASES:
                rolled_back = self._restore_previous_locked(
                    install_root=install_root,
                    backup=backup,
                    failed_candidate=failed_candidate,
                    journal=journal,
                )
                state = "rolled_back" if rolled_back else "failed"
                journal.transition(state, recovered=True)
                return self._result(
                    journal=journal,
                    layout=layout,
                    current_version=current_version,
                    release=release,
                    state=state,
                    install_root=install_root,
                    backup=backup,
                )

            raise HSRManagedUpdateError(
                "JOURNAL_PHASE_INVALID",
                f"无法恢复未知事务阶段: {phase}",
            )

    def rollback(
        self,
        *,
        install_root: Path,
        layout: HSRManagedUpdateLayout,
        transaction_id: str,
        release: HSRTrustedRelease,
    ) -> HSRManagedUpdateResult:
        install_root = _validate_install_root(install_root)
        transaction_id = _validate_transaction_id(transaction_id)
        workspace = _workspace_root(install_root)

        with _TransactionLock(workspace / "active.lock", transaction_id):
            tx_root = _transaction_root(
                workspace,
                transaction_id=transaction_id,
                create_parent=False,
            )
            journal = _Journal.load(tx_root / "journal.json")
            self._validate_recovery_identity(
                journal=journal,
                install_root=install_root,
                layout=layout,
                release=release,
                transaction_id=transaction_id,
            )
            if journal.phase != "committed":
                raise HSRManagedUpdateError(
                    "ROLLBACK_NOT_AVAILABLE",
                    f"仅 committed 事务可手动回滚，当前为 {journal.phase}",
                )
            backup = tx_root / "previous"
            had_existing = bool(journal.payload.get("had_existing"))
            if (
                (
                    had_existing
                    and (
                        not backup.is_dir()
                        or _is_reparse_point(backup)
                    )
                )
                or not install_root.is_dir()
                or _is_reparse_point(install_root)
            ):
                raise HSRManagedUpdateError(
                    "ROLLBACK_NOT_AVAILABLE",
                    "回滚所需的新旧安装目录不完整或不安全",
                )
            transaction_pointer = _managed_current_pointer(
                journal=journal,
                install_root=install_root,
                release=release,
            )
            actual_current = _read_current_pointer(
                workspace,
                install_root=install_root,
            )
            _assert_current_lineage(
                actual_current,
                transaction_pointer,
                workspace=workspace,
                install_root=install_root,
            )
            candidate_identity = _journal_tree_identity(
                journal,
                "candidate_identity",
            )
            _assert_tree_identity(
                install_root,
                candidate_identity,
                role="active",
            )
            if had_existing:
                _assert_tree_identity(
                    backup,
                    _journal_tree_identity(
                        journal,
                        "backup_identity",
                    ),
                    role="previous",
                )
            self._assert_process_stopped(install_root)
            forward_backup = tx_root / "replaced-current"
            rollback_pointer = _rollback_current_pointer(
                journal=journal,
                install_root=install_root,
                active_current=actual_current,
            )
            journal.transition(
                "manual_rollback_move_current_intent",
                replaced_current=str(forward_backup),
                manual_expected_generation=_current_generation(
                    actual_current
                ),
                manual_active_pointer=actual_current,
                rollback_pointer=rollback_pointer,
            )
            self._call_hook("manual_rollback_move_current_intent")
            return self._recover_manual_rollback_locked(
                install_root=install_root,
                layout=layout,
                release=release,
                journal=journal,
                workspace=workspace,
                backup=backup,
            )

    def _recover_manual_rollback_locked(
        self,
        *,
        install_root: Path,
        layout: HSRManagedUpdateLayout,
        release: HSRTrustedRelease,
        journal: _Journal,
        workspace: Path,
        backup: Path,
    ) -> HSRManagedUpdateResult:
        current_version = _optional_string(journal.payload.get("from_version"))
        forward_backup = journal.path.parent / "replaced-current"
        recorded_forward = journal.payload.get("replaced_current")
        if (
            recorded_forward is not None
            and str(recorded_forward) != str(forward_backup)
        ):
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "手动回滚 replaced-current 路径不是规范事务子路径",
            )
        _assert_transaction_child(forward_backup, journal.path.parent)
        transaction_pointer = _managed_current_pointer(
            journal=journal,
            install_root=install_root,
            release=release,
        )
        expected_generation = journal.payload.get(
            "manual_expected_generation"
        )
        if (
            not isinstance(expected_generation, int)
            or isinstance(expected_generation, bool)
            or expected_generation < _current_generation(transaction_pointer)
        ):
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "手动回滚 expected_generation 无效",
            )
        expected_active = dict(transaction_pointer)
        expected_active["generation"] = expected_generation
        _validate_current_pointer_payload(
            expected_active,
            install_root=install_root,
        )
        if journal.payload.get("manual_active_pointer") != expected_active:
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "手动回滚 active pointer 与可信 lineage 不一致",
            )
        target_pointer = _rollback_current_pointer(
            journal=journal,
            install_root=install_root,
            active_current=expected_active,
        )
        if journal.payload.get("rollback_pointer") != target_pointer:
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "手动回滚 target pointer 与可信 lineage 不一致",
            )
        _validate_current_pointer_payload(
            target_pointer,
            install_root=install_root,
        )
        had_existing = bool(journal.payload.get("had_existing"))
        candidate_identity = _journal_tree_identity(
            journal,
            "candidate_identity",
        )
        backup_identity = (
            _journal_tree_identity(journal, "backup_identity")
            if had_existing
            else None
        )
        if _path_lexically_exists(forward_backup):
            _assert_tree_identity(
                forward_backup,
                candidate_identity,
                role="replaced-current",
            )
        if _path_lexically_exists(backup):
            if backup_identity is None:
                raise HSRManagedUpdateError(
                    "RECOVERY_STATE_MISMATCH",
                    "fresh install 事务不应存在 previous 安装目录",
                )
            _assert_tree_identity(
                backup,
                backup_identity,
                role="previous",
            )
        actual_current = _read_current_pointer(
            workspace,
            install_root=install_root,
        )
        if actual_current == target_pointer:
            if target_pointer.get("state") == "absent":
                if _path_lexically_exists(install_root):
                    raise HSRManagedUpdateError(
                        "RECOVERY_STATE_MISMATCH",
                        "absent CURRENT tombstone 与安装目录冲突",
                    )
            else:
                if backup_identity is None:
                    raise HSRManagedUpdateError(
                        "JOURNAL_CORRUPTED",
                        "非 absent 回滚缺少 previous 树身份",
                    )
                _assert_tree_identity(
                    install_root,
                    backup_identity,
                    role="restored",
                )
                self._validate_required_files(install_root, layout)
            journal.transition("rolled_back", manual=True, recovered=True)
            return self._result(
                journal=journal,
                layout=layout,
                current_version=current_version,
                release=release,
                state="rolled_back",
                install_root=install_root,
                backup=backup,
            )
        if (
            actual_current != expected_active
            or _current_generation(actual_current) != expected_generation
        ):
            raise HSRManagedUpdateError(
                "STALE_TRANSACTION",
                "CURRENT 已指向其他事务，拒绝旧事务执行手动回滚",
            )

        self._assert_process_stopped(install_root)
        install_exists = _path_lexically_exists(install_root)
        forward_exists = _path_lexically_exists(forward_backup)
        backup_exists = _path_lexically_exists(backup)
        restored_after_rename = (
            journal.phase
            in {
                "manual_rollback_restore_intent",
                "manual_rollback_restored",
                "manual_rollback_pointer_intent",
            }
            and install_exists
            and forward_exists
            and not backup_exists
        )
        if install_exists and not restored_after_rename:
            _assert_tree_identity(
                install_root,
                candidate_identity,
                role="active",
            )
            if forward_exists:
                raise HSRManagedUpdateError(
                    "RECOVERY_STATE_MISMATCH",
                    "手动回滚的新版本与 replaced-current 同时存在",
                )
            journal.transition(
                "manual_rollback_move_current_intent",
                replaced_current=str(forward_backup),
                recovered=True,
            )
            _rename(install_root, forward_backup)
            _assert_tree_identity(
                forward_backup,
                candidate_identity,
                role="replaced-current",
            )
            self._call_hook("after_manual_current_move_rename")
            journal.transition(
                "manual_rollback_current_moved",
                replaced_current=str(forward_backup),
                recovered=True,
            )
            self._call_hook("manual_rollback_current_moved")
        elif not install_exists and not forward_exists:
            raise HSRManagedUpdateError(
                "RECOVERY_STATE_MISMATCH",
                "手动回滚缺少当前版本和 replaced-current",
            )

        if _path_lexically_exists(backup):
            journal.transition(
                "manual_rollback_restore_intent",
                replaced_current=str(forward_backup),
                recovered=True,
            )
            _rename(backup, install_root)
            if backup_identity is None:
                raise HSRManagedUpdateError(
                    "JOURNAL_CORRUPTED",
                    "回滚恢复缺少 previous 树身份",
                )
            _assert_tree_identity(
                install_root,
                backup_identity,
                role="restored",
            )
            self._call_hook("after_manual_restore_rename")
            journal.transition(
                "manual_rollback_restored",
                replaced_current=str(forward_backup),
                recovered=True,
            )
            self._call_hook("manual_rollback_restored")
        elif had_existing and not restored_after_rename:
            raise HSRManagedUpdateError(
                "RECOVERY_STATE_MISMATCH",
                "手动回滚缺少 previous 安装目录",
            )

        if had_existing:
            if backup_identity is None:
                raise HSRManagedUpdateError(
                    "JOURNAL_CORRUPTED",
                    "回滚恢复缺少 previous 树身份",
                )
            _assert_tree_identity(
                install_root,
                backup_identity,
                role="restored",
            )
            self._validate_required_files(install_root, layout)
        elif _path_lexically_exists(install_root):
            raise HSRManagedUpdateError(
                "RECOVERY_STATE_MISMATCH",
                "fresh install 回滚后安装目录仍存在",
            )
        journal.transition(
            "manual_rollback_pointer_intent",
            current_pointer=target_pointer,
            replaced_current=str(forward_backup),
            recovered=True,
        )
        self._call_hook("manual_rollback_pointer_intent")
        _write_current_pointer(
            workspace,
            target_pointer,
            install_root=install_root,
        )
        self._call_hook("after_manual_pointer_publish")
        journal.transition(
            "rolled_back",
            manual=True,
            replaced_current=str(forward_backup),
            recovered=True,
        )
        return self._result(
            journal=journal,
            layout=layout,
            current_version=current_version,
            release=release,
            state="rolled_back",
            install_root=install_root,
            backup=backup,
        )

    def _obtain_artifact(
        self,
        *,
        artifact: HSRTrustedArtifact,
        journal: _Journal,
    ) -> Path:
        cache_root = _prepare_cache_root(self.cache_root)
        cached = cache_root / f"{artifact.sha256}.zip"
        if cached.is_file():
            _verify_artifact(cached, artifact)
            journal.transition("verified", cache_hit=True)
            self._call_hook("verified")
            return cached
        partial = cache_root / (
            f".{artifact.sha256}."
            f"{journal.payload['transaction_id']}.download.part"
        )
        if _path_lexically_exists(partial):
            raise HSRManagedUpdateError(
                "TRANSACTION_PATH_COLLISION",
                "当前事务的 cache 下载临时文件已存在",
            )
        self.download(artifact, partial)
        _verify_artifact(partial, artifact)
        if _path_lexically_exists(cached):
            _verify_artifact(cached, artifact)
        else:
            journal.transition(
                "cache_publish_intent",
                cache_path=str(cached),
            )
            self._call_hook("cache_publish_intent")
            _rename(partial, cached)
            self._call_hook("after_cache_publish_rename")
        journal.transition("verified", cache_hit=False)
        self._call_hook("verified")
        return cached

    def _validate_candidate(
        self,
        root: Path,
        layout: HSRManagedUpdateLayout,
        release: HSRTrustedRelease,
    ) -> None:
        self._validate_required_files(root, layout)
        if self.validator is not None:
            self.validator(root, release)

    @staticmethod
    def _validate_required_files(
        root: Path,
        layout: HSRManagedUpdateLayout,
    ) -> None:
        if (
            not root.is_dir()
            or _is_reparse_point(root)
            or not _path_lexically_exists(root)
        ):
            raise HSRManagedUpdateError(
                "VALIDATION_FAILED",
                "候选安装根不是安全的实体目录",
            )
        for relative in layout.required_paths:
            required = root / Path(relative)
            if not _path_lexically_exists(required):
                raise HSRManagedUpdateError(
                    "VALIDATION_FAILED",
                    f"候选安装缺少必需路径: {relative}",
                )
            _assert_no_reparse_components(
                required,
                boundary=root,
                code="REQUIRED_PATH_REPARSE_REJECTED",
            )
            _assert_path_owned_by(required, root)
            if not required.is_file():
                raise HSRManagedUpdateError(
                    "REQUIRED_PATH_TYPE_INVALID",
                    f"必需路径必须是普通文件: {relative}",
                )

    @staticmethod
    def _validate_installation_state(
        *,
        install_root: Path,
        had_existing: bool,
        current_version: str | None,
    ) -> None:
        if had_existing:
            _assert_no_reparse_components(
                install_root,
                code="UNSAFE_INSTALL_ROOT",
            )
            if not install_root.is_dir() or _is_reparse_point(install_root):
                raise HSRManagedUpdateError(
                    "UNSAFE_INSTALL_ROOT",
                    "现有安装路径必须是非 reparse 的实体目录",
                )
            if current_version is None:
                raise HSRManagedUpdateError(
                    "CURRENT_VERSION_REQUIRED",
                    "现有安装目录缺少 current_version，拒绝猜测或覆盖",
                )
            return
        if current_version is not None:
            raise HSRManagedUpdateError(
                "INSTALLATION_STATE_MISMATCH",
                "安装目录不存在时 current_version 必须为空",
            )

    @staticmethod
    def _validate_current_binding(
        *,
        previous_current: dict[str, Any] | None,
        install_root: Path,
        current_version: str | None,
        had_existing: bool,
    ) -> None:
        if previous_current is None:
            return
        if not had_existing:
            if previous_current.get("state") == "absent":
                return
            raise HSRManagedUpdateError(
                "CURRENT_STATE_MISMATCH",
                "非 absent CURRENT 指针存在但安装目录不存在",
            )
        if previous_current.get("state") == "absent":
            raise HSRManagedUpdateError(
                "CURRENT_STATE_MISMATCH",
                "absent CURRENT tombstone 与现有安装目录冲突",
            )
        pointer_version = _optional_string(previous_current.get("version"))
        if (
            pointer_version is not None
            and current_version is not None
            and _version_key(pointer_version) != _version_key(current_version)
        ):
            raise HSRManagedUpdateError(
                "CURRENT_VERSION_MISMATCH",
                "调用方 current_version 与 CURRENT 指针不一致",
            )
        if previous_current.get("install_root") != str(install_root):
            raise HSRManagedUpdateError(
                "CURRENT_STATE_MISMATCH",
                "CURRENT 指针属于其他安装目录",
            )

    def _assert_process_stopped(self, install_root: Path) -> None:
        try:
            active = bool(self.process_guard(install_root))
        except Exception as exc:  # noqa: BLE001
            raise HSRManagedUpdateError(
                "PROCESS_GUARD_FAILED",
                f"无法确认脚本进程是否停止: {type(exc).__name__}: {exc}",
            ) from exc
        if active:
            raise HSRManagedUpdateError(
                "PROCESS_ACTIVE",
                "SRA/M7A 仍在运行，已拒绝更新或回滚",
            )

    @staticmethod
    def _validate_pre_switch_state(
        *,
        install_root: Path,
        journal: _Journal,
    ) -> None:
        had_existing = bool(journal.payload.get("had_existing"))
        exists = _path_lexically_exists(install_root)
        if exists != had_existing:
            raise HSRManagedUpdateError(
                "RECOVERY_STATE_MISMATCH",
                "切换前事务的安装目录状态与 journal 不一致",
            )
        if exists and (
            not install_root.is_dir() or _is_reparse_point(install_root)
        ):
            raise HSRManagedUpdateError(
                "UNSAFE_INSTALL_ROOT",
                "恢复时发现安装目录不是安全实体目录",
            )

    def _validate_terminal_recovery(
        self,
        *,
        install_root: Path,
        layout: HSRManagedUpdateLayout,
        release: HSRTrustedRelease,
        journal: _Journal,
        workspace: Path,
    ) -> None:
        phase = journal.phase
        if phase == "committed":
            expected = _managed_current_pointer(
                journal=journal,
                install_root=install_root,
                release=release,
            )
            actual = _read_current_pointer(
                workspace,
                install_root=install_root,
            )
            _assert_current_lineage(
                actual,
                expected,
                workspace=workspace,
                install_root=install_root,
            )
            _assert_tree_identity(
                install_root,
                _journal_tree_identity(
                    journal,
                    "candidate_identity",
                ),
                role="active",
            )
            self._validate_candidate(install_root, layout, release)
            return

        if phase == "rolled_back" and bool(journal.payload.get("manual")):
            transaction_pointer = _managed_current_pointer(
                journal=journal,
                install_root=install_root,
                release=release,
            )
            expected_generation = journal.payload.get(
                "manual_expected_generation"
            )
            if (
                not isinstance(expected_generation, int)
                or isinstance(expected_generation, bool)
                or expected_generation < _current_generation(
                    transaction_pointer
                )
            ):
                raise HSRManagedUpdateError(
                    "JOURNAL_CORRUPTED",
                    "手动回滚 journal expected_generation 无效",
                )
            active = dict(transaction_pointer)
            active["generation"] = expected_generation
            expected = _rollback_current_pointer(
                journal=journal,
                install_root=install_root,
                active_current=active,
            )
            if (
                journal.payload.get("manual_active_pointer") != active
                or journal.payload.get("rollback_pointer") != expected
                or journal.payload.get("current_pointer") != expected
            ):
                raise HSRManagedUpdateError(
                    "JOURNAL_CORRUPTED",
                    "手动回滚 journal 指针与可信 lineage 不一致",
                )
            _validate_current_pointer_payload(
                expected,
                install_root=install_root,
            )
            _assert_current_pointer(
                workspace,
                install_root=install_root,
                expected=expected,
            )
            if expected.get("state") == "absent":
                if _path_lexically_exists(install_root):
                    raise HSRManagedUpdateError(
                        "RECOVERY_STATE_MISMATCH",
                        "absent CURRENT tombstone 与实体安装目录冲突",
                    )
            else:
                _assert_tree_identity(
                    install_root,
                    _journal_tree_identity(
                        journal,
                        "backup_identity",
                    ),
                    role="restored",
                )
                self._validate_required_files(install_root, layout)
            forward = journal.path.parent / "replaced-current"
            if _path_lexically_exists(forward):
                _assert_tree_identity(
                    forward,
                    _journal_tree_identity(
                        journal,
                        "candidate_identity",
                    ),
                    role="replaced-current",
                )
            return

        previous_current = _journal_previous_current(journal)
        _assert_current_pointer(
            workspace,
            install_root=install_root,
            expected=previous_current,
        )
        had_existing = bool(journal.payload.get("had_existing"))
        exists = _path_lexically_exists(install_root)
        if exists != had_existing:
            raise HSRManagedUpdateError(
                "RECOVERY_STATE_MISMATCH",
                f"{phase} 终态与安装目录存在性不一致",
            )
        if exists:
            if journal.payload.get("backup_identity") is not None:
                _assert_tree_identity(
                    install_root,
                    _journal_tree_identity(
                        journal,
                        "backup_identity",
                    ),
                    role="restored",
                )
            elif phase != "failed":
                raise HSRManagedUpdateError(
                    "JOURNAL_CORRUPTED",
                    "恢复终态缺少 previous 树身份",
                )
            self._validate_required_files(install_root, layout)

    def _rollback_failed_update_locked(
        self,
        *,
        install_root: Path,
        backup: Path,
        failed_candidate: Path,
        journal: _Journal,
        workspace: Path,
    ) -> bool:
        actual_current = _read_current_pointer(
            workspace,
            install_root=install_root,
        )
        previous_current = _journal_previous_current(journal)
        if actual_current != previous_current:
            raise HSRManagedUpdateError(
                "CURRENT_STATE_CHANGED",
                "失败回滚前 CURRENT 已变化，保留事务供显式恢复",
            )
        if journal.phase in _PRE_SWITCH_PHASES:
            self._validate_pre_switch_state(
                install_root=install_root,
                journal=journal,
            )
            return False
        return self._restore_previous_locked(
            install_root=install_root,
            backup=backup,
            failed_candidate=failed_candidate,
            journal=journal,
        )

    def _finalize_published_commit_after_error(
        self,
        *,
        install_root: Path,
        layout: HSRManagedUpdateLayout,
        release: HSRTrustedRelease,
        journal: _Journal,
        workspace: Path,
        error: HSRManagedUpdateError,
    ) -> bool:
        """Keep the irreversible CURRENT outcome authoritative after an error."""
        try:
            expected = _managed_current_pointer(
                journal=journal,
                install_root=install_root,
                release=release,
            )
            actual = _read_current_pointer(
                workspace,
                install_root=install_root,
            )
            if actual != expected:
                return False
            _assert_tree_identity(
                install_root,
                _journal_tree_identity(
                    journal,
                    "candidate_identity",
                ),
                role="active",
            )
            self._validate_candidate(install_root, layout, release)
        except Exception:  # noqa: BLE001
            return False

        try:
            journal.transition(
                "committed",
                recovered=True,
                post_commit_error_code=error.code,
            )
        except Exception:  # noqa: BLE001
            # CURRENT is the only persistent commit point.  A later recover()
            # can repair an older journal phase without rolling the install
            # back over the already-published generation.
            pass
        return True

    def _restore_previous_locked(
        self,
        *,
        install_root: Path,
        backup: Path,
        failed_candidate: Path,
        journal: _Journal,
    ) -> bool:
        had_existing = bool(journal.payload.get("had_existing"))
        install_exists = _path_lexically_exists(install_root)
        backup_exists = _path_lexically_exists(backup)
        failed_exists = _path_lexically_exists(failed_candidate)
        candidate_identity = _journal_tree_identity(
            journal,
            "candidate_identity",
        )
        backup_identity = (
            _journal_tree_identity(journal, "backup_identity")
            if had_existing
            else None
        )

        if backup_exists:
            if backup_identity is None:
                raise HSRManagedUpdateError(
                    "RECOVERY_STATE_MISMATCH",
                    "fresh install 事务不应存在 previous 安装目录",
                )
            _assert_tree_identity(
                backup,
                backup_identity,
                role="previous",
            )
        if failed_exists:
            _assert_tree_identity(
                failed_candidate,
                candidate_identity,
                role="failed-candidate",
            )

        if had_existing and not backup_exists:
            if install_exists and journal.phase == "switch_old_intent":
                if backup_identity is None:
                    raise HSRManagedUpdateError(
                        "JOURNAL_CORRUPTED",
                        "旧安装切换缺少 previous 树身份",
                    )
                _assert_tree_identity(
                    install_root,
                    backup_identity,
                    role="previous",
                )
                return False
            if (
                install_exists
                and failed_exists
                and journal.phase
                in {
                    "failure_restore_intent",
                    "rollback_applied",
                    "rollback_failed",
                }
            ):
                if backup_identity is None:
                    raise HSRManagedUpdateError(
                        "JOURNAL_CORRUPTED",
                        "失败恢复缺少 previous 树身份",
                    )
                _assert_tree_identity(
                    install_root,
                    backup_identity,
                    role="restored",
                )
                return True
            raise HSRManagedUpdateError(
                "RECOVERY_STATE_MISMATCH",
                "需要回滚旧安装，但 previous 目录不存在",
            )

        self._assert_process_stopped(install_root)
        if install_exists:
            _assert_tree_identity(
                install_root,
                candidate_identity,
                role="active",
            )
            if failed_exists:
                raise HSRManagedUpdateError(
                    "RECOVERY_STATE_MISMATCH",
                    "当前候选和 failed-candidate 同时存在",
                )
            journal.transition(
                "failure_isolate_intent",
                failed_candidate=str(failed_candidate),
            )
            self._call_hook("failure_isolate_intent")
            _rename(install_root, failed_candidate)
            _assert_tree_identity(
                failed_candidate,
                candidate_identity,
                role="failed-candidate",
            )
            self._call_hook("after_failure_isolate_rename")
            journal.transition(
                "failure_candidate_isolated",
                failed_candidate=str(failed_candidate),
            )
            self._call_hook("failure_candidate_isolated")
        elif not failed_exists and not backup_exists:
            if had_existing:
                raise HSRManagedUpdateError(
                    "RECOVERY_STATE_MISMATCH",
                    "新旧安装及隔离候选均不存在",
                )
            return False

        if not had_existing:
            return False
        if not _path_lexically_exists(backup):
            raise HSRManagedUpdateError(
                "RECOVERY_STATE_MISMATCH",
                "回滚阶段缺少 previous 安装目录",
            )
        self._assert_process_stopped(install_root)
        journal.transition("failure_restore_intent")
        self._call_hook("failure_restore_intent")
        if backup_identity is None:
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "失败恢复缺少 previous 树身份",
            )
        _rename(backup, install_root)
        _assert_tree_identity(
            install_root,
            backup_identity,
            role="restored",
        )
        self._call_hook("after_failure_restore_rename")
        journal.transition("rollback_applied")
        self._call_hook("rollback_applied")
        return True

    @staticmethod
    def _validate_release(
        layout: HSRManagedUpdateLayout,
        release: HSRTrustedRelease,
        artifact: HSRTrustedArtifact,
    ) -> None:
        if release.engine != layout.engine:
            raise HSRManagedUpdateError(
                "ENGINE_MISMATCH",
                "release 与 Managed 更新布局的引擎不一致",
            )
        if artifact not in release.artifacts:
            raise HSRManagedUpdateError(
                "UNTRUSTED_ARTIFACT",
                "选择的资产不在插件固定 release 清单内",
            )

    @staticmethod
    def _validate_version(
        current: str | None,
        target: str,
        *,
        allow_downgrade: bool,
    ) -> None:
        if not current:
            return
        current_key = _version_key(current)
        target_key = _version_key(target)
        if current_key == target_key:
            raise HSRManagedUpdateError(
                "SAME_VERSION",
                f"目标版本与当前版本相同: {target}",
            )
        if target_key < current_key and not allow_downgrade:
            raise HSRManagedUpdateError(
                "DOWNGRADE_REJECTED",
                f"默认拒绝从 {current} 降级到 {target}",
            )

    @staticmethod
    def _validate_recovery_identity(
        *,
        journal: _Journal,
        install_root: Path,
        layout: HSRManagedUpdateLayout,
        release: HSRTrustedRelease,
        transaction_id: str,
    ) -> None:
        if journal.payload.get("schema_version") != 2:
            raise HSRManagedUpdateError(
                "JOURNAL_MIGRATION_REQUIRED",
                "旧版事务 journal 缺少 generation/WAI 信息，禁止自动恢复",
            )
        expected = {
            "transaction_id": transaction_id,
            "engine": layout.engine,
            "release_id": release.release_id,
            "install_root": str(install_root),
        }
        for key, value in expected.items():
            if journal.payload.get(key) != value:
                raise HSRManagedUpdateError(
                    "JOURNAL_IDENTITY_MISMATCH",
                    f"更新 journal 的 {key} 与当前请求不一致",
                )
        previous_current = _journal_previous_current(journal)
        if journal.payload.get("expected_generation") != _current_generation(
            previous_current
        ):
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "journal expected_generation 与 previous_current 不一致",
            )
        if journal.payload.get("to_version") != release.version:
            raise HSRManagedUpdateError(
                "JOURNAL_IDENTITY_MISMATCH",
                "更新 journal 的目标版本与 release 不一致",
            )

    @staticmethod
    def _result(
        *,
        journal: _Journal,
        layout: HSRManagedUpdateLayout,
        current_version: str | None,
        release: HSRTrustedRelease,
        state: HSRManagedUpdateState,
        install_root: Path,
        backup: Path,
        error: HSRManagedUpdateError | None = None,
    ) -> HSRManagedUpdateResult:
        return HSRManagedUpdateResult(
            transaction_id=str(journal.payload["transaction_id"]),
            engine=layout.engine,
            from_version=current_version,
            to_version=release.version,
            state=state,
            installation_path=str(install_root),
            journal_path=str(journal.path),
            backup_path=str(backup) if backup.exists() else None,
            error_code=error.code if error else None,
            error=str(error) if error else None,
        )

    def _call_hook(self, phase: str) -> None:
        if self.phase_hook is not None:
            self.phase_hook(phase)


def safe_extract_hsr_archive(
    archive: Path,
    destination: Path,
    *,
    max_members: int = 100_000,
    max_uncompressed_bytes: int = 8 * 1024 * 1024 * 1024,
    max_member_bytes: int = 2 * 1024 * 1024 * 1024,
    max_ratio: float = 300.0,
) -> tuple[Path, ...]:
    """Extract a trusted-digest ZIP while rejecting Windows path hazards."""

    archive = Path(archive)
    destination = Path(destination)
    if destination.exists():
        raise HSRManagedUpdateError(
            "STAGING_EXISTS",
            "事务 staging 目录已存在",
        )
    destination.mkdir(parents=True, exist_ok=False)
    try:
        with zipfile.ZipFile(archive, "r") as package:
            entries = package.infolist()
            if len(entries) > max_members:
                raise HSRManagedUpdateError(
                    "ARCHIVE_BUDGET_EXCEEDED",
                    f"ZIP 成员数超限: {len(entries)}",
                )
            normalized: list[tuple[zipfile.ZipInfo, str]] = []
            seen: set[str] = set()
            total = 0
            for entry in entries:
                name = _normalize_archive_name(entry.filename)
                collision_key = name.casefold()
                if collision_key in seen:
                    raise HSRManagedUpdateError(
                        "ARCHIVE_PATH_COLLISION",
                        f"ZIP 包含 Windows 路径碰撞: {name}",
                    )
                seen.add(collision_key)
                mode = entry.external_attr >> 16
                file_type = stat.S_IFMT(mode)
                if file_type == stat.S_IFLNK:
                    raise HSRManagedUpdateError(
                        "ARCHIVE_LINK_REJECTED",
                        f"ZIP 包含符号链接: {name}",
                    )
                if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise HSRManagedUpdateError(
                        "ARCHIVE_SPECIAL_FILE_REJECTED",
                        f"ZIP 包含特殊文件: {name}",
                    )
                if entry.file_size > max_member_bytes:
                    raise HSRManagedUpdateError(
                        "ARCHIVE_BUDGET_EXCEEDED",
                        f"ZIP 单文件超限: {name}",
                    )
                total += entry.file_size
                if total > max_uncompressed_bytes:
                    raise HSRManagedUpdateError(
                        "ARCHIVE_BUDGET_EXCEEDED",
                        "ZIP 解压总大小超限",
                    )
                if (
                    entry.file_size > 64 * 1024 * 1024
                    and entry.compress_size > 0
                    and entry.file_size / entry.compress_size > max_ratio
                ):
                    raise HSRManagedUpdateError(
                        "ARCHIVE_RATIO_REJECTED",
                        f"ZIP 压缩比异常: {name}",
                    )
                normalized.append((entry, name))

            extracted: list[Path] = []
            written_total = 0
            destination_resolved = destination.resolve()
            for entry, name in normalized:
                target = destination / Path(name)
                target_resolved = target.resolve()
                try:
                    target_resolved.relative_to(destination_resolved)
                except ValueError as exc:
                    raise HSRManagedUpdateError(
                        "ARCHIVE_PATH_ESCAPE",
                        f"ZIP 路径越界: {name}",
                    ) from exc
                if entry.is_dir() or name.endswith("/"):
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with package.open(entry, "r") as source, target.open("xb") as sink:
                    while chunk := source.read(1024 * 1024):
                        written += len(chunk)
                        written_total += len(chunk)
                        if (
                            written > entry.file_size
                            or written_total > max_uncompressed_bytes
                        ):
                            raise HSRManagedUpdateError(
                                "ARCHIVE_BUDGET_EXCEEDED",
                                f"ZIP 解压数据超出声明大小: {name}",
                            )
                        sink.write(chunk)
                    sink.flush()
                    os.fsync(sink.fileno())
                if written != entry.file_size:
                    raise HSRManagedUpdateError(
                        "ARCHIVE_SIZE_MISMATCH",
                        f"ZIP 成员大小不一致: {name}",
                    )
                extracted.append(target)
            return tuple(extracted)
    except Exception:
        # Keep the isolated transaction directory for audit/recovery. It is
        # never published as the user's active installation.
        raise


def _validate_relative_path(value: str) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    pure = PurePosixPath(raw)
    windows = PureWindowsPath(raw)
    if (
        not raw
        or pure.is_absolute()
        or windows.is_absolute()
        or windows.drive
        or any(part in ("", ".", "..") for part in pure.parts)
    ):
        raise ValueError(f"必须使用安全的相对路径: {value!r}")
    for part in pure.parts:
        if "\0" in part or ":" in part or part.endswith((" ", ".")):
            raise ValueError(f"Windows 不安全路径片段: {part!r}")
        basename = part.split(".", 1)[0].upper()
        if basename in _WINDOWS_RESERVED_NAMES:
            raise ValueError(f"Windows 保留路径名: {part!r}")
    return pure.as_posix()


def _normalize_archive_name(value: str) -> str:
    try:
        normalized = _validate_relative_path(value.rstrip("/"))
    except ValueError as exc:
        raise HSRManagedUpdateError(
            "ARCHIVE_PATH_REJECTED",
            str(exc),
        ) from exc
    return f"{normalized}/" if value.endswith(("/", "\\")) else normalized


def _validate_install_root(path: Path) -> Path:
    raw = Path(path).expanduser()
    try:
        _validate_relative_path(raw.name)
    except ValueError as exc:
        raise HSRManagedUpdateError(
            "UNSAFE_INSTALL_ROOT",
            f"安装目录名称不符合 Windows 安全规则: {raw.name!r}",
        ) from exc
    lexical = _lexical_absolute(raw)
    if lexical == Path(lexical.anchor) or lexical.parent == lexical:
        raise HSRManagedUpdateError(
            "UNSAFE_INSTALL_ROOT",
            "拒绝把卷根目录作为脚本安装目录",
        )
    if not lexical.parent.is_dir():
        raise HSRManagedUpdateError(
            "UNSAFE_INSTALL_ROOT",
            "脚本安装目录的父目录不存在或不是目录",
        )
    _assert_no_reparse_components(
        lexical.parent,
        code="UNSAFE_INSTALL_ROOT",
    )
    if _path_lexically_exists(lexical):
        _assert_no_reparse_components(
            lexical,
            code="UNSAFE_INSTALL_ROOT",
        )
    return lexical


def _workspace_root(install_root: Path) -> Path:
    workspace = install_root.parent / f".{install_root.name}.automas-hsr-update"
    if workspace.parent != install_root.parent:
        raise HSRManagedUpdateError(
            "UNSAFE_WORKSPACE",
            "更新事务目录必须与安装目录同级",
        )
    if _path_lexically_exists(workspace):
        _assert_no_reparse_components(
            workspace,
            code="UNSAFE_WORKSPACE",
        )
        if not workspace.is_dir() or _is_reparse_point(workspace):
            raise HSRManagedUpdateError(
                "UNSAFE_WORKSPACE",
                "更新事务路径必须是非 reparse 的实体目录",
            )
    else:
        workspace.mkdir(parents=False, exist_ok=False)
        _assert_no_reparse_components(
            workspace,
            code="UNSAFE_WORKSPACE",
        )
    return workspace


def _transaction_root(
    workspace: Path,
    *,
    transaction_id: str,
    create_parent: bool,
) -> Path:
    transaction_id = _validate_transaction_id(transaction_id)
    transactions = workspace / "transactions"
    if not _path_lexically_exists(transactions):
        if not create_parent:
            raise HSRManagedUpdateError(
                "TRANSACTION_NOT_FOUND",
                "事务目录不存在",
            )
        transactions.mkdir(parents=False, exist_ok=False)
    _assert_no_reparse_components(
        transactions,
        boundary=workspace,
        code="UNSAFE_TRANSACTION_PATH",
    )
    if not transactions.is_dir() or _is_reparse_point(transactions):
        raise HSRManagedUpdateError(
            "UNSAFE_TRANSACTION_PATH",
            "transactions 必须是非 reparse 的实体目录",
        )
    tx_root = transactions / transaction_id
    if not create_parent:
        if not tx_root.is_dir() or _is_reparse_point(tx_root):
            raise HSRManagedUpdateError(
                "TRANSACTION_NOT_FOUND",
                "指定事务不存在或不安全",
            )
        _assert_no_reparse_components(
            tx_root,
            boundary=transactions,
            code="UNSAFE_TRANSACTION_PATH",
        )
    return tx_root


def _assert_missing_current_is_pristine(workspace: Path) -> None:
    transactions = workspace / "transactions"
    if not _path_lexically_exists(transactions):
        return
    _assert_no_reparse_components(
        transactions,
        boundary=workspace,
        code="UNSAFE_TRANSACTION_PATH",
    )
    if not transactions.is_dir():
        raise HSRManagedUpdateError(
            "UNSAFE_TRANSACTION_PATH",
            "transactions 不是目录",
        )
    for transaction in transactions.iterdir():
        if (
            _is_reparse_point(transaction)
            or not transaction.is_dir()
        ):
            raise HSRManagedUpdateError(
                "UNSAFE_TRANSACTION_PATH",
                "历史事务条目必须是非 reparse 的实体目录",
            )
        try:
            _validate_transaction_id(transaction.name)
        except HSRManagedUpdateError as exc:
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "历史事务目录名无效，无法证明 CURRENT 缺失是安全的",
            ) from exc
        journal_path = transaction / "journal.json"
        if not _path_lexically_exists(journal_path):
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "历史事务缺少 journal，无法证明 CURRENT 缺失是安全的",
            )
        if _is_reparse_point(journal_path) or not journal_path.is_file():
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                "历史事务 journal 不是安全普通文件",
            )
        journal = _Journal.load(journal_path)
        if journal.payload.get("schema_version") != 2:
            raise HSRManagedUpdateError(
                "JOURNAL_MIGRATION_REQUIRED",
                "CURRENT 缺失时存在旧版事务 journal，禁止继续安装",
            )
        previous_current = _journal_previous_current(journal)
        phase = journal.phase
        manual_rollback = bool(journal.payload.get("manual"))
        if (
            previous_current is not None
            or phase == "committed"
            or (phase == "rolled_back" and manual_rollback)
            or phase not in {
                "failed",
                "rolled_back",
                "recovered_aborted",
            }
        ):
            raise HSRManagedUpdateError(
                "CURRENT_MISSING",
                "检测到已发布或未恢复的事务，但 CURRENT 指针缺失",
            )


def _select_payload_root(
    unpacked: Path,
    layout: HSRManagedUpdateLayout,
) -> Path:
    def complete(candidate: Path) -> bool:
        if not candidate.is_dir() or _is_reparse_point(candidate):
            return False
        for relative in layout.required_paths:
            required = candidate / Path(relative)
            if not _path_lexically_exists(required):
                return False
            _assert_no_reparse_components(
                required,
                boundary=candidate,
                code="REQUIRED_PATH_REPARSE_REJECTED",
            )
            _assert_path_owned_by(required, candidate)
            if not required.is_file():
                raise HSRManagedUpdateError(
                    "REQUIRED_PATH_TYPE_INVALID",
                    f"必需路径必须是普通文件: {relative}",
                )
        return True

    if complete(unpacked):
        return unpacked
    candidates = [
        child
        for child in unpacked.iterdir()
        if child.is_dir() and not _is_reparse_point(child) and complete(child)
    ]
    if len(candidates) != 1:
        raise HSRManagedUpdateError(
            "ARCHIVE_ROOT_AMBIGUOUS",
            "无法唯一确定发布包安装根",
        )
    return candidates[0]


def _apply_preservation_rules(
    install_root: Path,
    candidate_root: Path,
    rules: tuple[HSRPreservationRule, ...],
) -> None:
    for rule in rules:
        source = install_root / Path(rule.path)
        if not _path_lexically_exists(source):
            continue
        _assert_no_reparse_components(
            source,
            boundary=install_root,
            code="PRESERVED_LINK_REJECTED",
        )
        _assert_path_owned_by(source, install_root)
        destination = candidate_root / Path(rule.path)
        if _is_reparse_point(source):
            raise HSRManagedUpdateError(
                "PRESERVED_LINK_REJECTED",
                f"保留路径不能是符号链接: {rule.path}",
            )
        if source.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            continue
        if not source.is_dir():
            raise HSRManagedUpdateError(
                "PRESERVED_SPECIAL_FILE_REJECTED",
                f"保留路径类型不受支持: {rule.path}",
            )
        for current_root, directories, files in os.walk(
            source,
            topdown=True,
            followlinks=False,
        ):
            current = Path(current_root)
            for directory in tuple(directories):
                directory_path = current / directory
                if _is_reparse_point(directory_path):
                    raise HSRManagedUpdateError(
                        "PRESERVED_LINK_REJECTED",
                        f"保留目录包含符号链接: {directory_path}",
                    )
            for filename in files:
                source_file = current / filename
                if _is_reparse_point(source_file):
                    raise HSRManagedUpdateError(
                        "PRESERVED_LINK_REJECTED",
                        f"保留目录包含符号链接: {source_file}",
                    )
                relative = source_file.relative_to(source)
                relative_text = relative.as_posix()
                if rule.patterns and not any(
                    fnmatch.fnmatch(relative_text, pattern)
                    or fnmatch.fnmatch(filename, pattern)
                    for pattern in rule.patterns
                ):
                    continue
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_file, target)


def _assert_path_owned_by(path: Path, root: Path) -> None:
    try:
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise HSRManagedUpdateError(
            "PRESERVED_PATH_ESCAPE",
            f"保留路径越出安装目录: {path}",
        ) from exc


def _verify_artifact(path: Path, artifact: HSRTrustedArtifact) -> None:
    if _is_reparse_point(path) or not path.is_file():
        raise HSRManagedUpdateError(
            "ARTIFACT_PATH_REJECTED",
            "下载资产必须是非 reparse 的普通文件",
        )
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise HSRManagedUpdateError(
            "ARTIFACT_MISSING",
            f"无法读取下载资产: {exc}",
        ) from exc
    if size != artifact.size:
        raise HSRManagedUpdateError(
            "ARTIFACT_SIZE_MISMATCH",
            f"资产大小不一致: expected={artifact.size}, actual={size}",
        )
    digest = _sha256(path)
    if digest != artifact.sha256:
        raise HSRManagedUpdateError(
            "ARTIFACT_DIGEST_MISMATCH",
            "资产 SHA-256 与插件固定值不一致",
        )
    if not zipfile.is_zipfile(path):
        raise HSRManagedUpdateError(
            "ARTIFACT_FORMAT_INVALID",
            "固定资产不是有效 ZIP",
        )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _capture_tree_identity(path: Path) -> dict[str, int]:
    if (
        not _path_lexically_exists(path)
        or _is_reparse_point(path)
        or not path.is_dir()
    ):
        raise HSRManagedUpdateError(
            "TREE_IDENTITY_UNAVAILABLE",
            f"无法为非实体目录建立事务树身份: {path}",
        )
    _assert_no_reparse_components(
        path,
        code="UNSAFE_TRANSACTION_PATH",
    )
    try:
        metadata = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        raise HSRManagedUpdateError(
            "TREE_IDENTITY_UNAVAILABLE",
            f"无法读取事务树身份: {path}",
        ) from exc
    device = int(metadata.st_dev)
    inode = int(metadata.st_ino)
    if inode <= 0:
        raise HSRManagedUpdateError(
            "TREE_IDENTITY_UNAVAILABLE",
            "文件系统未提供可跨 rename 验证的目录身份",
        )
    return {
        "schema_version": 1,
        "device": device,
        "inode": inode,
    }


def _validate_tree_identity_payload(value: Any) -> dict[str, int]:
    if not isinstance(value, dict) or set(value) != _TREE_IDENTITY_KEYS:
        raise HSRManagedUpdateError(
            "JOURNAL_CORRUPTED",
            "事务树身份 schema 无效",
        )
    schema_version = value.get("schema_version")
    if (
        not isinstance(schema_version, int)
        or isinstance(schema_version, bool)
        or schema_version != 1
    ):
        raise HSRManagedUpdateError(
            "JOURNAL_CORRUPTED",
            "事务树身份版本无效",
        )
    for key in ("device", "inode"):
        item = value.get(key)
        if (
            not isinstance(item, int)
            or isinstance(item, bool)
            or item < 0
            or (key == "inode" and item == 0)
        ):
            raise HSRManagedUpdateError(
                "JOURNAL_CORRUPTED",
                f"事务树身份 {key} 无效",
            )
    return {
        "schema_version": 1,
        "device": int(value["device"]),
        "inode": int(value["inode"]),
    }


def _journal_tree_identity(
    journal: _Journal,
    key: str,
) -> dict[str, int]:
    try:
        return _validate_tree_identity_payload(journal.payload.get(key))
    except HSRManagedUpdateError as exc:
        raise HSRManagedUpdateError(
            "JOURNAL_CORRUPTED",
            f"更新 journal 的 {key} 无效",
        ) from exc


def _assert_tree_identity(
    path: Path,
    expected: dict[str, int],
    *,
    role: str,
) -> None:
    actual = _capture_tree_identity(path)
    if actual != _validate_tree_identity_payload(expected):
        raise HSRManagedUpdateError(
            "TRANSACTION_TREE_IDENTITY_MISMATCH",
            f"{role} 目录不是该事务记录的原始目录对象",
        )


def _rename(source: Path, destination: Path) -> None:
    if not _path_lexically_exists(source):
        raise HSRManagedUpdateError(
            "TRANSACTION_SOURCE_MISSING",
            f"事务源不存在: {source}",
        )
    if _is_reparse_point(source):
        raise HSRManagedUpdateError(
            "UNSAFE_TRANSACTION_SOURCE",
            f"事务源不能是符号链接、junction 或 reparse point: {source}",
        )
    _assert_no_reparse_components(
        source,
        code="UNSAFE_TRANSACTION_SOURCE",
    )
    try:
        source_mode = os.lstat(source).st_mode
    except OSError as exc:
        raise HSRManagedUpdateError(
            "TRANSACTION_SOURCE_MISSING",
            f"无法读取事务源: {source}",
        ) from exc
    if not (stat.S_ISREG(source_mode) or stat.S_ISDIR(source_mode)):
        raise HSRManagedUpdateError(
            "UNSAFE_TRANSACTION_SOURCE",
            f"事务源类型不受支持: {source}",
        )
    if _path_lexically_exists(destination):
        raise HSRManagedUpdateError(
            "TRANSACTION_PATH_COLLISION",
            f"事务目标已存在: {destination}",
        )
    _assert_no_reparse_components(
        destination.parent,
        code="UNSAFE_TRANSACTION_PATH",
    )
    source_parent = source.parent
    _replace_path_write_through(
        source,
        destination,
        replace_existing=False,
    )
    if (
        not _path_lexically_exists(destination)
        or _is_reparse_point(destination)
    ):
        raise HSRManagedUpdateError(
            "TRANSACTION_RENAME_UNVERIFIED",
            f"rename 后无法验证事务目标: {destination}",
        )
    _flush_directory_best_effort(source_parent)
    if destination.parent != source_parent:
        _flush_directory_best_effort(destination.parent)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _assert_no_reparse_components(
        path.parent,
        code="UNSAFE_ATOMIC_WRITE_PATH",
    )
    if _path_lexically_exists(path) and _is_reparse_point(path):
        raise HSRManagedUpdateError(
            "UNSAFE_ATOMIC_WRITE_PATH",
            f"原子写目标不能是 reparse point: {path}",
        )
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as sink:
            json.dump(payload, sink, ensure_ascii=False, sort_keys=True, indent=2)
            sink.write("\n")
            sink.flush()
            os.fsync(sink.fileno())
        if _is_reparse_point(temporary):
            raise HSRManagedUpdateError(
                "UNSAFE_ATOMIC_WRITE_PATH",
                "原子写临时文件不能是 reparse point",
            )
        _replace_path_write_through(
            temporary,
            path,
            replace_existing=True,
        )
        _flush_directory_best_effort(path.parent)
    finally:
        if _path_lexically_exists(temporary):
            try:
                temporary.unlink()
            except OSError:
                pass


def _replace_path_write_through(
    source: Path,
    destination: Path,
    *,
    replace_existing: bool,
) -> None:
    """Rename atomically; Windows requests metadata write-through.

    File contents are fsync'd by the caller before publication.  MoveFileExW
    with MOVEFILE_WRITE_THROUGH narrows the metadata-loss window on Windows,
    but tests still cannot prove survival across real power loss/controller
    cache loss.
    """

    if os.name != "nt":
        if replace_existing:
            os.replace(source, destination)
        else:
            source.replace(destination)
        return

    import ctypes
    from ctypes import wintypes

    move_file_ex = ctypes.WinDLL(
        "kernel32",
        use_last_error=True,
    ).MoveFileExW
    move_file_ex.argtypes = (
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
    )
    move_file_ex.restype = wintypes.BOOL
    flags = 0x00000008
    if replace_existing:
        flags |= 0x00000001
    if not move_file_ex(str(source), str(destination), flags):
        error = ctypes.get_last_error()
        raise OSError(
            error,
            f"MoveFileExW failed: {source} -> {destination}",
        )


def _flush_directory_best_effort(path: Path) -> bool:
    """Best-effort parent metadata flush; unsupported filesystems may refuse."""

    if os.name != "nt":
        flags = os.O_RDONLY | int(getattr(os, "O_DIRECTORY", 0))
        try:
            descriptor = os.open(path, flags)
        except OSError:
            return False
        try:
            os.fsync(descriptor)
        except OSError:
            return False
        finally:
            os.close(descriptor)
        return True

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    flush = kernel32.FlushFileBuffers
    flush.argtypes = (wintypes.HANDLE,)
    flush.restype = wintypes.BOOL
    close = kernel32.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    handle = create_file(
        str(path),
        0x40000000,
        0x00000001 | 0x00000002 | 0x00000004,
        None,
        3,
        0x02000000,
        None,
    )
    invalid = wintypes.HANDLE(-1).value
    if handle == invalid:
        return False
    try:
        return bool(flush(handle))
    finally:
        close(handle)


def _version_key(value: str) -> Version:
    normalized = str(value or "").strip().lstrip("vV")
    try:
        return Version(normalized)
    except InvalidVersion as exc:
        raise HSRManagedUpdateError(
            "VERSION_UNPARSEABLE",
            f"无法比较版本号: {value}",
        ) from exc


def _validate_transaction_id(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if len(normalized) != 32 or any(
        character not in "0123456789abcdef" for character in normalized
    ):
        raise HSRManagedUpdateError(
            "INVALID_TRANSACTION",
            "事务 ID 无效",
        )
    return normalized


def _lexical_absolute(path: Path) -> Path:
    return Path(
        os.path.abspath(
            os.path.expanduser(os.fspath(path)),
        )
    )


def _path_lexically_exists(path: Path) -> bool:
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _is_reparse_point(path: Path) -> bool:
    try:
        metadata = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    if stat.S_ISLNK(metadata.st_mode):
        return True
    attributes = int(getattr(metadata, "st_file_attributes", 0))
    reparse_flag = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    if attributes & reparse_flag:
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction is not None and is_junction())


def _assert_no_reparse_components(
    path: Path,
    *,
    boundary: Path | None = None,
    code: str,
) -> None:
    lexical = _lexical_absolute(path)
    if boundary is None:
        start = Path(lexical.anchor)
        parts = lexical.parts[1:]
    else:
        lexical_boundary = _lexical_absolute(boundary)
        _assert_lexically_owned(lexical, lexical_boundary, code=code)
        start = lexical_boundary
        if _path_lexically_exists(start) and _is_reparse_point(start):
            raise HSRManagedUpdateError(
                code,
                f"路径包含 reparse point: {start}",
            )
        parts = lexical.relative_to(lexical_boundary).parts
    current = start
    for part in parts:
        current = current / part
        if not _path_lexically_exists(current):
            break
        if _is_reparse_point(current):
            raise HSRManagedUpdateError(
                code,
                f"路径包含符号链接、junction 或 reparse point: {current}",
            )


def _assert_lexically_owned(
    path: Path,
    root: Path,
    *,
    code: str,
) -> None:
    path_text = os.path.normcase(os.fspath(_lexical_absolute(path)))
    root_text = os.path.normcase(os.fspath(_lexical_absolute(root)))
    try:
        common = os.path.commonpath((path_text, root_text))
    except ValueError as exc:
        raise HSRManagedUpdateError(
            code,
            f"路径不属于预期目录: {path}",
        ) from exc
    if common != root_text:
        raise HSRManagedUpdateError(
            code,
            f"路径不属于预期目录: {path}",
        )


def _assert_transaction_child(path: Path, tx_root: Path) -> None:
    _assert_lexically_owned(
        path,
        tx_root,
        code="UNSAFE_TRANSACTION_PATH",
    )
    if _lexical_absolute(path) == _lexical_absolute(tx_root):
        raise HSRManagedUpdateError(
            "UNSAFE_TRANSACTION_PATH",
            "事务子路径不能等于事务根",
        )
    _assert_no_reparse_components(
        path.parent,
        boundary=tx_root,
        code="UNSAFE_TRANSACTION_PATH",
    )


def _prepare_cache_root(path: Path) -> Path:
    raw = Path(path).expanduser()
    try:
        _validate_relative_path(raw.name)
    except ValueError as exc:
        raise HSRManagedUpdateError(
            "UNSAFE_CACHE_ROOT",
            f"缓存目录名称不符合 Windows 安全规则: {raw.name!r}",
        ) from exc
    cache_root = _lexical_absolute(raw)
    if cache_root == Path(cache_root.anchor):
        raise HSRManagedUpdateError(
            "UNSAFE_CACHE_ROOT",
            "缓存目录不能是卷根",
        )
    if _path_lexically_exists(cache_root):
        _assert_no_reparse_components(
            cache_root,
            code="UNSAFE_CACHE_ROOT",
        )
        if not cache_root.is_dir() or _is_reparse_point(cache_root):
            raise HSRManagedUpdateError(
                "UNSAFE_CACHE_ROOT",
                "缓存路径必须是非 reparse 的实体目录",
            )
    else:
        _assert_no_reparse_components(
            cache_root.parent,
            code="UNSAFE_CACHE_ROOT",
        )
        if not cache_root.parent.is_dir():
            cache_root.parent.mkdir(parents=True, exist_ok=True)
        _assert_no_reparse_components(
            cache_root.parent,
            code="UNSAFE_CACHE_ROOT",
        )
        cache_root.mkdir(parents=False, exist_ok=False)
    return cache_root


def _current_generation(pointer: dict[str, Any] | None) -> int:
    if pointer is None:
        return 0
    generation = pointer.get("generation")
    if (
        not isinstance(generation, int)
        or isinstance(generation, bool)
        or generation < 1
    ):
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "CURRENT generation 必须是正整数",
        )
    return generation


def _read_current_pointer(
    workspace: Path,
    *,
    install_root: Path,
) -> dict[str, Any] | None:
    path = workspace / _CURRENT_POINTER_NAME
    if not _path_lexically_exists(path):
        return None
    if _is_reparse_point(path) or not path.is_file():
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "CURRENT 必须是非 reparse 的普通文件",
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            f"无法读取 CURRENT: {exc}",
        ) from exc
    _validate_current_pointer_payload(
        payload,
        install_root=install_root,
    )
    return payload


def _validate_current_pointer_payload(
    payload: Any,
    *,
    install_root: Path,
) -> None:
    if (
        not isinstance(payload, dict)
        or set(payload) != _CURRENT_POINTER_KEYS
    ):
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "CURRENT schema 无效",
        )
    schema_version = payload.get("schema_version")
    if (
        not isinstance(schema_version, int)
        or isinstance(schema_version, bool)
        or schema_version != 1
    ):
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "CURRENT schema 版本无效",
        )
    _current_generation(payload)
    if payload.get("state") not in {"managed", "unmanaged", "absent"}:
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "CURRENT state 无效",
        )
    active_transaction = payload.get("active_transaction")
    if active_transaction is not None:
        try:
            normalized_transaction = (
                _validate_transaction_id(active_transaction)
                if isinstance(active_transaction, str)
                else None
            )
        except HSRManagedUpdateError as exc:
            raise HSRManagedUpdateError(
                "CURRENT_CORRUPTED",
                "CURRENT active_transaction 无效",
            ) from exc
        if normalized_transaction != active_transaction:
            raise HSRManagedUpdateError(
                "CURRENT_CORRUPTED",
                "CURRENT active_transaction 无效",
            )
    engine = payload.get("engine")
    if engine not in {"SRA", "M7A"}:
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "CURRENT engine 无效",
        )
    state = payload["state"]
    if state == "managed" and (
        active_transaction is None
        or not isinstance(payload.get("version"), str)
        or not str(payload["version"]).strip()
        or payload["version"] != str(payload["version"]).strip()
        or not isinstance(payload.get("release_id"), int)
        or isinstance(payload.get("release_id"), bool)
        or int(payload["release_id"]) <= 0
    ):
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "managed CURRENT 必须包含严格的事务、release 和 version",
        )
    if state in {"unmanaged", "absent"} and active_transaction is not None:
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            f"{state} CURRENT 不得包含 active transaction",
        )
    if state == "absent" and payload.get("version") is not None:
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "absent CURRENT 不得包含 version",
        )
    if state in {"unmanaged", "absent"} and payload.get("release_id") is not None:
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            f"{state} CURRENT 不得包含 release_id",
        )
    if state == "unmanaged" and (
        not isinstance(payload.get("version"), str)
        or not str(payload["version"]).strip()
        or payload["version"] != str(payload["version"]).strip()
    ):
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "unmanaged CURRENT 必须包含严格 version",
        )
    if (
        not isinstance(payload.get("install_root"), str)
        or payload.get("install_root") != str(install_root)
    ):
        raise HSRManagedUpdateError(
            "CURRENT_CORRUPTED",
            "CURRENT install_root 与当前安装目录不一致",
        )


def _write_current_pointer(
    workspace: Path,
    pointer: dict[str, Any],
    *,
    install_root: Path,
) -> None:
    _validate_current_pointer_payload(
        pointer,
        install_root=install_root,
    )
    _atomic_write_json(workspace / _CURRENT_POINTER_NAME, pointer)


def _assert_current_pointer(
    workspace: Path,
    *,
    install_root: Path,
    expected: dict[str, Any] | None,
) -> None:
    actual = _read_current_pointer(
        workspace,
        install_root=install_root,
    )
    if actual != expected:
        raise HSRManagedUpdateError(
            "CURRENT_STATE_CHANGED",
            "CURRENT generation/active transaction 已变化",
        )


def _assert_current_lineage(
    actual: dict[str, Any] | None,
    canonical: dict[str, Any],
    *,
    workspace: Path,
    install_root: Path,
) -> None:
    if actual is None:
        raise HSRManagedUpdateError(
            "CURRENT_STATE_CHANGED",
            "CURRENT 缺失，无法证明事务 lineage",
        )
    if _current_generation(actual) < _current_generation(canonical):
        raise HSRManagedUpdateError(
            "CURRENT_STATE_CHANGED",
            "CURRENT generation 早于事务提交 generation",
        )
    for key in _CURRENT_POINTER_KEYS - {"generation"}:
        if actual.get(key) != canonical.get(key):
            raise HSRManagedUpdateError(
                "CURRENT_STATE_CHANGED",
                "CURRENT 已指向不同事务 lineage",
            )
    if actual == canonical:
        return

    transactions = workspace / "transactions"
    if (
        not transactions.is_dir()
        or _is_reparse_point(transactions)
    ):
        raise HSRManagedUpdateError(
            "CURRENT_STATE_CHANGED",
            "无法验证 CURRENT lineage 的事务目录",
        )
    _assert_no_reparse_components(
        transactions,
        boundary=workspace,
        code="UNSAFE_TRANSACTION_PATH",
    )
    journals: list[_Journal] = []
    for child in transactions.iterdir():
        if (
            not child.is_dir()
            or _is_reparse_point(child)
        ):
            raise HSRManagedUpdateError(
                "CURRENT_STATE_CHANGED",
                "CURRENT lineage 包含不安全事务条目",
            )
        try:
            child_transaction_id = _validate_transaction_id(child.name)
        except HSRManagedUpdateError as exc:
            raise HSRManagedUpdateError(
                "CURRENT_STATE_CHANGED",
                "CURRENT lineage 包含无效事务目录名",
            ) from exc
        journal_path = child / "journal.json"
        if not _path_lexically_exists(journal_path):
            raise HSRManagedUpdateError(
                "CURRENT_STATE_CHANGED",
                "CURRENT lineage 包含无 journal 的事务",
            )
        journal = _Journal.load(journal_path)
        if (
            journal.payload.get("schema_version") == 2
            and journal.phase == "rolled_back"
            and journal.payload.get("manual") is True
        ):
            if journal.payload.get("transaction_id") != child_transaction_id:
                raise HSRManagedUpdateError(
                    "CURRENT_STATE_CHANGED",
                    "CURRENT lineage 的事务目录与 journal 身份不一致",
                )
            journals.append(journal)

    known = dict(canonical)
    target_generation = _current_generation(actual)
    while _current_generation(known) < target_generation:
        edges: list[dict[str, Any]] = []
        for journal in journals:
            try:
                previous = _journal_previous_current(journal)
            except HSRManagedUpdateError as exc:
                raise HSRManagedUpdateError(
                    "CURRENT_STATE_CHANGED",
                    "CURRENT lineage 包含损坏的 previous pointer",
                ) from exc
            if previous != known:
                continue
            transaction_id = _validate_transaction_id(
                str(journal.payload.get("transaction_id") or "")
            )
            active = {
                "schema_version": 1,
                "generation": _current_generation(known) + 1,
                "state": "managed",
                "active_transaction": transaction_id,
                "engine": journal.payload.get("engine"),
                "release_id": journal.payload.get("release_id"),
                "version": journal.payload.get("to_version"),
                "install_root": str(install_root),
            }
            _validate_current_pointer_payload(
                active,
                install_root=install_root,
            )
            if journal.payload.get("expected_generation") != (
                _current_generation(known)
            ):
                raise HSRManagedUpdateError(
                    "CURRENT_STATE_CHANGED",
                    "CURRENT lineage 的事务起始 generation 不一致",
                )
            edge = _rollback_current_pointer(
                journal=journal,
                install_root=install_root,
                active_current=active,
            )
            if (
                journal.payload.get("install_root") != str(install_root)
                or journal.payload.get("manual_expected_generation")
                != _current_generation(active)
                or journal.payload.get("manual_active_pointer") != active
                or journal.payload.get("rollback_pointer") != edge
                or journal.payload.get("current_pointer") != edge
            ):
                raise HSRManagedUpdateError(
                    "CURRENT_STATE_CHANGED",
                    "CURRENT lineage 的回滚事务证据不一致",
                )
            forward = journal.path.parent / "replaced-current"
            if (
                journal.payload.get("replaced_current") != str(forward)
                or not _path_lexically_exists(forward)
            ):
                raise HSRManagedUpdateError(
                    "CURRENT_STATE_CHANGED",
                    "CURRENT lineage 缺少规范 replaced-current 证据",
                )
            try:
                _assert_tree_identity(
                    forward,
                    _journal_tree_identity(
                        journal,
                        "candidate_identity",
                    ),
                    role="lineage replaced-current",
                )
            except HSRManagedUpdateError as exc:
                raise HSRManagedUpdateError(
                    "CURRENT_STATE_CHANGED",
                    "CURRENT lineage 的 replaced-current 身份无效",
                ) from exc
            edges.append(edge)
        if len(edges) != 1:
            raise HSRManagedUpdateError(
                "CURRENT_STATE_CHANGED",
                "CURRENT generation 缺少唯一、连续的回滚 lineage 证据",
            )
        known = edges[0]
        if _current_generation(known) > target_generation:
            raise HSRManagedUpdateError(
                "CURRENT_STATE_CHANGED",
                "CURRENT generation 与回滚 lineage 不连续",
            )
    if known != actual:
        raise HSRManagedUpdateError(
            "CURRENT_STATE_CHANGED",
            "CURRENT 与已验证回滚 lineage 的终点不一致",
        )


def _journal_previous_current(
    journal: _Journal,
) -> dict[str, Any] | None:
    value = journal.payload.get("previous_current")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HSRManagedUpdateError(
            "JOURNAL_CORRUPTED",
            "previous_current 必须是对象或 null",
        )
    install_root = journal.payload.get("install_root")
    if not isinstance(install_root, str) or not install_root:
        raise HSRManagedUpdateError(
            "JOURNAL_CORRUPTED",
            "journal install_root 无效",
        )
    try:
        _validate_current_pointer_payload(
            value,
            install_root=Path(install_root),
        )
    except HSRManagedUpdateError as exc:
        raise HSRManagedUpdateError(
            "JOURNAL_CORRUPTED",
            "journal previous_current schema 无效",
        ) from exc
    return value


def _managed_current_pointer(
    *,
    journal: _Journal,
    install_root: Path,
    release: HSRTrustedRelease,
) -> dict[str, Any]:
    transaction_id = _validate_transaction_id(
        str(journal.payload.get("transaction_id") or "")
    )
    previous = _journal_previous_current(journal)
    return {
        "schema_version": 1,
        "generation": _current_generation(previous) + 1,
        "state": "managed",
        "active_transaction": transaction_id,
        "engine": release.engine,
        "release_id": release.release_id,
        "version": release.version,
        "install_root": str(install_root),
    }


def _rollback_current_pointer(
    *,
    journal: _Journal,
    install_root: Path,
    active_current: dict[str, Any],
) -> dict[str, Any]:
    next_generation = _current_generation(active_current) + 1
    previous = _journal_previous_current(journal)
    if previous is not None:
        restored = dict(previous)
        restored["generation"] = next_generation
        restored["install_root"] = str(install_root)
        return restored
    had_existing = bool(journal.payload.get("had_existing"))
    return {
        "schema_version": 1,
        "generation": next_generation,
        "state": "unmanaged" if had_existing else "absent",
        "active_transaction": None,
        "engine": journal.payload.get("engine"),
        "release_id": None,
        "version": (
            _optional_string(journal.payload.get("from_version"))
            if had_existing
            else None
        ),
        "install_root": str(install_root),
    }


def _coerce_update_error(error: Exception) -> HSRManagedUpdateError:
    if isinstance(error, HSRManagedUpdateError):
        return error
    return HSRManagedUpdateError(
        "UPDATE_FAILED",
        f"{type(error).__name__}: {error}",
    )


def _optional_string(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)
