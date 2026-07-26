from __future__ import annotations

import hashlib
import json
import shutil
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Literal
from unittest.mock import patch

import automas_script_hsr.managed_update as managed_update_module
from automas_hsr_adapter_m7a.installation import M7A_MANAGED_LAYOUT
from automas_hsr_adapter_sra.installation import SRA_MANAGED_LAYOUT
from automas_script_hsr import (
    HSRManagedUpdateCrash,
    HSRManagedUpdateError,
    HSRManagedUpdateLayout,
    HSRManagedUpdater,
    HSRPreservationRule,
    HSRTrustedArtifact,
    HSRTrustedRelease,
    safe_extract_hsr_archive,
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _make_archive(
    path: Path,
    *,
    files: dict[str, bytes | str] | None = None,
    raw_entries: tuple[tuple[zipfile.ZipInfo | str, bytes | str], ...] = (),
) -> None:
    payload = files or {
        "app.exe": b"new executable",
        "VERSION": "2.0.0\n",
        "defaults/settings.json": "{}\n",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as package:
        for name, content in payload.items():
            package.writestr(
                name,
                content.encode("utf-8")
                if isinstance(content, str)
                else content,
            )
        for entry, content in raw_entries:
            package.writestr(
                entry,
                content.encode("utf-8")
                if isinstance(content, str)
                else content,
            )


def _trusted_release(
    archive: Path,
    *,
    version: str = "2.0.0",
    digest: str | None = None,
    size: int | None = None,
    engine: Literal["SRA", "M7A"] = "SRA",
) -> tuple[HSRTrustedRelease, HSRTrustedArtifact]:
    artifact = HSRTrustedArtifact(
        asset_id=200,
        name=archive.name,
        download_url="https://example.invalid/release.zip",
        size=archive.stat().st_size if size is None else size,
        sha256=_sha256(archive) if digest is None else digest,
    )
    release = HSRTrustedRelease(
        engine=engine,
        release_id=100,
        tag=f"v{version}",
        version=version,
        channel="stable",
        published_at="2026-07-23T00:00:00Z",
        upstream_immutable=False,
        artifacts=(artifact,),
    )
    return release, artifact


def _workspace_for(install_root: Path) -> Path:
    return install_root.parent / (
        f".{install_root.name}.automas-hsr-update"
    )


def _current_for(install_root: Path) -> dict:
    return json.loads(
        (_workspace_for(install_root) / "CURRENT.json").read_text(
            encoding="utf-8"
        )
    )


class ManagedUpdateTransactionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            prefix="automas-hsr-managed-update-"
        )
        self.root = Path(self.temporary.name)
        self.install = self.root / "installed"
        self.cache = self.root / "cache"
        self.release_archive = self.root / "release.zip"
        self.layout = HSRManagedUpdateLayout(
            engine="SRA",
            required_paths=("app.exe", "VERSION"),
            preserved_paths=(HSRPreservationRule("user/settings.json"),),
        )
        self.install.mkdir()
        (self.install / "app.exe").write_bytes(b"old executable")
        (self.install / "VERSION").write_text("1.0.0\n", encoding="utf-8")
        (self.install / "user").mkdir()
        (self.install / "user" / "settings.json").write_text(
            '{"token":"secret"}\n',
            encoding="utf-8",
        )
        _make_archive(self.release_archive)
        self.release, self.artifact = _trusted_release(self.release_archive)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _updater(
        self,
        *,
        process_active: bool = False,
        validator=None,
        phase_hook=None,
    ) -> HSRManagedUpdater:
        def download(_artifact: HSRTrustedArtifact, destination: Path) -> None:
            shutil.copy2(self.release_archive, destination)

        return HSRManagedUpdater(
            cache_root=self.cache,
            download=download,
            process_guard=lambda _root: process_active,
            validator=validator,
            phase_hook=phase_hook,
        )

    def test_commit_preserves_user_file_and_retains_rollback_backup(self) -> None:
        result = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )

        self.assertTrue(result.success)
        self.assertEqual(result.state, "committed")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"new executable")
        self.assertEqual(
            (self.install / "user" / "settings.json").read_text(
                encoding="utf-8"
            ),
            '{"token":"secret"}\n',
        )
        self.assertIsNotNone(result.backup_path)
        backup = Path(str(result.backup_path))
        self.assertEqual((backup / "app.exe").read_bytes(), b"old executable")
        self.assertTrue(Path(result.journal_path).is_file())

    def test_cache_hit_is_reverified_without_downloading(self) -> None:
        cached = self.cache / f"{self.artifact.sha256}.zip"
        cached.parent.mkdir()
        shutil.copy2(self.release_archive, cached)

        updater = HSRManagedUpdater(
            cache_root=self.cache,
            download=lambda _artifact, _destination: self.fail(
                "cache hit must not download"
            ),
            process_guard=lambda _root: False,
        )
        result = updater.execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )

        self.assertTrue(result.success)

    def test_digest_mismatch_leaves_installation_unchanged(self) -> None:
        release, artifact = _trusted_release(
            self.release_archive,
            digest="0" * 64,
        )
        result = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=release,
            artifact=artifact,
            current_version="1.0.0",
        )

        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "ARTIFACT_DIGEST_MISMATCH")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")

    def test_size_mismatch_leaves_installation_unchanged(self) -> None:
        release, artifact = _trusted_release(
            self.release_archive,
            size=self.release_archive.stat().st_size + 1,
        )
        result = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=release,
            artifact=artifact,
            current_version="1.0.0",
        )

        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "ARTIFACT_SIZE_MISMATCH")
        self.assertEqual((self.install / "VERSION").read_text(), "1.0.0\n")

    def test_active_process_is_rejected_before_transaction(self) -> None:
        with self.assertRaisesRegex(HSRManagedUpdateError, "仍在运行"):
            self._updater(process_active=True).execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")

    def test_same_version_and_downgrade_fail_closed(self) -> None:
        with self.assertRaisesRegex(HSRManagedUpdateError, "相同"):
            self._updater().execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="2.0.0.0",
            )
        with self.assertRaisesRegex(HSRManagedUpdateError, "降级"):
            self._updater().execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="3.0.0",
            )

    def test_post_switch_validation_failure_rolls_back(self) -> None:
        calls = 0

        def validator(_root: Path, _release: HSRTrustedRelease) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise HSRManagedUpdateError(
                    "VALIDATION_FAILED",
                    "post-switch validation failed",
                )

        result = self._updater(validator=validator).execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )

        self.assertEqual(result.state, "rolled_back")
        self.assertEqual(result.error_code, "VALIDATION_FAILED")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")

    def test_crash_after_old_move_recovers_by_rollback(self) -> None:
        transaction: dict[str, str] = {}

        def crash(phase: str) -> None:
            if phase == "old_moved":
                workspace = self.install.parent / (
                    f".{self.install.name}.automas-hsr-update"
                )
                journals = tuple(workspace.glob("transactions/*/journal.json"))
                transaction["id"] = journals[0].parent.name
                raise HSRManagedUpdateCrash()

        with self.assertRaises(HSRManagedUpdateCrash):
            self._updater(phase_hook=crash).execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )
        self.assertFalse(self.install.exists())

        recovered = self._updater().recover(
            install_root=self.install,
            layout=self.layout,
            transaction_id=transaction["id"],
            release=self.release,
        )

        self.assertEqual(recovered.state, "rolled_back")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")

    def test_crash_after_new_install_recovers_as_committed(self) -> None:
        transaction: dict[str, str] = {}

        def crash(phase: str) -> None:
            if phase == "installed":
                workspace = self.install.parent / (
                    f".{self.install.name}.automas-hsr-update"
                )
                journals = tuple(workspace.glob("transactions/*/journal.json"))
                transaction["id"] = journals[0].parent.name
                raise HSRManagedUpdateCrash()

        with self.assertRaises(HSRManagedUpdateCrash):
            self._updater(phase_hook=crash).execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )

        recovered = self._updater().recover(
            install_root=self.install,
            layout=self.layout,
            transaction_id=transaction["id"],
            release=self.release,
        )

        self.assertEqual(recovered.state, "committed")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"new executable")
        self.assertTrue(recovered.rollback_available)

    def test_manual_rollback_restores_previous_installation(self) -> None:
        updater = self._updater()
        committed = updater.execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )

        rolled_back = updater.rollback(
            install_root=self.install,
            layout=self.layout,
            transaction_id=committed.transaction_id,
            release=self.release,
        )

        self.assertEqual(rolled_back.state, "rolled_back")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")

    def test_recovery_and_rollback_reject_transaction_path_traversal(self) -> None:
        updater = self._updater()
        for operation in (updater.recover, updater.rollback):
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(
                    HSRManagedUpdateError,
                    "事务 ID 无效",
                ):
                    operation(
                        install_root=self.install,
                        layout=self.layout,
                        transaction_id="../../outside",
                        release=self.release,
                    )

    def test_single_wrapping_directory_is_selected(self) -> None:
        _make_archive(
            self.release_archive,
            files={
                "release-root/app.exe": b"wrapped executable",
                "release-root/VERSION": "2.0.0\n",
            },
        )
        self.release, self.artifact = _trusted_release(self.release_archive)

        result = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )

        self.assertTrue(result.success)
        self.assertEqual(
            (self.install / "app.exe").read_bytes(),
            b"wrapped executable",
        )

    def test_lock_is_acquired_before_process_guard_and_transaction(self) -> None:
        observed: dict[str, bool] = {}

        def process_guard(_root: Path) -> bool:
            workspace = _workspace_for(self.install)
            observed["lock_exists"] = (workspace / "active.lock").is_file()
            observed["transactions_absent"] = not (
                workspace / "transactions"
            ).exists()
            return True

        updater = HSRManagedUpdater(
            cache_root=self.cache,
            download=lambda _artifact, destination: shutil.copy2(
                self.release_archive,
                destination,
            ),
            process_guard=process_guard,
        )
        with self.assertRaises(HSRManagedUpdateError) as raised:
            updater.execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )

        self.assertEqual(raised.exception.code, "PROCESS_ACTIVE")
        self.assertEqual(
            observed,
            {"lock_exists": True, "transactions_absent": True},
        )

    def test_process_guard_is_rechecked_immediately_before_switch(self) -> None:
        checks = 0

        def process_guard(_root: Path) -> bool:
            nonlocal checks
            checks += 1
            return checks == 2

        updater = HSRManagedUpdater(
            cache_root=self.cache,
            download=lambda _artifact, destination: shutil.copy2(
                self.release_archive,
                destination,
            ),
            process_guard=process_guard,
        )
        result = updater.execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )

        self.assertEqual(checks, 2)
        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "PROCESS_ACTIVE")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")

    def test_existing_install_without_current_version_fails_closed(self) -> None:
        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version=None,
            )

        self.assertEqual(raised.exception.code, "CURRENT_VERSION_REQUIRED")
        workspace = _workspace_for(self.install)
        self.assertFalse((workspace / "transactions").exists())
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")

    def test_fresh_install_commit_and_manual_rollback_use_absent_tombstone(
        self,
    ) -> None:
        fresh = self.root / "fresh-install"
        updater = self._updater()

        committed = updater.execute(
            install_root=fresh,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version=None,
        )
        first_pointer = _current_for(fresh)
        self.assertEqual(first_pointer["generation"], 1)
        self.assertEqual(first_pointer["state"], "managed")
        self.assertEqual(
            first_pointer["active_transaction"],
            committed.transaction_id,
        )

        rolled_back = updater.rollback(
            install_root=fresh,
            layout=self.layout,
            transaction_id=committed.transaction_id,
            release=self.release,
        )
        tombstone = _current_for(fresh)
        self.assertEqual(rolled_back.state, "rolled_back")
        self.assertFalse(fresh.exists())
        self.assertEqual(tombstone["generation"], 2)
        self.assertEqual(tombstone["state"], "absent")
        self.assertIsNone(tombstone["active_transaction"])

        recovered = updater.recover(
            install_root=fresh,
            layout=self.layout,
            transaction_id=committed.transaction_id,
            release=self.release,
        )
        self.assertEqual(recovered.state, "rolled_back")

        reinstalled = updater.execute(
            install_root=fresh,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version=None,
        )
        self.assertTrue(reinstalled.success)
        self.assertEqual(_current_for(fresh)["generation"], 3)

    def test_fresh_post_switch_failure_isolates_bad_candidate(self) -> None:
        fresh = self.root / "fresh-invalid"
        calls = 0

        def validator(_root: Path, _release: HSRTrustedRelease) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise HSRManagedUpdateError(
                    "VALIDATION_FAILED",
                    "installed candidate rejected",
                )

        result = self._updater(validator=validator).execute(
            install_root=fresh,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version=None,
        )

        self.assertEqual(result.state, "failed")
        self.assertFalse(fresh.exists())
        failed_candidate = Path(result.journal_path).parent / "failed-candidate"
        self.assertEqual(
            (failed_candidate / "app.exe").read_bytes(),
            b"new executable",
        )
        self.assertFalse((_workspace_for(fresh) / "CURRENT.json").exists())

    def test_recovery_handles_crash_after_old_rename_before_done_record(
        self,
    ) -> None:
        transaction: dict[str, str] = {}

        def crash(phase: str) -> None:
            if phase == "after_old_move_rename":
                journals = tuple(
                    _workspace_for(self.install).glob(
                        "transactions/*/journal.json"
                    )
                )
                transaction["id"] = journals[0].parent.name
                raise HSRManagedUpdateCrash()

        with self.assertRaises(HSRManagedUpdateCrash):
            self._updater(phase_hook=crash).execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )

        journal = json.loads(
            (
                _workspace_for(self.install)
                / "transactions"
                / transaction["id"]
                / "journal.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(journal["phase"], "switch_old_intent")
        recovered = self._updater().recover(
            install_root=self.install,
            layout=self.layout,
            transaction_id=transaction["id"],
            release=self.release,
        )
        self.assertEqual(recovered.state, "rolled_back")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")

    def test_recovery_handles_crash_after_new_rename_before_done_record(
        self,
    ) -> None:
        transaction: dict[str, str] = {}

        def crash(phase: str) -> None:
            if phase == "after_new_install_rename":
                journals = tuple(
                    _workspace_for(self.install).glob(
                        "transactions/*/journal.json"
                    )
                )
                transaction["id"] = journals[0].parent.name
                raise HSRManagedUpdateCrash()

        with self.assertRaises(HSRManagedUpdateCrash):
            self._updater(phase_hook=crash).execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )

        recovered = self._updater().recover(
            install_root=self.install,
            layout=self.layout,
            transaction_id=transaction["id"],
            release=self.release,
        )
        pointer = _current_for(self.install)
        self.assertEqual(recovered.state, "committed")
        self.assertEqual(pointer["generation"], 1)
        self.assertEqual(
            pointer["active_transaction"],
            transaction["id"],
        )

    def test_manual_rollback_recovers_each_rename_and_pointer_gap(self) -> None:
        crash_phases = (
            "after_manual_current_move_rename",
            "after_manual_restore_rename",
            "after_manual_pointer_publish",
        )
        for crash_phase in crash_phases:
            with self.subTest(crash_phase=crash_phase):
                install = self.root / crash_phase
                install.mkdir()
                (install / "app.exe").write_bytes(b"old executable")
                (install / "VERSION").write_text("1.0.0\n", encoding="utf-8")
                updater = self._updater()
                committed = updater.execute(
                    install_root=install,
                    layout=self.layout,
                    release=self.release,
                    artifact=self.artifact,
                    current_version="1.0.0",
                )
                fired = False

                def crash(phase: str) -> None:
                    nonlocal fired
                    if phase == crash_phase and not fired:
                        fired = True
                        raise HSRManagedUpdateCrash()

                with self.assertRaises(HSRManagedUpdateCrash):
                    self._updater(phase_hook=crash).rollback(
                        install_root=install,
                        layout=self.layout,
                        transaction_id=committed.transaction_id,
                        release=self.release,
                    )
                recovered = updater.recover(
                    install_root=install,
                    layout=self.layout,
                    transaction_id=committed.transaction_id,
                    release=self.release,
                )
                pointer = _current_for(install)
                self.assertEqual(recovered.state, "rolled_back")
                self.assertEqual(
                    (install / "app.exe").read_bytes(),
                    b"old executable",
                )
                self.assertEqual(pointer["generation"], 2)
                self.assertEqual(pointer["state"], "unmanaged")

    def test_current_generation_prevents_old_transaction_aba(self) -> None:
        updater = self._updater()
        first = updater.execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )
        _make_archive(
            self.release_archive,
            files={
                "app.exe": b"third executable",
                "VERSION": "3.0.0\n",
            },
        )
        third_release, third_artifact = _trusted_release(
            self.release_archive,
            version="3.0.0",
        )
        second = updater.execute(
            install_root=self.install,
            layout=self.layout,
            release=third_release,
            artifact=third_artifact,
            current_version="2.0.0",
        )
        self.assertEqual(_current_for(self.install)["generation"], 2)

        with self.assertRaises(HSRManagedUpdateError) as recovered:
            updater.recover(
                install_root=self.install,
                layout=self.layout,
                transaction_id=first.transaction_id,
                release=self.release,
            )
        self.assertEqual(recovered.exception.code, "CURRENT_STATE_CHANGED")

        with self.assertRaises(HSRManagedUpdateError) as raised:
            updater.rollback(
                install_root=self.install,
                layout=self.layout,
                transaction_id=first.transaction_id,
                release=self.release,
            )
        self.assertEqual(raised.exception.code, "CURRENT_STATE_CHANGED")

        rolled_back = updater.rollback(
            install_root=self.install,
            layout=self.layout,
            transaction_id=second.transaction_id,
            release=third_release,
        )
        restored_pointer = _current_for(self.install)
        self.assertEqual(rolled_back.state, "rolled_back")
        self.assertEqual(restored_pointer["generation"], 3)
        self.assertEqual(
            restored_pointer["active_transaction"],
            first.transaction_id,
        )
        self.assertEqual((self.install / "app.exe").read_bytes(), b"new executable")

    def test_manual_rollback_rejects_newer_expected_generation(self) -> None:
        committed = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )
        current_path = _workspace_for(self.install) / "CURRENT.json"
        pointer = _current_for(self.install)
        pointer["generation"] += 2
        current_path.write_text(
            json.dumps(pointer),
            encoding="utf-8",
        )

        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().rollback(
                install_root=self.install,
                layout=self.layout,
                transaction_id=committed.transaction_id,
                release=self.release,
            )
        self.assertEqual(raised.exception.code, "CURRENT_STATE_CHANGED")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"new executable")

    def test_recover_honors_process_guard_before_mutation(self) -> None:
        transaction: dict[str, str] = {}

        def crash(phase: str) -> None:
            if phase == "old_moved":
                journal = next(
                    _workspace_for(self.install).glob(
                        "transactions/*/journal.json"
                    )
                )
                transaction["id"] = journal.parent.name
                raise HSRManagedUpdateCrash()

        with self.assertRaises(HSRManagedUpdateCrash):
            self._updater(phase_hook=crash).execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )

        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater(process_active=True).recover(
                install_root=self.install,
                layout=self.layout,
                transaction_id=transaction["id"],
                release=self.release,
            )
        self.assertEqual(raised.exception.code, "PROCESS_ACTIVE")
        self.assertFalse(self.install.exists())

        recovered = self._updater().recover(
            install_root=self.install,
            layout=self.layout,
            transaction_id=transaction["id"],
            release=self.release,
        )
        self.assertEqual(recovered.state, "rolled_back")

    def test_prerelease_comparison_uses_packaging_semantics(self) -> None:
        result = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="2.0.0rc1",
        )
        self.assertTrue(result.success)

        prerelease, artifact = _trusted_release(
            self.release_archive,
            version="2.0.0rc2",
        )
        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().execute(
                install_root=self.install,
                layout=self.layout,
                release=prerelease,
                artifact=artifact,
                current_version="2.0.0",
            )
        self.assertEqual(raised.exception.code, "DOWNGRADE_REJECTED")

    def test_required_paths_reject_directory_and_reparse_types(self) -> None:
        _make_archive(
            self.release_archive,
            files={"app.exe/placeholder": b"x", "VERSION": "2.0.0\n"},
        )
        self.release, self.artifact = _trusted_release(self.release_archive)
        invalid_type = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )
        self.assertEqual(
            invalid_type.error_code,
            "REQUIRED_PATH_TYPE_INVALID",
        )

        _make_archive(self.release_archive)
        self.release, self.artifact = _trusted_release(self.release_archive)
        original = managed_update_module._is_reparse_point

        def fake_reparse(path: Path) -> bool:
            return path.name == "app.exe" or original(path)

        with patch.object(
            managed_update_module,
            "_is_reparse_point",
            side_effect=fake_reparse,
        ):
            rejected = self._updater().execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )
        self.assertEqual(
            rejected.error_code,
            "REQUIRED_PATH_REPARSE_REJECTED",
        )

    def test_asset_name_never_controls_local_download_path(self) -> None:
        unsafe_artifact = HSRTrustedArtifact(
            asset_id=self.artifact.asset_id,
            name="../../escape.zip",
            download_url=self.artifact.download_url,
            size=self.artifact.size,
            sha256=self.artifact.sha256,
        )
        release = HSRTrustedRelease(
            engine="SRA",
            release_id=self.release.release_id,
            tag=self.release.tag,
            version=self.release.version,
            channel="stable",
            published_at=self.release.published_at,
            upstream_immutable=False,
            artifacts=(unsafe_artifact,),
        )
        destinations: list[Path] = []

        def download(
            _artifact: HSRTrustedArtifact,
            destination: Path,
        ) -> None:
            destinations.append(destination)
            shutil.copy2(self.release_archive, destination)

        result = HSRManagedUpdater(
            cache_root=self.cache,
            download=download,
            process_guard=lambda _root: False,
        ).execute(
            install_root=self.install,
            layout=self.layout,
            release=release,
            artifact=unsafe_artifact,
            current_version="1.0.0",
        )

        self.assertTrue(result.success)
        self.assertEqual(destinations[0].parent, self.cache)
        self.assertNotIn("escape", destinations[0].name)
        self.assertFalse((self.root / "escape.zip.part").exists())

    def test_terminal_recover_validates_current_and_active_tree(self) -> None:
        committed = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )
        (self.install / "app.exe").replace(self.install / "renamed.exe")

        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().recover(
                install_root=self.install,
                layout=self.layout,
                transaction_id=committed.transaction_id,
                release=self.release,
            )
        self.assertEqual(raised.exception.code, "VALIDATION_FAILED")

    def test_update_journal_records_intent_before_every_switch_done(self) -> None:
        committed = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )
        payload = json.loads(
            Path(committed.journal_path).read_text(encoding="utf-8")
        )
        phases = [event["phase"] for event in payload["events"]]
        self.assertLess(
            phases.index("switch_old_intent"),
            phases.index("old_moved"),
        )
        self.assertLess(
            phases.index("switch_new_intent"),
            phases.index("installed"),
        )
        self.assertLess(
            phases.index("commit_intent"),
            phases.index("current_published"),
        )

    def test_update_recovery_handles_automatic_rollback_rename_gaps(
        self,
    ) -> None:
        for crash_phase in (
            "after_failure_isolate_rename",
            "after_failure_restore_rename",
        ):
            with self.subTest(crash_phase=crash_phase):
                install = self.root / crash_phase
                install.mkdir()
                (install / "app.exe").write_bytes(b"old executable")
                (install / "VERSION").write_text(
                    "1.0.0\n",
                    encoding="utf-8",
                )
                validator_calls = 0

                def validator(
                    _root: Path,
                    _release: HSRTrustedRelease,
                ) -> None:
                    nonlocal validator_calls
                    validator_calls += 1
                    if validator_calls == 2:
                        raise HSRManagedUpdateError(
                            "VALIDATION_FAILED",
                            "reject installed candidate",
                        )

                transaction: dict[str, str] = {}

                def crash(phase: str) -> None:
                    if phase == crash_phase:
                        journal = next(
                            _workspace_for(install).glob(
                                "transactions/*/journal.json"
                            )
                        )
                        transaction["id"] = journal.parent.name
                        raise HSRManagedUpdateCrash()

                with self.assertRaises(HSRManagedUpdateCrash):
                    self._updater(
                        validator=validator,
                        phase_hook=crash,
                    ).execute(
                        install_root=install,
                        layout=self.layout,
                        release=self.release,
                        artifact=self.artifact,
                        current_version="1.0.0",
                    )
                recovered = self._updater().recover(
                    install_root=install,
                    layout=self.layout,
                    transaction_id=transaction["id"],
                    release=self.release,
                )
                self.assertEqual(recovered.state, "rolled_back")
                self.assertEqual(
                    (install / "app.exe").read_bytes(),
                    b"old executable",
                )

    def test_update_recovery_handles_current_pointer_publish_gap(self) -> None:
        transaction: dict[str, str] = {}

        def crash(phase: str) -> None:
            if phase == "after_current_publish":
                journal = next(
                    _workspace_for(self.install).glob(
                        "transactions/*/journal.json"
                    )
                )
                transaction["id"] = journal.parent.name
                raise HSRManagedUpdateCrash()

        with self.assertRaises(HSRManagedUpdateCrash):
            self._updater(phase_hook=crash).execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )
        recovered = self._updater().recover(
            install_root=self.install,
            layout=self.layout,
            transaction_id=transaction["id"],
            release=self.release,
        )
        self.assertEqual(recovered.state, "committed")

    def test_ordinary_error_after_current_publish_keeps_committed_install(
        self,
    ) -> None:
        def fail_after_commit_point(phase: str) -> None:
            if phase == "after_current_publish":
                raise RuntimeError("post-CURRENT journal failure")

        result = self._updater(phase_hook=fail_after_commit_point).execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )

        self.assertEqual(result.state, "committed")
        self.assertTrue(result.success)
        self.assertEqual((self.install / "app.exe").read_bytes(), b"new executable")
        pointer = _current_for(self.install)
        self.assertEqual(pointer["active_transaction"], result.transaction_id)

        recovered = self._updater().recover(
            install_root=self.install,
            layout=self.layout,
            transaction_id=result.transaction_id,
            release=self.release,
        )
        self.assertEqual(recovered.state, "committed")

    def test_cache_publish_rename_gap_is_recoverable_without_switch(self) -> None:
        transaction: dict[str, str] = {}

        def crash(phase: str) -> None:
            if phase == "after_cache_publish_rename":
                journal = next(
                    _workspace_for(self.install).glob(
                        "transactions/*/journal.json"
                    )
                )
                transaction["id"] = journal.parent.name
                raise HSRManagedUpdateCrash()

        with self.assertRaises(HSRManagedUpdateCrash):
            self._updater(phase_hook=crash).execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )
        recovered = self._updater().recover(
            install_root=self.install,
            layout=self.layout,
            transaction_id=transaction["id"],
            release=self.release,
        )
        self.assertEqual(recovered.state, "recovered_aborted")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")
        self.assertTrue(
            (self.cache / f"{self.artifact.sha256}.zip").is_file()
        )

    def test_missing_current_after_commit_fails_closed(self) -> None:
        committed = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )
        current = _workspace_for(self.install) / "CURRENT.json"
        current.replace(self.root / "detached-CURRENT.json")

        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="2.0.0",
            )
        self.assertEqual(raised.exception.code, "CURRENT_MISSING")
        self.assertTrue(
            Path(committed.journal_path).is_file(),
        )

    def test_lexical_install_and_workspace_reparse_points_are_rejected(
        self,
    ) -> None:
        with self.assertRaises(HSRManagedUpdateError) as unsafe_name:
            self._updater().execute(
                install_root=self.root / "unsafe.",
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version=None,
            )
        self.assertEqual(unsafe_name.exception.code, "UNSAFE_INSTALL_ROOT")

        original = managed_update_module._is_reparse_point
        install_parent = self.install.parent

        def parent_reparse(path: Path) -> bool:
            return Path(path) == install_parent or original(path)

        with patch.object(
            managed_update_module,
            "_is_reparse_point",
            side_effect=parent_reparse,
        ):
            with self.assertRaises(HSRManagedUpdateError) as install_error:
                self._updater().execute(
                    install_root=self.install,
                    layout=self.layout,
                    release=self.release,
                    artifact=self.artifact,
                    current_version="1.0.0",
                )
        self.assertEqual(install_error.exception.code, "UNSAFE_INSTALL_ROOT")

        workspace = _workspace_for(self.install)
        workspace.mkdir()

        def workspace_reparse(path: Path) -> bool:
            return Path(path) == workspace or original(path)

        with patch.object(
            managed_update_module,
            "_is_reparse_point",
            side_effect=workspace_reparse,
        ):
            with self.assertRaises(HSRManagedUpdateError) as workspace_error:
                self._updater().execute(
                    install_root=self.install,
                    layout=self.layout,
                    release=self.release,
                    artifact=self.artifact,
                    current_version="1.0.0",
                )
        self.assertEqual(workspace_error.exception.code, "UNSAFE_WORKSPACE")


    def test_layout_rejects_required_preserved_overlap(self) -> None:
        overlaps = (
            ("app.exe", "app.exe"),
            ("config/app.exe", "config"),
            ("config", "config/user/settings.json"),
            ("Config/App.exe", "config"),
        )
        for required, preserved in overlaps:
            with self.subTest(required=required, preserved=preserved):
                with self.assertRaisesRegex(ValueError, "不能重叠"):
                    HSRManagedUpdateLayout(
                        engine="SRA",
                        required_paths=(required,),
                        preserved_paths=(
                            HSRPreservationRule(preserved),
                        ),
                    )

    def test_missing_current_rejects_schema1_history(self) -> None:
        workspace = _workspace_for(self.install)
        transaction = workspace / "transactions" / ("1" * 32)
        transaction.mkdir(parents=True)
        (transaction / "journal.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "transaction_id": "1" * 32,
                    "phase": "failed",
                    "events": [],
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )
        self.assertEqual(
            raised.exception.code,
            "JOURNAL_MIGRATION_REQUIRED",
        )

    def test_missing_current_rejects_unknown_journal_schema(self) -> None:
        workspace = _workspace_for(self.install)
        transaction = workspace / "transactions" / ("2" * 32)
        transaction.mkdir(parents=True)
        (transaction / "journal.json").write_text(
            json.dumps(
                {
                    "schema_version": 999,
                    "transaction_id": "2" * 32,
                    "phase": "failed",
                    "events": [],
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )
        self.assertEqual(raised.exception.code, "JOURNAL_CORRUPTED")

    def test_missing_current_rejects_terminal_history_with_previous_pointer(
        self,
    ) -> None:
        workspace = _workspace_for(self.install)
        transaction = workspace / "transactions" / ("3" * 32)
        transaction.mkdir(parents=True)
        previous = {
            "schema_version": 1,
            "generation": 1,
            "state": "managed",
            "active_transaction": "a" * 32,
            "engine": "SRA",
            "release_id": 10,
            "version": "1.0.0",
            "install_root": str(self.install),
        }
        (transaction / "journal.json").write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "transaction_id": "3" * 32,
                    "install_root": str(self.install),
                    "phase": "failed",
                    "previous_current": previous,
                    "events": [],
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )
        self.assertEqual(raised.exception.code, "CURRENT_MISSING")

    def test_manual_rollback_recovery_rejects_tampered_pointer(self) -> None:
        committed = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )

        def crash(phase: str) -> None:
            if phase == "after_manual_current_move_rename":
                raise HSRManagedUpdateCrash()

        with self.assertRaises(HSRManagedUpdateCrash):
            self._updater(phase_hook=crash).rollback(
                install_root=self.install,
                layout=self.layout,
                transaction_id=committed.transaction_id,
                release=self.release,
            )
        journal_path = Path(committed.journal_path)
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
        journal["rollback_pointer"]["version"] = "tampered"
        journal_path.write_text(
            json.dumps(journal),
            encoding="utf-8",
        )

        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().recover(
                install_root=self.install,
                layout=self.layout,
                transaction_id=committed.transaction_id,
                release=self.release,
            )
        self.assertEqual(raised.exception.code, "JOURNAL_CORRUPTED")
        self.assertEqual(
            _current_for(self.install)["active_transaction"],
            committed.transaction_id,
        )

    def test_rollback_rejects_backup_reparse_point(self) -> None:
        committed = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )
        backup = Path(str(committed.backup_path))
        original = managed_update_module._is_reparse_point

        def backup_reparse(path: Path) -> bool:
            return Path(path) == backup or original(path)

        with patch.object(
            managed_update_module,
            "_is_reparse_point",
            side_effect=backup_reparse,
        ):
            with self.assertRaises(HSRManagedUpdateError) as raised:
                self._updater().rollback(
                    install_root=self.install,
                    layout=self.layout,
                    transaction_id=committed.transaction_id,
                    release=self.release,
                )
        self.assertEqual(raised.exception.code, "ROLLBACK_NOT_AVAILABLE")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"new executable")

    def test_rename_rejects_reparse_source(self) -> None:
        source = self.root / "rename-source"
        destination = self.root / "rename-destination"
        source.mkdir()
        original = managed_update_module._is_reparse_point

        def source_reparse(path: Path) -> bool:
            return Path(path) == source or original(path)

        with patch.object(
            managed_update_module,
            "_is_reparse_point",
            side_effect=source_reparse,
        ):
            with self.assertRaises(HSRManagedUpdateError) as raised:
                managed_update_module._rename(source, destination)
        self.assertEqual(
            raised.exception.code,
            "UNSAFE_TRANSACTION_SOURCE",
        )
        self.assertTrue(source.is_dir())
        self.assertFalse(destination.exists())

    def test_recovery_rejects_reparse_failed_candidate(self) -> None:
        validator_calls = 0
        transaction: dict[str, str] = {}

        def validator(
            _root: Path,
            _release: HSRTrustedRelease,
        ) -> None:
            nonlocal validator_calls
            validator_calls += 1
            if validator_calls == 2:
                raise HSRManagedUpdateError(
                    "VALIDATION_FAILED",
                    "reject installed candidate",
                )

        def crash(phase: str) -> None:
            if phase == "after_failure_isolate_rename":
                journal = next(
                    _workspace_for(self.install).glob(
                        "transactions/*/journal.json"
                    )
                )
                transaction["id"] = journal.parent.name
                raise HSRManagedUpdateCrash()

        with self.assertRaises(HSRManagedUpdateCrash):
            self._updater(
                validator=validator,
                phase_hook=crash,
            ).execute(
                install_root=self.install,
                layout=self.layout,
                release=self.release,
                artifact=self.artifact,
                current_version="1.0.0",
            )
        failed_candidate = (
            _workspace_for(self.install)
            / "transactions"
            / transaction["id"]
            / "failed-candidate"
        )
        original = managed_update_module._is_reparse_point

        def failed_reparse(path: Path) -> bool:
            return Path(path) == failed_candidate or original(path)

        with patch.object(
            managed_update_module,
            "_is_reparse_point",
            side_effect=failed_reparse,
        ):
            with self.assertRaises(HSRManagedUpdateError) as raised:
                self._updater().recover(
                    install_root=self.install,
                    layout=self.layout,
                    transaction_id=transaction["id"],
                    release=self.release,
                )
        self.assertEqual(
            raised.exception.code,
            "TREE_IDENTITY_UNAVAILABLE",
        )

    def test_rollback_rejects_replaced_active_tree_identity(self) -> None:
        committed = self._updater().execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )
        detached = self.root / "detached-active"
        self.install.replace(detached)
        self.install.mkdir()
        (self.install / "app.exe").write_bytes(b"new executable")
        (self.install / "VERSION").write_text("2.0.0\n", encoding="utf-8")

        with self.assertRaises(HSRManagedUpdateError) as raised:
            self._updater().rollback(
                install_root=self.install,
                layout=self.layout,
                transaction_id=committed.transaction_id,
                release=self.release,
            )
        self.assertEqual(
            raised.exception.code,
            "TRANSACTION_TREE_IDENTITY_MISMATCH",
        )

    def test_two_level_manual_rollback_preserves_generation_lineage(
        self,
    ) -> None:
        updater = self._updater()
        first = updater.execute(
            install_root=self.install,
            layout=self.layout,
            release=self.release,
            artifact=self.artifact,
            current_version="1.0.0",
        )
        _make_archive(
            self.release_archive,
            files={
                "app.exe": b"third executable",
                "VERSION": "3.0.0\n",
            },
        )
        third_release, third_artifact = _trusted_release(
            self.release_archive,
            version="3.0.0",
        )
        second = updater.execute(
            install_root=self.install,
            layout=self.layout,
            release=third_release,
            artifact=third_artifact,
            current_version="2.0.0",
        )

        second_rollback = updater.rollback(
            install_root=self.install,
            layout=self.layout,
            transaction_id=second.transaction_id,
            release=third_release,
        )
        self.assertEqual(second_rollback.state, "rolled_back")
        self.assertEqual(_current_for(self.install)["generation"], 3)
        self.assertEqual(
            _current_for(self.install)["active_transaction"],
            first.transaction_id,
        )
        recovered_first = updater.recover(
            install_root=self.install,
            layout=self.layout,
            transaction_id=first.transaction_id,
            release=self.release,
        )
        self.assertEqual(recovered_first.state, "committed")

        first_rollback = updater.rollback(
            install_root=self.install,
            layout=self.layout,
            transaction_id=first.transaction_id,
            release=self.release,
        )
        pointer = _current_for(self.install)
        self.assertEqual(first_rollback.state, "rolled_back")
        self.assertEqual(pointer["generation"], 4)
        self.assertEqual(pointer["state"], "unmanaged")
        self.assertEqual((self.install / "app.exe").read_bytes(), b"old executable")

    def test_os_transaction_lock_rejects_second_holder(self) -> None:
        workspace = _workspace_for(self.install)
        workspace.mkdir()
        lock_path = workspace / "active.lock"
        with managed_update_module._TransactionLock(
            lock_path,
            "a" * 32,
        ):
            with self.assertRaises(HSRManagedUpdateError) as raised:
                with managed_update_module._TransactionLock(
                    lock_path,
                    "b" * 32,
                ):
                    self.fail("second lock holder must not enter")
        self.assertEqual(raised.exception.code, "LOCK_HELD")


class SafeArchiveTests(unittest.TestCase):
    def test_rejects_traversal_and_windows_drive_paths(self) -> None:
        for unsafe in ("../escape.txt", "C:/escape.txt", "/absolute.txt"):
            with self.subTest(path=unsafe), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive = root / "unsafe.zip"
                _make_archive(
                    archive,
                    files={},
                    raw_entries=((unsafe, b"bad"),),
                )
                with self.assertRaises(HSRManagedUpdateError):
                    safe_extract_hsr_archive(archive, root / "out")
                self.assertFalse((root / "escape.txt").exists())

    def test_rejects_windows_case_collision_and_reserved_names(self) -> None:
        cases = (
            (("Config.yaml", b"a"), ("config.yaml", b"b")),
            (("AUX.txt", b"a"),),
            (("safe:name.txt", b"a"),),
        )
        for entries in cases:
            with (
                self.subTest(entries=entries),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                archive = root / "unsafe.zip"
                _make_archive(
                    archive,
                    files={},
                    raw_entries=tuple(entries),
                )
                with self.assertRaises(HSRManagedUpdateError):
                    safe_extract_hsr_archive(archive, root / "out")

    def test_rejects_symbolic_link_entries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "symlink.zip"
            link = zipfile.ZipInfo("link")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            _make_archive(
                archive,
                files={},
                raw_entries=((link, b"target"),),
            )
            with self.assertRaisesRegex(HSRManagedUpdateError, "符号链接"):
                safe_extract_hsr_archive(archive, root / "out")


class AdapterManagedLayoutTests(unittest.TestCase):
    def test_sra_layout_replaces_script_without_copying_appdata(self) -> None:
        self.assertEqual(SRA_MANAGED_LAYOUT.engine, "SRA")
        self.assertIn("SRA-cli.exe", SRA_MANAGED_LAYOUT.required_paths)
        self.assertEqual(SRA_MANAGED_LAYOUT.preserved_paths, ())

    def test_m7a_layout_keeps_antitamper_pair_managed(self) -> None:
        self.assertEqual(M7A_MANAGED_LAYOUT.engine, "M7A")
        self.assertIn(
            "assets/app/images/sponsor.jpg",
            M7A_MANAGED_LAYOUT.required_paths,
        )
        self.assertIn(
            "module/config/__init__.py",
            M7A_MANAGED_LAYOUT.required_paths,
        )
        preserved = {rule.path for rule in M7A_MANAGED_LAYOUT.preserved_paths}
        self.assertNotIn("assets/app/images/sponsor.jpg", preserved)
        self.assertNotIn("tasks", preserved)
        self.assertEqual(
            preserved,
            {
                "config.yaml",
                "config",
                "warp.json",
                "logs",
                "screenshots",
                "settings",
                "smtp_temp.bin",
            },
        )

    def test_m7a_transaction_preserves_user_data_but_replaces_tasks(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(
            prefix="automas-hsr-m7a-preservation-"
        ) as directory:
            root = Path(directory)
            install = root / "m7a"
            cache = root / "cache"
            archive = root / "m7a.zip"
            install.mkdir()
            old_files = {
                "March7th Assistant.exe": b"old executable",
                "assets/config/version.txt": "2026.1\n",
                "assets/app/images/sponsor.jpg": b"old sponsor",
                "module/config/__init__.py": b"old checker",
                "config.yaml": "old config\n",
                "config/account.json": '{"uid":"old"}\n',
                "warp.json": '{"warp":"old"}\n',
                "logs/run.log": "old log\n",
                "screenshots/result.png": b"old screenshot",
                "settings/preferences.json": '{"theme":"old"}\n',
                "smtp_temp.bin": b"old smtp",
                "tasks/owned.yaml": "old source task\n",
            }
            for relative, content in old_files.items():
                destination = install / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    destination.write_bytes(content)
                else:
                    destination.write_text(content, encoding="utf-8")

            _make_archive(
                archive,
                files={
                    "March7th Assistant.exe": b"new executable",
                    "assets/config/version.txt": "2026.2\n",
                    "assets/app/images/sponsor.jpg": b"new sponsor",
                    "module/config/__init__.py": b"new checker",
                    "tasks/owned.yaml": "new source task\n",
                },
            )
            release, artifact = _trusted_release(
                archive,
                version="2026.2",
                engine="M7A",
            )

            updater = HSRManagedUpdater(
                cache_root=cache,
                download=lambda _artifact, destination: shutil.copy2(
                    archive,
                    destination,
                ),
                process_guard=lambda _root: False,
            )
            result = updater.execute(
                install_root=install,
                layout=M7A_MANAGED_LAYOUT,
                release=release,
                artifact=artifact,
                current_version="2026.1",
            )

            self.assertTrue(result.success)
            for relative in (
                "config.yaml",
                "config/account.json",
                "warp.json",
                "logs/run.log",
                "screenshots/result.png",
                "settings/preferences.json",
                "smtp_temp.bin",
            ):
                expected = old_files[relative]
                actual = install / relative
                if isinstance(expected, bytes):
                    self.assertEqual(actual.read_bytes(), expected)
                else:
                    self.assertEqual(
                        actual.read_text(encoding="utf-8"),
                        expected,
                    )
            self.assertEqual(
                (install / "tasks/owned.yaml").read_text(encoding="utf-8"),
                "new source task\n",
            )


if __name__ == "__main__":
    unittest.main()
