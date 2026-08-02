from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.release import (
    PACKAGE_CONFIG,
    RELEASE_ORDER,
    _write_github_outputs,
    project_version,
    resolve_changed_releases,
    resolve_release,
)


class ReleaseTargetTests(unittest.TestCase):
    def _version(self, package: str) -> str:
        package_dir, _ = PACKAGE_CONFIG[package]
        return project_version(package_dir)

    def test_manual_first_release_must_run_from_main(self) -> None:
        with self.assertRaisesRegex(ValueError, "main branch"):
            resolve_release(
                event_name="workflow_dispatch",
                ref="refs/heads/feature/test",
                manual_package="automas-script-hsr",
                manual_version="0.1.0",
            )

    def test_manual_release_version_must_match_project(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not match"):
            resolve_release(
                event_name="workflow_dispatch",
                ref="refs/heads/main",
                manual_package="automas-script-hsr",
                manual_version="999.0.0",
            )

    def test_supported_tags_resolve_to_their_package(self) -> None:
        for package in PACKAGE_CONFIG:
            with self.subTest(package=package):
                version = self._version(package)
                target = resolve_release(
                    event_name="push",
                    ref=f"refs/tags/{package}-v{version}",
                )
                self.assertEqual(target.package, package)
                self.assertEqual(target.version, version)

    def test_unknown_tag_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported release tag"):
            resolve_release(
                event_name="push",
                ref="refs/tags/v0.1.0",
            )

    def test_unchanged_versions_do_not_publish(self) -> None:
        previous = {package: self._version(package) for package in PACKAGE_CONFIG}
        self.assertEqual(resolve_changed_releases(previous), ())

    def test_changed_versions_follow_dependency_order(self) -> None:
        previous = {package: "previous-version" for package in PACKAGE_CONFIG}
        targets = resolve_changed_releases(previous)
        self.assertEqual(tuple(target.package for target in targets), RELEASE_ORDER)

    def test_only_changed_distribution_is_selected(self) -> None:
        previous = {package: self._version(package) for package in PACKAGE_CONFIG}
        previous["automas-hsr-adapter-sra"] = "previous-version"
        targets = resolve_changed_releases(previous)
        self.assertEqual(
            tuple(target.package for target in targets),
            ("automas-hsr-adapter-sra",),
        )

    def test_github_outputs_mark_only_selected_packages(self) -> None:
        previous = {package: self._version(package) for package in PACKAGE_CONFIG}
        previous["automas-hsr-adapter-m7a"] = "previous-version"
        targets = resolve_changed_releases(previous)

        with TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "github-output.txt"
            _write_github_outputs(targets, output_path)
            values = dict(
                line.split("=", 1)
                for line in output_path.read_text(encoding="utf-8").splitlines()
            )

        self.assertEqual(values["has_targets"], "true")
        self.assertEqual(values["m7a_selected"], "true")
        self.assertEqual(values["script_selected"], "false")
        self.assertEqual(values["sra_selected"], "false")
        self.assertEqual(values["meta_selected"], "false")
        self.assertIn("automas-hsr-adapter-m7a", values["m7a_artifact"])
