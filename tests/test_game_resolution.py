from __future__ import annotations

import json
import unittest
from dataclasses import dataclass

from automas_script_hsr.runtime import game_resolution
from automas_script_hsr.runtime.game_resolution import HSRGameResolutionOverride


@dataclass
class _Key:
    path: str

    def __enter__(self) -> "_Key":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class _Registry:
    HKEY_CURRENT_USER = object()
    KEY_QUERY_VALUE = 1
    KEY_SET_VALUE = 2
    REG_DWORD = 4
    REG_BINARY = 3

    def __init__(self) -> None:
        self.keys: dict[str, dict[str, tuple[object, int]]] = {}
        self.fail_delete = False

    def OpenKey(
        self,
        _root: object,
        path: str,
        _reserved: int = 0,
        _access: int = 0,
    ) -> _Key:
        if path not in self.keys:
            raise FileNotFoundError(path)
        return _Key(path)

    def QueryValueEx(self, key: _Key, name: str) -> tuple[object, int]:
        try:
            return self.keys[key.path][name]
        except KeyError as exc:
            raise FileNotFoundError(name) from exc

    def SetValueEx(
        self,
        key: _Key,
        name: str,
        _reserved: int,
        value_type: int,
        value: object,
    ) -> None:
        self.keys[key.path][name] = (value, value_type)

    def DeleteValue(self, key: _Key, name: str) -> None:
        if self.fail_delete:
            raise PermissionError(name)
        try:
            del self.keys[key.path][name]
        except KeyError as exc:
            raise FileNotFoundError(name) from exc


class GameResolutionOverrideTests(unittest.TestCase):
    def setUp(self) -> None:
        game_resolution._ACTIVE_OWNER = None
        self.registry = _Registry()
        self.path = game_resolution.HSR_REGISTRY_PATHS[0]
        original_payload = (
            json.dumps(
                {
                    "width": 2560,
                    "height": 1600,
                    "isFullScreen": True,
                    "custom": "keep",
                },
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\x00"
        )
        self.original_payload = original_payload
        self.registry.keys[self.path] = {
            game_resolution._WIDTH_VALUE: (2560, self.registry.REG_DWORD),
            game_resolution._HEIGHT_VALUE: (1600, self.registry.REG_DWORD),
            game_resolution._PC_RESOLUTION_VALUE: (
                original_payload,
                self.registry.REG_BINARY,
            ),
        }

    def test_apply_then_restore_preserves_exact_original_values(self) -> None:
        override = HSRGameResolutionOverride(self.registry)

        self.assertTrue(override.apply())
        values = self.registry.keys[self.path]
        self.assertEqual(values[game_resolution._WIDTH_VALUE][0], 1920)
        self.assertEqual(values[game_resolution._HEIGHT_VALUE][0], 1080)
        self.assertEqual(values[game_resolution._USE_NATIVE_VALUE][0], 0)
        payload = json.loads(
            values[game_resolution._PC_RESOLUTION_VALUE][0]
            .rstrip(b"\x00")
            .decode("utf-8")
        )
        self.assertEqual(payload["width"], 1920)
        self.assertEqual(payload["height"], 1080)
        self.assertFalse(payload["isFullScreen"])
        self.assertEqual(payload["custom"], "keep")

        self.assertTrue(override.restore())
        restored = self.registry.keys[self.path]
        self.assertEqual(restored[game_resolution._WIDTH_VALUE][0], 2560)
        self.assertEqual(restored[game_resolution._HEIGHT_VALUE][0], 1600)
        self.assertEqual(
            restored[game_resolution._PC_RESOLUTION_VALUE][0],
            self.original_payload,
        )
        self.assertNotIn(game_resolution._USE_NATIVE_VALUE, restored)
        self.assertFalse(override.active)

    def test_restore_error_keeps_snapshot_for_retry(self) -> None:
        override = HSRGameResolutionOverride(self.registry)
        override.apply()
        self.registry.fail_delete = True

        with self.assertRaises(RuntimeError):
            override.restore()

        self.assertTrue(override.active)
        self.assertEqual(override.target_count, 1)
        self.registry.fail_delete = False
        self.assertTrue(override.restore())
        self.assertFalse(override.active)

    def test_apply_fails_without_star_rail_registry(self) -> None:
        override = HSRGameResolutionOverride(_Registry())
        with self.assertRaises(RuntimeError):
            override.apply()


if __name__ == "__main__":
    unittest.main()
