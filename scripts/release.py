from __future__ import annotations

import argparse
import os
import subprocess
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_CONFIG = {
    "automas-hsr": (
        "packages/automas_hsr",
        "pypi-hsr",
    ),
    "automas-script-hsr": (
        "packages/automas_script_hsr",
        "pypi-script-hsr",
    ),
    "automas-hsr-adapter-sra": (
        "packages/automas_hsr_adapter_sra",
        "pypi-adapter-sra",
    ),
    "automas-hsr-adapter-m7a": (
        "packages/automas_hsr_adapter_m7a",
        "pypi-adapter-m7a",
    ),
}

RELEASE_ORDER = (
    "automas-script-hsr",
    "automas-hsr-adapter-sra",
    "automas-hsr-adapter-m7a",
    "automas-hsr",
)

PACKAGE_OUTPUT_KEYS = {
    "automas-script-hsr": "script",
    "automas-hsr-adapter-sra": "sra",
    "automas-hsr-adapter-m7a": "m7a",
    "automas-hsr": "meta",
}


@dataclass(frozen=True, slots=True)
class ReleaseTarget:
    package: str
    package_dir: str
    environment: str
    version: str

    @property
    def artifact_name(self) -> str:
        return f"release-{self.package}-{self.version}"


def project_version(package_dir: str) -> str:
    pyproject = ROOT / package_dir / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def project_version_at(package_dir: str, revision: str) -> str | None:
    """Read a package version from a Git revision.

    A missing package path is treated as a newly added distribution. Invalid
    revisions fail closed so an incomplete checkout cannot accidentally publish.
    """

    revision = revision.strip()
    if not revision or set(revision) == {"0"}:
        return None

    revision_check = subprocess.run(
        ["git", "cat-file", "-e", f"{revision}^{{commit}}"],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    if revision_check.returncode != 0:
        raise ValueError(f"cannot resolve previous release revision: {revision}")

    pyproject = f"{package_dir}/pyproject.toml"
    file_check = subprocess.run(
        ["git", "cat-file", "-e", f"{revision}:{pyproject}"],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    if file_check.returncode != 0:
        return None

    content = subprocess.run(
        ["git", "show", f"{revision}:{pyproject}"],
        cwd=ROOT,
        capture_output=True,
        check=True,
        text=True,
        encoding="utf-8",
    ).stdout
    data = tomllib.loads(content)
    return str(data["project"]["version"])


def _tag_target(ref: str) -> tuple[str, str]:
    prefix = "refs/tags/"
    if not ref.startswith(prefix):
        raise ValueError("tag release must run from refs/tags/<package>-v<version>")
    tag = ref.removeprefix(prefix)
    for package in PACKAGE_CONFIG:
        package_prefix = f"{package}-v"
        if tag.startswith(package_prefix):
            version = tag.removeprefix(package_prefix)
            if not version:
                break
            return package, version
    raise ValueError(f"unsupported release tag: {tag}")


def resolve_release(
    *,
    event_name: str,
    ref: str,
    manual_package: str = "",
    manual_version: str = "",
) -> ReleaseTarget:
    if event_name == "workflow_dispatch":
        if ref != "refs/heads/main":
            raise ValueError("manual first release must run from the main branch")
        package = manual_package.strip()
        version = manual_version.strip()
        if package not in PACKAGE_CONFIG:
            raise ValueError(f"unsupported package: {package}")
        if not version:
            raise ValueError("manual release version is required")
    elif event_name == "push":
        package, version = _tag_target(ref)
    else:
        raise ValueError(f"unsupported release event: {event_name}")

    package_dir, environment = PACKAGE_CONFIG[package]
    configured_version = project_version(package_dir)
    if version != configured_version:
        raise ValueError(
            f"release version {version!r} does not match {package} "
            f"project version {configured_version!r}"
        )
    return ReleaseTarget(
        package=package,
        package_dir=package_dir,
        environment=environment,
        version=version,
    )


def resolve_changed_releases(
    previous_versions: Mapping[str, str | None],
) -> tuple[ReleaseTarget, ...]:
    """Resolve changed package versions in dependency-safe publication order."""

    targets: list[ReleaseTarget] = []
    for package in RELEASE_ORDER:
        package_dir, environment = PACKAGE_CONFIG[package]
        version = project_version(package_dir)
        if previous_versions.get(package) == version:
            continue
        targets.append(
            ReleaseTarget(
                package=package,
                package_dir=package_dir,
                environment=environment,
                version=version,
            )
        )
    return tuple(targets)


def resolve_release_plan(
    *,
    event_name: str,
    ref: str,
    manual_package: str = "",
    manual_version: str = "",
    before_sha: str = "",
) -> tuple[ReleaseTarget, ...]:
    if event_name == "workflow_dispatch" or ref.startswith("refs/tags/"):
        return (
            resolve_release(
                event_name=event_name,
                ref=ref,
                manual_package=manual_package,
                manual_version=manual_version,
            ),
        )

    if event_name != "push" or ref != "refs/heads/main":
        raise ValueError(f"unsupported automatic release ref: {event_name} {ref}")
    if not before_sha.strip():
        raise ValueError("automatic main release requires the previous commit SHA")

    previous_versions = {
        package: project_version_at(package_dir, before_sha)
        for package, (package_dir, _) in PACKAGE_CONFIG.items()
    }
    return resolve_changed_releases(previous_versions)


def _write_github_outputs(
    targets: tuple[ReleaseTarget, ...], output_path: Path
) -> None:
    selected = {target.package: target for target in targets}
    values: dict[str, str] = {
        "has_targets": str(bool(targets)).lower(),
        "packages": ",".join(target.package for target in targets),
    }
    for package in RELEASE_ORDER:
        key = PACKAGE_OUTPUT_KEYS[package]
        target = selected.get(package)
        values[f"{key}_selected"] = str(target is not None).lower()
        values[f"{key}_version"] = target.version if target else ""
        values[f"{key}_artifact"] = target.artifact_name if target else ""

    with output_path.open("a", encoding="utf-8") as output:
        for key, value in values.items():
            output.write(f"{key}={value}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Resolve and validate a release target")
    parser.add_argument("--event-name", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--package", default="")
    parser.add_argument("--version", default="")
    parser.add_argument("--before-sha", default="")
    args = parser.parse_args()

    targets = resolve_release_plan(
        event_name=args.event_name,
        ref=args.ref,
        manual_package=args.package,
        manual_version=args.version,
        before_sha=args.before_sha,
    )
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        _write_github_outputs(targets, Path(github_output))
    else:
        if not targets:
            print("no package version changes detected")
        for target in targets:
            print(
                f"{target.package} {target.version} "
                f"({target.package_dir}, {target.environment})"
            )


if __name__ == "__main__":
    main()
