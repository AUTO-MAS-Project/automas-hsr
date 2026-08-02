from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import yaml

# Install the lightweight AUTO-MAS host used by the adapter unit tests.
import test_m7a_cultivation_target as _mock_host_m7a  # noqa: F401
import test_sra_cultivation_target as _mock_host_sra  # noqa: F401

from automas_hsr_adapter_m7a.catalog import M7ATaskCatalog
from automas_hsr_adapter_m7a.control import HSRM7AControl
from automas_hsr_adapter_sra import catalog as sra_catalog
from automas_hsr_adapter_sra import runner as sra_runner
from automas_hsr_adapter_sra.catalog import SRATaskCatalog
from automas_script_hsr.runtime.tasks import get_module


class _Config:
    def __init__(self, data: dict[str, dict[str, Any]] | None = None) -> None:
        self._data = data or {}

    def get(self, group: str, key: str) -> Any:
        return self._data.get(group, {}).get(key)


class DynamicSRAConfigTests(unittest.TestCase):
    def test_native_fields_are_discovered_and_user_values_reach_execution(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hsr_dynamic_sra_") as temp_dir:
            app_data = Path(temp_dir) / "SRA"
            config_path = app_data / "configs" / "profile.json"
            config_path.parent.mkdir(parents=True)
            config_path.write_text(
                json.dumps(
                    {
                        "trailblazePower": {
                            "enabled": True,
                            "tasklist": [],
                            "useBuildTarget": False,
                            "activity.enabled": False,
                            "futureStaminaOption": "native",
                        },
                        "receiveRewards": {"enabled": True, "rewards": [True]},
                        "cosmicStrife": {},
                    }
                ),
                encoding="utf-8",
            )
            script_config = _Config({"SRA": {"Config": "profile"}})
            user_config = _Config(
                {
                    "Managed": {
                        "Options": {
                            "SRA": {
                                "Daily": {
                                    "activity.enabled": True,
                                    "futureStaminaOption": "per-user",
                                }
                            }
                        }
                    },
                    "Stage": {"ScriptStage": {}, "ScriptEchoOfWar": {}},
                }
            )

            with (
                patch.object(
                    sra_runner,
                    "get_sra_app_data_dir",
                    return_value=app_data,
                ),
                patch.object(
                    sra_catalog,
                    "get_sra_app_data_dir",
                    return_value=app_data,
                ),
            ):
                modules = SRATaskCatalog().list_managed_modules(
                    script_config=script_config,
                    user_config=user_config,
                )
                module = get_module("Daily")
                assert module is not None
                generated = sra_runner.build_sra_module_config(
                    module,
                    script_config,
                    user_config,
                )

            daily = next(item for item in modules if item.key == "Daily")
            fields = {field.key: field.value for field in daily.fields}
            self.assertTrue(fields["activity.enabled"])
            self.assertEqual(fields["futureStaminaOption"], "per-user")
            self.assertTrue(generated["trailblazePower"]["activity.enabled"])
            self.assertEqual(
                generated["trailblazePower"]["futureStaminaOption"],
                "per-user",
            )

    def test_activity_stages_are_dynamic_chinese_selects(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hsr_dynamic_sra_activity_") as temp_dir:
            root = Path(temp_dir) / "SRA-root"
            catalog_path = root / "tasks" / "config" / "trailblaze_power.toml"
            catalog_path.parent.mkdir(parents=True)
            catalog_path.write_text(
                """
[subtasks.calyx_golden]
name = "拟造花萼（金）"
func = "calyx_golden"
levels = ["金一"]
results = ["信用点"]

[subtasks.calyx_crimson]
name = "拟造花萼（赤）"
func = "calyx_crimson"
levels = ["赤一"]
results = ["行迹材料"]

[subtasks.ornament_extraction]
name = "饰品提取"
func = "ornament_extraction"
levels = ["饰品一"]
results = ["位面饰品"]

[subtasks.caver_of_corrosion]
name = "侵蚀隧洞"
func = "caver_of_corrosion"
levels = ["隧洞一"]
results = ["遗器"]
""".strip(),
                encoding="utf-8",
            )
            app_data = Path(temp_dir) / "AppData" / "SRA"
            native_path = app_data / "configs" / "profile.json"
            native_path.parent.mkdir(parents=True)
            native_path.write_text(
                json.dumps(
                    {
                        "trailblazePower": {
                            "enabled": True,
                            "tasklist": [],
                            "activity.gardenOfPlenty.level1": 0,
                            "activity.gardenOfPlenty.level2": 0,
                            "activity.planarFissure.level": 0,
                            "activity.realmOfTheStrange.level": 0,
                        },
                        "receiveRewards": {
                            "enabled": True,
                            "redeemCodes": "CODE-A",
                            "rewards": [True, True, True, True, True, True, True],
                        },
                        "cosmicStrife": {},
                    }
                ),
                encoding="utf-8",
            )
            script_config = _Config(
                {"SRA": {"Path": str(root), "Config": "profile"}}
            )

            with patch.object(
                sra_catalog,
                "get_sra_app_data_dir",
                return_value=app_data,
            ):
                modules = SRATaskCatalog().list_managed_modules(
                    script_config=script_config,
                    user_config=_Config(),
                )

            daily = next(item for item in modules if item.key == "Daily")
            fields = {field.key: field for field in daily.fields}
            expected_labels = {
                "activity.gardenOfPlenty.level1": "花藏繁生：拟造花萼（金）",
                "activity.gardenOfPlenty.level2": "花藏繁生：拟造花萼（赤）",
                "activity.planarFissure.level": "位面分裂：饰品提取",
                "activity.realmOfTheStrange.level": "异器盈界：侵蚀隧洞",
            }
            for key, label in expected_labels.items():
                with self.subTest(key=key):
                    self.assertEqual(fields[key].label, label)
                    self.assertEqual(fields[key].type, "select")
                    self.assertEqual(fields[key].options[0].value, 0)
                    self.assertEqual(fields[key].options[0].label, "不刷")
                    self.assertEqual(fields[key].options[1].value, 1)

            rewards = next(item for item in modules if item.key == "ReceiveRewards")
            reward_fields = {field.key: field for field in rewards.fields}
            self.assertEqual(reward_fields["rewards.6"].label, "兑换码奖励")
            self.assertEqual(reward_fields["rewards.6"].type, "boolean")
            self.assertTrue(reward_fields["rewards.6"].value)
            self.assertNotIn("redeemCodes", reward_fields)


class DynamicM7AConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_future_native_activity_field_is_discovered_and_written(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hsr_dynamic_m7a_") as temp_dir:
            root = Path(temp_dir)
            config_path = root / "config.yaml"
            config_path.write_text(
                yaml.safe_dump(
                    {
                        "build_target_enable": False,
                        "build_target_scheme": "instance",
                        "build_target_ornament_weekly_count": 1,
                        "build_target_use_user_instance_when_only_erosion_and_ornament": False,
                        "activity_enable": True,
                        "activity_future_stamina_enable": False,
                        "reward_redemption_code_enable": True,
                        "redemption_code": ["CODE-A"],
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            script_config = _Config({"M7A": {"Path": str(root)}})
            user_config = _Config(
                {
                    "Managed": {
                        "Options": {
                            "M7A": {
                                "Daily": {
                                    "activity_future_stamina_enable": True,
                                }
                            }
                        }
                    },
                    "Stage": {"ScriptStage": {}, "ScriptEchoOfWar": {}},
                    "TaskOpt": {"EchoOfWarWeekday": "Monday"},
                }
            )

            modules = M7ATaskCatalog().list_managed_modules(
                script_config=script_config,
                user_config=user_config,
            )
            daily = next(item for item in modules if item.key == "Daily")
            fields = {field.key: field.value for field in daily.fields}
            self.assertTrue(fields["activity_future_stamina_enable"])
            rewards = next(item for item in modules if item.key == "ReceiveRewards")
            reward_fields = {field.key: field for field in rewards.fields}
            self.assertEqual(
                reward_fields["reward_redemption_code_enable"].label,
                "兑换码奖励",
            )
            self.assertTrue(
                reward_fields["reward_redemption_code_enable"].value
            )
            self.assertNotIn("redemption_code", reward_fields)

            account_switcher = SimpleNamespace(
                wait_before_external_script=AsyncMock()
            )
            control = HSRM7AControl(
                script_config=script_config,
                account_switcher=account_switcher,
                append_log=lambda _message: None,
            )
            module = get_module("Daily")
            assert module is not None
            runner = SimpleNamespace(
                run_task=AsyncMock(
                    return_value=SimpleNamespace(
                        success=True,
                        output="done",
                        error="",
                        returncode=0,
                    )
                )
            )
            plan = control.create_module_item(
                user_cfg=user_config,
                user_name="main",
                module=module,
                timeout_seconds=600,
                m7a_path=str(root),
                m7a_runner=runner,
                daily_eow_enabled=False,
            )
            self.assertIsNotNone(plan)
            assert plan is not None
            await plan.run()

            written = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            self.assertTrue(written["activity_enable"])
            self.assertTrue(written["activity_future_stamina_enable"])
            self.assertFalse(written["cloud_game_enable"])
            runner.run_task.assert_awaited_once_with("routine", timeout=600)


if __name__ == "__main__":
    unittest.main()
