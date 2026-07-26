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


class RuntimeSourceContractTests(unittest.TestCase):
    def test_runtime_does_not_import_legacy_config_graph(self) -> None:
        sources = [PACKAGE_ROOT / "plugin.py", *(PACKAGE_ROOT / "runtime").glob("*.py")]
        forbidden = (
            "app.models.ConfigBase",
            "app.models.config",
            "app.models.plugin_script_config",
            "MultipleConfig",
            "PluginScriptConfig",
            "Config.ScriptConfig.save",
            "_config_item_index",
        )

        for source in sources:
            text = source.read_text(encoding="utf-8")
            for marker in forbidden:
                with self.subTest(source=source.name, marker=marker):
                    self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
