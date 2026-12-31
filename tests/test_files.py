#!/usr/bin/env python3
"""Checks that saving never loses the old text or changes its line ends, that only abandoned half-made copies are cleared
away, that deleting a folder never empties a drive mounted in it, and that odd names, dates and drives don't break anything.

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


class LineEnds(unittest.TestCase):
    """The editor in the browser only knows \\n."""

    def check(self, old, text, want):
        self.assertEqual(PM.keep_line_ends(old, text), want)

    def test_kept(self):
        self.check(b"a\r\nb\r\n", "a\nX\nb\n", b"a\r\nX\r\nb\r\n")
        self.check(b"a\nb\n", "a\nX\nb\n", b"a\nX\nb\n")
        self.check(b"a\r\nb", "a\nb\nc", b"a\r\nb\r\nc")
        self.check(b"a\r\nb\nc\r\nd\r\n", "a\nb\nc\nd\nnew\n", b"a\r\nb\nc\r\nd\r\nnew\r\n")
        self.check(b"", "a\nb\n", b"a\nb\n")

    def test_nothing_changed(self):
        for old in (b"a\r\nb\r\n", b"a\r\n\r\nb", b"x\ny\r\nz", b"\r\n", b"a\rb\r"):
            self.check(old, old.decode().replace("\r\n", "\n").replace("\r", "\n"), old)


class Names(unittest.TestCase):
    def test_backslash_is_part_of_the_name(self):
        self.assertEqual(PM.clean_rel("dir/a\\b"), ["dir", "a\\b"])

    def test_bytes_that_are_not_utf8(self):
        self.assertEqual(PM._zip_name("d\udce9/\u00e9\udcff.txt"), "d%E9/\u00e9%FF.txt")
        h = PM.H.__new__(PM.H)
        h.path = "/api/info?p64=YmFk_y50eHQ="
        self.assertEqual(h._q("p"), "bad\udcff.txt")

    def test_dates_a_zip_cannot_hold(self):
        for t in (-5, 0, 9e9):
            y = PM._zip_time(t)[0]
            self.assertTrue(1980 <= y <= 2107, y)


class Busy(unittest.TestCase):
    def test_a_move_that_has_to_wait_is_reported(self):
        """As many jobs run as may: what needs one more is named as failed, and nothing is lost."""
        src, dst = os.path.join(TMP, "from"), os.path.join(TMP, "to")
        os.makedirs(src)
        os.makedirs(dst)
        for n in ("one", "two"):
            with open(os.path.join(src, n), "w") as fh:
                fh.write(n)
        h = PM.H.__new__(PM.H)
        h._json = lambda code, o, *a, **k: (code, o)
        h._note, h._track = {}, lambda **k: None
        h._ip = lambda: "127.0.0.1"
        zips = dict(PM.zips)
        PM.zips.update({str(i): {"finished": 0} for i in range(PM.ZIP_MAX_RUNNING)})
        rename = PM.os.rename

        def other_drive(a, b, **k):
            if a == "two":
                raise OSError(errno.EXDEV, "another drive")
            return rename(a, b, **k)
        PM.os.rename = other_drive
        try:
            code, d = h.api_move({"p": "from", "items": ["one", "two"], "dest": "to"})
        finally:
            PM.os.rename = rename
            PM.zips.clear()
            PM.zips.update(zips)
        self.assertEqual((code, d["moved"], [f["name"] for f in d["failed"]]), (200, ["one"], ["two"]))
        self.assertTrue(os.path.exists(os.path.join(dst, "one")) and os.path.exists(os.path.join(src, "two")))


class Drives(unittest.TestCase):
    def test_where_an_extended_partition_ends(self):
        mbr = bytearray(512)
        mbr[446 + 16:446 + 32] = bytes([0, 0, 0, 0, 0xf, 0, 0, 0]) + (2048).to_bytes(4, "little") + (4096).to_bytes(4, "little")
        p = os.path.join(TMP, "mbr")
        with open(p, "wb") as fh:
            fh.write(mbr)
        self.assertEqual(PM._ext_end(p, 2048 * 512, 512), 6144 * 512 - 1)
        self.assertIsNone(PM._ext_end(p, 4096 * 512, 512))
        self.assertIsNone(PM._ext_end(p + "-gone", 0, 512))

    def test_a_drive_without_permissions(self):
        chmod = PM.os.fchmod

        def no(fd, mode):
            raise OSError(code, "no")
        PM.os.fchmod = no
        try:
            code = errno.EPERM
            PM.set_mode(3, 0o644)
            code = errno.EIO
            with self.assertRaises(OSError):
                PM.set_mode(3, 0o644)
        finally:
            PM.os.fchmod = chmod


class Answers(unittest.TestCase):
    def handle(self, sent, e):
        h, out = PM.H.__new__(PM.H), []
        h.command, h.close_connection = "GET", False
        h._host_ok = lambda: True
        h._route = lambda: ("api", "download")
        h._activity = lambda sub: None
        h._json = lambda code, o, *a, **k: out.append(code)

        def api(sub):
            h._code = 200 if sent else None
            raise e
        h._api = api
        log, PM.log = PM.log, lambda *a: None
        try:
            h._handle()
        finally:
            PM.log = log
        return out, h.close_connection

    def test_an_error_during_a_download_ends_it(self):
        """An error message must not end up inside the file."""
        self.assertEqual(self.handle(True, OSError(errno.EIO, "gone")), ([], True))
        self.assertEqual(self.handle(True, PM.Fail(500, "x")), ([], True))

    def test_an_error_before_it_is_told(self):
        self.assertEqual(self.handle(False, PM.Fail(404, "x"))[0], [404])
        self.assertEqual(self.handle(False, OSError(errno.EACCES, "x"))[0], [403])
        self.assertEqual(self.handle(False, ValueError("x"))[0], [500])


class Backups(unittest.TestCase):
    def test_ssh_backups_kept(self):
        was = PM.SSH_BACKUPS, PM._ssh_files
        PM.SSH_BACKUPS = os.path.join(TMP, "ssh")
        os.makedirs(PM.SSH_BACKUPS)
        PM._ssh_files = lambda: {PM.SSH_MAIN: (b"Port 22\n", 0o644)}
        try:
            for i in range(35):
                open(os.path.join(PM.SSH_BACKUPS, "ssh-config-20200101-0000%02d.tar.gz" % i), "w").close()
            name = PM.ssh_backup()
            left = [b["name"] for b in PM.ssh_backups()]
        finally:
            PM.SSH_BACKUPS, PM._ssh_files = was
        self.assertEqual((len(left), left[0], left[-1]), (30, name, "ssh-config-20200101-000006.tar.gz"))


if __name__ == "__main__":
    unittest.main()
