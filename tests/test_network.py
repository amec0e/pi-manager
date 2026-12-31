#!/usr/bin/env python3
"""Checks that the Network page never calls a port safer than the firewall makes it.

    python3 tests/test_network.py

Needs nothing but python3 and changes nothing: the firewall, the sockets and the addresses are made up
(examples, and a well-known public DNS server as "a public address").
"""
import atexit
import importlib.util
import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import unittest

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True


def load():
    tmp = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, tmp, True)
    with open(os.path.join(tmp, "config.json"), "w") as fh:
        json.dump({"root": tmp, "state_dir": tmp}, fh)
    os.environ["PFM_CONFIG"] = os.path.join(tmp, "config.json")
    spec = importlib.util.spec_from_file_location("pm_server", os.path.join(TOP, "filemanager-server.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


PM = load()
PRIV4 = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"]
LAN = ["ufw allow from %s comment 'Pi-Manager: private networks'" % n for n in PRIV4 + ["fc00::/7", "fe80::/10"]]
HOME, PUB4, PUB6 = "192.168.1.10", "1.1.1.1", "2606:4700::1111"


def hex4(a):
    return "%08X" % struct.unpack("<I", socket.inet_aton(a))[0]


def dump(ports, addrs=(HOME,), extra=()):
    socks, owners = [], {}
    for i, p in enumerate(ports):
        port, name = p[0], p[1] if len(p) > 1 else "prog"
        v6 = len(p) > 2 and p[2]
        socks.append(["tcp6" if v6 else "tcp", "0A", "0" * 32 if v6 else hex4("0.0.0.0"), port, "0" * 32 if v6 else hex4("0.0.0.0"), 0, 100 + i, 0])
        owners[str(100 + i)] = [1000 + i, name, "", 0]
    for i, name in enumerate(extra):                  # a program with only an outgoing connection
        socks.append(["tcp", "01", hex4(HOME), 40000 + i, hex4("203.0.113.9"), 443, 900 + i, 0])
        owners[str(900 + i)] = [2000 + i, name, "", 0]
    info = [{"local": a, "prefixlen": 64 if ":" in a else 24, "family": "inet6" if ":" in a else "inet"} for a in addrs]
    return {"sockets": socks, "owners": owners, "dev": {}, "wifi": {}, "gw": {}, "root": True,
            "ifaces": [{"ifname": "eth0", "link_type": "ether", "operstate": "UP", "flags": ["UP"], "addr_info": info}]}


def fw(rules, **kw):
    return dict({"ufw": True, "active": True, "incoming": "deny", "outgoing": "allow", "rows": [], "added": list(rules), "ipv6": True,
                 "other": [], "docker": False, "error": None}, **kw)


def plan(ports, rules, addrs=(HOME,), extra=(), **kw):
    return PM.net_plan(dump(ports, addrs, extra), fw(rules, **kw), "192.168.1.20")


def reach(rules, port=80, addrs=(HOME,), name="prog", **kw):
    return plan([(port, name)], rules, addrs, **kw)["listen"][0]


def titles(p, *levels):
    return [a["title"] for a in p["alerts"] if a["level"] in levels]


class Reach(unittest.TestCase):
    def test_private_only(self):
        self.assertEqual(reach(LAN)["reach"], "lan-fw")
        self.assertEqual(reach([])["reach"], "fw-local")

    def test_rules_that_let_anyone_in(self):
        for rule in ("ufw allow 80/tcp", "ufw allow 80", "ufw limit 80/tcp", "ufw allow 70:90/tcp", "ufw allow in on eth0",
                     "ufw allow in on eth0 to any port 80", "ufw allow from any port 53", "ufw allow to 192.168.1.10",
                     "ufw allow proto tcp from any to any port 80,443 comment 'from the shop'"):
            r = reach(LAN + [rule])
            self.assertEqual((r["reach"], r["rules"]), ("any", [rule]), rule)
            self.assertEqual(reach(LAN + [rule], addrs=(PUB4,))["reach"], "internet", rule)

    def test_rules_about_something_else(self):
        for rule in ("ufw allow 81/tcp", "ufw allow 80/udp", "ufw allow out 80/tcp", "ufw allow in on wg0", "ufw allow in on docker0",
                     "ufw route allow 80/tcp", "ufw deny 80/tcp comment 'allow 80'"):
            self.assertEqual(reach(LAN + [rule])["reach"], "lan-fw", rule)

    def test_application_profiles(self):
        with tempfile.TemporaryDirectory() as t:
            with open(os.path.join(t, "web"), "w") as fh:
                fh.write("[Lighttpd Full]\ntitle=x\ndescription=x\nports=80,443/tcp|53/udp\n")
            old, PM.UFW_APPS = PM.UFW_APPS, t
            try:
                self.assertEqual(reach(LAN + ["ufw allow 'Lighttpd Full'"])["reach"], "any")
                self.assertEqual(reach(LAN + ["ufw allow 'Lighttpd Full'"], port=22)["reach"], "lan-fw")
                self.assertEqual(reach(LAN + ["ufw allow 'Who Knows'"])["reach"], "any")       # not known: never called safe
            finally:
                PM.UFW_APPS = old

    def test_order_counts(self):
        self.assertEqual(reach(["ufw deny 80/tcp", "ufw allow 80/tcp"] + LAN)["reach"], "fw-local")
        self.assertEqual(reach(["ufw allow in on eth0", "ufw deny 80/tcp"])["reach"], "any")
        self.assertEqual(reach(["ufw allow from 192.168.1.40 to any port 80 proto tcp", "ufw deny 80/tcp"] + LAN)["reach"], "fw-ips")
        self.assertEqual(reach(LAN + ["ufw allow from 192.168.1.40 to any port 80 proto tcp"])["reach"], "lan-fw")

    def test_addresses_that_are_not_private(self):
        r = reach(LAN + ["ufw allow from 203.0.113.0/24"])
        self.assertEqual((r["reach"], r["out"]), ("fw-out", True))
        r = reach(["ufw allow from 203.0.113.5 to any port 80 proto tcp"])
        self.assertEqual((r["reach"], r["out"]), ("fw-ips", True))
        self.assertTrue(any("aren't private" in t for t in titles(plan([(80,)], LAN + ["ufw allow from 0.0.0.0/1"]), "info")))

    def test_docker_goes_round_the_firewall(self):
        r = reach(LAN, name="docker-proxy", docker=True)
        self.assertEqual((r["reach"], r["dock"]), ("lan", True))
        self.assertEqual(reach(LAN, name="docker-proxy", docker=True, addrs=(PUB4,))["reach"], "internet")

    def test_firewall_off_or_open(self):
        self.assertEqual(reach(LAN + ["ufw allow 80/tcp"], active=False)["reach"], "lan")
        self.assertEqual(reach([], incoming="allow")["reach"], "lan")
        self.assertEqual(reach(LAN, active=False, addrs=(PUB4,))["reach"], "internet")
        r = plan([(80, "prog", True)], [], (HOME, PUB6), active=False)
        self.assertTrue(r["listen"][0]["six"])
        self.assertIn("The Pi has a public IPv6 address", titles(r, "warn"))


class Alerts(unittest.TestCase):
    def test_public_address(self):
        self.assertTrue(titles(plan([(80,)], [], (PUB4,), active=False), "bad"))
        self.assertFalse(titles(plan([(80,)], LAN, (PUB4,)), "bad"))
        self.assertTrue(titles(plan([(80,)], LAN + ["ufw allow 80/tcp"], (PUB4,)), "bad"))
        self.assertFalse(titles(plan([(80,)], ["ufw allow from 192.168.1.0/24 to any port 80 proto tcp"], (PUB4,)), "bad"))

    def test_ipv6_off_means_blocked(self):
        p = plan([(80,)], LAN[:4], (HOME, PUB6), ipv6=False)
        self.assertIn("The firewall blocks all IPv6", titles(p, "info"))
        self.assertFalse(titles(p, "warn", "bad"))

    def test_tunnels(self):
        p = plan([(80,)], LAN, extra=("cloudflared", "tailscaled"))
        self.assertEqual(p["tunnels"], ["Cloudflare Tunnel"])
        self.assertTrue(any("Tailscale" in t for t in titles(p, "info")))
        self.assertEqual(plan([(80,)], LAN, extra=("curl", "ngrokker"))["tunnels"], [])


class Router(unittest.TestCase):
    def ask(self, out):
        old = PM.tool, PM.subprocess.run
        PM.tool = lambda n: "/usr/bin/" + n
        PM.subprocess.run = lambda *a, **k: PM.subprocess.CompletedProcess(a, 0, out.encode())
        try:
            return PM.upnp_list()
        finally:
            PM.tool, PM.subprocess.run = old

    def test_answers(self):
        head = "Found valid IGD : http://192.168.1.1/\nLocal LAN ip address : 192.168.1.10\nExternalIPAddress = 198.51.100.7\n i protocol exPort->inAddr:inPort description remoteHost leaseTime\n"
        one = " 0 TCP  8080->192.168.1.10:80    'web' '' 0\n"
        end = "GetGenericPortMappingEntry() returned %s\n"
        r = self.ask(head + one + end % "713 (SpecifiedArrayIndexInvalid)")
        self.assertEqual((r["found"], len(r["mappings"]), r["cut"]), (True, 1, False))
        self.assertTrue(self.ask(head + end % "606 (Action not authorized)")["cut"])
        for none in ("No IGD UPnP Device found on the network !", "No valid UPNP Internet Gateway Device found."):
            self.assertFalse(self.ask(none)["found"])
        for odd in ("", "upnpDiscover() error code=-1"):
            with self.assertRaises(PM.Fail):
                self.ask(odd)


if __name__ == "__main__":
    unittest.main()
