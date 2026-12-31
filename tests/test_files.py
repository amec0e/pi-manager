#!/usr/bin/env python3
"""Checks that saving never loses the old text, that only abandoned half-made copies are cleared away, and that deleting a
folder never empties a drive mounted in it.

    python3 tests/test_files.py

Needs nothing but python3 and only touches a temporary folder.
"""
import atexit
import errno
import fcntl
import hashlib
import importlib.util
import io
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


def load():
    with open(os.path.join(TMP, "config.json"), "w") as fh:
        json.dump({"root": TMP, "state_dir": TMP}, fh)
    os.environ["PFM_CONFIG"] = os.path.join(TMP, "config.json")
    spec = importlib.util.spec_from_file_location("pm_server_files", os.path.join(TOP, "filemanager-server.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


PM = load()


class Save(unittest.TestCase):
    def setUp(self):
        self.p = os.path.join(TMP, "note.txt")
        with open(self.p, "w") as fh:
            fh.write("the old text\n")
        self.h = PM.H.__new__(PM.H)
        self.h._json = lambda code, o, *a, **k: (code, o)
        self.write, self.free = PM.write_all, PM.free_space

    def tearDown(self):
        PM.write_all, PM.free_space = self.write, self.free

    def save(self, text, was="the old text\n"):
        return self.h.api_save({"p": "note.txt", "content": text, "hash": hashlib.sha256(was.encode()).hexdigest(), "eol": "lf"})

    def text(self):
        with open(self.p) as fh:
            return fh.read()

    def test_saves(self):
        self.assertEqual(self.save("new\n")[0], 200)
        self.assertEqual(self.text(), "new\n")
        self.assertEqual(self.save("new\n")[0], 200, "the same save again, after its answer got lost")

    def test_full_drive(self):
        PM.free_space = lambda fd: 1000
        with self.assertRaises(PM.Fail):
            self.save("x" * 5000)
        self.assertEqual(self.text(), "the old text\n")

    def test_write_fails_half_way(self):
        calls = []

        def broken(fd, data):
            calls.append(1)
            if len(calls) == 1:
                os.write(fd, bytes(data)[:3])
                raise OSError(errno.ENOSPC, "No space left on device")
            return self.write(fd, data)
        PM.write_all = broken
        with self.assertRaises(PM.Fail) as c:
            self.save("something else\n")
        self.assertIn("as it was", str(c.exception.args))
        self.assertEqual(self.text(), "the old text\n")

    def test_changed_meanwhile(self):
        with self.assertRaises(PM.Fail):
            self.save("mine\n", was="what I opened\n")
        self.assertEqual(self.text(), "the old text\n")


class Leftovers(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(dir=TMP)
        self.fd = os.open(self.d, os.O_RDONLY | os.O_DIRECTORY)

    def tearDown(self):
        os.close(self.fd)

    def folder(self, name, age):
        p = os.path.join(self.d, name)
        os.makedirs(os.path.join(p, "sub"))
        with open(os.path.join(p, "sub", "f"), "w") as fh:
            fh.write("x")
        os.utime(p, (time.time() - age,) * 2)
        return p

    def test_only_old_unused_ones(self):
        old = self.folder(".a.pfm-part-0123456789abcdef", 90000)
        new = self.folder(".b.pfm-part-0123456789abcdef", 60)
        mine = self.folder("a.pfm-part-0123456789abcdef", 90000)
        used = self.folder(".c.pfm-part-0123456789abcdef", 90000)
        k = os.open(used, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(k, fcntl.LOCK_SH)
        PM.gc_parts(self.fd)
        self.assertEqual([os.path.exists(x) for x in (old, new, mine, used)], [False, True, True, True])
        os.close(k)
        PM.gc_parts(self.fd)
        self.assertFalse(os.path.exists(used))


class Mounted(unittest.TestCase):
    """A made-up list of mounts: nothing is really mounted."""

    def setUp(self):
        self.d = tempfile.mkdtemp(dir=TMP)
        self.fd = os.open(self.d, os.O_RDONLY | os.O_DIRECTORY)
        self.open = open

    def tearDown(self):
        PM.__dict__.pop("open", None)
        os.close(self.fd)

    def mounts(self, *at):
        lines = b"".join(b"36 25 8:1 / " + os.fsencode(a).replace(b" ", b"\\040") + b" rw,relatime shared:1 - ext4 /dev/sda1 rw\n" for a in at)
        PM.open = lambda p, *a, **k: io.BytesIO(lines) if p == "/proc/self/mountinfo" else self.open(p, *a, **k)

    def test_finds_them(self):
        self.mounts("/", self.d + "/my files/usb stick", self.d + "/my files2")
        self.assertEqual(PM.mounted_in(self.fd, "my files"), [("sda1", self.d + "/my files/usb stick", "/usb stick")])
        self.assertEqual(PM.mounted_in(self.fd, "my files2"), [("sda1", self.d + "/my files2", "")])
        self.assertEqual(PM.mounted_in(self.fd, "my"), [])

    def test_delete_is_refused(self):
        os.makedirs(os.path.join(self.d, "a", "usb"))
        f = os.path.join(self.d, "a", "usb", "photo.jpg")
        with open(f, "w") as fh:
            fh.write("x")
        h = PM.H.__new__(PM.H)
        h._json = lambda code, o, *a, **k: (code, o)
        h._note, h._track = {}, lambda **k: None
        what = {"p": os.path.relpath(self.d, TMP) + "/a", "recursive": True}
        self.mounts("/", self.d + "/a/usb")
        with self.assertRaises(PM.Fail) as c:
            h.api_delete(what)
        self.assertIn("sda1", str(c.exception.msg))
        self.assertEqual(c.exception.extra["mounted"], [{"at": self.d + "/a/usb", "p": what["p"] + "/usb", "in": self.d + "/a"}])
        self.assertTrue(os.path.exists(f))
        self.mounts("/")
        self.assertEqual(h.api_delete(what)[0], 200)
        self.assertFalse(os.path.exists(os.path.join(self.d, "a")))


if __name__ == "__main__":
    unittest.main()
