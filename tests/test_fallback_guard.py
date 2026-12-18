from __future__ import annotations

import os
import sys
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fallback_guard  # noqa: E402


class FallbackGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 8, 8, 9, 59, tzinfo=timezone.utc)

    def test_manual_and_push_dispatches_always_run(self) -> None:
        fresh = self.now - timedelta(minutes=1)
        for event_name in ("workflow_dispatch", "push"):
            self.assertTrue(
                fallback_guard.fallback_is_needed(event_name, fresh, self.now)
            )

    def test_duplicate_cloudflare_dispatch_skips_covered_current_slot(self) -> None:
        now = self.now.replace(minute=31)
        updated_at = now.replace(second=5)
        self.assertFalse(
            fallback_guard.fallback_is_needed(
                "workflow_dispatch",
                updated_at,
                now,
                trigger="cloudflare-cron",
            )
        )

    def test_cloudflare_dispatch_runs_when_current_slot_is_missing(self) -> None:
        now = self.now.replace(minute=31)
        updated_at = now.replace(minute=29)
        self.assertTrue(
            fallback_guard.fallback_is_needed(
                "workflow_dispatch",
                updated_at,
                now,
                trigger="cloudflare-cron",
            )
        )

    def test_cloudflare_dispatch_runs_when_timestamp_is_in_the_future(self) -> None:
        updated_at = self.now + timedelta(minutes=6)
        self.assertTrue(
            fallback_guard.fallback_is_needed(
                "workflow_dispatch",
                updated_at,
                self.now,
                trigger="cloudflare-cron",
            )
        )

    def test_current_primary_time_selects_the_active_half_hour(self) -> None:
        at_top = self.now.replace(minute=29)
        at_half = self.now.replace(minute=31)
        self.assertEqual(
            fallback_guard.current_primary_time(at_top),
            at_top.replace(minute=0, second=0, microsecond=0),
        )
        self.assertEqual(
            fallback_guard.current_primary_time(at_half),
            at_half.replace(minute=30, second=0, microsecond=0),
        )

    def test_delayed_40_minute_fallback_skips_completed_30_minute_slot(self) -> None:
        updated_at = self.now.replace(minute=31)
        self.assertFalse(
            fallback_guard.fallback_is_needed(
                "schedule", updated_at, self.now, "40 * * * *"
            )
        )

    def test_delayed_40_minute_fallback_runs_when_30_minute_slot_is_missing(self) -> None:
        updated_at = self.now.replace(minute=1)
        self.assertTrue(
            fallback_guard.fallback_is_needed(
                "schedule", updated_at, self.now, "40 * * * *"
            )
        )

    def test_10_minute_fallback_targets_the_top_of_the_hour(self) -> None:
        now = self.now.replace(minute=16)
        target = fallback_guard.target_primary_time("10 * * * *", now)
        self.assertEqual(target, now.replace(minute=0, second=0, microsecond=0))

    def test_fallback_delayed_into_next_hour_keeps_previous_target(self) -> None:
        now = self.now.replace(hour=10, minute=2)
        target = fallback_guard.target_primary_time("40 * * * *", now)
        self.assertEqual(
            target,
            now.replace(hour=9, minute=30, second=0, microsecond=0),
        )

    def test_scheduled_fallback_runs_when_timestamp_is_unavailable(self) -> None:
        self.assertTrue(
            fallback_guard.fallback_is_needed(
                "schedule", None, self.now, "40 * * * *"
            )
        )

    def test_future_timestamp_runs_to_repair_clock_or_data_errors(self) -> None:
        updated_at = self.now + timedelta(minutes=6)
        self.assertTrue(
            fallback_guard.fallback_is_needed(
                "schedule", updated_at, self.now, "40 * * * *"
            )
        )

    def test_unknown_schedule_fails_safe_and_runs(self) -> None:
        self.assertTrue(
            fallback_guard.fallback_is_needed(
                "schedule", self.now, self.now, "unknown"
            )
        )

    def test_primary_half_hour_schedules_always_run(self) -> None:
        for schedule in ("13 * * * *", "43 * * * *"):
            with self.subTest(schedule=schedule):
                self.assertTrue(
                    fallback_guard.fallback_is_needed(
                        "schedule", self.now, self.now, schedule
                    )
                )


class TriggerGateTests(unittest.TestCase):
    def test_unsupported_triggers_skip_without_reading_data(self) -> None:
        cases = [
            ("workflow_dispatch", "unknown", ""),
        ]
        for event, trigger, schedule in cases:
            with self.subTest(event=event, trigger=trigger, schedule=schedule):
                env = {
                    "FALLBACK_EVENT_NAME": event,
                    "FALLBACK_TRIGGER": trigger,
                    "FALLBACK_SCHEDULE": schedule,
                }
                with mock.patch.dict(os.environ, env, clear=True), \
                     mock.patch.object(fallback_guard, "write_output") as output, \
                     mock.patch.object(fallback_guard, "load_updated_at") as load, \
                     mock.patch("builtins.print"):
                    self.assertEqual(fallback_guard.main(), 0)
                    output.assert_called_once_with(False)
                    load.assert_not_called()

    def test_scheduled_triggers_are_enabled(self) -> None:
        for schedule in ("13 * * * *", "43 * * * *", "10 * * * *", "40 * * * *"):
            with self.subTest(schedule=schedule):
                env = {
                    "FALLBACK_EVENT_NAME": "schedule",
                    "FALLBACK_SCHEDULE": schedule,
                }
                with mock.patch.dict(os.environ, env, clear=True), \
                     mock.patch.object(fallback_guard, "write_output") as output, \
                     mock.patch.object(fallback_guard, "load_updated_at", return_value=None), \
                     mock.patch("builtins.print"):
                    self.assertEqual(fallback_guard.main(), 0)
                    output.assert_called_once_with(True)

    def test_explicit_manual_and_website_triggers_remain_available(self) -> None:
        for trigger in (None, "", "manual", "website", "cloudflare-cron"):
            with self.subTest(trigger=trigger):
                env = {"FALLBACK_EVENT_NAME": "workflow_dispatch"}
                if trigger is not None:
                    env["FALLBACK_TRIGGER"] = trigger
                with mock.patch.dict(os.environ, env, clear=True), \
                     mock.patch.object(fallback_guard, "write_output") as output, \
                     mock.patch.object(fallback_guard, "load_updated_at", return_value=None), \
                     mock.patch("builtins.print"):
                    self.assertEqual(fallback_guard.main(), 0)
                    output.assert_called_once_with(True)

    def test_explicit_push_trigger_is_enabled(self) -> None:
        env = {"FALLBACK_EVENT_NAME": "push"}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(fallback_guard, "write_output") as output, \
             mock.patch.object(fallback_guard, "load_updated_at", return_value=None), \
             mock.patch("builtins.print"):
            self.assertEqual(fallback_guard.main(), 0)
            output.assert_called_once_with(True)


if __name__ == "__main__":
    unittest.main()
