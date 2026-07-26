"""周常 / 历战余响的重置边界必须走 UTC+4 游戏日口径。

崩坏：星穹铁道国服在北京时间 04:00 重置，宿主统一用 UTC+4 表达这个边界
（app/core/config.py 的 isoweekday()/strftime("%A")、app/configuration/roots/plan.py）。
插件此前在 _period_markers / _resolve_daily_params / _resolve_weekly_skip
以及 schema.build_hsr_tags 里用 UTC+8 挂钟时间算周，导致周一 00:00-04:00
提前翻周：游戏还没重置，插件已经放行周常，跑完再把 WeeklyCompletedThisWeek
写到下一周，真正的那一周整周被跳过。
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

# 复用已有的宿主 app 包 mock（该模块在 import 时即安装 mock）。
import test_cultivation_target_contract as _mock_host  # noqa: F401

from automas_script_hsr.runtime import autoproxy as autoproxy_mod
from automas_script_hsr.runtime.autoproxy import HSRAutoProxyTask
from automas_script_hsr.schema import build_hsr_tags


UTC4 = timezone(timedelta(hours=4))
UTC8 = timezone(timedelta(hours=8))

# 北京时间 2026-07-27 01:30（周一凌晨，游戏尚未重置）
WALL_CLOCK_MONDAY_0130 = datetime(2026, 7, 27, 1, 30, tzinfo=UTC8)
# 同一时刻的游戏日：2026-07-26 21:30 +04:00，仍属于 2026-W30 的周日
GAME_TIME_STILL_SUNDAY = WALL_CLOCK_MONDAY_0130.astimezone(UTC4)


class _UserConfig:
    """支持 .get(section, key) 的用户配置替身。"""

    def __init__(self, data: dict[str, dict[str, Any]]) -> None:
        self._data = data

    def get(self, section: str, key: str) -> Any:
        return self._data.get(section, {}).get(key)


class GameDayClockTests(unittest.TestCase):
    def test_game_now_uses_utc4(self) -> None:
        now = autoproxy_mod._game_now()
        self.assertEqual(now.utcoffset(), timedelta(hours=4))

    def test_monday_before_0400_is_still_previous_game_week(self) -> None:
        """这就是漏跳周常的那一刻：挂钟已是周一 W31，游戏日仍是周日 W30。"""

        self.assertEqual(GAME_TIME_STILL_SUNDAY.strftime("%Y-%m-%d"), "2026-07-26")
        self.assertEqual(GAME_TIME_STILL_SUNDAY.strftime("%A"), "Sunday")

        wall_year, wall_week, _ = WALL_CLOCK_MONDAY_0130.isocalendar()
        game_year, game_week, _ = GAME_TIME_STILL_SUNDAY.isocalendar()
        self.assertEqual(f"{wall_year:04d}-W{wall_week:02d}", "2026-W31")
        self.assertEqual(f"{game_year:04d}-W{game_week:02d}", "2026-W30")


class PeriodMarkerTests(unittest.TestCase):
    def test_default_markers_follow_game_day(self) -> None:
        with patch.object(
            autoproxy_mod, "_game_now", return_value=GAME_TIME_STILL_SUNDAY
        ):
            today, week = HSRAutoProxyTask._period_markers()

        self.assertEqual(today, "2026-07-26")
        self.assertEqual(week, "2026-W30")

    def test_explicit_now_dt_still_wins(self) -> None:
        today, week = HSRAutoProxyTask._period_markers(
            datetime(2026, 7, 30, 12, 0, tzinfo=UTC4)
        )
        self.assertEqual(today, "2026-07-30")
        self.assertEqual(week, "2026-W31")


class WeeklyResetBoundaryTests(unittest.TestCase):
    def _weekly_user(self, last_reset_week: str) -> _UserConfig:
        switches = {
            key: True for key in autoproxy_mod.MODULE_KEYS_BY_PHASE["weekly"]
        }
        return _UserConfig(
            {
                "TaskSwitch": switches,
                "Data": {
                    "WeeklyLastResetWeek": last_reset_week,
                    "WeeklyCompletedThisWeek": True,
                },
            }
        )

    def test_weekly_stays_completed_before_game_reset(self) -> None:
        """周日跑完周常后，周一 00:00-04:00 不得判成新的一周。"""

        user_config = self._weekly_user("2026-W30")
        with patch.object(
            autoproxy_mod, "_game_now", return_value=GAME_TIME_STILL_SUNDAY
        ):
            skip, reason, is_new_week = HSRAutoProxyTask._resolve_weekly_skip(
                user_config
            )

        self.assertTrue(skip)
        self.assertEqual(reason, "本周已完成（周常）")
        self.assertFalse(is_new_week)

    def test_weekly_reopens_after_game_reset(self) -> None:
        """跨过北京时间周一 04:00 之后才允许翻周。"""

        after_reset = datetime(2026, 7, 27, 4, 30, tzinfo=UTC8).astimezone(UTC4)
        user_config = self._weekly_user("2026-W30")
        with patch.object(autoproxy_mod, "_game_now", return_value=after_reset):
            skip, _reason, is_new_week = HSRAutoProxyTask._resolve_weekly_skip(
                user_config
            )

        self.assertFalse(skip)
        self.assertTrue(is_new_week)


class EchoOfWarWeekdayBoundaryTests(unittest.TestCase):
    def _eow_user(self, weekday: str) -> _UserConfig:
        return _UserConfig(
            {
                "TaskOpt": {"EchoOfWarWeekday": weekday},
                "Data": {
                    "EchoOfWarLastResetWeek": "2026-W29",
                    "EchoOfWarCompletedThisWeek": False,
                },
            }
        )

    def test_sunday_target_still_enabled_before_game_reset(self) -> None:
        """EchoOfWarWeekday=Sunday 的用户在周一 00:00-04:00 仍应放行历战余响。"""

        with patch.object(
            autoproxy_mod, "_game_now", return_value=GAME_TIME_STILL_SUNDAY
        ):
            eow_enabled, is_new_week = HSRAutoProxyTask._resolve_daily_params(
                self._eow_user("Sunday")
            )

        self.assertTrue(eow_enabled)
        self.assertTrue(is_new_week)

    def test_new_game_week_marker_matches_period_markers(self) -> None:
        """_resolve_daily_params 的周标记必须与 _period_markers 同源。"""

        with patch.object(
            autoproxy_mod, "_game_now", return_value=GAME_TIME_STILL_SUNDAY
        ):
            _today, week = HSRAutoProxyTask._period_markers()
            _eow_enabled, is_new_week = HSRAutoProxyTask._resolve_daily_params(
                _UserConfig(
                    {
                        "TaskOpt": {"EchoOfWarWeekday": "Monday"},
                        "Data": {
                            "EchoOfWarLastResetWeek": week,
                            "EchoOfWarCompletedThisWeek": True,
                        },
                    }
                )
            )

        self.assertEqual(week, "2026-W30")
        self.assertFalse(is_new_week)


class TagWeekMarkerTests(unittest.TestCase):
    """展示侧（用户列表标签）必须与写入侧同一口径。"""

    def _tag_user(self, week: str) -> _UserConfig:
        return _UserConfig(
            {
                "Data": {
                    "IfPassCheck": True,
                    "LastProxyDate": "",
                    "ProxyTimes": 0,
                    "EchoOfWarCompletedThisWeek": True,
                    "EchoOfWarLastResetWeek": week,
                    "WeeklyCompletedThisWeek": True,
                    "WeeklyLastResetWeek": week,
                },
                "Info": {"RemainedDay": -1, "Notes": ""},
                "TaskSwitch": {"DivergentUniverse": True, "CurrencyWars": False},
            }
        )

    def test_tags_use_game_day_week(self) -> None:
        game_year, game_week, _ = datetime.now(tz=UTC4).isocalendar()
        current_game_week = f"{game_year:04d}-W{game_week:02d}"

        tags = build_hsr_tags(self._tag_user(current_game_week))
        self.assertIn("历战余响：已完成", tags)
        self.assertIn("差分宇宙 已完成", tags)

    def test_schema_does_not_use_wall_clock_week(self) -> None:
        from pathlib import Path

        schema_source = (
            Path(__file__).resolve().parents[1]
            / "packages"
            / "automas_script_hsr"
            / "src"
            / "automas_script_hsr"
            / "schema.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("UTC8", schema_source)


if __name__ == "__main__":
    unittest.main()
