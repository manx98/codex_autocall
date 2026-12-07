import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import refresh_useage as app


def stamp(hour, minute, second=0, day=7):
    return int(datetime(2026, 12, day, hour, minute, second).timestamp())


def snapshot(reset, weekly=None):
    return {"rateLimitsByLimitId": {"codex": {
        "primary": {"windowDurationMins": 300, "resetsAt": reset},
        "secondary": {"windowDurationMins": 10080, "resetsAt": weekly},
    }}}


class ScheduleTests(unittest.TestCase):
    def test_windows(self):
        windows = app.parse_windows("05:00-08:00, 22:00-06:00")
        for h, m in [(5, 0), (7, 59), (22, 0), (0, 0), (4, 59)]:
            self.assertTrue(app.in_windows(stamp(h, m), windows))
        for h, m in [(8, 0), (12, 0), (21, 59)]:
            self.assertFalse(app.in_windows(stamp(h, m), windows))
        self.assertTrue(app.in_windows(stamp(23, 59), app.parse_windows("00:00-24:00")))
        for invalid in ("", "05:00", "25:00-06:00", "05:00-05:00", "24:00-06:00"):
            with self.assertRaises(ValueError):
                app.parse_windows(invalid)

    def test_quota_selection(self):
        self.assertEqual(app.get_reset_times(snapshot(123, 456)), {300: 123, 10080: 456})
        self.assertEqual(app.get_reset_times(snapshot(None, 123)), {10080: 123})
        self.assertEqual(app.get_reset_times({"rateLimits": {
            "secondary": {"windowDurationMins": 300, "resetsAt": 456}
        }}), {300: 456})
        self.assertEqual(app.get_reset_times(snapshot(None)), {})
        with self.assertRaises(ValueError):
            app.get_reset_times(snapshot(123), "other")

    def test_eligibility(self):
        windows = app.parse_windows(app.RUN_WINDOWS)
        reset = stamp(14, 38, 46)
        self.assertFalse(app.eligible(reset, reset + 4, windows, 0))
        self.assertTrue(app.eligible(reset, reset + 5, windows, 0))
        self.assertFalse(app.eligible(reset, reset + 121, windows, 0))
        self.assertFalse(app.eligible(reset, reset + 5, windows, reset))
        outside = stamp(4, 59, 58)
        self.assertFalse(app.eligible(outside, outside + 5, windows, 0))
        self.assertTrue(app.eligible(stamp(22, 0), stamp(22, 0, 5), windows, 0))
        self.assertFalse(app.eligible(stamp(23, 0), stamp(23, 0, 5), windows, 0))
        closing = stamp(22, 59, 58)
        self.assertFalse(app.eligible(closing, closing + 5, windows, 0))

    def test_state(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            self.assertEqual(app.load_last_attempts(path), {})
            app.save_attempts(path, {300: 123, 10080: 456})
            self.assertEqual(app.load_last_attempts(path), {300: 123, 10080: 456})
            self.assertFalse(path.with_suffix(".tmp").exists())

    def test_legacy_state(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            path.write_text('{"last_attempt": 123}')
            self.assertEqual(app.load_last_attempts(path), {300: 123})

    def simulate(self, replies, start, windows, duration, last_attempt=None, succeeds=True):
        clock = [start]
        calls = []
        queried = []
        class StopSimulation(Exception):
            pass
        def sleep(seconds):
            clock[0] += seconds
            if clock[0] > start + duration:
                raise StopSimulation
        def query():
            queried.append(clock[0])
            reply = replies[min(len(queried) - 1, len(replies) - 1)]
            if isinstance(reply, Exception):
                raise reply
            return snapshot(*reply) if isinstance(reply, tuple) else snapshot(reply)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            if last_attempt:
                app.save_attempts(path, last_attempt)
            with patch.object(app, "STATE_PATH", path), \
                 patch.object(app.time, "time", lambda: clock[0]), \
                 patch.object(app.time, "monotonic", lambda: clock[0]), \
                 patch.object(app.time, "sleep", sleep), \
                 patch.object(app, "query_rate_limits", query), \
                 patch.object(app, "run_codex", lambda: calls.append(clock[0]) or succeeds):
                with self.assertRaises(StopSimulation):
                    app.schedule(app.parse_windows(windows), 60, "codex")
            return calls, queried, app.load_last_attempts(path)

    def test_scheduler_refresh_and_dedup(self):
        start = stamp(14, 0)
        reset = start + 85
        calls, queries, state = self.simulate([reset], start, "05:00-21:00", 240)
        self.assertEqual(calls, [reset + 5])
        self.assertEqual(state, {300: reset})
        self.assertGreater(len(queries), 1)
        calls, _, _ = self.simulate([reset], reset + 10, "05:00-21:00", 180, {300: reset})
        self.assertEqual(calls, [])

    def test_changed_reset(self):
        start = stamp(14, 0)
        calls, _, _ = self.simulate([start + 180, start + 240], start, "05:00-21:00", 300)
        self.assertEqual(calls, [start + 245])

    def test_outside_and_failure(self):
        start = stamp(14, 0)
        calls, _, _ = self.simulate([start + 85], start, "05:00-12:00", 240)
        self.assertEqual(calls, [])
        calls, _, _ = self.simulate([start + 180, OSError("offline")], start, "05:00-21:00", 300)
        self.assertEqual(calls, [])

    def test_weekly_only_and_independent_state(self):
        start = stamp(14, 0)
        reset = start + 85
        calls, _, state = self.simulate([(None, reset)], start, app.RUN_WINDOWS, 240,
                                        {300: reset})
        self.assertEqual(calls, [reset + 5])
        self.assertEqual(state, {300: reset, 10080: reset})
        calls, _, _ = self.simulate([(None, reset)], reset + 10, app.RUN_WINDOWS, 180, state)
        self.assertEqual(calls, [])

    def test_merge_both_orders_and_boundary(self):
        start = stamp(14, 0)
        for difference in (0, 30, 60, -60):
            with self.subTest(difference=difference):
                first, second = start + 145, start + 145 + difference
                calls, _, state = self.simulate([(first, second)], start, app.RUN_WINDOWS, 360)
                self.assertEqual(calls, [max(first, second) + 5])
                self.assertEqual(state, {300: first, 10080: second})

    def test_separate_when_more_than_60_seconds(self):
        start = stamp(14, 0)
        first, second = start + 85, start + 146
        calls, _, state = self.simulate([(first, second)], start, app.RUN_WINDOWS, 300)
        self.assertEqual(calls, [first + 5, second + 5])
        self.assertEqual(state, {300: first, 10080: second})

    def test_merge_does_not_cross_window_end(self):
        start = stamp(22, 57)
        first, second = stamp(22, 59, 10), stamp(23, 0)
        calls, _, state = self.simulate([(first, second)], start, app.RUN_WINDOWS, 240)
        self.assertEqual(calls, [first + 5])
        self.assertEqual(state, {300: first})

    def test_merge_failure_is_not_retried(self):
        start = stamp(14, 0)
        first, second = start + 85, start + 115
        calls, _, state = self.simulate([(first, second)], start, app.RUN_WINDOWS, 300,
                                        succeeds=False)
        self.assertEqual(calls, [second + 5])
        self.assertEqual(state, {300: first, 10080: second})

    def test_merge_preserves_earlier_reset_during_wait(self):
        start = stamp(14, 0)
        first, second = start + 85, start + 145
        calls, queries, _ = self.simulate([(first, second), (None, second)], start,
                                           app.RUN_WINDOWS, 240)
        self.assertEqual(calls, [second + 5])
        self.assertFalse(any(first <= q < second + 5 for q in queries))


if __name__ == "__main__":
    unittest.main()
