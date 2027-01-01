#!/usr/bin/env python3
"""Checks that Pi-Manager never removes, or suggests removing, a package it or anything else still needs.

    python3 tests/test_packages.py

Needs nothing but python3 and bash, and changes nothing: apt and dpkg are replaced by small stand-ins in a temporary folder.
Run it before every release. It fails when
  - a line anywhere removes a package, or tells people to, without going through pkg_ok in setup.sh;
  - pkg_ok would allow a package Pi-Manager uses, or one that takes others with it;
  - the server runs a program whose package the Versions card doesn't list.
"""
import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(name):
    with open(os.path.join(TOP, name), encoding="utf-8") as fh:
        return fh.read()


SETUP, UNINSTALL, SERVER = read("setup.sh"), read("uninstall.sh"), read("filemanager-server.py")
TREE = ast.parse(SERVER)


def constant(name):
    for n in TREE.body:
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == name:
            return ast.literal_eval(n.value)
    raise AssertionError("%s isn't in filemanager-server.py any more: this test and setup.sh read it" % name)


LISTED = [c[0] for c in constant("COMPONENTS")]


def shell_func(text, name):
    m = re.search(r"(?m)^%s\(\) \{.*?(?:^\}|\}$)" % re.escape(name), text, re.S)
    if not m:
        raise AssertionError("%s() is gone" % name)
    return m.group(0)


class NoUncheckedRemoval(unittest.TestCase):
    """Every removal, and every hint to remove something, goes through the check."""
    REMOVES = re.compile(r"\b(?:apt|apt-get|aptitude|dpkg)\b[^\n#]{0,120}?(?:\bremove\b|\bpurge\b|\bautoremove\b|\s-r\b|\s-P\b|--purge\b)")

    def leftover(self, text, allowed):
        for a in allowed:
            self.assertIn(a, text, "this test's list of checked places is out of date")
            text = text.replace(a, "")
        return [x.strip()[:160] for x in text.splitlines() if self.REMOVES.search(x) and not x.lstrip().startswith("#")]

    def test_setup(self):
        allowed = [shell_func(SETUP, f) for f in ("pkg_extra", "pkg_remove", "pkg_hint")]
        allowed += ["grep 'apt remove gdisk' \"$ETC_DIR/cleaned.json\"",             # reads what 2.28.0 wrote
                    'so \\"apt autoremove\\" leaves them:$MARK_"']                    # says what marking is for
        self.assertEqual(self.leftover(SETUP, allowed), [])

    def test_the_checks_are_used(self):
        for f in ("pkg_remove", "pkg_hint"):
            self.assertRegex(shell_func(SETUP, f), r"\{ pkg_ok \"\$@\" && ", f + " has to ask pkg_ok first")

    def test_uninstall(self):
        a = UNINSTALL.index('if X_="$(pkg_extra $PFM_INSTALLED_PKGS)"; then')
        hint = '[ -n "$X_" ] || echo "Nothing else installed needs them. To remove them: sudo apt remove $(echo $PFM_INSTALLED_PKGS)"'
        self.assertGreater(UNINSTALL.index(hint), a)
        self.assertEqual(self.leftover(UNINSTALL, [
            shell_func(UNINSTALL, "pkg_extra"), hint, "apt would also remove: $X_", 'so \\"apt autoremove\\" leaves them. To undo that:']), [])
        self.assertEqual(shell_func(UNINSTALL, "pkg_extra"), shell_func(SETUP, "pkg_extra"))

    def test_server_and_pages(self):
        for f in ["filemanager-server.py", "README.md"] + ["static/" + x for x in sorted(os.listdir(os.path.join(TOP, "static")))]:
            if f.endswith((".py", ".md", ".js", ".html")):
                self.assertEqual(self.leftover(read(f), []), [], f)
        for n in ast.walk(TREE):                                                     # ["apt-get", ..., "remove", ...]
            if isinstance(n, ast.List):
                v = [e.value for e in n.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                if v and v[0] in ("apt", "apt-get", "dpkg"):
                    self.assertFalse(set(v) & {"remove", "purge", "autoremove", "--purge", "-r", "-P"}, "line %d" % n.lineno)


class TheCheckItself(unittest.TestCase):
    """pkg_ok with a stand-in apt that answers like the systems people have."""

    def ask(self, func, pkgs, apt, listed=None):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "apt-get"), "w") as fh:
                fh.write('#!/bin/sh\necho "$*" >> "%s/log"\n%s\n' % (d, apt))
            os.chmod(os.path.join(d, "apt-get"), 0o755)
            script = "set -Eeuo pipefail\nPM_PKGS=%s\n" % ("'%s'" % "\n".join(LISTED if listed is None else listed))
            script += "\n".join(shell_func(SETUP, f) for f in ("pkg_extra", "pkg_ok", "pkg_remove", "pkg_hint"))
            script += "\n%s %s\n" % (func, " ".join(pkgs))
            r = subprocess.run(["bash", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                               env={"PATH": d + ":/usr/sbin:/usr/bin:/sbin:/bin"})
            self.assertEqual(r.stderr, "")
            log = ""
            if os.path.exists(os.path.join(d, "log")):
                with open(os.path.join(d, "log")) as fh:
                    log = fh.read()
            return r.returncode, r.stdout.strip(), [x for x in log.splitlines() if " -s " not in " " + x + " "]

    ALONE = 'echo "Reading package lists..."; echo "Remv gdisk [1.0.9-2.1]"'
    DEBIAN12 = 'echo "Remv udisks2 [2.9.4-4]"; echo "Remv libblockdev-part2 [2.28-2]"; echo "Remv gdisk [1.0.9-2.1]"'

    def test_takes_nothing_else(self):
        self.assertEqual(self.ask("pkg_hint", ["gdisk"], self.ALONE), (0, "sudo apt remove gdisk", []))
        rc, _out, real = self.ask("pkg_remove", ["gdisk"], self.ALONE)
        self.assertEqual((rc, len(real)), (0, 1))
        self.assertNotIn("autoremove", real[0])

    def test_takes_others_with_it(self):                  # gdisk on Debian 12 takes udisks2
        for f in ("pkg_ok", "pkg_hint", "pkg_remove"):
            rc, out, real = self.ask(f, ["gdisk"], self.DEBIAN12)
            self.assertEqual((rc != 0, out, real), (True, "", []), f)
        self.assertEqual(self.ask("pkg_extra", ["gdisk"], self.DEBIAN12)[1], "udisks2 libblockdev-part2")

    def test_brings_something_in(self):
        self.assertNotEqual(self.ask("pkg_ok", ["gdisk"], self.ALONE + '; echo "Inst other (1)"')[0], 0)

    def test_what_pi_manager_uses(self):
        for p in LISTED:
            self.assertNotEqual(self.ask("pkg_ok", [p], 'echo "Remv %s [1]"' % p)[0], 0, p)

    def test_not_sure(self):
        self.assertNotEqual(self.ask("pkg_ok", ["gdisk"], "exit 100")[0], 0, "apt couldn't say")
        self.assertNotEqual(self.ask("pkg_ok", ["gdisk"], self.ALONE, listed=[])[0], 0, "no list of what Pi-Manager uses")


class VersionsCard(unittest.TestCase):
    """Every program the server runs comes from a package on the Versions card, or from the base system."""
    BASE = set("apt-get apt-cache dpkg dpkg-query bash sh env nologin login chmod chown dd id install mkdir mv rm stat sync yes cat cp ln ls "
               "true test tar gzip systemctl systemd-run systemd-inhibit journalctl loginctl timedatectl udevadm hostname sleep setsid "
               "adduser useradd usermod passwd kill dmesg uname vcgencmd rpi-eeprom-update modprobe".split())
    FROM = {"parted": "parted", "partprobe": "parted", "lsblk": "util-linux", "blkid": "util-linux", "wipefs": "util-linux", "blockdev": "util-linux",
            "unshare": "util-linux", "partx": "util-linux", "findmnt": "util-linux", "flock": "util-linux", "fstrim": "util-linux",
            "mount": "mount", "umount": "mount", "losetup": "mount", "mkfs.vfat": "dosfstools", "fsck.fat": "dosfstools",
            "mkfs.exfat": "exfatprogs", "mkfs.ntfs": "ntfs-3g", "ntfsresize": "ntfs-3g", "ntfsfix": "ntfs-3g", "resize2fs": "e2fsprogs",
            "e2fsck": "e2fsprogs", "e2image": "e2fsprogs", "mkfs.ext4": "e2fsprogs", "debugfs": "e2fsprogs", "dumpe2fs": "e2fsprogs", "tune2fs": "e2fsprogs",
            "udisksctl": "udisks2", "curl": "curl", "ufw": "ufw", "upnpc": "miniupnpc", "nft": "nftables", "ip": "iproute2", "ss": "iproute2",
            "iw": "iw", "sshd": "openssh-server", "ssh": "openssh-client", "ssh-keygen": "openssh-client", "xz": "xz-utils", "zstd": "zstd", "7z": "7zip", "7zz": "7zip",
            "7za": "7zip", "openssl": "openssl", "lighttpd": "lighttpd", "python3": "python3", "gpg": "gnupg"}
    # only looked for or used when they happen to be there, and Pi-Manager does the same without them
    EXTRA = {"pigz", "dockerd", "fdisk", "iwgetid"}
    RUNNERS = {"run", "Popen", "check_output", "run_root", "popen_root", "_sd_run", "_cmd", "tool", "_apt", "_apt_text"}

    def test_every_program_is_listed(self):
        used = {}
        for n in ast.walk(TREE):
            if isinstance(n, ast.Call) and n.args and getattr(n.func, "id", getattr(n.func, "attr", "")) in self.RUNNERS:
                a = n.args[0]
                for x in ast.walk(a) if isinstance(a, ast.IfExp) else [a]:
                    e = x.elts[0] if isinstance(x, ast.List) and x.elts else x if x is a else None
                    if isinstance(e, ast.Constant) and isinstance(e.value, str) and re.match(r"[\w./-]+$", e.value):
                        used.setdefault(os.path.basename(e.value), n.lineno)
        self.assertGreater(len(used), 20)
        for prog, line in sorted(used.items()):
            if prog in self.BASE or prog in self.EXTRA:
                continue
            self.assertIn(prog, self.FROM, "line %d runs %s: add its package to COMPONENTS, and to this test" % (line, prog))
            self.assertIn(self.FROM[prog], LISTED, "%s (line %d) isn't on the Versions card" % (self.FROM[prog], line))

    def test_the_list_is_whole(self):
        self.assertEqual(sorted(set(LISTED)), sorted(LISTED))
        for pkg, label, role in constant("COMPONENTS"):
            self.assertTrue(pkg and label and role, pkg)
        self.assertFalse(set(constant("HELD_UP")) & set(LISTED))
        self.assertLessEqual(constant("OPTIONAL") | constant("ONLY_IF_HERE"), set(LISTED))
        self.assertFalse(constant("OPTIONAL") & constant("ONLY_IF_HERE"))

    def held_up(self, inst, deps):
        ns = {"re": re, "COMPONENTS": constant("COMPONENTS"), "HELD_UP": constant("HELD_UP")}
        f = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "_held_up"]
        exec(compile(ast.Module(body=f, type_ignores=[]), "server", "exec"), ns)       # that one function, nothing else of it
        return ns["_held_up"](inst, deps)

    def test_gdisk_is_shown_while_needed(self):
        inst = {"udisks2": "2.9.4-4", "libblockdev-part2": "2.28-2", "gdisk": "1.0.9-2.1"}
        deps = {"udisks2": "libblockdev-part2, dbus, parted, libc6 (>= 2.34)", "libblockdev-part2": "gdisk, parted, libc6 (>= 2.17)", "gdisk": "libc6 (>= 2.34)"}
        self.assertEqual(self.held_up(inst, deps), [("libblockdev-part2", ["udisks2"]), ("gdisk", ["libblockdev-part2"])])
        deps["libblockdev-part2"] = "parted, libfdisk1 (>= 2.31)"                      # newer systems don't need gdisk
        self.assertEqual(self.held_up(inst, deps), [("libblockdev-part2", ["udisks2"])])
        self.assertEqual(self.held_up({"gdisk": "1"}, {"gdisk": ""}), [])


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False, verbosity=1).result.wasSuccessful() else 1)
