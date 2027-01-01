#!/usr/bin/env python3
"""Checks how SD Imager reads the partitions in an image and changes them on a copy.

    python3 tests/test_images.py

The first part needs nothing but python3. The rest makes small images in a temporary folder and runs real jobs on them,
so it needs root, loop devices, e2fsprogs and dosfstools; it's skipped without them. It never opens a real drive.
"""
import atexit
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(TOP, "filemanager-server.py")
sys.dont_write_bytecode = True
TMP = tempfile.mkdtemp()
atexit.register(shutil.rmtree, TMP, True)
MIB = 1 << 20


def load():
    with open(os.path.join(TMP, "config.json"), "w") as fh:
        json.dump({"root": TMP, "state_dir": TMP}, fh)
    os.environ["PFM_CONFIG"] = os.path.join(TMP, "config.json")
    spec = importlib.util.spec_from_file_location("pm_server_images", SERVER)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


PM = load()


def table(parts, size, kind="msdos"):
    return {"table": kind, "size": size, "parts": [dict({"n": i + 1, "start": s * MIB, "size": z * MIB, "fs": "ext4", "can": "both", "min": MIB,
                                                         "used": z * MIB // 2, "dirty": False, "why": ""}, **k) for i, (s, z, k) in enumerate(parts)]}


def mbr(path, parts, size, sig=0xdeadbeef):
    """parts: (number, type, first sector, sectors)"""
    b = bytearray(512)
    struct.pack_into("<I", b, 440, sig)
    for n, t, a, c in parts:
        b[446 + (n - 1) * 16 + 4] = t
        struct.pack_into("<II", b, 446 + (n - 1) * 16 + 8, a, c)
    b[510:] = b"\x55\xaa"
    with open(path, "wb") as fh:
        fh.write(b)
        fh.truncate(size)


def read(path, mins=False):
    fd = os.open(path, os.O_RDONLY)
    try:
        return PM.img_layout(fd, mins)
    finally:
        os.close(fd)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class Plan(unittest.TestCase):
    def at(self, t, want):
        plan, end = PM.img_plan(t, {n: z * MIB for n, z in want.items()})
        return [(x["start"] / MIB, x["size"] / MIB) for x in plan], end / MIB

    def test_the_next_one_moves_along(self):
        t = table([(4, 256, {}), (260, 1000, {})], 2000 * MIB)
        self.assertEqual(self.at(t, {1: 512}), ([(4, 512), (516, 1000)], 1516))
        self.assertEqual(self.at(t, {1: 512, 2: 600}), ([(4, 512), (516, 600)], 1116))
        self.assertEqual(self.at(t, {2: 3000}), ([(4, 256), (260, 3000)], 3260))
        self.assertEqual(self.at(t, {}), ([(4, 256), (260, 1000)], 1260))

    def test_space_that_no_partition_uses_is_taken_first(self):
        t = table([(4, 100, {}), (204, 100, {}), (304, 100, {})], 404 * MIB)
        self.assertEqual(self.at(t, {1: 150})[0], [(4, 150), (204, 100), (304, 100)])
        self.assertEqual(self.at(t, {1: 250})[0], [(4, 250), (254, 100), (354, 100)])
        self.assertEqual(self.at(t, {1: 50})[0], [(4, 50), (154, 100), (254, 100)])     # the space between them stays as big
        self.assertEqual(self.at(t, {1: 50, 2: 150})[0], [(4, 50), (154, 150), (304, 100)])

    def test_an_odd_start_stays_aligned(self):
        t = table([(4, 41, {}), (48, 1000, {})], 1048 * MIB)
        t["parts"][0]["size"] = 85045 * 512                          # an old image: its first partition ends anywhere
        plan, _end = PM.img_plan(t, {1: 512 * MIB})
        self.assertEqual(plan[1]["start"] % MIB, 0)
        self.assertGreaterEqual(plan[1]["start"], plan[0]["start"] + plan[0]["size"])

    def test_they_never_overlap(self):
        t = table([(1, 10, {}), (13, 7, {}), (20, 30, {}), (55, 9, {})], 64 * MIB)
        for a in (1, 9, 10, 11, 12, 13, 40):
            for b in (1, 6, 7, 8, 30):
                for c in (1, 29, 30, 34, 35, 36, 80):
                    plan, end = PM.img_plan(t, {1: a * MIB, 2: b * MIB, 3: c * MIB})
                    for x, y in zip(plan, plan[1:]):
                        self.assertLessEqual(x["start"] + x["size"], y["start"], (a, b, c))
                    self.assertEqual(end, plan[-1]["start"] + plan[-1]["size"])

    def test_what_is_refused(self):
        t = table([(4, 256, {"can": "grow"}), (260, 1000, {"min": 300 * MIB}), (1260, 10, {"can": "", "why": "it's swap space"})], 1270 * MIB)
        PM.img_check(t, {1: 512 * MIB, 2: 300 * MIB, 3: 10 * MIB})
        for want in ({1: 128 * MIB}, {2: 299 * MIB}, {3: 11 * MIB}, {4: MIB}, {2: 400 * MIB + 512}, {2: 3 << 40}):
            with self.assertRaises(PM.Fail):
                PM.img_check(t, want)


class Table(unittest.TestCase):
    def setUp(self):
        self.p = os.path.join(TMP, "t.img")

    def refused(self, word):
        with self.assertRaises(PM.Fail) as c:
            read(self.p)
        self.assertIn(word, c.exception.msg)

    def test_mbr(self):
        mbr(self.p, [(1, 0x0c, 8192, 2048), (2, 0x83, 10240, 4096)], 16 * MIB)
        t = read(self.p)
        self.assertEqual((t["table"], t["why"], t["id"]), ("msdos", "", "deadbeef"))
        self.assertEqual([(p["n"], p["start"], p["size"], p["id"]) for p in t["parts"]],
                         [(1, 4 * MIB, MIB, "deadbeef-01"), (2, 5 * MIB, 2 * MIB, "deadbeef-02")])
        self.assertTrue(all(p["used"] is None and p["can"] == "" and p["why"] for p in t["parts"]))        # nothing in them: not guessed

    def test_not_an_image(self):
        with open(self.p, "wb") as fh:
            fh.write(b"hello")
        self.refused("no partition table")
        mbr(self.p, [], MIB)
        self.refused("no partitions")
        mbr(self.p, [(1, 0x83, 2048, 1 << 20)], 4 * MIB)
        self.refused("cut short")
        mbr(self.p, [(1, 0x83, 2048, 4096), (2, 0x83, 4096, 2048)], 16 * MIB)
        self.refused("overlap")
        mbr(self.p, [(1, 0xee, 1, 4096)], 16 * MIB)
        self.refused("damaged")

    def test_extended(self):
        mbr(self.p, [(1, 0x83, 2048, 2048), (2, 0x05, 4096, 16384)], 16 * MIB)
        with open(self.p, "r+b") as fh:                              # 5 is in the first small table, 6 in the one it points to
            for at, e in ((4096, [(0x83, 2048, 2048), (0x05, 6144, 4096)]), (10240, [(0x83, 2048, 2048)])):
                b = bytearray(512)
                for i, (t, a, c) in enumerate(e):
                    b[446 + i * 16 + 4] = t
                    struct.pack_into("<II", b, 446 + i * 16 + 8, a, c)
                b[510:] = b"\x55\xaa"
                fh.seek(at * 512)
                fh.write(b)
        t = read(self.p)
        self.assertEqual([(p["n"], p["start"] // 512) for p in t["parts"]], [(1, 2048), (5, 6144), (6, 12288)])
        self.assertIn("extended", t["why"])

    def test_the_fingerprint(self):
        mbr(self.p, [(1, 0x83, 2048, 2048)], 4 * MIB)
        a = read(self.p)["fp"]
        self.assertEqual(a, read(self.p)["fp"])
        st = os.stat(self.p)
        with open(self.p, "r+b") as fh:
            fh.seek(3 * MIB)
            fh.write(b"x")
        os.utime(self.p, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
        self.assertNotEqual(a, read(self.p)["fp"])


def can_run():
    if os.geteuid() or not all(PM.tool(x) for x in ("losetup", "mkfs.ext4", "mkfs.vfat", "resize2fs", "e2image", "parted")):
        return False
    p = subprocess.run(["losetup", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p.returncode == 0


@unittest.skipUnless(can_run(), "needs root, loop devices, e2fsprogs and dosfstools")
class Jobs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """A small "card": 40 MB of boot files, 200 MB of system with files in it, 20 MB that no partition uses."""
        cls.dir = os.path.join(TMP, "jobs")
        os.makedirs(cls.dir)
        cls.src = os.path.join(TMP, "master.img")
        mbr(cls.src, [(1, 0x0c, 8192, 40 * 2048), (2, 0x83, 8192 + 40 * 2048, 200 * 2048)], 264 * MIB)
        tree = os.path.join(TMP, "tree")
        os.makedirs(tree + "/etc/systemd/system")
        os.makedirs(tree + "/usr/lib/systemd")
        for i in range(300):
            with open(tree + "/f%d" % i, "wb") as fh:
                fh.write(os.urandom(1 + i * 997))
        os.link(tree + "/f7", tree + "/hard")
        os.symlink("/etc/passwd", tree + "/link")
        boot = os.path.join(TMP, "boot")
        cls.fs("mkfs.vfat", ["-F", "32", "-s", "1", "-n", "BOOTFS"], boot, 40)
        cls.fs("mkfs.ext4", ["-q", "-L", "rootfs", "-d", tree], boot + "2", 200)
        with open(cls.src, "r+b") as out:
            for f, at in ((boot, 4), (boot + "2", 44)):
                out.seek(at * MIB)
                with open(f, "rb") as fh:
                    shutil.copyfileobj(fh, out, MIB)
        cls.fat_file(cls.src, 4 * MIB, b"KERNEL8 IMG", os.urandom(3 * MIB + 77))

    @staticmethod
    def fs(tool, args, path, mb):
        with open(path, "wb") as fh:
            fh.truncate(mb * MIB)
        subprocess.run([PM.tool(tool)] + args + [path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @staticmethod
    def fat_file(path, at, name, data):
        """One file in the top folder of a FAT32 that was just made, without needing to mount it"""
        with open(path, "r+b") as fh:
            f = PM.fat32_info(fh.fileno(), at, 40 * MIB)
            n = -(-len(data) // (f["spc"] * 512))
            for i in range(f["nf"]):
                fh.seek(at + (f["rsv"] + i * f["fsz"]) * 512 + 12)
                fh.write(struct.pack("<%dI" % n, *(list(range(4, 3 + n)) + [0x0fffffff])))
            top = at + f["data"] * 512
            fh.seek(top)
            old = fh.read(512)
            free = next(i for i in range(0, 512, 32) if old[i] == 0)
            fh.seek(top + free)
            fh.write(name + b"\x20" + b"\0" * 14 + struct.pack("<HI", 3, len(data)))
            fh.seek(top + f["spc"] * 512)
            fh.write(data)
            fh.seek(at + f["info"] * 512 + 488)
            fh.write(struct.pack("<I", f["clusters"] - 1 - n))

    def setUp(self):
        self.img = os.path.join(self.dir, "card.img")
        subprocess.run(["cp", "--sparse=always", self.src, self.img], check=True)
        os.chmod(self.img, 0o640)
        self.t = read(self.img, True)
        self.was = sha(self.img)

    def tearDown(self):
        left = subprocess.run(["losetup", "-n", "-O", "BACK-FILE"], stdout=subprocess.PIPE).stdout.decode()
        self.assertNotIn(self.dir, left)
        self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".partial")], [])
        for n in os.listdir(self.dir):
            os.unlink(os.path.join(self.dir, n))

    def argv(self, **k):
        s = {"op": "edit", "img": ["jobs", "card.img"], "out": ["jobs", "new.img"], "fp": self.t["fp"], "sizes": {}, "uid": 1234, "gid": 1234}
        s.update(k)
        return [sys.executable, "-I", SERVER, "--sdimg-job", json.dumps(s)]

    def job(self, ok=True, **k):
        p = subprocess.run(self.argv(**k), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.stdout.decode()
        self.assertEqual(p.returncode, 0 if ok else 1, out[-3000:])
        return out

    def new(self):
        return read(os.path.join(self.dir, "new.img"))

    def test_used_and_free_add_up(self):
        for p in self.t["parts"]:
            self.assertEqual(p["used"] + p["free"], p["size"])
        self.assertEqual([p["can"] for p in self.t["parts"]], ["grow", "both"])
        self.assertGreater(self.t["parts"][0]["used"], 3 * MIB)
        self.assertLess(self.t["parts"][0]["used"], 5 * MIB)

    def test_both_change(self):
        self.job(sizes={"1": 100 * MIB, "2": 120 * MIB}, autoexpand=True)
        self.assertEqual(sha(self.img), self.was)
        t = self.new()
        self.assertEqual([(p["n"], p["start"] // MIB, p["size"] // MIB, p["id"], p["uuid"]) for p in t["parts"]],
                         [(1, 4, 100, "deadbeef-01", self.t["parts"][0]["uuid"]), (2, 104, 120, "deadbeef-02", self.t["parts"][1]["uuid"])])
        self.assertEqual(t["size"], 224 * MIB)
        st = os.stat(os.path.join(self.dir, "new.img"))
        self.assertEqual((stat.S_IMODE(st.st_mode), st.st_uid), (0o640, 1234))

    def test_it_can_tell_that_it_grows_by_itself(self):
        def grows(name):
            fd = os.open(os.path.join(self.dir, name), os.O_RDONLY)
            try:
                return PM.ext_grows(fd, img["parts"][1]["start"])
            finally:
                os.close(fd)
        img = self.t
        self.assertFalse(grows("card.img"))
        self.job(autoexpand=True)
        self.assertTrue(grows("new.img"))
        self.job(op="expand", extra=0)
        self.assertTrue(grows("card.img"))

    def test_bigger(self):
        self.job(sizes={"2": 900 * MIB})
        self.assertEqual([p["size"] // MIB for p in self.new()["parts"]], [40, 900])

    def test_smallest(self):
        self.job(sizes={"2": self.t["parts"][1]["min"]})
        self.assertLess(self.new()["size"], self.t["size"])

    def test_only_the_unused_end_is_cut(self):
        self.job(sizes={"2": 200 * MIB})
        self.assertEqual(self.new()["size"], 244 * MIB)

    def test_replace(self):
        with open(self.img + ".sha256", "w") as fh:
            fh.write("%s  card.img\n" % self.was)
        self.job(sizes={"1": 64 * MIB}, out=["jobs", "card.img"], replace=True)
        self.assertEqual(sorted(os.listdir(self.dir)), ["card.img", "card.img.sha256"])
        with open(self.img + ".sha256") as fh:
            self.assertEqual(fh.read().split()[0], sha(self.img))
        self.assertEqual(read(self.img)["parts"][0]["size"], 64 * MIB)

    def test_the_wrong_image_is_left_alone(self):
        for k in ({"fp": "0" * 32}, {"sizes": {"3": 64 * MIB}}, {"sizes": {"1": 8 * MIB}}, {"out": ["jobs", "card.img"]}):
            self.job(False, **dict({"sizes": {"1": 64 * MIB}}, **k))
            self.assertEqual((os.listdir(self.dir), sha(self.img)), (["card.img"], self.was))
        for op in ("shrink", "expand"):
            self.assertIn("changed since", self.job(False, op=op, extra=0, fp="0" * 32))
            self.assertEqual(sha(self.img), self.was)

    def test_not_shut_down_cleanly(self):
        subprocess.run([PM.tool("debugfs"), "-w", "-R", "ssv state 0", "%s?offset=%d" % (self.img, 44 * MIB)], check=True, stderr=subprocess.DEVNULL)
        t = read(self.img, True)
        self.assertTrue(t["parts"][1]["dirty"])
        self.assertEqual(t["parts"][1]["min"], self.t["parts"][1]["min"])
        self.assertIn("weren't compared one by one", self.job(sizes={"2": 150 * MIB}, fp=t["fp"]))

    def test_in_place(self):
        self.job(op="shrink", extra=0, to=100 * MIB, autoexpand=True)
        t = read(self.img)
        self.assertEqual((t["size"] // MIB, [p["size"] // MIB for p in t["parts"]]), (144, [40, 100]))

    def test_stopped(self):
        for wait in (0.25, 0.5, 0.8, 1.1, 1.5):
            p = subprocess.Popen(self.argv(sizes={"1": 100 * MIB, "2": 120 * MIB}), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            time.sleep(wait)
            p.send_signal(signal.SIGTERM)
            p.communicate(timeout=60)
            self.assertEqual(sha(self.img), self.was)
            if p.returncode == 0:                                    # it was done already: then it's all there
                self.assertEqual(self.new()["size"], 224 * MIB)
                os.unlink(os.path.join(self.dir, "new.img"))
            else:
                self.assertIn(p.returncode, (143, -15))              # (-15: before it had even started)
                self.assertEqual(os.listdir(self.dir), ["card.img"])


if __name__ == "__main__":
    unittest.main()
