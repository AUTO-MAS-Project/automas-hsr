from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from automas_hsr_adapter_m7a.installation import (
    M7A_EXECUTABLE,
    M7A_TRUSTED_RELEASE,
    M7A_VERSION_PATH,
    M7AUpdateProvider,
)
from automas_hsr_adapter_sra.catalog import SRATaskCatalog
from automas_hsr_adapter_sra.installation import (
    SRA_EXECUTABLE,
    SRA_TRUSTED_RELEASE,
    SRAUpdateProvider,
)
from automas_script_hsr import (
    HSRRegistryService,
    HSRTrustedArtifact,
    HSRTrustedRelease,
    HSRUpdateDescriptor,
)


class _FakeSRAController:
    descriptor = SRATaskCatalog.descriptor

    def probe(self, script_config: object) -> tuple[bool, str]:
        _ = script_config
        return True, ""

    def lock_paths(self, script_config: object) -> tuple[str, ...]:
        _ = script_config
        return ()

    async def open_session(self, **kwargs: object) -> object:
        _ = kwargs
        return object()


class UpdatePolicyTests(unittest.TestCase):
    def test_managed_mode_fails_closed_without_trusted_asset_metadata(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            "可信资产元数据",
        ):
            HSRUpdateDescriptor(
                engine="SRA",
                repository_url="https://example.invalid/repository",
                managed_enabled=True,
                trusted_asset_metadata=False,
            )

    def test_real_adapters_pin_digest_but_keep_managed_fail_closed(self) -> None:
        for provider in (SRAUpdateProvider(), M7AUpdateProvider()):
            with self.subTest(engine=provider.descriptor.engine):
                descriptor = provider.descriptor
                self.assertEqual(descriptor.default_mode, "external")
                self.assertFalse(descriptor.release_check_enabled)
                self.assertFalse(descriptor.managed_enabled)
                self.assertTrue(descriptor.trusted_asset_metadata)
                self.assertTrue(descriptor.trusted_releases)
                self.assertTrue(descriptor.managed_block_reason)

    def test_pinned_release_assets_match_observed_github_digest(self) -> None:
        expected = {
            "SRA": (
                SRA_TRUSTED_RELEASE,
                483523868,
                174872014,
                "4ee5a9c407e418c0c5fc5b0b6fbba80"
                "c7c0c28ea0e0051ea31e7eddd85e4dd86",
            ),
            "M7A": (
                M7A_TRUSTED_RELEASE,
                441830058,
                747724694,
                "6bb1f9a599f94603cddfbc01e0cdd7d4"
                "705ba19516027c950bf8067627fcabd9",
            ),
        }
        for engine, (
            release,
            asset_id,
            size,
            sha256,
        ) in expected.items():
            with self.subTest(engine=engine):
                self.assertEqual(release.engine, engine)
                self.assertFalse(release.upstream_immutable)
                self.assertEqual(len(release.artifacts), 1)
                artifact = release.artifacts[0]
                self.assertEqual(artifact.asset_id, asset_id)
                self.assertEqual(artifact.size, size)
                self.assertEqual(artifact.sha256, sha256)

    def test_invalid_pinned_digest_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            HSRTrustedArtifact(
                asset_id=1,
                name="package.zip",
                download_url="https://example.invalid/package.zip",
                size=1,
                sha256="not-a-digest",
            )

    def test_descriptor_rejects_release_for_other_engine(self) -> None:
        artifact = HSRTrustedArtifact(
            asset_id=1,
            name="package.zip",
            download_url="https://example.invalid/package.zip",
            size=1,
            sha256="a" * 64,
        )
        release = HSRTrustedRelease(
            engine="M7A",
            release_id=1,
            tag="v1",
            version="1",
            channel="stable",
            published_at="2026-01-01T00:00:00Z",
            upstream_immutable=False,
            artifacts=(artifact,),
        )
        with self.assertRaisesRegex(ValueError, "引擎不一致"):
            HSRUpdateDescriptor(
                engine="SRA",
                repository_url="https://example.invalid/repository",
                trusted_asset_metadata=True,
                trusted_releases=(release,),
                managed_block_reason="test",
            )


class SRAInstallationTests(unittest.TestCase):
    def test_missing_configuration_is_not_installed(self) -> None:
        snapshot = SRAUpdateProvider().inspect({"SRA": {"Path": ""}})

        self.assertFalse(snapshot.installed)
        self.assertFalse(snapshot.ready)
        self.assertEqual(snapshot.root_path, "")
        self.assertIsNone(snapshot.version)

    def test_null_path_is_treated_as_missing_configuration(self) -> None:
        snapshot = SRAUpdateProvider().inspect({"SRA": {"Path": None}})

        self.assertFalse(snapshot.installed)
        self.assertFalse(snapshot.ready)
        self.assertEqual(snapshot.root_path, "")
        self.assertEqual(snapshot.executable_path, "")

    def test_pe_version_is_reported_separately_from_adapter_version(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / SRA_EXECUTABLE
            executable.write_bytes(b"not-a-real-pe")

            with patch(
                "automas_hsr_adapter_sra.installation._read_windows_file_version",
                return_value="2.17.0.0",
            ):
                snapshot = SRAUpdateProvider().inspect(
                    {"SRA": {"Path": str(root)}}
                )

        self.assertTrue(snapshot.installed)
        self.assertTrue(snapshot.ready)
        self.assertEqual(snapshot.version, "2.17.0.0")
        self.assertEqual(snapshot.version_source, "pe.fixed_file_info")
        self.assertEqual(snapshot.executable_path, str(executable))


class M7AInstallationTests(unittest.TestCase):
    def test_null_path_is_treated_as_missing_configuration(self) -> None:
        snapshot = M7AUpdateProvider().inspect({"M7A": {"Path": None}})

        self.assertFalse(snapshot.installed)
        self.assertFalse(snapshot.ready)
        self.assertEqual(snapshot.root_path, "")
        self.assertEqual(snapshot.executable_path, "")

    def test_version_uses_assets_config_version_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / M7A_EXECUTABLE
            version_path = root / M7A_VERSION_PATH
            executable.write_bytes(b"placeholder")
            version_path.parent.mkdir(parents=True)
            version_path.write_text("v2026.6.8\n", encoding="utf-8")

            snapshot = M7AUpdateProvider().inspect(
                {"M7A": {"Path": str(root)}}
            )

        self.assertTrue(snapshot.installed)
        self.assertTrue(snapshot.ready)
        self.assertEqual(snapshot.version, "v2026.6.8")
        self.assertEqual(
            snapshot.version_source,
            "assets/config/version.txt",
        )

    def test_missing_version_does_not_make_executable_unusable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / M7A_EXECUTABLE).write_bytes(b"placeholder")

            snapshot = M7AUpdateProvider().inspect(
                {"M7A": {"Path": str(root)}}
            )

        self.assertTrue(snapshot.installed)
        self.assertTrue(snapshot.ready)
        self.assertIsNone(snapshot.version)
        self.assertIn("无法读取版本文件", snapshot.message)


class RegistryUpdateSnapshotTests(unittest.TestCase):
    def test_registry_exposes_policy_and_read_only_installation_snapshot(
        self,
    ) -> None:
        registry = HSRRegistryService()
        provider = SRAUpdateProvider()
        registry.register_group(
            owner="test:sra",
            task_catalog=SRATaskCatalog(),
            controller=_FakeSRAController(),
            update_provider=provider,
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / SRA_EXECUTABLE).write_bytes(b"not-a-real-pe")
            with patch(
                "automas_hsr_adapter_sra.installation._read_windows_file_version",
                return_value="2.17.0.0",
            ):
                snapshot = registry.snapshot(
                    script_config={"SRA": {"Path": str(root)}}
                )

        adapter = snapshot.adapters[0]
        self.assertEqual(adapter["engine"], "SRA")
        self.assertEqual(
            adapter["update"]["policy"]["default_mode"],
            "external",
        )
        self.assertFalse(
            adapter["update"]["policy"]["managed_enabled"],
        )
        trusted_release = adapter["update"]["policy"]["trusted_releases"][0]
        self.assertEqual(trusted_release["tag"], "v2.18.3")
        self.assertEqual(
            trusted_release["artifacts"][0]["asset_id"],
            483523868,
        )
        self.assertEqual(
            adapter["update"]["installation"]["version"],
            "2.17.0.0",
        )


if __name__ == "__main__":
    unittest.main()
