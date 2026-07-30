from __future__ import annotations

import uuid
import unittest
from collections.abc import Mapping
from pathlib import Path

from automas_script_hsr.runtime.config_access import (
    StructuredConfigMapping,
    load_structured_collection,
    resolve_script_storage,
)


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = (
    ROOT
    / "packages"
    / "automas_script_hsr"
    / "src"
    / "automas_script_hsr"
)


class _StorageRecord:
    def __init__(self, type_key: str) -> None:
        self.type_key = type_key

    def get(self, group: str, field: str):
        if (group, field) == ("Meta", "PluginTypeKey"):
            return self.type_key
        raise AttributeError(f"{group}.{field}")


class _NativeConfig:
    def __init__(self, uid: uuid.UUID, storage: object, type_key: str) -> None:
        self.ScriptConfig = {uid: storage}
        self.type_key = type_key
        self.calls: list[uuid.UUID] = []

    def get_script_type_key(self, script_id: uuid.UUID) -> str:
        self.calls.append(script_id)
        return self.type_key


class _StructuralConfig:
    def __init__(self, uid: uuid.UUID, storage: object) -> None:
        self.ScriptConfig = {uid: storage}


class AuthoritativeScriptStorageTests(unittest.TestCase):
    def test_native_type_resolver_accepts_structural_plugin_record(self) -> None:
        uid = uuid.uuid4()
        storage = object()
        config = _NativeConfig(uid, storage, "HSR")

        resolved = resolve_script_storage(config, uid, expected_type_key="HSR")

        self.assertIs(resolved, storage)
        self.assertEqual(config.calls, [uid])

    def test_structural_fallback_does_not_require_plugin_script_class(self) -> None:
        uid = uuid.uuid4()
        storage = _StorageRecord("HSR")
        config = _StructuralConfig(uid, storage)

        self.assertIs(
            resolve_script_storage(config, str(uid), expected_type_key="HSR"),
            storage,
        )

    def test_wrong_provider_type_is_rejected(self) -> None:
        uid = uuid.uuid4()
        config = _NativeConfig(uid, object(), "GENERAL")

        with self.assertRaisesRegex(ValueError, "HSR"):
            resolve_script_storage(config, uid, expected_type_key="HSR")


class StructuredWebhookTests(unittest.TestCase):
    def test_wire_collection_becomes_ordered_mapping_views(self) -> None:
        first = str(uuid.uuid4())
        second = str(uuid.uuid4())
        collection = load_structured_collection(
            {
                "instances": [
                    {"uid": second, "type": "Webhook"},
                    {"uid": first, "type": "Webhook"},
                ],
                first: {
                    "Info": {"Name": "first", "Enabled": True},
                    "Data": {"Url": "https://first.invalid"},
                },
                second: {
                    "Info": {"Name": "second", "Enabled": False},
                    "Data": {"Url": "https://second.invalid"},
                },
            }
        )

        self.assertEqual([item.get("Info", "Name") for item in collection], ["second", "first"])
        self.assertTrue(all(isinstance(item, Mapping) for item in collection))
        self.assertIsInstance(collection[0], StructuredConfigMapping)


def _iter_workspace_sources() -> list[Path]:
    """遍历 packages/*/src 下的全部一手源码（排除构建产物 build/）。"""

    sources: list[Path] = []
    for package_dir in sorted((ROOT / "packages").iterdir()):
        src_root = package_dir / "src"
        if not src_root.is_dir():
            continue
        for path in sorted(src_root.rglob("*.py")):
            if "build" in path.parts or "__pycache__" in path.parts:
                continue
            sources.append(path)
    return sources


FORBIDDEN_LEGACY_MARKERS = (
    "app.models.ConfigBase",
    "app.models.config",
    "app.models.plugin_script_config",
    "MultipleConfig",
    "PluginScriptConfig",
    "Config.ScriptConfig.save",
    "_config_item_index",
)


class RuntimeSourceContractTests(unittest.TestCase):
    def test_runtime_does_not_import_legacy_config_graph(self) -> None:
        sources = [PACKAGE_ROOT / "plugin.py", *(PACKAGE_ROOT / "runtime").glob("*.py")]

        for source in sources:
            text = source.read_text(encoding="utf-8")
            for marker in FORBIDDEN_LEGACY_MARKERS:
                with self.subTest(source=source.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_all_workspace_packages_avoid_legacy_config_graph(self) -> None:
        """契约守卫必须覆盖两个 adapter 包。

        SRA/M7A adapter 是唯一直接 import app.utils 的地方，之前守卫只扫
        automas_script_hsr，导致 sra/runner.py 里的 _config_item_index 逃逸。
        """

        sources = _iter_workspace_sources()
        self.assertTrue(sources, "未扫描到任何 packages/*/src 源码")
        scanned_packages = {
            path.relative_to(ROOT / "packages").parts[0] for path in sources
        }
        self.assertIn("automas_hsr_adapter_sra", scanned_packages)
        self.assertIn("automas_hsr_adapter_m7a", scanned_packages)

        for source in sources:
            text = source.read_text(encoding="utf-8")
            for marker in FORBIDDEN_LEGACY_MARKERS:
                with self.subTest(
                    source=str(source.relative_to(ROOT)), marker=marker
                ):
                    self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
