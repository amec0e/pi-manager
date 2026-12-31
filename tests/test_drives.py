#!/usr/bin/env python3
"""Checks how the drive tools make sure they still have the drive that was chosen, and that nothing else works on it.

    python3 tests/test_drives.py

Needs nothing but python3, never opens a real drive and only touches a temporary folder.
"""
import atexit
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
TMP = tempfile.mkdtemp()
atexit.register(shutil.rmtree, TMP, True)
MIB = 1 << 20


def load():
    with open(os.path.join(TMP, "config.json"), "w") as fh:
        json.dump({"root": TMP, "state_dir": TMP}, fh)
    os.environ["PFM_CONFIG"] = os.path.join(TMP, "config.json")
    spec = importlib.util.spec_from_file_location("pm_server_drives", os.path.join(TOP, "filemanager-server.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


PM = load()


def drive(**k):
    d = {"name": "sdx", "path": "/dev/sdx", "size": 64 * MIB, "model": "Stick", "serial": "1", "ptuuid": "aa", "protect": "", "mounts": [],
         "parts": [{"partn": 5, "start": 2 * MIB, "size": 8 * MIB, "mounts": []}, {"partn": 6, "start": 12 * MIB, "size": 8 * MIB, "mounts": []}]}
    d.update(k)
    return d


class Drives(unittest.TestCase):
    def setUp(self):
        PM.disk_busy.clear()
        PM.disk_held.clear()
        PM.upd_job.clear()

    def refused(self, code, fn, *a, **k):
        with self.assertRaises(PM.Fail) as c:
            fn(*a, **k)
        self.assertEqual(c.exception.code, code)
        return c.exception.msg

    def test_fingerprint_tells_two_sticks_and_layouts_apart(self):
        with mock.patch.object(PM, "disk_seq", return_value="7"):
            a = PM.fingerprint(drive())
            self.assertEqual(a, PM.fingerprint(drive()))
            moved = drive(parts=[{"partn": 5, "start": 12 * MIB, "size": 8 * MIB}])       # 5 was deleted, so 6 became 5
            self.assertNotEqual(a, PM.fingerprint(moved))
        with mock.patch.object(PM, "disk_seq", return_value="8"):                         # the same model, serial and layout
            self.assertNotEqual(a, PM.fingerprint(drive()))

    def test_a_busy_drive_is_refused_and_let_go_again(self):
        PM._claim("sdx", "being formatted")
        self.assertIn("being formatted", self.refused(409, PM._claim, "sdx", "mounted"))
        self.refused(409, PM._drives_idle)
        PM._release("sdx")
        PM._drives_idle()
        PM._claim("sdx", "mounted")

    def test_no_drive_work_while_pi_manager_is_updated(self):
        PM.upd_job["job"] = {"state": "running", "items": ["apt", "self"]}
        self.refused(409, PM._claim, "sdx", "mounted")
        PM.upd_job["job"] = {"state": "running", "items": ["apt"]}
        PM._claim("sdx", "mounted")

    def test_a_drive_that_changed_is_not_taken(self):
        held = mock.Mock()
        with mock.patch.object(PM, "_Held", return_value=held), mock.patch.object(PM, "_unmount_all") as um, \
                mock.patch.object(PM, "_not_in_use"):
            for now in (None, drive(fp="new"), drive(fp="old", protect="it's the drive the Pi starts from")):
                with mock.patch.object(PM, "find_disk", return_value=now):
                    with self.assertRaises(PM.Fail):
                        PM._take(drive(fp="old"), "being formatted")
                self.assertEqual((PM.disk_busy, PM.disk_held), ({}, {}))
            um.assert_not_called()
            held.same.return_value = False
            with mock.patch.object(PM, "find_disk", return_value=drive(fp="old")):
                self.refused(409, PM._take, drive(fp="old"), "being formatted")
                held.same.return_value = True
                PM._take(drive(fp="old"), "being formatted")
            self.assertIn("sdx", PM.disk_held)
            held.same.return_value = False
            self.refused(409, PM._still, "sdx")
            PM._release("sdx")
            self.assertTrue(held.close.called)

    def test_the_kernel_must_have_the_partition_where_the_table_has_it(self):
        old = {"sdx5": (5, 2 * MIB, 8 * MIB), "sdx6": (6, 12 * MIB, 8 * MIB)}
        t = iter(range(0, 1000, 3))
        with mock.patch.object(PM, "_kernel_parts", return_value=old), mock.patch.object(PM.os.path, "exists", return_value=True), \
                mock.patch.object(PM.time, "sleep"), mock.patch.object(PM.time, "time", side_effect=lambda: next(t)):
            PM._sure(drive(), 5, 2 * MIB, 8 * MIB)
            self.refused(409, PM._sure, drive(), 5, 12 * MIB)
            self.refused(409, PM._sure, drive(), 6, 12 * MIB, 9 * MIB)
            self.refused(409, PM._sure, drive(), 7, 22 * MIB)

    def test_files_on_the_drive_itself(self):
        ms = [("sda2", "/", "ext4", "/dev/sda2"), ("sdx1", "/mnt/card", "ext4", "/dev/sdx1")]
        with mock.patch.object(PM, "mounts", return_value=ms), mock.patch.object(PM, "parent_disks", side_effect=lambda k: {k[:3]}):
            self.assertTrue(PM._on_disk("/mnt/card/a.img", drive()))
            self.assertTrue(PM._on_disk("/mnt/card", drive()))
            self.assertFalse(PM._on_disk("/mnt/cards/a.img", drive()))
            self.assertFalse(PM._on_disk("/home/a.img", drive()))

    def test_what_is_said_when_a_drive_goes_away(self):
        j = {"kind": "sdimg", "op": "restore", "gone": "sdx", "log": "== Checking the image against its checksum\n"}
        self.assertIn("Nothing was written", PM._gone_msg(j))
        j["log"] += "== Writing the image to the card\n"
        self.assertIn("incomplete", PM._gone_msg(j))
        self.assertIn("Nothing was written", PM._gone_msg({"kind": "ventoy", "phase": "checking", "gone": "sdx"}))
        self.assertIn("incomplete", PM._gone_msg({"kind": "ventoy", "phase": "partitioning", "gone": "sdx"}))


if __name__ == "__main__":
    unittest.main()
