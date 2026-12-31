#!/usr/bin/env python3
"""Checks when Pi-Manager looks for updates (Settings, Updates), and that it never says a check worked when it didn't.

    python3 tests/test_updates.py

Needs nothing but python3, asks nobody anything and only touches a temporary folder.
"""
import atexit
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
TMP = tempfile.mkdtemp()
atexit.register(shutil.rmtree, TMP, True)
os.environ["TZ"] = "Europe/London"                       # a time zone with summer time
time.tzset()


def load():
    with open(os.path.join(TMP, "config.json"), "w") as fh:
        json.dump({"root": TMP, "state_dir": TMP}, fh)
    os.environ["PFM_CONFIG"] = os.path.join(TMP, "config.json")
    spec = importlib.util.spec_from_file_location("pm_server_updates", os.path.join(TOP, "filemanager-server.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


PM = load()


def at(*a):
    a = list(a) + [0] * (5 - len(a))
    return time.mktime(tuple(a) + (0, 0, 0, -1))


def sched(since=0, **k):
    return dict(PM._sched(k), since=since)


class Slots(unittest.TestCase):
    def next(self, now, **k):
        return PM.sched_slots(PM._sched(k), now)[1]

    def test_daily(self):
        self.assertEqual(self.next(at(2027, 1, 1, 2, 59)), at(2027, 1, 1, 3))         # 03:00 unless changed
        self.assertEqual(self.next(at(2027, 1, 1, 3)), at(2027, 1, 2, 3))

    def test_weekly(self):
        self.assertEqual(self.next(at(2026, 12, 31, 21), mode="weekly", wday=0, hour=23, minute=59), at(2027, 1, 4, 23, 59))

    def test_short_months(self):
        self.assertEqual(self.next(at(2027, 1, 31, 4), mode="monthly", mday=31), at(2027, 2, 28, 3))
        self.assertEqual(self.next(at(2028, 1, 31, 4), mode="monthly", mday=31), at(2028, 2, 29, 3))
        self.assertEqual(self.next(at(2027, 2, 28, 4), mode="monthly", mday=31), at(2027, 3, 31, 3))

    def test_every_turn_comes_once(self):
        for k, n in (({"hour": 1, "minute": 30}, 1096), ({"mode": "monthly", "mday": 31}, 36), ({"mode": "monthly", "mday": 1}, 36)):
            t, seen, end = at(2027, 1, 1), 0, at(2030, 1, 1)
            while True:
                prev, nxt = PM.sched_slots(PM._sched(k), t)
                self.assertTrue(prev <= t < nxt)
                if nxt >= end:
                    break
                t, seen = nxt, seen + 1
            self.assertEqual(seen, n, k)

    def test_what_isnt_possible_becomes_the_usual(self):
        self.assertEqual(PM._sched({"mode": "hourly", "hour": 24, "minute": True, "wday": -1, "mday": 0}), PM._sched({}))


class Due(unittest.TestCase):
    now = at(2027, 1, 5, 12)

    def due(self, st, **k):
        return PM.check_next(sched(**k), st, self.now)

    def test_missed(self):
        self.assertLessEqual(self.due({"try": at(2027, 1, 4, 3)}), self.now)
        self.assertLessEqual(self.due({}), self.now)                                 # never checked yet

    def test_done(self):
        self.assertEqual(self.due({"try": at(2027, 1, 5, 3)}), at(2027, 1, 6, 3))

    def test_a_changed_schedule_waits_for_its_first_time(self):
        self.assertEqual(self.due({"try": at(2027, 1, 1)}, since=int(self.now) - 5), at(2027, 1, 6, 3))

    def test_tries_again(self):
        last = self.now - 60
        self.assertEqual(self.due({"try": last, "fails": 1}), last + PM.CHECK_RETRY)
        self.assertEqual(self.due({"try": last, "fails": PM.CHECK_RETRIES}), last + PM.CHECK_RETRY)
        self.assertEqual(self.due({"try": last, "fails": PM.CHECK_RETRIES + 1}), at(2027, 1, 6, 3))

    def test_manual(self):
        self.assertIsNone(self.due({}, mode="manual"))

    def test_the_clock_was_ahead(self):
        self.assertLessEqual(self.due({"try": self.now + 9e6}), self.now)


class Apt(unittest.TestCase):
    """apt-get update ends with code 0 also when nothing answered."""

    def run_with(self, got, out):
        def fake(j, argv, what, timeout, verb=None):
            j["got"], j["out"] = got, out
        old, PM._apt = PM._apt, fake
        saved, PM.chk_save = PM.chk_save, lambda **k: self.said.update(k)
        self.said = {}
        try:
            PM.apt_update({})
        finally:
            PM._apt, PM.chk_save = old, saved
        return self.said

    def test_nothing_answered(self):
        with self.assertRaises(PM.Fail) as e:
            self.run_with(False, "W: Failed to fetch http://one.example/dists/x/InRelease  Could not connect\nW: Some index files failed to download.")
        self.assertIn("one.example", e.exception.msg)
        self.assertEqual(self.said, {})

    def test_one_source_failed(self):
        d = self.run_with(True, "W: Failed to fetch http://two.example/dists/x/InRelease  Could not connect")
        self.assertIn("two.example", d["aptErr"])
        self.assertTrue(d["apt"])

    def test_all_well(self):
        self.assertIsNone(self.run_with(True, "Reading package lists...")["aptErr"])


class NobodyAskedByThePage(unittest.TestCase):
    def test_only_a_check_asks(self):
        def no(*a, **k):
            raise AssertionError("asked the network")
        old, PM.net_open = PM.net_open, no
        try:
            PM.pm_latest()
            PM.ventoy_latest()
            PM.isoimg_info(True)
        finally:
            PM.net_open = old

    def test_a_failed_check_keeps_what_was_known(self):
        old, PM.net_open = PM.net_open, lambda *a, **k: (_ for _ in ()).throw(OSError("no network"))
        c = {"key": "self", "t": 5, "ok": 5, "v": "9.8.7", "url": None, "err": None}
        try:
            v, _url, err = PM.gh_version("x/y", c, True)
        finally:
            PM.net_open = old
        self.assertEqual((v, c["ok"]), ("9.8.7", 5))
        self.assertTrue(err)


if __name__ == "__main__":
    unittest.main()
