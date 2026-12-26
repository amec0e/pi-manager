#!/usr/bin/env python3
# =============================================================================
#  Pi-Manager - small, password-protected file manager service (Python 3.7+, stdlib only)
#
#  Runs as your own Pi user and listens on 127.0.0.1 only; lighttpd forwards
#  https://<pi>/pi-manager/ to it (mod_proxy), restricts it to your LAN and forces HTTPS.
#  It can do what your user can do. Anything more needs "admin mode" (below).
#
#  Admin mode: the same program also runs as root with --admin (pi-manager-admin.service),
#  listening only on a unix socket that just this service may connect to. It does nothing until
#  it is given the separate ADMIN password (a salted hash in /var/www/html/pi-manager/conf/admin.json,
#  readable by root only, so this unprivileged service can't check or bypass it). A correct
#  admin password gives a 10-minute unlock token; while a session holds one, its file requests
#  are passed to the root service. /proc, /sys and /dev are always off limits, /boot and /run
#  can't be changed, and top-level folders can't be deleted or renamed.
#
#  Password: setup.sh stores only a salted
#  PBKDF2-SHA256 hash in /var/www/html/pi-manager/conf/auth.json (change it: sudo pi-manager-passwd).
#  A correct password gets a random session token (HttpOnly cookie; 12 h, or 30 days with
#  "remember me"). Only token hashes are kept on disk, and changing the password signs every
#  device out.
#
#  Every file operation walks the path one folder at a time with O_NOFOLLOW, so a symbolic
#  link can never lead outside (or around) the managed folder, even if it appears mid-request.
#
#  API (under <prefix>/api/):
#    GET  state                         {auth, csrf?, version, maxUpload}
#    POST login   {password, remember}  sets the session cookie
#    POST logout
#    GET  list?p=                       folder listing
#    GET  download?p=                   the file (attachment, Range supported)
#    GET  read?p=                       text for the editor (UTF-8, <= max_edit_bytes)
#    POST save    {p, content, hash, eol}
#    POST mkdir / mkfile {p, name}   delete {p, recursive}   rename {p, to}   chmod {p, mode}
#    POST upload/start {p, name, size, overwrite} -> {id, received, chunk}  (resumes a match)
#    PUT  upload/chunk?id=&offset=     body = next bytes; 409 {received} if not the next byte
#    POST upload/finish {id}   upload/cancel {id}
#    POST admin/unlock {password, once, system}   admin/lock     (once: for one change, the page locks it right after;
#                                         system: the system drives, for one backup or one Apply, ended as it starts)
#    GET  sysinfo                       dashboard: CPU, temperature, voltage, memory, disks, network
#    GET  term                          your terminals;  POST term/open {root, p, cols, rows}
#    GET  term/read?id=&from=           output from byte offset `from` (waits up to 20 s for more)
#    POST term/write {id, data}   term/resize {id, cols, rows}   term/close {id}
#    GET  net[?fresh=1]                  Network tab: ports, connections, firewall, warnings, fixes (with commands)
#    GET  net/upnp                      ports programs opened on the router (UPnP)
#    POST net/fix {id, sig}   GET net/job   run one fix (admin; refused if its commands changed); POST net/job {dismiss: id}
#  Writes need the X-PFM-CSRF header (returned at login and by /state).
# =============================================================================
import base64, errno, fcntl, grp, html, hashlib, hmac, http.client, json, os, pwd, re, secrets, select, signal, socket, stat, struct, subprocess, sys, termios, threading, time
import urllib.parse
import tarfile
import tempfile
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socketserver

VERSION = "2.27.7"
CONFIG_FILE = os.environ.get("PFM_CONFIG", "/var/www/html/pi-manager/conf/config.json")
ADMIN = "--admin" in sys.argv[1:]          # the root helper (see the top of this file)
ADMIN_MINUTES = 10
# a one-change unlock ends as soon as one of these has started its job (the job carries on to the end)
ONCE_ENDS = ("ventoy/start", "ventoy/download", "sdimg/start", "isoimager/start", "disk/apply", "versions/sdimager", "versions/isoimager",
             "versions/install", "versions/update", "versions/ventoy", "versions/self", "versions/refresh")
ONCE_SECONDS = 300      # a pop-up's one-change unlock: the page locks it as soon as the change is done; this is the backstop
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")

CHUNK = 8 << 20                    # upload piece size
SPARE = 256 << 20                  # always leave this much free
PART_RE = re.compile(r"^\..*\.pfm-part-[0-9a-f]{16}\Z", re.S)
NAME_BAD = re.compile(r"[\x00-\x1f\x7f/\\]")


def load_config():
    with open(CONFIG_FILE) as fh:
        c = json.load(fh)
    c.setdefault("prefix", "/pi-manager")
    c.setdefault("state_dir", "/var/lib/pi-manager")
    c.setdefault("auth_file", os.path.join(os.path.dirname(CONFIG_FILE), "auth.json"))
    c.setdefault("allowed_hosts", ["localhost"])
    c.setdefault("new_file_mode", 0o644)
    c.setdefault("new_dir_mode", 0o755)
    c.setdefault("home", "")
    c.setdefault("admin_socket", "/run/pi-manager-admin/admin.sock")
    c.setdefault("admin_file", os.path.join(os.path.dirname(CONFIG_FILE), "admin.json"))
    c.setdefault("svc_uid", -1)
    c.setdefault("idle_timeout", 1800)
    c.setdefault("session_hours", 12)
    c.setdefault("remember_days", 30)
    c.setdefault("max_edit_bytes", 2 << 20)
    c.setdefault("max_upload_mb", 0)     # 0 = no limit: only free space is checked
    c.setdefault("port", 8091)
    c.setdefault("terminal", True)       # the Terminal tab (false = turned off)
    c.setdefault("protected_drives", [])  # drive names (sda, nvme0n1, ...) the Storage tabs must never change
    c["prefix"] = "/" + c["prefix"].strip("/")
    return c


CFG = load_config()
ROOT = os.path.realpath(CFG["root"])
if not os.path.isdir(ROOT):
    sys.exit("pi-manager: the managed folder %r is missing" % CFG["root"])
WHOLE = ROOT == "/"                         # whole filesystem: some system folders get extra protection
NO_GO = {"proc", "sys", "dev"}              # never opened (kernel files; reading some can hang)
NO_WRITE = NO_GO | {"boot", "run"}          # never changed
STATE = CFG["state_dir"]
TOKEN_FILE = os.path.join(STATE, "sessions.json")
lock = threading.RLock()


def log(*a):
    print("pi-manager:", *a, file=sys.stderr, flush=True)


# ----------------------------------------------------------------------------- password
_recs = {}


def _hash_rec(path):
    try:
        st = os.stat(path)
    except OSError:
        _recs.pop(path, None)
        return None
    cached = _recs.get(path)
    if not cached or cached[0] != st.st_mtime_ns:
        rec = None
        try:
            with open(path) as fh:
                rec = json.load(fh)
            if rec.get("algo") != "pbkdf2_sha256" or not rec.get("salt") or not rec.get("hash"):
                rec = None
        except Exception:
            rec = None
        cached = _recs[path] = (st.st_mtime_ns, rec)
    return cached[1]


def auth_rec():
    return _hash_rec(CFG["auth_file"])


def password_ok(pw, rec=None):
    rec = rec or auth_rec()
    if not rec or not isinstance(pw, str) or len(pw) > 4096:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(rec["salt"]), int(rec.get("iter", 200000)))
    return hmac.compare_digest(dk.hex(), rec["hash"])


# brute force: per client 5 free tries, then 30 s doubling up to 15 min; 20 failures in 10 min locks everyone 30 s
fails, recent_fails, glock = {}, [], [0.0]
login_gate = threading.Lock()                       # password checks run one at a time (see login)
LOCK_BASE = 30


def locked_for(ip):
    now = time.time()
    f = fails.get(ip)
    return max(0, (f[1] if f else 0) - now, glock[0] - now)


def note_fail(ip):
    now = time.time()
    with lock:
        f = fails.setdefault(ip, [0, 0])
        f[0] += 1
        if f[0] >= 5:
            f[1] = now + min(30 * LOCK_BASE, LOCK_BASE * 2 ** min(f[0] - 5, 10))
        recent_fails.append(now)
        recent_fails[:] = [x for x in recent_fails if now - x < 600]
        if len(recent_fails) >= 20:
            glock[0] = now + LOCK_BASE
            recent_fails.clear()


# ----------------------------------------------------------------------------- sessions (only token hashes stored)
sessions = {}   # sha256(token) -> {exp, last, ver, csrf, remember}


def _th(t):
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def load_sessions():
    try:
        with open(TOKEN_FILE) as fh:
            d = json.load(fh)
        now = time.time()
        # A new version of Pi-Manager signs everyone out, so each device signs in again on a freshly loaded page
        # (not the old page's code talking to the new service).
        sessions.update({k: v for k, v in d.items() if v.get("exp", 0) > now and v.get("app") == VERSION})
    except Exception:
        pass


# -- file history: uploads and downloads that go through this app (the file system keeps no such record).
# Kept by the signed-in service only (the root helper reports what it did in an X-PFM-Track header).
# Keyed by path, checked against the inode, so a file replaced outside the app doesn't inherit another's history.
FLOG_FILE = os.path.join(STATE, "file-history.json")
FLOG_MAX = 20000
flog_lock = threading.Lock()
flog = None


def _flog():
    global flog
    if flog is None:
        try:
            with open(FLOG_FILE) as fh:
                d = json.load(fh)
            flog = {"since": float(d.get("since") or time.time()), "files": {k: v for k, v in (d.get("files") or {}).items() if isinstance(v, dict)}}
        except Exception:
            flog = {"since": time.time(), "files": {}}
    return flog


def _flog_save():
    f = _flog()["files"]
    if len(f) > FLOG_MAX:                                  # forget the files with the oldest activity
        for k in sorted(f, key=lambda k: max(f[k].get("up") or 0, f[k].get("last") or 0))[:len(f) - FLOG_MAX]:
            f.pop(k, None)
    tmp = FLOG_FILE + ".tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(flog, fh, separators=(",", ":"))
        os.replace(tmp, FLOG_FILE)
    except OSError as e:
        log("could not save the file history:", e)


def flog_apply(events):
    now = time.time()
    with flog_lock:
        f = _flog()["files"]
        for ev in events:
            if not isinstance(ev, dict):
                continue
            e, p = ev.get("e"), str(ev.get("p") or "")
            if not p:
                continue
            if e in ("up", "dl"):
                r = f.get(p)
                if not r or not _same(r, ev.get("dev"), ev.get("ino"), ev.get("bt")):
                    r = f[p] = {"dev": ev.get("dev"), "ino": ev.get("ino")}
                r["mt"] = ev.get("mt")
                if ev.get("bt"):
                    r["bt"] = ev.get("bt")
                if e == "up":
                    r["up"] = now
                else:
                    r["dl"] = int(r.get("dl") or 0) + 1
                    r["last"] = now
            elif e in ("mv", "rm"):
                to = str(ev.get("to") or "")
                for k in [k for k in f if k == p or k.startswith(p + "/")]:
                    r = f.pop(k)
                    if e == "mv" and to:
                        f[to + k[len(p):]] = r
        _flog_save()


def _same(r, dev, ino, bt):
    # the inode number alone isn't enough: a new file often gets the number of one just deleted
    return (r.get("dev"), r.get("ino")) == (dev, ino) and (not r.get("bt") or not bt or r.get("bt") == bt)


def flog_info(path, dev, ino, mtime, bt=None):
    """The history of one file, or None. A file moved outside the app is found again by its inode and time."""
    with flog_lock:
        fl = _flog()
        f = fl["files"]
        r = f.get(path)
        if r and not _same(r, dev, ino, bt):
            f.pop(path, None)                              # a different file has this name now
            r = None
        if not r:
            k = next((k for k, v in f.items() if v.get("mt") == mtime and _same(v, dev, ino, bt)), None)
            if k is not None:
                r = f[path] = f.pop(k)
                _flog_save()
        out = {"since": fl["since"]}
        if r:
            out.update(uploaded=r.get("up"), downloads=int(r.get("dl") or 0), lastDownload=r.get("last"))
        return out


_statx = None


def birth_time(dfd, name):
    """When the file was created, if the file system records it (ext4 does; FAT and older kernels may not)."""
    global _statx
    try:
        if _statx is None:
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            _statx = (libc.statx, ctypes) if hasattr(libc, "statx") else False
        if not _statx:
            return None
        fn, ctypes = _statx
        buf = ctypes.create_string_buffer(256)
        flags = 0x100 | 0x800 | (0x1000 if name == "" else 0)   # AT_SYMLINK_NOFOLLOW | AT_STATX_DONT_SYNC (| AT_EMPTY_PATH: dfd itself)
        if fn(ctypes.c_int(dfd), name.encode("utf-8", "surrogateescape"), ctypes.c_int(flags), ctypes.c_uint(0x800), buf) != 0:
            return None                                    # STATX_BTIME
        mask = struct.unpack_from("I", buf.raw, 0)[0]
        sec, nsec = struct.unpack_from("qI", buf.raw, 80)  # struct statx: stx_btime {tv_sec, tv_nsec} is at offset 80
        return sec * 1000000000 + nsec if mask & 0x800 and sec > 0 else None    # in nanoseconds
    except Exception:
        return None


def save_sessions():
    with lock:
        now = time.time()
        for k in [k for k, v in sessions.items() if v["exp"] <= now]:
            sessions.pop(k, None)
        data = json.dumps({k: {a: b for a, b in v.items() if not a.startswith("elev")} for k, v in sessions.items()})
    tmp = TOKEN_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(data)
    os.replace(tmp, TOKEN_FILE)


# ----------------------------------------------------------------------------- activity log
# Every change made through the page (and every sign-in, wrong password and admin unlock): who, what, when.
# Kept in the state folder, so it survives restarts and reloads; only admin mode can clear it.
ACT_FILE = os.path.join(STATE, "activity.jsonl")
ACT_MAX = 5000                                   # entries kept (the oldest go first)
act_lock = threading.Lock()
ACT_SKIP = {"upload/start", "upload/chunk", "zip/dismiss", "image/dismiss", "net/job", "versions/job", "isoimager/pick", "net/rule/preview",
            "admin/lock", "term/write", "term/resize", "term/close", "term/read", "activity/clear"}
ACT_VERB = {
    "save": "Saved", "mkdir": "Made the folder", "mkfile": "Made the file", "delete": "Deleted", "rename": "Renamed",
    "chmod": "Changed the permissions of", "chown": "Changed the owner of", "upload/finish": "Uploaded",
    "upload/cancel": "Cancelled an upload", "zip/start": "Compressed", "zipdl/prepare": "Downloaded as a zip:", "zip/cancel": "Cancelled a compress or extract",
    "unzip/start": "Extracted", "procs/signal": "Sent a signal to a process", "services/action": "Service",
    "storage/mount": "Mounted", "storage/unmount": "Unmounted", "storage/eject": "Ejected",
    "storage/bootfix": "Mounted the boot files from the drive the Pi runs from",
    "disk/table": "New partition table on", "disk/create": "New partition on", "disk/delete": "Deleted a partition on",
    "disk/format": "Formatted a partition on", "disk/flag": "Changed a partition flag on", "disk/resize": "Resized a partition on",
    "disk/apply": "Applied partition changes to", "image/cancel": "Stopped writing an image",
    "ventoy/download": "Downloaded Ventoy", "ventoy/start": "Set up a Ventoy USB on", "sdimg/start": "SD Imager",
    "isoimager/start": "ISOImager",
    "versions/refresh": "Refreshed the package lists", "versions/update": "Updated", "versions/install": "Installed",
    "versions/sdimager": "Installed SD Imager", "versions/isoimager": "Installed ISOImager", "versions/ventoy": "Updated Ventoy to", "versions/self": "Updated Pi-Manager to",
    "net/fix": "Network change", "net/rule": "Firewall change", "login": "Successful sign-in", "logout": "Signed out",
    "admin/unlock": "Unlocked admin mode", "term/spawn": "Opened a terminal",
}


def _act_path(p, name=None):
    p = str(p or "").strip("/")
    if name:
        p = (p + "/" if p else "") + str(name)
    return ("/" + p) if WHOLE else (p or "the top folder")


def act_describe(ep, d, resp):
    """A line for the activity log from the request and its answer (for the requests without their own)."""
    d = d if isinstance(d, dict) else {}
    resp = resp if isinstance(resp, dict) else {}
    verb = ACT_VERB.get(ep) or ep
    bits = []
    items = d.get("items") if isinstance(d.get("items"), list) else None
    if ep == "move":
        verb = "Copied" if d.get("copy") else "Moved"
    if ep == "rename" and d.get("p"):
        return "Renamed %s to %s" % (_act_path(d.get("p")), str(d.get("to") or "")[:120])
    if ep == "delete" and isinstance(d.get("p"), list):
        items = d.get("p")
    if ep == "isoimager/start" and items:               # Create: what was ticked, and the new ISO
        names = [_act_path(x) for x in items if isinstance(x, str)]
        bits.append(str(d.get("op") or ""))
        bits.append(", ".join(names[:3]) + (" and %d more" % (len(names) - 3) if len(names) > 3 else ""))
        bits.append("to " + _act_path(d.get("p"), d.get("name")))
        return (verb + " " + " ".join(b for b in bits if b)).strip()[:300]
    if items:
        names = [str(x.get("name") if isinstance(x, dict) else x) for x in items]
        bits.append(", ".join(names[:5]) + (" and %d more" % (len(names) - 5) if len(names) > 5 else ""))
        if d.get("p") is not None and not isinstance(d.get("p"), list):
            bits.append("in " + _act_path(d.get("p")))
    elif "p" in d and ep not in ("procs/signal",):
        bits.append(_act_path(d.get("p"), d.get("name") if ep in ("save", "mkdir", "mkfile") else None))
    if d.get("dest") is not None and ep in ("move", "zip/start"):
        bits.append("to " + _act_path(d.get("dest")))
    if ep in ("chmod",) and d.get("mode") is not None:
        bits.append("(%s)" % d.get("mode"))
    if ep in ("chown",) and (d.get("owner") or d.get("group")):
        bits.append("(%s)" % ":".join(str(x) for x in (d.get("owner") or "", d.get("group") or "")))
    for k in ("dev", "disk"):
        if d.get(k):
            bits.append("/dev/" + str(d[k]).replace("/dev/", "")[:40])
            break
    if ep == "procs/signal":
        bits.append("(%s to %s)" % (d.get("sig") or "term", resp.get("name") or ("PID %s" % d.get("pid"))))
    if ep == "services/action":
        bits.append("%s %s" % (d.get("action") or "", d.get("unit") or d.get("name") or ""))
    if ep in ("sdimg/start", "isoimager/start"):
        bits.append(str(d.get("op") or ""))
    if ep in ("versions/update", "versions/install") and isinstance(d.get("pkgs"), list):
        names = [str(x) for x in d["pkgs"][:8]]
        if ep == "versions/install":                    # the GitHub tools come as flags, not package names
            names += (["SD Imager"] if d.get("sdimager") is True else []) + (["ISOImager"] if d.get("isoimager") is True else [])
        else:                                           # Update all: the other parts come as versions
            names += ["%s %s" % (n, str(d[k])[:12]) for k, n in (("ventoy", "Ventoy"), ("sdimager", "SD Imager"), ("isoimager", "ISOImager"), ("self", "Pi-Manager"))
                      if isinstance(d.get(k), str)]
        bits.append(", ".join(names))
    if ep in ("versions/ventoy", "versions/self", "versions/sdimager", "versions/isoimager") and d.get("version"):
        bits.append(str(d["version"]))
    if ep in ("net/fix", "net/rule"):
        job = resp.get("job") if isinstance(resp.get("job"), dict) else {}
        title = resp.get("title") or job.get("title")
        if title:
            bits.append(": " + str(title))
    if ep == "disk/apply" and isinstance(d.get("ops"), list):
        bits.append("(%d changes)" % len(d["ops"]))
    if ep == "term/spawn":
        bits.append("(root)" if d.get("root") else "")
    txt = (verb + " " + " ".join(b for b in bits if b)).replace(" : ", ": ").strip()
    return txt[:300]


def _act_device(ua):
    """The browser, from its user agent (the device is _act_kind)."""
    ua = (ua or "")[:1024]
    return next((n for k, n in (("Edg/", "Edge"), ("EdgA/", "Edge"), ("EdgiOS/", "Edge"), ("OPR/", "Opera"), ("SamsungBrowser/", "Samsung Internet"),
                                ("Firefox/", "Firefox"), ("CriOS/", "Chrome"), ("FxiOS/", "Firefox"), ("Chrome/", "Chrome"),
                                ("Safari/", "Safari"), ("curl/", "curl")) if k in ua), "Unknown")


# What the browsers' own Sec-CH-UA-Platform header may say (Chromium-based browsers send it on https by themselves)
CH_PLATFORMS = {"Android": "Android", "Chrome OS": "ChromeOS", "Chromium OS": "ChromeOS", "iOS": "iOS", "Linux": "Linux",
                "macOS": "Mac", "Windows": "Windows"}


def _act_kind(ua, ch_platform="", ch_mobile="", touch=False):
    """The kind of device, for the activity log: iPhone, iPad, Android phone, Android tablet, Windows PC, Mac,
    Chromebook, Linux PC or Unknown. From the user agent, the client hints Chromium browsers send (platform, and
    mobile or not) and whether the page has a touch screen (Safari on an iPad says it's a Mac). A browser can claim
    anything, so it's only a label: it never decides what anyone may do."""
    ua = (ua or "")[:1024]
    if any(k in ua for k in ("SMART-TV", "SmartTV", "Tizen", "Web0S", "webOS", "CrKey", "PlayStation", "Xbox", "Nintendo", "OculusBrowser")):
        return "Unknown"                                 # TVs, consoles and headsets: not one of the kinds above
    plat = CH_PLATFORMS.get((ch_platform or "").strip()[:40].strip('"'))
    mobile = {"?1": True, "?0": False}.get((ch_mobile or "").strip())
    if "iPhone" in ua or "iPod" in ua:
        return "iPhone"
    if "iPad" in ua:
        return "iPad"
    if "Android" in ua:
        if mobile is not None:
            return "Android phone" if mobile else "Android tablet"
        return "Android phone" if "Mobile" in ua and "Tablet" not in ua else "Android tablet"   # phones say Mobile (Firefox: Tablet)
    if plat == "Android":                                # "desktop site" on: a phone says it isn't mobile too
        return "Android phone" if mobile else "Android device"
    # the user agent's own system first (the hints only fill in where it has none); Android's "desktop site" is above
    if "CrOS" in ua:
        return "Chromebook"
    if "Windows" in ua:
        return "Windows PC"
    if "Macintosh" in ua or "Mac OS X" in ua:
        return "iPad" if touch and plat != "Mac" else "Mac"      # no Mac has a touch screen; Chrome on a Mac says macOS
    if "Linux" in ua:
        return "Linux PC or Android device" if touch and not plat else "Linux PC"   # Firefox's "desktop site" on Android
    return {"iOS": "iPhone or iPad", "ChromeOS": "Chromebook", "Windows": "Windows PC", "Mac": "Mac", "Linux": "Linux PC"}.get(plat, "Unknown")


def act_who(csrf):
    """A short, stable tag for one signed-in device (a hash, so the log never holds a usable token)."""
    return hashlib.sha256(("act:" + str(csrf)).encode()).hexdigest()[:6] if csrf else ""


_act_hosts = {}


def act_host(ip):
    """The device's name from a reverse lookup of its address (your router's DNS, or mDNS where the Pi has it),
    remembered for an hour. "" when it has none, or the lookup takes longer than a second."""
    if not ip:
        return ""
    now = time.time()
    c = _act_hosts.get(ip)
    if c and now - c[1] < 3600:
        return c[0]
    out = []

    def look():
        try:
            out.append(socket.gethostbyaddr(ip)[0])
        except (OSError, UnicodeError):
            pass
    th = threading.Thread(target=look, daemon=True)
    th.start()
    th.join(1.0)
    name = out[0] if out else ""
    if name == ip or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$", name):
        name = ""
    if len(_act_hosts) > 500:
        _act_hosts.clear()
    _act_hosts[ip] = (name, now)
    return name


# Where an address is from, for the activity log: only from the address the connection came from. Nothing is ever
# sent to, or asked of, that address or any outside service.
def ip_scope(ip):
    """"local" for this Pi and private networks (the ones the firewall calls private: LAN, VPN ranges, link-local),
    "outside" for anything else, an address that can't be read included. Checked again for each entry, on its own,
    so an outside address stands out even if the LAN-only rule in lighttpd let it through."""
    import ipaddress
    try:
        a = ipaddress.ip_address(str(ip or "").split("%")[0].strip("[]"))
    except ValueError:
        return "outside"
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    for n in NET_PRIV + ["127.0.0.0/8", "169.254.0.0/16", "::1/128"]:
        net = ipaddress.ip_network(n)
        if net.version == a.version and a in net:
            return "local"
    return "outside"


def act_add(what, ip="", ua="", who="", ok=True, admin=False, unlock=None, upd=None, kind=""):
    """unlock: how admin mode was on ("once" or "system": the admin password was accepted for this one change;
    "timed": unlocked for 10 minutes). Only that the password was accepted, never the password. upd: an update
    whose changelog the page can open ({"what": "self", "sdimager" or "isoimager", "version"})."""
    scope = ip_scope(ip)
    # an outside address gets no host name: a reverse lookup would ask a name server its owner may run
    e = {"t": round(time.time(), 1), "what": str(what)[:300], "ip": ip, "host": act_host(ip) if scope == "local" else "",
         "dev": _act_device(ua), "who": who, "ok": bool(ok), "admin": bool(admin), "kind": kind or _act_kind(ua), "net": scope}
    if admin and unlock in ("once", "system", "timed"):
        e["unlock"] = unlock
    if isinstance(upd, dict):
        e["upd"] = upd
    line = json.dumps(e) + "\n"
    with act_lock:
        try:
            fd = os.open(ACT_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as fh:
                fh.write(line)
            if os.path.getsize(ACT_FILE) > 1 << 20:          # past 1 MB (about 6000 entries): keep the newest ACT_MAX
                with open(ACT_FILE, encoding="utf-8", errors="replace") as fh:
                    keep = fh.readlines()[-ACT_MAX:]
                tmp = ACT_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.writelines(keep)
                os.chmod(tmp, 0o600)
                os.replace(tmp, ACT_FILE)
        except OSError as e:
            log("activity log:", os_msg(e))


def act_read(offset=0, limit=25):
    """One page of the log, newest first, with the total count and the size of the file on the Pi."""
    with act_lock:
        try:
            with open(ACT_FILE, encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
            size = os.path.getsize(ACT_FILE)
        except OSError:
            lines, size = [], 0
    lines.reverse()
    out = []
    for l in lines[offset:offset + limit]:
        try:
            e = json.loads(l)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if e.get("net") not in ("local", "outside"):     # logged before 2.25.0: worked out from its address now
            e["net"] = ip_scope(e.get("ip"))
        out.append(e)
    return out, len(lines), size


def new_session(remember):
    t = secrets.token_urlsafe(32)
    now = time.time()
    exp = now + (CFG["remember_days"] * 86400 if remember else CFG["session_hours"] * 3600)
    s = {"exp": exp, "last": now, "ver": auth_rec()["salt"], "csrf": secrets.token_urlsafe(24), "remember": bool(remember), "app": VERSION}
    with lock:
        sessions[_th(t)] = s
    save_sessions()
    return t, s


def get_session(t, touch=True):
    if not t:
        return None
    rec = auth_rec()
    if not rec:
        return None
    k = _th(t)
    now = time.time()
    with lock:
        s = sessions.get(k)
        if not s:
            return None
        idle_ok = s.get("remember") or now - s.get("last", 0) <= CFG["idle_timeout"]
        if s["exp"] <= now or s.get("ver") != rec["salt"] or not idle_ok:
            sessions.pop(k, None)
            return None
        touched = touch and now - s.get("last", 0) > 60
        if touch:
            s["last"] = now
    if touched:
        save_sessions()
    return s


def end_session(t):
    if t:
        with lock:
            sessions.pop(_th(t), None)
        save_sessions()


# ----------------------------------------------------------------------------- admin unlock (root helper side)
elev_tokens = {}                 # sha256(token) -> expiry
sys_tokens = set()               # sha256(token) of admin unlocks that also opened the system drives
REQ = threading.local()          # per request (root side): .sys = system drives unlocked for this request
admin_fails, admin_recent = {}, []
admin_glock = [0.0]


def admin_locked_for(ip):
    now = time.time()
    f = admin_fails.get(ip)
    return max(0, (f[1] if f else 0) - now, admin_glock[0] - now)


def admin_note_fail(ip):
    # stricter than sign-in: 3 tries, then 60 s doubling; 10 misses in 10 min lock admin mode for everyone for 5 min
    now = time.time()
    with lock:
        f = admin_fails.setdefault(ip, [0, 0])
        f[0] += 1
        if f[0] >= 3:
            f[1] = now + min(1800, 60 * 2 ** min(f[0] - 3, 10))
        admin_recent.append(now)
        admin_recent[:] = [x for x in admin_recent if now - x < 600]
        if len(admin_recent) >= 10:
            admin_glock[0] = now + 300
            admin_recent.clear()


def elev_ok(t):
    if not t:
        return False
    now = time.time()
    with lock:
        for k in [k for k, e in elev_tokens.items() if e <= now]:
            elev_tokens.pop(k, None)
        return _th(t) in elev_tokens


def sys_ok(t):
    """The admin unlock behind this token was the extra one for the system drives."""
    return elev_ok(t) and _th(t) in sys_tokens


# ----------------------------------------------------------------------------- safe paths
class Fail(Exception):
    def __init__(self, code, msg, **extra):
        Exception.__init__(self, msg)
        self.code, self.msg, self.extra = code, msg, extra


def clean_rel(rel):
    rel = str(rel or "")
    if len(rel) > 4096 or re.search(r"[\x00-\x1f\x7f]", rel):
        raise Fail(400, "Invalid path.")
    out = []
    for seg in rel.replace("\\", "/").split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise Fail(400, "Invalid path.")
        if len(seg.encode("utf-8", "surrogateescape")) > 255:
            raise Fail(400, "A name in the path is too long.")
        out.append(seg)
    return out


def clean_name(name):
    name = str(name or "").strip()
    if (not name or name in (".", "..") or len(name.encode("utf-8", "surrogateescape")) > 255
            or NAME_BAD.search(name) or PART_RE.match(name)):
        raise Fail(400, "Invalid name: it can't be empty, \".\" or \"..\", contain / or \\ or control characters, or be over 255 bytes.")
    return name


O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def guard_write(parts):
    if WHOLE and parts and parts[0] in NO_WRITE:
        raise Fail(403, "/%s is protected and can't be changed from here." % parts[0])


def guard_remove(parts):
    guard_write(parts)
    if WHOLE and len(parts) <= 1:
        raise Fail(403, "Top-level folders like /%s can't be deleted, moved or renamed from here." % parts[0])
    if parts == clean_rel(CFG["home"]):
        raise Fail(403, "Your home folder can't be deleted, moved or renamed from here.")


def inherit_owner(dfd, name):
    """In admin mode new items would belong to root; give them the owner and group of their folder instead."""
    if ADMIN:
        st = os.fstat(dfd)
        os.chown(name, st.st_uid, st.st_gid, dir_fd=dfd, follow_symlinks=False)


def open_dir(parts):
    """Open ROOT/parts as a directory fd, one component at a time, never following a symlink."""
    if WHOLE and parts and parts[0] in NO_GO:
        raise Fail(403, "/%s holds kernel files and is off limits here." % parts[0])
    fd = os.open(ROOT, O_DIR)
    try:
        for seg in parts:
            try:
                nfd = os.open(seg, O_DIR, dir_fd=fd)
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise Fail(400, "That path goes through a symbolic link or a file, which is not allowed.")
                if e.errno == errno.ENOENT:
                    raise Fail(404, "That folder does not exist.")
                if e.errno == errno.EACCES:
                    raise Fail(403, "No permission to open that folder.")
                raise
            os.close(fd)
            fd = nfd
        return fd
    except BaseException:
        os.close(fd)
        raise


class Entry(object):
    """A parent directory fd plus a name inside it (the name itself is never followed if it's a link)."""

    def __init__(self, parts):
        if not parts:
            raise Fail(400, "The top folder cannot be changed.")
        self.parts = parts
        self.name = parts[-1]
        self.dfd = open_dir(parts[:-1])

    def lstat(self):
        try:
            return os.stat(self.name, dir_fd=self.dfd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def close(self):
        os.close(self.dfd)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def rel_str(parts):
    return "/".join(parts)


def free_space(fd):
    st = os.fstatvfs(fd)
    return st.f_bavail * st.f_frsize


def user_name(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def group_name(gid):
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return str(gid)


def os_msg(e):
    return {errno.EACCES: "permission denied", errno.EPERM: "operation not permitted", errno.ENOSPC: "the disk is full",
            errno.EEXIST: "it already exists", errno.ENOTEMPTY: "the folder is not empty", errno.EROFS: "read-only filesystem",
            errno.EXDEV: "can't move across disks"}.get(e.errno, e.strerror or "error")


def write_all(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


# ----------------------------------------------------------------------------- uploads
uploads = {}   # id -> {dir:[parts], name, size, overwrite, ts}
up_done = {}   # id -> time finished: a repeated "finish" (its first reply was lost) succeeds again


def part_name(name, uid):
    b = name.encode("utf-8", "surrogateescape")
    if len(b) > 200:
        name = b[:200].decode("utf-8", "ignore")
    return "." + name + ".pfm-part-" + uid


def check_target(dfd, name, overwrite):
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise Fail(409, '"%s": a symbolic link with that name exists; not replaced.' % name)
    if not overwrite:
        raise Fail(409, '"%s" already exists (tick "Replace existing files" to overwrite).' % name)
    if not stat.S_ISREG(st.st_mode):
        raise Fail(409, '"%s": a folder or special file with that name exists.' % name)
    if not os.access(name, os.W_OK, dir_fd=dfd):
        raise Fail(403, '"%s": no permission to overwrite it.' % name)
    return st


def part_size(dfd, pname):
    try:
        st = os.stat(pname, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        raise Fail(404, "The partial upload is missing. Start the upload again.")
    if not stat.S_ISREG(st.st_mode):
        raise Fail(404, "The partial upload is missing. Start the upload again.")
    return st.st_size


def gc_parts(fd):
    now = time.time()
    try:
        for de in os.scandir(fd):
            if PART_RE.match(de.name):
                st = de.stat(follow_symlinks=False)
                if stat.S_ISREG(st.st_mode) and now - st.st_mtime > 86400:
                    try:
                        os.unlink(de.name, dir_fd=fd)
                    except OSError:
                        pass
    except OSError:
        pass
    with lock:
        for k in [k for k, u in uploads.items() if now - u["ts"] > 86400]:
            uploads.pop(k, None)
        for k in [k for k, t in up_done.items() if now - t > 3600]:
            up_done.pop(k, None)


def rm_tree(dfd, name, count):
    """Delete name inside dfd; folders recursively. Never follows links."""
    st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(name, dir_fd=dfd)
        count[0] += 1
        return
    sub = os.open(name, O_DIR, dir_fd=dfd)
    try:
        for de in list(os.scandir(sub)):
            rm_tree(sub, de.name, count)
    finally:
        os.close(sub)
    os.rmdir(name, dir_fd=dfd)
    count[0] += 1


# ----------------------------------------------------------------------------- zip / backup jobs
# A zip runs in a background thread; the page polls zip/status. It is written to a hidden temporary
# file in the target folder and only gets its real name when complete, so a cancelled, failed or
# disk-full zip never leaves a broken file behind.
zips = {}            # id -> job
ZIP_MAX_RUNNING = 2
STORE_EXT = {".zip", ".gz", ".tgz", ".xz", ".txz", ".bz2", ".7z", ".rar", ".zst", ".lz4", ".jpg", ".jpeg",
             ".png", ".gif", ".webp", ".heic", ".mp4", ".mkv", ".mov", ".avi", ".webm", ".mp3", ".m4a",
             ".ogg", ".opus", ".flac", ".deb", ".apk", ".jar", ".docx", ".xlsx", ".pptx", ".odt", ".pdf"}
ZIP_ENTRY_OVERHEAD = 200       # header + central directory bytes per entry, plus the name
# Compressing keeps more free than other writes: room for system updates (apt, logs) is left on that disk.
# The selection's full size is counted (as if nothing compresses), so the finished archive never takes more.
try:
    ZIP_SPARE = max(SPARE, int(CFG.get("compress_keep_free_mb", 1024)) << 20)
except (TypeError, ValueError):
    ZIP_SPARE = 1 << 30


class ZipStop(Exception):
    pass


# Finished jobs (compress, extract, move, copy, image writes, Ventoy) stay listed in Activity for a day, or until
# dismissed, so a page that reloads (on any device) shows them again. Older and dismissed ones are dropped when
# a new job starts.
JOB_KEEP = 86400


def zip_prune(now):
    """Forget finished jobs that are dismissed or older than JOB_KEEP. Call with lock held."""
    for k in [k for k, z in zips.items() if z.get("finished") and (z.get("dismissed") or now - z["finished"] > JOB_KEEP)]:
        zips.pop(k, None)


def image_prune(now):
    for k in [k for k, v in images.items() if v["ended"] and (v.get("dismissed") or now - v["ended"] > JOB_KEEP)]:
        images.pop(k, None)


def zip_recent(keep=JOB_KEEP):
    """Jobs still running, or finished in the last day and not dismissed, oldest first."""
    now = time.time()
    with lock:
        js = [zip_public(z) for z in zips.values() if not z.get("dismissed") and (not z.get("finished") or now - z["finished"] < keep)]
    return sorted(js, key=lambda j: j.get("started") or 0)


def zip_public(j):
    keys = ("id", "kind", "type", "fmt", "level", "byArchive", "zip", "state", "name", "dir", "files", "dirs", "links", "total", "done", "skipped", "skippedN", "skippedSome",
            "error", "size", "started", "finished", "items", "moved", "kept", "targets", "locked", "enc")
    return {k: j.get(k) for k in keys}


def _zip_walk(dfd, name, arc, j, visit):
    """Walk name inside dfd without following links. visit(kind, dfd, name, arc, st) for each entry."""
    if j["cancel"]:
        raise ZipStop("cancelled")
    if PART_RE.match(name):                                   # our own half-written uploads / zips
        if j["phase"] == "scan":
            j.setdefault("excl", []).append(arc)
        return
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except OSError as e:
        return _zip_skip(j, arc, e)
    if stat.S_ISLNK(st.st_mode):
        return visit("link", dfd, name, arc, st)
    if stat.S_ISREG(st.st_mode):
        return visit("file", dfd, name, arc, st)
    if not stat.S_ISDIR(st.st_mode):                          # sockets, pipes, devices: never read (a pipe would hang)
        return _zip_skip(j, arc, None, "not a regular file")
    try:
        sub = os.open(name, O_DIR, dir_fd=dfd)
    except OSError as e:
        return _zip_skip(j, arc + "/", e)
    try:
        visit("dir", dfd, name, arc, st)
        try:
            names = sorted(de.name for de in os.scandir(sub))
        except OSError as e:
            return _zip_skip(j, arc + "/", e)
        for n in names:
            _zip_walk(sub, n, arc + "/" + n, j, visit)
    finally:
        os.close(sub)


def _zip_skip(j, arc, e, why=None):
    if j["phase"] != "scan":                                  # each problem is reported once, by the scan
        return
    j.setdefault("excl", []).append(arc.rstrip("/"))         # 7-Zip is told to leave these out too
    j["skippedN"] += 1
    if len(j["skipped"]) < 20:
        j["skipped"].append("%s (%s)" % (arc, why or os_msg(e)))
    else:
        j["skippedSome"] = True


def _zip_time(t):
    tm = time.localtime(max(t, 315532800))                    # zip can't store dates before 1980
    return tm[:6]


def _space_ok(dst):
    if free_space(dst) < SPARE // 2:
        raise Fail(507, "Stopped: the disk is nearly full (less than %s free). Nothing was saved." % _hsize(SPARE // 2))


def _zip_space_ok(dst):          # while compressing: something else is filling the disk, so stop and give the space back
    if free_space(dst) < ZIP_SPARE // 2:
        raise Fail(507, "Stopped: the disk has less than %s free (something else is filling it). Nothing was saved, "
                        "so the space is free again." % _hsize(ZIP_SPARE // 2))


def zip_quick_size(parts, items, limit=3.0):
    """The selection's full size, the way the compress job counts it, if that takes under `limit` seconds (else
    None, and the job checks once it has counted everything)."""
    j = {"cancel": False, "phase": "scan", "skipped": [], "skippedN": 0, "skippedSome": False}
    need, end = [1024], time.time() + limit

    class Slow(Exception):
        pass

    def count(kind, dfd, name, arc, st):
        if time.time() > end:
            raise Slow()
        need[0] += ZIP_ENTRY_OVERHEAD + 2 * len(arc.encode("utf-8", "surrogateescape"))
        if kind == "file" and os.access(name, os.R_OK, dir_fd=dfd):
            need[0] += st.st_size
    try:
        src = open_dir(parts)
    except Fail:
        return None
    try:
        for n in items:
            _zip_walk(src, n, n, j, count)
        return need[0]
    except (Slow, Fail, ZipStop, OSError):
        return None
    finally:
        os.close(src)


def zip_space_msg(need, free):
    return ("Not enough free space to compress this. The selection is %s, and %s is always kept free on that disk "
            "(for system updates), so %s free is needed; it has %s free. Free up %s, or save the archive on another drive."
            % (_hsize(need), _hsize(ZIP_SPARE), _hsize(need + ZIP_SPARE), _hsize(free), _hsize(need + ZIP_SPARE - free)))


class _SrcFile:
    """Reads one file for an archive: counts progress, checks for cancel and free space as it goes."""

    def __init__(self, j, f, arc, dst):
        self.j, self.f, self.arc, self.dst = j, f, arc, dst

    def read(self, n=1 << 20):
        j = self.j
        if j["cancel"]:
            raise ZipStop("cancelled")
        try:
            b = os.read(self.f, min(max(n, 1), 1 << 20) if n and n > 0 else 1 << 20)
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EIO, errno.EPERM):
                raise Fail(500, '"%s" could not be read (%s). Nothing was saved.' % (self.arc, os_msg(e)))
            raise
        j["done"] += len(b)
        if j["done"] - j.get("_chk", 0) >= (64 << 20):
            j["_chk"] = j["done"]
            _zip_space_ok(self.dst)
        return b


def _open_src(j, dfd, name, arc):
    """The file to archive, opened without following links. None if it was skipped."""
    try:
        f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0), dir_fd=dfd)
    except OSError as e:
        _zip_skip(j, arc, e)
        return None, None
    fst = os.fstat(f)
    if not stat.S_ISREG(fst.st_mode):
        os.close(f)
        _zip_skip(j, arc, None, "changed while archiving")
        return None, None
    return f, fst


ZIP_LEVEL = {"store": 0, "fast": 1, "normal": 6, "best": 9}
TGZ_LEVEL = {"fast": 1, "normal": 6, "best": 9}
SZ_LEVEL = {"store": 0, "fast": 1, "normal": 5, "best": 7}
ZIP7_LEVEL = {"store": 0, "fast": 1, "normal": 5, "best": 9}      # a .zip made by 7-Zip (password-protected)
LEVELS = ("store", "fast", "normal", "best")
MAKE_EXT = {"zip": ".zip", "tar.gz": ".tar.gz", "7z": ".7z"}


def _make_zip(j, src, dst, fo):
    lvl = ZIP_LEVEL.get(j.get("level") or "normal", 6)
    with zipfile.ZipFile(fo, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        def add(kind, dfd, name, arc, st):
            zi = zipfile.ZipInfo(arc + ("/" if kind == "dir" else ""), _zip_time(st.st_mtime))
            zi.external_attr = (st.st_mode & 0xFFFF) << 16
            zi.create_system = 3                          # unix: keeps permissions and links
            if kind == "dir":
                zi.external_attr |= 0x10
                zf.writestr(zi, b"")
                return
            if kind == "link":
                try:
                    target = os.readlink(name, dir_fd=dfd)
                except OSError as e:
                    return _zip_skip(j, arc, e)
                zf.writestr(zi, os.fsencode(target))      # stored as a link, like zip -y
                return
            f, fst = _open_src(j, dfd, name, arc)
            if f is None:
                return
            try:
                ext = os.path.splitext(name)[1].lower()
                if lvl == 0 or ext in STORE_EXT:
                    zi.compress_type = zipfile.ZIP_STORED
                else:
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    zi._compresslevel = lvl
                r = _SrcFile(j, f, arc, dst)
                with zf.open(zi, "w", force_zip64=fst.st_size > (1 << 31)) as w:
                    while True:
                        b = r.read()
                        if not b:
                            break
                        w.write(b)
            finally:
                os.close(f)
        for n in j["items"]:
            _zip_walk(src, n, n, j, add)
        _zip_space_ok(dst)


# Download as zip: several files and folders in one .zip, made on the fly and sent as it's made (nothing is
# written to the Pi's disk and only a little is held in memory). The page asks for a ticket first (a POST, so
# the usual checks apply and the activity log has it), then the browser fetches the zip with it, once.
ZIPDL_MAX = 2                 # zips being sent at the same time, per service (each keeps a CPU core busy)
ZIPDL_KEEP = 120              # seconds a ticket can wait for the browser
ZIPDL_NOTE = "Not included.txt"
zipdl_tickets = {}            # ticket -> {"parts", "items", "name", "until"}
zipdl_running = [0]


class _ZipOut:
    """The answer's body for zipfile: buffered writes, no seeking (zipfile then writes data descriptors)."""

    def __init__(self, w):
        self.w, self.buf, self.n = w, bytearray(), 0

    def write(self, b):
        self.buf += b
        self.n += len(b)
        if len(self.buf) >= (256 << 10):
            self.flush()
        return len(b)

    def flush(self):
        if self.buf:
            self.w.write(bytes(self.buf))
            self.buf = bytearray()


def zipdl_name(parts, items):
    if len(items) == 1:
        base = items[0]
    else:
        base = parts[-1] if parts else ("files" if not WHOLE else "pi-files")
    return clean_name((base[:240] if len(base) > 240 else base) + ".zip")


def zipdl_write(zf, src, items, skipped):
    """Add items (names in the folder src) to zf: files (deflated unless they're already compressed), folders and
    what's in them. Links, special files and what can't be read are left out and listed in skipped."""
    j = {"cancel": False, "phase": "scan", "skipped": [], "skippedN": 0, "skippedSome": False}

    def add(kind, dfd, name, arc, st):
        if kind == "link":
            skipped.append("%s (a symbolic link, which isn't followed)" % arc)
            return
        zi = zipfile.ZipInfo(arc + ("/" if kind == "dir" else ""), _zip_time(st.st_mtime))
        zi.external_attr = (st.st_mode & 0xFFFF) << 16
        zi.create_system = 3
        if kind == "dir":
            zi.external_attr |= 0x10
            zf.writestr(zi, b"")
            return
        try:
            f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0), dir_fd=dfd)
        except OSError as e:
            skipped.append("%s (%s)" % (arc, os_msg(e)))
            return
        try:
            fst = os.fstat(f)
            if not stat.S_ISREG(fst.st_mode):
                skipped.append("%s (changed while it was being zipped)" % arc)
                return
            if os.path.splitext(name)[1].lower() in STORE_EXT:
                zi.compress_type = zipfile.ZIP_STORED
            else:
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi._compresslevel = 1                  # fast: the Pi's CPU, not the network, is what's slow here
            left = fst.st_size                         # what it had when it was opened (a file still growing is cut there)
            with zf.open(zi, "w", force_zip64=left > (1 << 31)) as w:
                while left > 0:
                    try:
                        b = os.read(f, min(1 << 20, left))
                    except OSError as e:
                        skipped.append("%s (only the first %s could be read: %s)" % (arc, _hsize(fst.st_size - left), os_msg(e)))
                        break
                    if not b:
                        break
                    w.write(b)
                    left -= len(b)
        finally:
            os.close(f)
    for n in items:
        _zip_walk(src, n, n, j, add)
    skipped.extend(j["skipped"])                       # what the walk itself couldn't open
    if j["skippedSome"]:
        skipped.append("and %d more" % (j["skippedN"] - len(j["skipped"])))


_names = {}


def _owner_names(uid, gid):
    k = (uid, gid)
    if k not in _names:
        try:
            u = pwd.getpwuid(uid).pw_name
        except KeyError:
            u = ""
        try:
            g = grp.getgrgid(gid).gr_name
        except KeyError:
            g = ""
        _names[k] = (u, g)
    return _names[k]


def _make_tgz(j, src, dst, fo):
    lvl = TGZ_LEVEL.get(j.get("level") or "normal", 6)
    tf = tarfile.open(fileobj=fo, mode="w:gz", compresslevel=lvl, format=tarfile.PAX_FORMAT, copybufsize=1 << 20)
    try:
        def add(kind, dfd, name, arc, st):
            ti = tarfile.TarInfo(arc)
            ti.mtime = max(0, int(st.st_mtime))
            ti.mode = st.st_mode & 0o7777
            ti.uid, ti.gid = st.st_uid, st.st_gid
            ti.uname, ti.gname = _owner_names(st.st_uid, st.st_gid)
            if kind == "dir":
                ti.type = tarfile.DIRTYPE
                tf.addfile(ti)
                return
            if kind == "link":
                try:
                    ti.linkname = os.readlink(name, dir_fd=dfd)
                except OSError as e:
                    return _zip_skip(j, arc, e)
                ti.type = tarfile.SYMTYPE
                tf.addfile(ti)
                return
            f, fst = _open_src(j, dfd, name, arc)
            if f is None:
                return
            try:
                ti.size = fst.st_size
                try:
                    tf.addfile(ti, _SrcFile(j, f, arc, dst))
                except OSError as e:
                    if e.errno is None:                 # tarfile: "unexpected end of data"
                        raise Fail(409, '"%s" got smaller while it was being archived. Nothing was saved; try again.' % arc)
                    raise
            finally:
                os.close(f)
        for n in j["items"]:
            _zip_walk(src, n, n, j, add)
        _zip_space_ok(dst)
    finally:
        tf.close()


def _mem_total():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return 0


def _make_7z(j, src, dst, tmp, pw=None):
    """7-Zip makes the .7z (or a password-protected .zip): it reads the chosen items from their folder and writes the
    hidden temporary file. A password goes in on 7-Zip's standard input."""
    b = sevenzip()
    if not b:
        raise Fail(400, "7-Zip isn't installed on the Pi, so .7z files can't be made. Install it with: sudo apt install 7zip")
    zipped = (j.get("fmt") or "zip") == "zip"
    args = [b, "a", "-tzip" if zipped else "-t7z", "-mx=%d" % (ZIP7_LEVEL if zipped else SZ_LEVEL).get(j.get("level") or "normal", 5),
            "-bsp1", "-bso0", "-bse2", "-y"]
    if pw:
        args.append("-p")                          # ask for it: it comes on stdin, never on the command line
        if zipped:
            args.append("-mem=" + ("ZipCrypto" if j.get("enc") == "zipcrypto" else "AES256"))
        else:
            args.append("-mhe=on")                 # .7z: the file names are hidden too
    if not _7z["p7zip"]:
        args += ["-snl", "-spd"]                   # keep links as links; names are names, not wildcards
    mem = _mem_total()
    if mem and mem < (2 << 30):
        args.append("-mmt=%d" % (1 if mem < (1 << 30) else 2))      # small Pis: fewer threads, less memory
    lst = None
    err = tempfile.TemporaryFile()
    p = None
    try:
        excl = [x for x in j.get("excl", []) if "\n" not in x]
        if excl:
            lst = tempfile.NamedTemporaryFile("w", encoding="utf-8", errors="surrogateescape", suffix=".lst", delete=False)
            lst.write("\n".join(excl) + "\n")
            lst.close()
            args.append("-x@" + lst.name)
        args += ["--", "/proc/self/fd/%d/%s" % (dst, tmp)] + list(j["items"])
        try:
            p = subprocess.Popen(args, cwd="/proc/self/fd/%d" % src, pass_fds=(src, dst), stdin=subprocess.PIPE if pw else subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=err, env=_7z_env(), preexec_fn=_die_with_parent)
        except OSError as e:
            raise Fail(500, "7-Zip couldn't be started (%s)." % os_msg(e))
        if pw:
            try:
                p.stdin.write(_pw_bytes(pw, 2))        # typed twice, as 7-Zip asks for it again to check
                p.stdin.close()
            except OSError:
                pass
        os.set_blocking(p.stdout.fileno(), False)
        last = time.time()
        while True:
            if j["cancel"]:
                raise ZipStop("cancelled")
            r, _, _ = select.select([p.stdout], [], [], 0.5)
            if r:
                chunk = p.stdout.read(65536)
                if chunk == b"":
                    break
                if chunk:
                    m = re.findall(rb"(\d{1,3})%", chunk)
                    if m:
                        j["done"] = min(j["total"], j["total"] * min(100, int(m[-1])) // 100)
            elif p.poll() is not None:
                break
            if time.time() - last > 5:
                last = time.time()
                _zip_space_ok(dst)
        rc = p.wait()
        err.seek(0)
        msgs = [ln.strip() for ln in err.read()[-20000:].decode("utf-8", "replace").splitlines() if ln.strip()]
        if rc == 1:                                # warnings: some files couldn't be read; the rest is saved
            for ln in msgs:
                if ln.upper().startswith("WARNING") or ":" in ln:
                    j["skippedN"] += 1
                    if len(j["skipped"]) < 20:
                        j["skipped"].append(ln[:200])
                    else:
                        j["skippedSome"] = True
        elif rc != 0:
            if rc == 8:
                raise Fail(507, "7-Zip ran out of memory. Try a lower compression level. Nothing was saved.")
            raise Fail(500, "7-Zip stopped (%s). Nothing was saved." % ((msgs[-1] if msgs else "code %d" % rc)[:200]))
        try:
            st = os.stat(tmp, dir_fd=dst, follow_symlinks=False)
        except FileNotFoundError:
            raise Fail(500, "7-Zip didn't make the file. Nothing was saved.")
        if not stat.S_ISREG(st.st_mode):
            raise Fail(500, "7-Zip didn't make a normal file. Nothing was saved.")
        f = os.open(tmp, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=dst)
        try:
            os.fsync(f)
            os.fchmod(f, CFG["new_file_mode"])
        finally:
            os.close(f)
        inherit_owner(dst, tmp)
        j["done"] = j["total"]
    finally:
        if p is not None and p.poll() is None:
            p.kill()
            p.wait()
        if p is not None:
            p.stdout.close()
        err.close()
        if lst is not None:
            try:
                os.unlink(lst.name)
            except OSError:
                pass


def zip_run(j):
    pw = j.pop("_pw", None)                        # kept only in this thread from here on
    src = dst = None
    tmp = None
    end = None                                      # the end state is shown only after the cleanup is done
    try:
        src = open_dir(j["dirParts"])
        dst = open_dir(j["destParts"])
        # -- 1. scan: count what will go in, so the space check and the progress bar are right
        j["phase"] = "scan"
        need = [0]

        def count(kind, dfd, name, arc, st):
            need[0] += ZIP_ENTRY_OVERHEAD + 2 * len(arc.encode("utf-8", "surrogateescape"))
            if kind == "file":
                if not os.access(name, os.R_OK, dir_fd=dfd):
                    return _zip_skip(j, arc, None, "no permission to read it")
                j["files"] += 1
                j["total"] += st.st_size
                need[0] += st.st_size
            elif kind == "dir":
                j["dirs"] += 1
            else:
                j["links"] += 1
        for n in j["items"]:
            _zip_walk(src, n, n, j, count)
        need[0] += 1024
        j["need"] = need[0]
        free = free_space(dst)
        if free < need[0] + ZIP_SPARE:
            raise Fail(507, zip_space_msg(need[0], free))
        # -- 2. write the archive to a hidden temporary file next to where it will end up
        j["phase"] = "zip"
        j["state"] = "zipping"
        tmp = part_name(j["name"], j["id"])
        fmt = j.get("fmt") or "zip"
        if fmt == "7z" or pw:
            _make_7z(j, src, dst, tmp, pw)
        else:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=dst)
            inherit_owner(dst, tmp)
            with os.fdopen(fd, "wb") as fo:
                (_make_tgz if fmt == "tar.gz" else _make_zip)(j, src, dst, fo)
                fo.flush()
                os.fsync(fo.fileno())
                os.fchmod(fo.fileno(), CFG["new_file_mode"])
        # -- 3. give it its real name, never replacing anything that appeared meanwhile
        try:
            os.link(tmp, j["name"], src_dir_fd=dst, dst_dir_fd=dst, follow_symlinks=False)
            os.unlink(tmp, dir_fd=dst)
        except FileExistsError:
            raise Fail(409, '"%s" appeared meanwhile. Nothing was replaced.' % j["name"])
        except OSError as e:
            if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK):
                raise
            try:                                          # disks without hard links (FAT/exFAT USB sticks)
                os.stat(j["name"], dir_fd=dst, follow_symlinks=False)
                raise Fail(409, '"%s" appeared meanwhile. Nothing was replaced.' % j["name"])
            except FileNotFoundError:
                os.rename(tmp, j["name"], src_dir_fd=dst, dst_dir_fd=dst)
        tmp = None
        j["size"] = os.stat(j["name"], dir_fd=dst, follow_symlinks=False).st_size
        j["state"] = "done"
        log("zip made:", rel_str(j["destParts"] + [j["name"]]), j["files"], "files")
    except ZipStop:
        end = ("cancelled", "Cancelled. Nothing was saved.")
    except Fail as e:
        end = ("error", e.msg)
    except Exception as e:  # noqa
        if isinstance(e, OSError) and e.errno == errno.ENOSPC:
            end = ("error", "Stopped: the disk is full. Nothing was saved.")
        else:
            log("zip failed:", repr(e))
            end = ("error", "Making the archive failed (%s). Nothing was saved." % (os_msg(e) if isinstance(e, OSError) else "internal error"))
    finally:
        if tmp and dst is not None:
            try:
                os.unlink(tmp, dir_fd=dst)
            except OSError:
                pass
        for fd_ in (src, dst):
            if fd_ is not None:
                os.close(fd_)
        if end:
            j["state"], j["error"] = end
        j["finished"] = time.time()


# ----------------------------------------------------------------------------- move jobs
# Moving within one disk is a rename: instant, done by move/start itself. Moving to another disk (a USB
# stick, an external drive) copies each item to a hidden temporary name there, gives it its real name
# once all of it is copied, and only then deletes the original. So a cancelled, failed or disk-full move
# leaves the original where it was and nothing half-copied behind. Links are copied as links, never
# followed; pipes, devices and other mounted disks inside a folder aren't copied, and then that
# folder's original is kept. The move shares the zip job table, so zip/status and zip/cancel follow it.
def _meta(dfd, name, st, is_link=False):
    """Copy the owner (as root), permissions and times. Disks like FAT can't keep some of these: fine."""
    if ADMIN:
        try:
            os.chown(name, st.st_uid, st.st_gid, dir_fd=dfd, follow_symlinks=False)
        except OSError:
            pass
    if not is_link:
        try:
            os.chmod(name, stat.S_IMODE(st.st_mode), dir_fd=dfd)
        except OSError:
            pass
    try:
        os.utime(name, ns=(st.st_atime_ns, st.st_mtime_ns), dir_fd=dfd, follow_symlinks=False)
    except (OSError, NotImplementedError):
        pass


def _copy_tree(j, sdfd, sname, ddfd, dname, top_dev, arc):
    """Copy sname (in sdfd) to dname (in ddfd). Returns False if something inside had to be left out."""
    if j["cancel"]:
        raise ZipStop("cancelled")
    st = os.stat(sname, dir_fd=sdfd, follow_symlinks=False)
    if stat.S_ISLNK(st.st_mode):
        target = os.readlink(sname, dir_fd=sdfd)
        try:
            os.symlink(target, dname, dir_fd=ddfd)
        except OSError as e:
            if e.errno in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP):
                return _move_skip(j, arc, "that disk can't hold links")
            raise
        _meta(ddfd, dname, st, True)
        j["links"] += 1
        return True
    if stat.S_ISREG(st.st_mode):
        try:
            src = os.open(sname, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=sdfd)
        except OSError as e:
            return _move_skip(j, arc, os_msg(e))
        try:
            dst = os.open(dname, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=ddfd)
            try:
                while True:
                    if j["cancel"]:
                        raise ZipStop("cancelled")
                    try:
                        b = os.read(src, 1 << 20)
                    except OSError as e:
                        raise Fail(500, '"%s" could not be read (%s). Nothing was moved from it.' % (arc, os_msg(e)))
                    if not b:
                        break
                    write_all(dst, b)
                    j["done"] += len(b)
                    if j["done"] - j.get("_chk", 0) >= (64 << 20):
                        j["_chk"] = j["done"]
                        _space_ok(ddfd)
                os.fsync(dst)
            finally:
                os.close(dst)
        finally:
            os.close(src)
        _meta(ddfd, dname, st)
        j["files"] += 1
        return True
    if not stat.S_ISDIR(st.st_mode):
        return _move_skip(j, arc, "not a regular file")
    if st.st_dev != top_dev:
        return _move_skip(j, arc + "/", "another disk is mounted here")
    sub = os.open(sname, O_DIR, dir_fd=sdfd)
    try:
        os.mkdir(dname, 0o700, dir_fd=ddfd)
        dsub = os.open(dname, O_DIR, dir_fd=ddfd)
        try:
            whole = True
            for n in sorted(de.name for de in os.scandir(sub)):
                whole = _copy_tree(j, sub, n, dsub, n, top_dev, arc + "/" + n) and whole
        finally:
            os.close(dsub)
    finally:
        os.close(sub)
    _meta(ddfd, dname, st)                       # after its contents, so the folder's time stays as it was
    j["dirs"] += 1
    return whole


def _meta_from(dfd, name, cur):
    """Give name the owner, group and permissions of the file it replaces."""
    try:
        os.chown(name, cur.st_uid if ADMIN else -1, cur.st_gid, dir_fd=dfd, follow_symlinks=False)
    except OSError:
        pass
    try:
        os.chmod(name, stat.S_IMODE(cur.st_mode), dir_fd=dfd)
    except OSError:
        pass


def _replace_check(st, tst, keep):
    """A file may replace a file, nothing else. Keeping another user's ownership needs admin."""
    if not (stat.S_ISREG(st.st_mode) and stat.S_ISREG(tst.st_mode)):
        raise Fail(409, "something with that name is already there, and only a file can replace a file")
    if keep and not ADMIN and tst.st_uid != st.st_uid:
        raise Fail(403, "keeping the replaced file's owner (%s) needs admin, or turn off Keep permissions when replacing" % user_name(tst.st_uid))
    if keep and not ADMIN and tst.st_gid != st.st_gid and tst.st_gid not in os.getgroups() and tst.st_gid != os.getegid():
        raise Fail(403, "keeping the replaced file's group (%s) needs admin, or turn off Keep permissions when replacing" % group_name(tst.st_gid))


def _copy_name(dfd, name, is_dir):
    """notes.txt -> notes (copy).txt, then notes (copy 2).txt, ...; a folder keeps no extension apart."""
    stem, ext = (name, "") if is_dir else os.path.splitext(name)
    if not is_dir and stem.endswith(".tar"):
        stem, ext = stem[:-4], ".tar" + ext
    if not stem:                                   # ".bashrc"
        stem, ext = name, ""
    for i in range(1, 1000):
        n = "%s (copy%s)%s" % (stem[:200], "" if i == 1 else " %d" % i, ext)
        try:
            os.stat(n, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            return n
    raise Fail(409, "too many copies already")


def _move_skip(j, arc, why):
    j["skippedN"] += 1
    if len(j["skipped"]) < 20:
        j["skipped"].append("%s (%s)" % (arc, why))
    else:
        j["skippedSome"] = True
    return False


def _final_name(dfd, tmp, name, is_dir, replace=None):
    if replace is not None:                        # a file replacing a file: atomic, never a folder
        try:
            cur = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            cur = None
        if cur is not None and not stat.S_ISREG(cur.st_mode):
            raise Fail(409, '"%s" in the destination isn\'t a file any more. Nothing was replaced.' % name)
        if cur is not None and replace.get("keep"):
            _meta_from(dfd, tmp, cur)
        os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        return
    try:
        os.stat(name, dir_fd=dfd, follow_symlinks=False)
        raise Fail(409, '"%s" appeared in the destination meanwhile. Nothing was replaced.' % name)
    except FileNotFoundError:
        pass
    if not is_dir:
        try:
            os.link(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)    # never replaces
            os.unlink(tmp, dir_fd=dfd)
            return
        except FileExistsError:
            raise Fail(409, '"%s" appeared in the destination meanwhile. Nothing was replaced.' % name)
        except OSError:
            pass                                   # FAT/exFAT: no hard links
    os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)


def move_run(j):
    src = dst = None
    tmp = tmp_dir = None
    end = None
    try:
        src = open_dir(j["dirParts"])
        dst = open_dir(j["destParts"])
        top_dev = os.fstat(src).st_dev
        cp = j.get("kind") == "copy"
        targets = j.get("targets") or {}
        # -- 1. count, so the space check and the progress bar are right
        j["phase"] = "scan"
        need = [0]

        def count(kind, dfd, name, arc, st):
            need[0] += 4096
            if kind == "file":
                j["total"] += st.st_size
                need[0] += st.st_size
        for n in j["items"]:
            _zip_walk(src, n, n, j, count)
        j["skipped"], j["skippedN"], j["skippedSome"] = [], 0, False      # the copy reports what it leaves out
        free = free_space(dst)
        if free < need[0] + SPARE:
            raise Fail(507, "Not enough free space: %s these needs %s, but only %s is free on that disk "
                       "(%s is always kept free). Nothing was %s." % ("copying" if cp else "moving", _hsize(need[0]), _hsize(max(0, free - SPARE)),
                                                                      _hsize(SPARE), "copied" if cp else "moved"))
        # -- 2. one item at a time: copy to a hidden name, give it its real name, then delete the original
        j["phase"] = "move"
        j["state"] = "moving"
        for n in j["items"]:
            st = os.stat(n, dir_fd=src, follow_symlinks=False)
            tmp = part_name(n, j["id"])
            tmp_dir = stat.S_ISDIR(st.st_mode)
            whole = _copy_tree(j, src, n, dst, tmp, top_dev, n)
            to = targets.get(n, n)
            if not whole and not tmp_dir:          # a single file that couldn't be copied: nothing to show for it
                try:
                    os.unlink(tmp, dir_fd=dst)
                except FileNotFoundError:
                    pass
                tmp = None
                continue
            _final_name(dst, tmp, to, tmp_dir, {"keep": j["keep"]} if n in j["replace"] else None)
            tmp = None
            if cp:                                 # a copy: the original always stays
                (j["moved"] if whole else j["kept"]).append(to)
                continue
            if not whole:
                j["kept"].append(n)                # copied what could be; the original stays as well
                continue
            try:
                if tmp_dir:
                    rm_tree(src, n, [0])
                else:
                    os.unlink(n, dir_fd=src)
            except OSError as e:
                j["kept"].append(n)
                _move_skip(j, n, "copied, but the original couldn't be deleted: " + os_msg(e))
                continue
            j["moved"].append(n)
        j["size"] = j["done"]
        j["state"] = "done"
        log("copied:" if cp else "moved:", len(j["moved"]), "item(s) to", rel_str(j["destParts"]))
    except ZipStop:
        if j.get("kind") == "copy":
            end = ("cancelled", "Cancelled. %s" % ("Nothing was copied." if not j["moved"] else
                   "%d item(s) had already been copied; the half-made copy was removed." % len(j["moved"])))
        else:
            end = ("cancelled", "Cancelled. %s" % ("Nothing was moved." if not j["moved"] else
                   "%d item(s) had already been moved; the rest are still where they were." % len(j["moved"])))
    except Fail as e:
        end = ("error", e.msg + ("" if not j["moved"] else " (%d item(s) had already been %s.)" % (len(j["moved"]), "copied" if j.get("kind") == "copy" else "moved")))
    except Exception as e:  # noqa
        if isinstance(e, OSError) and e.errno == errno.ENOSPC:
            end = ("error", "Stopped: the disk is full. The item being copied is still where it was.")
        else:
            log("move failed:", repr(e))
            end = ("error", "Moving failed (%s). The item being copied is still where it was." % (os_msg(e) if isinstance(e, OSError) else "internal error"))
    finally:
        if tmp and dst is not None:                # remove the half-made copy
            try:
                if tmp_dir:
                    rm_tree(dst, tmp, [0])
                else:
                    os.unlink(tmp, dir_fd=dst)
            except OSError:
                pass
        for fd_ in (src, dst):
            if fd_ is not None:
                os.close(fd_)
        if end:
            j["state"], j["error"] = end
        j["finished"] = time.time()


# ----------------------------------------------------------------------------- unzip jobs
# Extracting shares the zip job table, so zip/status and zip/cancel follow it too (also in admin mode).
# A zip is always extracted into a NEW folder, so nothing that's already there can be replaced. Every
# entry is checked: names that would climb out (../, /abs, C:\), control characters and our own temp
# names are skipped; links are only made when they point inside the new folder; device files are never
# made. Each file is capped at the size the zip declares, and the total must fit in the free space, so a
# zip bomb stops instead of filling the disk. A failed or cancelled extract removes what it made.
UNZIP_MAX_ENTRIES = 200000
try:
    import bz2 as _bz2, lzma as _lzma
    ZIP_DATA_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError, _lzma.LZMAError, OSError)
except ImportError:
    ZIP_DATA_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError)
ZIP_NAME_BAD = re.compile(r"[\x00-\x1f\x7f]")


def _zentry_kind(zi):
    mode = (zi.external_attr >> 16) & 0xFFFF if zi.create_system == 3 else 0
    if stat.S_ISLNK(mode):
        return "link"
    if zi.is_dir() or stat.S_ISDIR(mode):
        return "dir"
    if mode and stat.S_IFMT(mode) and not stat.S_ISREG(mode):
        return "special"
    return "file"


def zip_scan(zf):
    """What's in a zip: the safe entries, counts, unpacked size and whether it all sits in one top folder."""
    infos = zf.infolist()
    if len(infos) > UNZIP_MAX_ENTRIES:
        raise Fail(400, "This zip lists %d items; the most that can be extracted here is %d." % (len(infos), UNZIP_MAX_ENTRIES))
    return _scan_ents(ZipArc.ent(zi) for zi in infos)


def _scan_ents(ents, deadline=None):
    r = {"files": 0, "dirs": 0, "links": 0, "total": 0, "encrypted": False, "unsafe": [], "unsafeN": 0, "top": None, "complete": True}
    tops, topdirs = set(), 0
    for n, e in enumerate(ents):
        if n >= UNZIP_MAX_ENTRIES:
            raise Fail(400, "This archive lists more than %d items, the most that can be extracted here." % UNZIP_MAX_ENTRIES)
        if deadline and time.time() > deadline:
            r["complete"] = False                   # a big .tar.gz: only the start was read, the rest is counted while extracting
            break
        parts = _arc_parts(e.raw)
        if parts is None and e.kind == "dir" and _arc_is_dot(e.raw):
            continue
        if parts is None or e.kind == "special":
            r["unsafeN"] += 1
            if len(r["unsafe"]) < 20:
                r["unsafe"].append("%s (%s)" % (e.raw[:200], "not a normal file" if parts else "unsafe name or path"))
            continue
        if e.enc:
            r["encrypted"] = True
        tops.add(parts[0] if (len(parts) > 1 or e.kind == "dir") else None)
        if e.kind == "dir":
            r["dirs"] += 1
            topdirs += len(parts) == 1
        elif e.kind == "link":
            r["links"] += 1
        else:
            r["files"] += 1
            r["total"] += e.size
    if len(tops) == 1 and None not in tops:
        r["top"] = tops.pop()                      # everything is inside one folder: don't nest it twice
        r["dirs"] -= topdirs                       # that folder becomes the new one
    return r


def _arc_is_dot(raw):
    return not [s for s in raw.replace("\\", "/").split("/") if s not in ("", ".")]


def _arc_parts(raw):
    """An archive entry name as safe path segments, or None if it would land outside the new folder."""
    raw = raw.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    out = []
    for seg in raw.split("/"):
        if seg in ("", "."):
            continue
        if seg == ".." or len(seg.encode("utf-8", "surrogateescape")) > 255 or ZIP_NAME_BAD.search(seg) or PART_RE.match(seg):
            return None
        out.append(seg)
    return out or None


class ArcEnt:
    """One entry of any archive. mode is the full st_mode (type and permission bits), or 0 when unknown."""
    __slots__ = ("raw", "kind", "size", "mode", "mtime", "link", "enc", "h")

    def __init__(self, raw, kind, size=0, mode=0, mtime=None, link=None, enc=False, h=None):
        self.raw, self.kind, self.size, self.mode, self.mtime, self.link, self.enc, self.h = raw, kind, size, mode, mtime, link, enc, h


class ArcBad(Exception):
    """The archive's own data is damaged (never a disk error on our side)."""


ARC_TYPES = ((".tar.gz", "tar"), (".tgz", "tar"), (".tar.bz2", "tar"), (".tbz2", "tar"), (".tbz", "tar"),
             (".tar.xz", "tar"), (".txz", "tar"), (".tar", "tar"), (".zip", "zip"), (".7z", "7z"))
ARC_NAMES = ".zip, .7z, .tar, .tar.gz (.tgz), .tar.bz2 and .tar.xz"


def arc_type(name):
    """(type, name without the extension) for an archive we can extract, else (None, name)."""
    low = name.lower()
    for ext, k in ARC_TYPES:
        if low.endswith(ext) and len(low) > len(ext):
            return k, name[:-len(ext)]
    return None, name


_7z = {"t": 0, "bin": None, "p7zip": False}


def sevenzip():
    """The 7-Zip program, if installed (checked once a minute). 7zz/7z = 7-Zip, older Debian: p7zip's 7z."""
    now = time.time()
    if now - _7z["t"] > 60:
        b, p7 = None, False
        for n in ("7zz", "7z", "7za"):
            for d in ("/usr/bin", "/usr/local/bin", "/bin"):
                if os.access(os.path.join(d, n), os.X_OK):
                    b = os.path.join(d, n)
                    break
            if b:
                break
        if b:
            try:
                out = subprocess.run([b], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     timeout=10, env=_7z_env()).stdout[:600]
                p7 = b"p7zip" in out
                m = re.search(rb"(?:7-Zip|p7zip)[^0-9\n]*?([0-9]+\.[0-9]+)", out)
                _7z["ver"] = m.group(1).decode() if m else None
            except (OSError, subprocess.SubprocessError):
                b = None
        _7z.update(t=now, bin=b, p7zip=p7)
    return _7z["bin"]


def _7z_env():
    return {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "HOME": "/nonexistent"}


try:
    import ctypes
    _libc = ctypes.CDLL(None, use_errno=True)
except (ImportError, OSError):
    _libc = None


def _die_with_parent():          # in a child: if this server stops, the child stops too (never left running alone)
    if _libc is not None:
        _libc.prctl(1, signal.SIGKILL)               # PR_SET_PDEATHSIG


def _can_setuid():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("CapEff:"):
                    caps = int(line.split()[1], 16)
                    return bool(caps & (1 << 6)) and bool(caps & (1 << 7))      # CAP_SETGID, CAP_SETUID
    except (OSError, ValueError):
        pass
    return False


def _7z_no_password():
    return "-p" + "-" * 3                            # a dummy password: an encrypted archive fails instead of asking


def arc_password(v):
    """An archive password from a request: None if none was given. It's handed to 7-Zip on its standard input (never
    on its command line, where other programs could see it), and is never stored or logged."""
    if v is None or v == "":
        return None
    if not isinstance(v, str) or len(v) > 256 or any(c in v for c in "\r\n\x00"):
        raise Fail(400, "That password can't be used: up to 256 characters, without line breaks.")
    return v


def _pw_bytes(pw, times=1):
    return (pw + "\n").encode("utf-8", "surrogateescape") * times


def _7z_pw_err(text):
    t = text.lower()
    return "wrong password" in t or "encrypted" in t or "password" in t


def _arc_open_file(parts, name):
    """Open parts/name for reading without following links. Returns (dir fd, file object)."""
    dfd = open_dir(parts)
    try:
        try:
            f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0), dir_fd=dfd)
        except FileNotFoundError:
            raise Fail(404, '"%s" does not exist any more.' % name)
        except OSError as e:
            raise Fail(403 if e.errno in (errno.EACCES, errno.EPERM) else 400,
                       "Can't open \"%s\": %s." % (name, "it is a link" if e.errno == errno.ELOOP else os_msg(e)))
        fo = os.fdopen(f, "rb")
        if not stat.S_ISREG(os.fstat(f).st_mode):
            fo.close()
            raise Fail(400, '"%s" is not a file.' % name)
        return dfd, fo
    except BaseException:
        os.close(dfd)
        raise


def open_arc(kind, fo, name, pw=None):
    """A reader for an open archive file. It owns fo from here on (close() closes it). With a password, a .zip
    or .7z is read through 7-Zip, which handles both ZipCrypto and AES-256."""
    try:
        if pw and kind in ("zip", "7z"):
            return SevenArc(fo, name, pw, "zip" if kind == "zip" else "7z file")
        return {"zip": ZipArc, "tar": TarArc, "7z": SevenArc}[kind](fo, name)
    except BaseException:
        fo.close()
        raise


class ZipArc:
    def __init__(self, fo, name):
        self.fo, self.name = fo, name
        try:
            self.zf = zipfile.ZipFile(fo)
        except (zipfile.BadZipFile, OSError, ValueError, EOFError):
            raise Fail(400, '"%s" is not a zip file, or it is damaged.' % name)

    @staticmethod
    def ent(zi):
        full = (zi.external_attr >> 16) & 0xFFFF if zi.create_system == 3 else 0
        if zi.is_dir() and full and not stat.S_ISDIR(full):
            full = 0                                   # a folder marked with a file's mode: use the default
        return ArcEnt(zi.filename, _zentry_kind(zi), zi.file_size, full, _zip_mtime(zi), enc=bool(zi.flag_bits & 1), h=zi)

    def info(self, deadline=None):
        return zip_scan(self.zf)

    def entries(self):
        for zi in self.zf.infolist():
            yield self.ent(zi)

    def open(self, e):
        try:
            return self.zf.open(e.h)
        except NotImplementedError:
            raise Fail(400, '"%s" uses a compression method that isn\'t supported here. Try the Terminal tab: 7z x "%s"' % (e.raw[:200], self.name))
        except (zipfile.BadZipFile, zlib.error, EOFError, ValueError) as x:
            raise ArcBad(str(x))

    def link_target(self, e):
        if e.size > 4096:
            return None
        with self.open(e) as r:
            return r.read(4097)

    def pos(self):
        return None

    def finish(self):
        pass

    def close(self):
        self.zf.close()
        self.fo.close()


class _Counted:
    """Counts how much of the (compressed) archive has been read: the progress of a streamed .tar.gz."""

    def __init__(self, f):
        self.f, self.n = f, 0

    def read(self, n=-1):
        b = self.f.read(n)
        self.n += len(b)
        return b


TAR_ERRORS = (tarfile.TarError, EOFError, zlib.error, OSError, ValueError) + ((_lzma.LZMAError,) if "_lzma" in globals() else ())


class TarArc:
    """A .tar, .tar.gz, .tar.bz2 or .tar.xz, read once from start to end (no need to unpack it twice)."""

    def __init__(self, fo, name):
        self.fo, self.name, self.cnt, self.tf = fo, name, None, None
        self.size = os.fstat(fo.fileno()).st_size

    def _start(self):
        self.fo.seek(0)
        self.cnt = _Counted(self.fo)
        try:
            self.tf = tarfile.open(fileobj=self.cnt, mode="r|*")
        except TAR_ERRORS:
            raise Fail(400, '"%s" is not a tar archive, or it is damaged.' % self.name)

    def _ents(self):
        self._start()
        while True:
            try:
                ti = self.tf.next()
            except TAR_ERRORS as x:
                raise ArcBad(str(x) or "damaged")
            if ti is None:
                return
            self.tf.members.clear()                     # stream mode keeps every header otherwise
            perm = ti.mode & 0o7777
            if ti.isreg():
                e = ArcEnt(ti.name, "file", ti.size, stat.S_IFREG | perm, ti.mtime, h=ti)
            elif ti.isdir():
                e = ArcEnt(ti.name, "dir", 0, stat.S_IFDIR | perm, ti.mtime, h=ti)
            elif ti.issym():
                e = ArcEnt(ti.name, "link", 0, stat.S_IFLNK | 0o777, ti.mtime, link=ti.linkname, h=ti)
            elif ti.islnk():
                e = ArcEnt(ti.name, "hard", 0, stat.S_IFREG | perm, ti.mtime, link=ti.linkname, h=ti)
            else:
                e = ArcEnt(ti.name, "special", 0, 0, ti.mtime, h=ti)
            yield e

    def info(self, deadline=None):
        try:
            return _scan_ents(self._ents(), deadline)
        except ArcBad as x:
            raise Fail(400, '"%s" is damaged (%s).' % (self.name, str(x)[:120]))

    def entries(self):
        return self._ents()

    def open(self, e):
        try:
            return self.tf.extractfile(e.h)
        except TAR_ERRORS as x:
            raise ArcBad(str(x))

    def link_target(self, e):
        return os.fsencode(e.link) if e.link and len(e.link) <= 4096 else None

    def pos(self):
        return self.cnt.n if self.cnt else 0

    def finish(self):
        pass

    def close(self):
        try:
            if self.tf is not None:
                self.tf.close()
        except TAR_ERRORS:
            pass
        self.fo.close()


def _mode_str(s):
    """'drwxr-xr-x' -> st_mode."""
    t = {"-": stat.S_IFREG, "d": stat.S_IFDIR, "l": stat.S_IFLNK, "c": stat.S_IFCHR, "b": stat.S_IFBLK,
         "p": stat.S_IFIFO, "s": stat.S_IFSOCK}.get(s[:1])
    if t is None or len(s) < 10:
        return 0
    m = 0
    for ch, bit in zip(s[1:10], (0o400, 0o200, 0o100, 0o40, 0o20, 0o10, 0o4, 0o2, 0o1)):
        if ch not in "-ST":                          # S/T: setuid/sticky without the x bit
            m |= bit
    return t | m


class _Exact:
    """Exactly n bytes of 7-Zip's output: one file's data."""

    def __init__(self, f, n):
        self.f, self.left = f, n

    def read(self, n=1 << 20):
        if self.left <= 0:
            return b""
        b = self.f.read(min(n, self.left))
        if not b:
            raise ArcBad("the data ends early")
        self.left -= len(b)
        return b

    def drain(self):
        while self.left > 0:
            self.read()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class SevenArc:
    """A .7z, read through 7-Zip. 7-Zip only ever reads the archive and writes its contents to a pipe, in the order
    it lists them; this server writes every file itself, with the same checks as for a zip. 7-Zip never writes to disk."""

    def __init__(self, fo, name, pw=None, what="7z file"):
        self.fo, self.name, self.p, self.err, self.cur = fo, name, None, None, None
        self.pw, self.what = pw, what
        self.bin = sevenzip()
        if not self.bin:
            raise Fail(400, "7-Zip isn't installed on the Pi, so %s can't be opened. Install it with: sudo apt install 7zip "
                            "(or run setup again and answer Yes to 7-Zip)." % ("password-protected zips" if what == "zip" else ".7z files"))
        self.path = "/proc/self/fd/%d" % fo.fileno()
        self.list = None

    def _pwa(self):          # with a password, 7-Zip asks for it on stdin; without, a dummy one makes it fail instead
        return [] if self.pw else [_7z_no_password()]

    def _bad_pw(self):
        return Fail(400, "Wrong password for \"%s\"." % self.name, wrongPassword=True)

    def verify(self):
        """The password opens it? Listing already proves it when the names are encrypted too; otherwise 7-Zip
        tests the smallest encrypted file. (If that takes too long, extracting will tell.)"""
        if not self.pw:
            return
        enc = [e for e in self._list() if e.enc and e.kind == "file"]
        if not enc:
            return
        e = min(enc, key=lambda x: x.size)
        args = [self.bin, "t", "-y"] + ([] if _7z["p7zip"] else ["-spd"]) + ["--", self.path, e.raw]
        try:
            kw = self._kw()
            kw.pop("stdin", None)
            r = subprocess.run(args, input=_pw_bytes(self.pw), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20, **kw)
        except subprocess.TimeoutExpired:
            return
        except OSError as x:
            raise Fail(500, "7-Zip couldn't be started (%s)." % os_msg(x))
        if r.returncode != 0 and _7z_pw_err(r.stdout[-4000:].decode("utf-8", "replace")):
            raise self._bad_pw()

    def pw_failed(self):
        """After extracting stopped early: did 7-Zip say the password was wrong?"""
        if self.p is None or self.err is None:
            return False
        try:
            self.p.wait(timeout=5)
            self.err.seek(0)
            return _7z_pw_err(self.err.read()[-4000:].decode("utf-8", "replace"))
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _kw(self):
        kw = {"pass_fds": (self.fo.fileno(),), "stdin": subprocess.PIPE if self.pw else subprocess.DEVNULL, "env": _7z_env(),
              "preexec_fn": _die_with_parent}
        if os.geteuid() == 0 and _can_setuid():      # admin mode: 7-Zip reads the archive as whoever owns it, not as root
            st = os.fstat(self.fo.fileno())
            if st.st_uid != 0:
                kw.update(user=st.st_uid, group=st.st_gid, extra_groups=[])
        return kw

    def _list(self):
        if self.list is not None:
            return self.list
        try:
            kw = self._kw()
            if self.pw:
                kw.pop("stdin")
                kw["input"] = _pw_bytes(self.pw)
            r = subprocess.run([self.bin, "l", "-slt"] + self._pwa() + ["--", self.path], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=180, **kw)
        except subprocess.TimeoutExpired:
            raise Fail(400, "7-Zip took too long to read \"%s\"." % self.name)
        except OSError as x:
            raise Fail(500, "7-Zip couldn't be started (%s)." % os_msg(x))
        err = (r.stderr + r.stdout[-2000:]).decode("utf-8", "replace")
        if r.returncode != 0:
            if _7z_pw_err(err):
                if self.pw:
                    raise self._bad_pw()
                raise Fail(400, '"%s" is password-protected. Type its password to extract it.' % self.name, needPassword=True)
            raise Fail(400, '"%s" is not a %s, or it is damaged.' % (self.name, self.what))
        text = r.stdout.decode("utf-8", "surrogateescape")
        _, sep, body = text.partition("\n----------\n")
        if not sep:
            raise Fail(400, '"%s" is not a %s, or it is damaged.' % (self.name, self.what))
        rows, cur = [], None
        for line in body.split("\n"):
            if line.startswith("Path = "):
                cur = {"Path": line[7:]}
                rows.append(cur)
                if len(rows) > UNZIP_MAX_ENTRIES:
                    raise Fail(400, "This archive lists more than %d items, the most that can be extracted here." % UNZIP_MAX_ENTRIES)
            elif cur is not None and " = " in line:
                k, _, v = line.partition(" = ")
                cur.setdefault(k, v)
        out = []
        for c in rows:
            attr = c.get("Attributes", "")
            um = re.search(r"(?:^|\s)([-dlcbps][-rwxsStT]{9})(?:\s|$)", attr)
            full = _mode_str(um.group(1)) if um else 0
            if full:
                kind = {stat.S_IFDIR: "dir", stat.S_IFLNK: "link", stat.S_IFREG: "file"}.get(stat.S_IFMT(full), "special")
            else:
                kind = "dir" if ("D" in attr.split(" ")[0] or c.get("Folder") == "+") else "file"
            try:
                size = max(0, int(c.get("Size") or 0))
            except ValueError:
                size = 0
            mt = None
            try:
                mt = time.mktime(time.strptime(c.get("Modified", "")[:19], "%Y-%m-%d %H:%M:%S"))
            except (ValueError, OverflowError):
                pass
            out.append(ArcEnt(c["Path"], kind, size if kind != "dir" else 0, full, mt, enc=c.get("Encrypted") == "+",
                              h=size))           # h: how many bytes 7-Zip writes for it
        self.list = out
        return out

    def info(self, deadline=None):
        return _scan_ents(iter(self._list()))

    def entries(self):
        ents = self._list()
        self.err = tempfile.TemporaryFile()
        try:
            self.p = subprocess.Popen([self.bin, "x", "-so", "-y"] + self._pwa() + ["--", self.path], stdout=subprocess.PIPE,
                                      stderr=self.err, bufsize=1 << 20, **self._kw())
        except OSError as x:
            raise Fail(500, "7-Zip couldn't be started (%s)." % os_msg(x))
        if self.pw:
            try:
                self.p.stdin.write(_pw_bytes(self.pw))
                self.p.stdin.close()
            except OSError:
                pass
        for e in ents:
            self.cur = _Exact(self.p.stdout, e.h)
            yield e
            self.cur.drain()                          # whatever wasn't used (a skipped entry) is read past
        self.cur = None

    def open(self, e):
        return self.cur

    def link_target(self, e):
        if e.h > 4096:
            return None
        return self.cur.read(4097)

    def pos(self):
        return None

    def finish(self):
        extra = self.p.stdout.read(1)
        rc = self.p.wait()
        if rc != 0 or extra:
            self.err.seek(0)
            msg = [ln.strip() for ln in self.err.read()[-3000:].decode("utf-8", "replace").splitlines() if ln.strip()]
            if self.pw and _7z_pw_err(" ".join(msg)):
                raise self._bad_pw()
            raise ArcBad((msg[-1] if msg else "7-Zip stopped with code %d" % rc)[:160] if rc else "more data than listed")

    def close(self):
        if self.p is not None:
            if self.p.poll() is None:
                self.p.kill()
            for f in (self.p.stdout, self.p.stdin):
                try:
                    if f is not None:
                        f.close()
                except OSError:
                    pass
            self.p.wait()
        if self.err is not None:
            self.err.close()
        self.fo.close()


def _free_folder_name(dfd, want):
    want = want[:200]
    for i in range(1, 1000):
        n = want if i == 1 else "%s (%d)" % (want, i)
        try:
            os.stat(n, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            return n
    return want + " " + secrets.token_hex(3)


def _zip_mtime(zi):
    try:
        return time.mktime(tuple(zi.date_time) + (0, 0, -1))
    except (OverflowError, ValueError):
        return None


def _safe_mode(full, kind):
    m = full & 0o777
    if not m or (kind == "dir" and not stat.S_ISDIR(full)):     # no mode, or a folder marked with a file's mode
        return CFG["new_dir_mode"] if kind == "dir" else CFG["new_file_mode"]
    m &= ~0o022                                     # never world- or group-writable, never setuid
    if kind == "dir":
        return m | 0o700 | ((m & 0o444) >> 2)       # a folder anyone may read can also be opened
    return m | 0o400


def _set_time(fd, t):
    try:
        if t is not None and 0 <= float(t) < 4102444800:
            os.utime(fd, (float(t), float(t)))
    except (OverflowError, ValueError, OSError):
        pass


def _mkdirs(base, parts):
    """Open base/parts as a dir fd, creating missing folders. Never follows a link."""
    fd = os.dup(base)
    try:
        for seg in parts:
            try:
                os.mkdir(seg, 0o700, dir_fd=fd)
                inherit_owner(fd, seg)
            except FileExistsError:
                pass
            nfd = os.open(seg, O_DIR, dir_fd=fd)
            os.close(fd)
            fd = nfd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _link_inside(parts, target):
    """Does a link at parts (inside the new folder) pointing to target stay inside it?"""
    if not target or target.startswith("/") or "\x00" in target:
        return False
    depth = len(parts) - 1
    for seg in target.split("/"):
        if seg == "..":
            depth -= 1
        elif seg not in ("", "."):
            depth += 1
        if depth < 0:
            return False
    return True


def unzip_run(j):
    """Extract any supported archive (j["type"]: zip, tar or 7z) into a new folder."""
    src = dst = out = None
    arc = None
    made_folder = False
    end = None                                      # the end state is shown only after the cleanup is done
    what = {"zip": "zip", "tar": "archive", "7z": "7z file"}.get(j.get("type"), "archive")
    pw = j.pop("_pw", None)                         # kept only in this thread from here on
    try:
        src, fo = _arc_open_file(j["dirParts"], j["zip"])
        arc = open_arc(j.get("type", "zip"), fo, j["zip"], pw)
        if pw:
            arc.verify()                              # a wrong password stops here, before a folder is made
        dst = open_dir(j["destParts"])
        j.update(files=0, dirs=0, links=0, skipped=[], skippedN=0, skippedSome=False)
        if j.get("type") == "tar":                  # read once, start to end: progress is how far through the archive we are
            j["byArchive"] = True
            j["total"] = arc.size
            free = free_space(dst)
            if free < SPARE + (1 << 20):
                raise Fail(507, "That disk has less than %s free, so nothing can be extracted there." % _hsize(SPARE))
        else:
            sc = arc.info()
            if sc["encrypted"] and not pw:
                raise Fail(400, "This %s is password-protected. Extract it again and type its password." % what)
            j["total"] = sc["total"]
            need = sc["total"] + 4096 * (sc["files"] + sc["dirs"] + sc["links"] + 1)
            free = free_space(dst)
            if free < need + SPARE:
                raise Fail(507, "Not enough free space: this %s unpacks to %s, but only %s is free on that disk "
                           "(%s is always kept free)." % (what, _hsize(need), _hsize(max(0, free - SPARE)), _hsize(SPARE)))
        try:
            os.mkdir(j["name"], 0o700, dir_fd=dst)
        except FileExistsError:
            raise Fail(409, '"%s" already exists. Choose another folder name.' % j["name"])
        made_folder = True
        inherit_owner(dst, j["name"])
        out = os.open(j["name"], O_DIR, dir_fd=dst)
        j["phase"] = "unzip"
        j["state"] = "unzipping"
        last_check = [0]
        written = [0]
        dirs, links, hards, seen, tops = {}, [], [], set(), set()

        def skip(arc_name, why):
            j["skippedN"] += 1
            if len(j["skipped"]) < 20:
                j["skipped"].append("%s (%s)" % (arc_name[:200], why))
            else:
                j["skippedSome"] = True

        def progress(n):
            written[0] += n
            j["done"] = arc.pos() if j.get("byArchive") else written[0]
            if written[0] - last_check[0] >= (64 << 20):
                last_check[0] = written[0]
                if free_space(out) < SPARE // 2:
                    raise Fail(507, "Stopped: the disk is nearly full (less than %s free)." % _hsize(SPARE // 2))
        count = 0
        try:
            for e in arc.entries():
                if j["cancel"]:
                    raise ZipStop("cancelled")
                count += 1
                if count > UNZIP_MAX_ENTRIES:
                    raise Fail(400, "This archive has more than %d items, the most that can be extracted here." % UNZIP_MAX_ENTRIES)
                if j.get("byArchive"):
                    j["done"] = arc.pos()
                parts = _arc_parts(e.raw)
                if parts is None and e.kind == "dir" and _arc_is_dot(e.raw):
                    continue                            # "./" at the top of many tar files
                if parts is None:
                    skip(e.raw, "unsafe name or path")
                    continue
                if e.kind == "special":
                    skip(e.raw, "not a normal file")
                    continue
                if e.enc and not pw:
                    raise Fail(400, "This %s is password-protected. Extract it again and type its password." % what)
                tops.add(parts[0] if (len(parts) > 1 or e.kind == "dir") else None)
                if e.kind == "dir":
                    try:
                        os.close(_mkdirs(out, parts))
                    except OSError as x:
                        skip(e.raw, "a file has that name" if x.errno in (errno.ENOTDIR, errno.ELOOP, errno.EEXIST) else os_msg(x))
                        continue
                    dirs[tuple(parts)] = (e.mode, e.mtime)
                    continue
                if e.kind == "link":
                    t = arc.link_target(e)
                    if t is None:
                        skip(e.raw, "link target too long")
                        continue
                    links.append((e.raw, parts, t.decode("utf-8", "surrogateescape")))
                    continue
                if e.kind == "hard":
                    hards.append((e.raw, parts, e.link or ""))
                    continue
                key = tuple(parts)
                if key in seen:
                    skip(e.raw, "listed twice in the archive; the first one was kept")
                    continue
                try:
                    pfd = _mkdirs(out, parts[:-1])
                except OSError as x:
                    skip(e.raw, "its folder couldn't be made: " + ("a file has that name" if x.errno in (errno.ENOTDIR, errno.ELOOP, errno.EEXIST) else os_msg(x)))
                    continue
                try:
                    try:
                        f = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=pfd)
                    except FileExistsError:
                        skip(e.raw, "a folder in the archive has the same name")
                        continue
                    seen.add(key)
                    try:
                        inherit_owner(pfd, parts[-1])
                        left = e.size
                        r = arc.open(e)
                        try:
                            while True:
                                if j["cancel"]:
                                    raise ZipStop("cancelled")
                                try:
                                    b = r.read(1 << 20)
                                except NotImplementedError:
                                    raise Fail(400, '"%s" uses a compression method that isn\'t supported here.' % e.raw[:200])
                                except (ArcBad, Fail, ZipStop):
                                    raise
                                except Exception as x:  # noqa: anything reading the archive's data means it's damaged
                                    raise ArcBad(str(x) or type(x).__name__)
                                if not b:
                                    break
                                left -= len(b)
                                if left < 0:
                                    raise Fail(400, '"%s" unpacks to more than the %s says. The %s is damaged or made to fill the disk, so it was stopped.' % (e.raw[:200], what, what))
                                write_all(f, b)
                                progress(len(b))
                        finally:
                            if r is not None and not isinstance(r, _Exact):
                                r.close()
                        if left:
                            raise ArcBad('"%s" is shorter than the %s says' % (e.raw[:200], what))
                        os.fchmod(f, _safe_mode(e.mode, "file"))
                        _set_time(f, e.mtime)
                    finally:
                        os.close(f)
                    j["files"] += 1
                finally:
                    os.close(pfd)
            arc.finish()
        except ArcBad as x:
            if pw and getattr(arc, "pw_failed", None) and arc.pw_failed():
                raise Fail(400, "Wrong password for \"%s\". Nothing was kept." % j["zip"])
            raise Fail(400, "The %s is damaged (%s). Nothing was kept." % (what, str(x)[:160] or "bad data"))
        # everything inside one folder: that folder becomes the new one (moved up, so nothing is nested twice)
        if j["strip"] and len(tops) == 1 and None not in tops:
            top = tops.pop()
            tmpn = ".pfm-strip-" + secrets.token_hex(8)
            os.rename(top, tmpn, src_dir_fd=out, dst_dir_fd=out)
            tfd = os.open(tmpn, O_DIR, dir_fd=out)
            try:
                for n in [de.name for de in os.scandir(tfd)]:
                    os.rename(n, n, src_dir_fd=tfd, dst_dir_fd=out)
            finally:
                os.close(tfd)
            os.rmdir(tmpn, dir_fd=out)
            dirs = {k[1:]: v for k, v in dirs.items()}
            links = [(a, p[1:], t) for a, p, t in links]
            hards = [(a, p[1:], t) for a, p, t in hards]
            seen = {k[1:] for k in seen}
            strip = 1
        else:
            strip = 0
        # hard links (tar): only to a file this archive made
        for raw, parts, target in hards:
            if j["cancel"]:
                raise ZipStop("cancelled")
            tp = _arc_parts(target)
            tp = tp[strip:] if tp else None
            if not parts or not tp or tuple(tp) not in seen or tuple(parts) in seen:
                skip(raw, "hard link to something that isn't a file in the archive")
                continue
            try:
                spfd = _mkdirs(out, tp[:-1])
            except OSError as x:
                skip(raw, os_msg(x))
                continue
            try:
                dpfd = _mkdirs(out, parts[:-1])
            except OSError as x:
                os.close(spfd)
                skip(raw, os_msg(x))
                continue
            try:
                try:
                    os.link(tp[-1], parts[-1], src_dir_fd=spfd, dst_dir_fd=dpfd, follow_symlinks=False)
                except OSError as x:
                    if x.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK):
                        raise
                    sf = os.open(tp[-1], os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=spfd)   # no hard links on FAT: copy
                    try:
                        df = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=dpfd)
                        try:
                            while True:
                                b = os.read(sf, 1 << 20)
                                if not b:
                                    break
                                write_all(df, b)
                                progress(len(b))
                            os.fchmod(df, os.fstat(sf).st_mode & 0o777)
                        finally:
                            os.close(df)
                    finally:
                        os.close(sf)
                seen.add(tuple(parts))
                j["files"] += 1
            except OSError as x:
                skip(raw, "couldn't make the hard link: " + ("something has that name" if x.errno == errno.EEXIST else os_msg(x)))
            finally:
                os.close(spfd)
                os.close(dpfd)
        # links last, and only if they stay inside the new folder (so a link can't redirect anything)
        for raw, parts, target in links:
            if j["cancel"]:
                raise ZipStop("cancelled")
            if not parts:
                skip(raw, "a link in place of the folder itself")
                continue
            if not _link_inside(parts, target):
                skip(raw, "link to %s points outside the folder" % (target[:100] or "nothing"))
                continue
            try:
                pfd = _mkdirs(out, parts[:-1])
            except OSError as x:
                skip(raw, os_msg(x))
                continue
            try:
                os.symlink(target, parts[-1], dir_fd=pfd)
                inherit_owner(pfd, parts[-1])
                j["links"] += 1
            except OSError as x:
                skip(raw, "couldn't make the link: " + ("something has that name" if x.errno == errno.EEXIST else os_msg(x)))
            finally:
                os.close(pfd)
        # folder modes and dates last (a read-only folder in the archive would otherwise block its own files)
        for key in sorted(dirs, key=len, reverse=True):
            mode, mtime = dirs[key]
            try:
                fd = _mkdirs(out, list(key))
            except OSError:
                continue
            try:
                os.fchmod(fd, _safe_mode(mode, "dir"))
                _set_time(fd, mtime)
            finally:
                os.close(fd)
        if () not in dirs:
            os.fchmod(out, CFG["new_dir_mode"])

        def count_dirs(fd):
            n = 0
            for de in os.scandir(fd):
                if de.is_dir(follow_symlinks=False):
                    sub = os.open(de.name, O_DIR, dir_fd=fd)
                    try:
                        n += 1 + count_dirs(sub)
                    finally:
                        os.close(sub)
            return n
        j["dirs"] = count_dirs(out)
        j["size"] = written[0]
        if j.get("byArchive"):
            j["done"] = j["total"]
        j["state"] = "done"
        made_folder = False
        log("extracted:", rel_str(j["dirParts"] + [j["zip"]]), "to", rel_str(j["destParts"] + [j["name"]]), j["files"], "files")
    except ZipStop:
        end = ("cancelled", "Cancelled. Nothing was kept.")
    except Fail as e:
        end = ("error", e.msg)
    except Exception as e:  # noqa
        if isinstance(e, OSError) and e.errno == errno.ENOSPC:
            end = ("error", "Stopped: the disk is full. Nothing was kept.")
        else:
            log("extract failed:", repr(e))
            end = ("error", "Extracting failed (%s). Nothing was kept." % (os_msg(e) if isinstance(e, OSError) else "internal error"))
    finally:
        if out is not None:
            os.close(out)
        if arc is not None:
            try:
                arc.close()
            except Exception as e:  # noqa
                log("extract: closing the archive:", repr(e))
        if made_folder and dst is not None:
            try:
                rm_tree(dst, j["name"], [0])
            except OSError as e:
                log("extract: couldn't remove the partial folder:", repr(e))
        for fd_ in (src, dst):
            if fd_ is not None:
                os.close(fd_)
        if end:
            j["state"], j["error"] = end
        j["finished"] = time.time()


def _hsize(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return ("%d %s" % (n, u)) if u == "B" else ("%.1f %s" % (n, u))
        n /= 1024.0
    return "%.1f TB" % n


# ----------------------------------------------------------------------------- processes (task manager)
# Read from /proc only when the Processes tab asks (it polls only while it is open).
_pp = {"t": 0.0, "cpu": {}, "res": None}
_pp_lock = threading.Lock()
CLK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
NCPU = os.cpu_count() or 1
STATES = {"R": "running", "S": "sleeping", "D": "waiting on disk", "Z": "zombie", "T": "stopped", "t": "traced",
          "I": "idle", "X": "dead", "P": "parked", "W": "paging", "K": "wakekill"}


def _boot_time():
    for line in _read("/proc/stat").splitlines():
        if line.startswith("btime "):
            return int(line.split()[1])
    return 0


INTERP_RE = re.compile(r"^(python[0-9.]*|pypy[0-9.]*|node|nodejs|deno|bun|perl[0-9.]*|ruby[0-9.]*|php[0-9.]*(-cgi)?|"
                       r"bash|sh|dash|zsh|ksh|lua[0-9.]*|java|Rscript|tclsh[0-9.]*)\Z")
OPT_WITH_VALUE = {"-W", "-X", "-Q", "-r", "--require", "--import", "--loader", "-I", "-cp", "-classpath", "--class-path",
                  "-c:", "--inspect-port", "--max-old-space-size", "-d", "-n"}
SCRIPT_EXT = re.compile(r"\.(py|pyw|pyc|js|mjs|cjs|ts|pl|pm|rb|sh|bash|php|jar|lua|r|tcl)\Z", re.I)


def script_of(argv, comm):
    """What an interpreter is running: python3 /x/backup.py -> "backup", python3 -m http.server -> "http.server"."""
    if not argv:
        return ""
    exe = os.path.basename(argv[0]).lstrip("-")
    if not (INTERP_RE.match(exe) or INTERP_RE.match(comm)):
        return ""
    args, i = argv[1:], 0
    while i < len(args):
        a = args[i]
        if a in ("-m", "-jar") and i + 1 < len(args):
            return SCRIPT_EXT.sub("", os.path.basename(args[i + 1])) if a == "-jar" else args[i + 1]
        if a in ("-c", "-e", "--eval", "-E"):
            return ""                                    # inline code: nothing useful to show
        if a == "--":
            i += 1
            break
        if a.startswith("-"):
            if a in OPT_WITH_VALUE:
                i += 1
            i += 1
            continue
        break
    if i >= len(args):
        return ""
    return SCRIPT_EXT.sub("", os.path.basename(args[i].rstrip("/")))[:60]


def processes():
    with _pp_lock:
        now = time.time()
        if _pp["res"] and now - _pp["t"] < 1.0:          # several open tabs share one reading per second
            return _pp["res"]
        boot = _boot_time()
        mem_total = 0
        for line in _read("/proc/meminfo").splitlines():
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1]) * 1024
        dt = now - _pp["t"] if _pp["t"] else 0
        prev, cur, out = _pp["cpu"], {}, []
        users = {}
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            pid = int(name)
            try:
                with open("/proc/%d/stat" % pid, "rb") as f:
                    raw = f.read().decode("utf-8", "replace")
                st = os.stat("/proc/%d" % pid)
            except OSError:
                continue                                  # ended while we looked
            l, r = raw.find("("), raw.rfind(")")
            comm, f_ = raw[l + 1:r], raw[r + 2:].split()
            try:
                ppid, ticks = int(f_[1]), int(f_[11]) + int(f_[12])
                nice, threads, start = int(f_[16]), int(f_[17]), int(f_[19])
                rss = int(f_[21]) * PAGE
            except (IndexError, ValueError):
                continue
            key = (pid, start)
            cur[key] = ticks
            cpu = None
            if dt > 0 and key in prev:
                cpu = round(max(0.0, (ticks - prev[key]) / CLK / dt * 100), 1)   # 100 = one whole core
            cmd, argv = "", []
            try:
                with open("/proc/%d/cmdline" % pid, "rb") as f:
                    raw_cmd = f.read(4096)
                argv = [a.decode("utf-8", "replace") for a in raw_cmd.rstrip(b"\0").split(b"\0")] if raw_cmd else []
                cmd = " ".join(argv).strip()
            except OSError:
                pass
            uid = st.st_uid
            if uid not in users:
                users[uid] = user_name(uid)
            out.append({"pid": pid, "ppid": ppid, "name": comm, "script": script_of(argv, comm), "cmd": cmd[:400], "user": users[uid], "uid": uid,
                        "state": f_[0], "cpu": cpu, "rss": rss, "threads": threads, "nice": nice,
                        "started": boot + start / CLK if boot else None,
                        "kernel": pid == 2 or ppid == 2})
        _pp["cpu"], _pp["t"] = cur, now
        la = [float(x) for x in _read("/proc/loadavg", "0 0 0").split()[:3]]
        _pp["res"] = {"time": now, "procs": out, "memTotal": mem_total, "cores": NCPU, "load": la,
                      "states": STATES, "me": os.getuid(), "first": dt == 0}
        return _pp["res"]


def signal_process(pid, sig):
    if pid <= 2:
        raise Fail(403, "That is a core system process and can't be stopped from here.", noAdmin=True)
    try:
        with open("/proc/%d/stat" % pid, "rb") as f:
            raw = f.read().decode("utf-8", "replace")
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            cmd = f.read(4096)
        comm = raw[raw.find("(") + 1:raw.rfind(")")]
        if int(raw[raw.rfind(")") + 2:].split()[1]) == 2:
            raise Fail(403, "That is a kernel thread and can't be stopped.", noAdmin=True)
        if pid in (os.getpid(), os.getppid()) or b"filemanager-server.py" in cmd:
            raise Fail(403, "That is Pi-Manager itself. Use: sudo systemctl restart pi-manager", noAdmin=True)
        if comm == "lighttpd":
            raise Fail(403, "That is the web server showing this page (and your other sites). Use: sudo systemctl restart lighttpd", noAdmin=True)
        os.kill(pid, sig)
    except FileNotFoundError:
        raise Fail(404, "That process has already ended.")
    except ProcessLookupError:
        raise Fail(404, "That process has already ended.")
    except PermissionError:
        raise Fail(403, "No permission to stop that process (it belongs to another user). Unlock admin to stop it.", admin=True)


# ----------------------------------------------------------------------------- services (systemd)
SVC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:\\-]{0,239}\.service\Z")
SVC_KEEP_RUNNING = {   # stopping these would cut you off from the Pi or this page; restart is fine
    "lighttpd", "pi-manager", "pi-manager-admin", "pi-filemanager", "pi-filemanager-admin", "ssh", "sshd", "dbus", "dbus-broker", "systemd-journald",
    "systemd-logind", "systemd-udevd", "systemd-networkd", "systemd-resolved", "NetworkManager", "dhcpcd",
    "wpa_supplicant", "networking", "getty@tty1"}
SVC_NO_RESTART = {"pi-manager-admin", "pi-filemanager-admin", "dbus", "dbus-broker"}     # would break the request itself or the whole system
SVC_DELAYED = {"lighttpd", "pi-manager", "pi-filemanager"}                         # restarted a moment after we answer
_svc_cache = {"t": 0.0, "res": None}


def _systemctl(args, timeout=10):
    import subprocess
    for d in ("/usr/bin", "/bin"):
        exe = os.path.join(d, "systemctl")
        if os.access(exe, os.X_OK):
            break
    else:
        raise Fail(503, "systemd isn't available on this machine.")
    try:
        r = subprocess.run([exe] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                           env={"PATH": "/usr/bin:/bin", "SYSTEMD_COLORS": "0", "SYSTEMD_PAGER": "", "LANG": "C.UTF-8"})
    except subprocess.TimeoutExpired:
        raise Fail(504, "systemctl took too long to answer.")
    except OSError as e:
        raise Fail(503, "Couldn't run systemctl (%s)." % os_msg(e))
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def services():
    now = time.time()
    if _svc_cache["res"] and now - _svc_cache["t"] < 2:
        return _svc_cache["res"]
    rc, out, err = _systemctl(["list-units", "--type=service", "--all", "--plain", "--no-legend", "--no-pager"])
    if rc != 0:
        raise Fail(503, "systemd isn't answering here (%s)." % (err.strip().splitlines() or ["no details"])[-1][:200])
    units = {}
    for line in out.splitlines():
        f = line.strip().lstrip("\u25cf*").split(None, 4)
        if len(f) < 4 or not f[0].endswith(".service"):
            continue
        units[f[0]] = {"unit": f[0], "load": f[1], "active": f[2], "sub": f[3], "desc": f[4] if len(f) > 4 else "", "file": ""}
    rc, out, _ = _systemctl(["list-unit-files", "--type=service", "--no-legend", "--no-pager"])
    for line in (out.splitlines() if rc == 0 else []):
        f = line.split()
        if len(f) < 2 or not f[0].endswith(".service"):
            continue
        if f[0] in units:
            units[f[0]]["file"] = f[1]
        elif "@." not in f[0]:                          # installed but never loaded (e.g. disabled)
            units[f[0]] = {"unit": f[0], "load": "not-loaded", "active": "inactive", "sub": "dead", "desc": "", "file": f[1]}
    for u in units.values():                            # instances (getty@tty1) take their template's state
        if not u["file"] and "@" in u["unit"]:
            u["file"] = "instance"
    res = {"time": now, "services": sorted(units.values(), key=lambda u: u["unit"].lower())}
    _svc_cache.update(t=now, res=res)
    return res


def service_status(unit):
    rc, out, err = _systemctl(["status", "--no-pager", "--full", "--lines=25", "--", unit], timeout=8)
    if rc == 4 or (not out.strip() and "could not be found" in err):
        raise Fail(404, "There is no service called %s." % unit)
    return out or err


def service_action(unit, action):
    name = unit[:-len(".service")]
    base = name.split("@")[0] + "@" if "@" in name else name
    if action == "stop" and (name in SVC_KEEP_RUNNING or base in SVC_KEEP_RUNNING):
        raise Fail(403, "%s can't be stopped from here: it would cut you off from the Pi or this page. Restart it instead." % name, noAdmin=True)
    if action == "restart" and name in SVC_NO_RESTART:
        raise Fail(403, "%s can't be restarted from here. Use: sudo systemctl restart %s" % (name, name), noAdmin=True)
    rc, out, err = _systemctl(["show", "--property=LoadState", "--value", "--", unit])
    if rc != 0 or out.strip() not in ("loaded",):
        raise Fail(404, "There is no service called %s." % name)
    _svc_cache["res"] = None
    if action == "restart" and name in SVC_DELAYED:
        def later():
            time.sleep(1.5)
            _systemctl(["restart", "--", unit], timeout=60)
        threading.Thread(target=later, daemon=True).start()
        return "%s restarts in a moment. This page will be unavailable for a few seconds." % name
    rc, out, err = _systemctl(["--no-block", action, "--", unit], timeout=20)
    if rc != 0:
        raise Fail(500, "systemctl %s %s failed: %s" % (action, name, (err.strip() or out.strip() or "no details")[:300]))
    return {"restart": "Restarting %s.", "stop": "Stopping %s.", "start": "Starting %s."}[action] % name


# ----------------------------------------------------------------------------- system dashboard
_prev = {"cpu": None, "net": None, "t": 0}
_cmd_cache = {}


def _read(path, default=""):
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "replace").strip("\x00 \n")
    except OSError:
        return default


def _cmd(args, ttl=10):
    """Run a small read-only command (vcgencmd, ip, systemctl) with a short cache and timeout."""
    import subprocess
    key = tuple(args)
    now = time.time()
    hit = _cmd_cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    out = None
    for d in ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/opt/vc/bin"):
        exe = os.path.join(d, args[0])
        if os.access(exe, os.X_OK):
            try:
                r = subprocess.run([exe] + list(args[1:]), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
                out = r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else None
            except (OSError, subprocess.SubprocessError):
                out = None
            break
    _cmd_cache[key] = (now, out)
    return out


BITS_OF = {"arm64": 64, "aarch64": 64, "amd64": 64, "x86_64": 64, "riscv64": 64, "ppc64el": 64, "mips64el": 64,
           "armhf": 32, "armel": 32, "armv7l": 32, "armv6l": 32, "i386": 32, "i686": 32}


def os_arch():
    """What the system runs: the installed packages' architecture (arm64 / armhf ...) and the kernel's (aarch64 ...).
    A 32-bit Pi OS can run a 64-bit kernel, so they can differ; tools like Ventoy follow the kernel."""
    kern = os.uname().machine
    user = _cmd(["dpkg", "--print-architecture"], 3600) or ""
    bits = BITS_OF.get(user) or (struct.calcsize("P") * 8)
    return {"system": user or None, "bits": bits, "kernel": kern, "kernelBits": BITS_OF.get(kern)}


_ver_cache = {"t": 0, "v": None, "key": None}


def _ver_key():
    """Changes when a package is installed or upgraded, or a Ventoy version is added or removed."""
    k = []
    for f in ("/var/lib/dpkg/status", VENTOY_HOME, SDIMG_BIN, ISOIMG_BIN):
        try:
            k.append(os.stat(f).st_mtime_ns)
        except OSError:
            k.append(None)
    return tuple(k)


def versions():
    """The versions of what the file manager uses (checked every 10 minutes, and right after an update)."""
    now = time.time()
    key = _ver_key()
    if now - _ver_cache["t"] < 600 and _ver_cache["v"] and _ver_cache["key"] == key:
        return dict(_ver_cache["v"])
    if _ver_cache["key"] != key:
        _7z["t"] = 0                                   # look for 7-Zip again too: it may have just been upgraded
    import platform
    lt = _cmd(["lighttpd", "-v"], 600) or ""
    m = re.search(r"lighttpd/([0-9][0-9.]*)", lt)
    vt = None
    try:
        vt = ventoy_installed()
    except Exception:
        pass
    z = sevenzip()
    v = {"fileManager": VERSION, "lighttpd": m.group(1) if m else None, "ventoy": vt["version"] if vt else None,
         "python": platform.python_version(), "sevenZip": (_7z.get("ver") or "installed") if z else None,
         "sevenZipKind": ("p7zip" if _7z.get("p7zip") else "7-Zip") if z else None,
         "sdimager": tool_installed("sdimager"), "isoimager": tool_installed("isoimager")}
    _ver_cache.update(t=now, v=v, key=key)
    return dict(v)


# -- what the file manager relies on, and updates for it. Packages come from apt (signed, matched to this OS).
# Ventoy isn't in apt: its newest release is looked up on GitHub, and an update is only used when its
# SHA-256 matches the checksum list published on GitHub AND the separate copy on SourceForge.
COMPONENTS = [  # (package, label, what it's for)
    ("lighttpd", "lighttpd", "web server in front of Pi-Manager"),
    ("lighttpd-mod-openssl", "lighttpd TLS module", "HTTPS"),
    ("python3", "Python", "runs Pi-Manager"),
    ("openssl", "OpenSSL", "HTTPS certificates"),
    ("7zip", "7-Zip", "making and opening .7z files"),
    ("p7zip-full", "7-Zip (p7zip)", "making and opening .7z files"),
    ("curl", "curl", "downloading Ventoy"),
    ("parted", "parted", "Partition Manager"),
    ("fdisk", "fdisk", "partition tables (sfdisk)"),
    ("util-linux", "util-linux", "lsblk, mount, partx"),
    ("e2fsprogs", "e2fsprogs", "ext4 (format, resize, check)"),
    ("dosfstools", "dosfstools", "FAT32"),
    ("exfatprogs", "exfatprogs", "exFAT"),
    ("ntfs-3g", "ntfs-3g", "NTFS"),
    ("udisks2", "udisks2", "safely removing drives (optional)"),
    ("ufw", "ufw", "the firewall (Network \u2192 Firewall and Rules)"),
    ("miniupnpc", "miniupnpc (upnpc)", "the router check (Network \u2192 Firewall \u2192 Router (UPnP))"),
    ("gdisk", "gdisk", "GPT cards in SD Imager"),
    ("zstd", "zstd", "zstd-compressed backups in SD Imager"),
    ("wimtools", "wimtools", "Windows ISOs on USB sticks in ISOImager"),
    ("xorriso", "xorriso", "making ISOs in ISOImager"),
    ("mtools", "mtools", "UEFI-bootable ISOs in ISOImager"),
    ("isolinux", "isolinux", "USB-bootable Linux ISOs in ISOImager"),
    ("genisoimage", "genisoimage", "Windows ISOs with files over 4 GB in ISOImager"),
    ("gnupg", "GnuPG", "checking signatures in ISOImager"),
    ("gddrescue", "GNU ddrescue", "scratched discs in ISOImager (rescue mode)"),
]
OPTIONAL = {"lighttpd-mod-openssl", "p7zip-full", "7zip", "udisks2", "exfatprogs", "ntfs-3g", "dosfstools", "curl", "ufw", "miniupnpc", "gdisk", "zstd",
            "wimtools", "xorriso", "mtools", "isolinux", "genisoimage", "gnupg", "gddrescue"}
VENTOY_SRC = {"latest_api": "https://api.github.com/repos/ventoy/Ventoy/releases/latest",
              "latest_page": "https://github.com/ventoy/Ventoy/releases/latest",
              "tgz": ["https://github.com/ventoy/Ventoy/releases/download/v{v}/ventoy-{v}-linux.tar.gz",
                      "https://sourceforge.net/projects/ventoy/files/v{v}/ventoy-{v}-linux.tar.gz/download"],
              "sums": ["https://github.com/ventoy/Ventoy/releases/download/v{v}/sha256.txt",
                       "https://sourceforge.net/projects/ventoy/files/v{v}/sha256.txt/download"]}
VENTOY_SRC.update(CFG.get("ventoy_sources") or {})          # (tests point these at a local copy)
_vt_latest = {"t": 0, "v": None, "err": None}
UPDATE_REPO = str(CFG.get("update_repo") or "amec0e/pi-manager")    # new versions of Pi-Manager: the main branch of this repo
_pm_latest = {"t": 0, "v": None, "url": None, "err": None}
UPDATE_RAW = str(CFG.get("update_raw") or "https://raw.githubusercontent.com").rstrip("/")   # (tests point these
UPDATE_API = str(CFG.get("update_api") or "https://api.github.com").rstrip("/")              #  three at a local copy)
UPDATE_ZIP = str(CFG.get("update_zip") or "https://codeload.github.com").rstrip("/")
SELF_DIR = CFG.get("self_update_dir") or "/var/cache/pi-manager-update"     # root's work folder for updating Pi-Manager itself


# -- network trouble in plain words. A Pi on Wi-Fi now and then can't look a name up for a moment, so the questions
#    and downloads below try again a couple of times when the network (not GitHub's answer) was the problem.
NET_CHECK = "Check the Pi's internet connection and try again."
CURL_NET_RC = (5, 6, 7, 35, 52, 56)      # curl: proxy or host not found, no connection, TLS start, empty reply, cut off


def net_why(e):
    """An exception from urllib -> (what went wrong in words, kind): kind "net" when the Pi couldn't reach the
    server at all, "http" when the server answered with an error, "other" for anything else."""
    import urllib.error
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (403, 429):
            return "GitHub is turning away questions from this network for now (HTTP %d); try again in a while" % e.code, "http"
        if e.code >= 500:
            return "GitHub had a problem of its own (HTTP %d); try again in a while" % e.code, "http"
        return "the server said HTTP %d" % e.code, "http"
    r = getattr(e, "reason", e)
    host = ""
    if isinstance(r, socket.gaierror) or "name resolution" in str(r) or "not known" in str(r):
        return "the Pi couldn't look up the server's address (its DNS didn't answer)", "net"
    if isinstance(r, (socket.timeout, TimeoutError)) or "timed out" in str(r):
        return "the server didn't answer in time", "net"
    if isinstance(r, (ConnectionError, OSError)) and not isinstance(r, str):
        if "CERTIFICATE" in str(r).upper():
            return "the secure connection failed (is the Pi's clock right?)", "net"
        return "the Pi couldn't connect%s (%s)" % (host, os_msg(r) if getattr(r, "errno", None) else str(r)[:80]), "net"
    return str(e)[:120], "other"


def curl_why(rc, msg):
    """curl's exit code and message -> (what went wrong in words, kind), as net_why."""
    m = re.search(r"returned error: (\d{3})", msg or "")
    if rc == 22 and m:
        code = int(m.group(1))
        if code in (403, 429):
            return "GitHub is turning away questions from this network for now (HTTP %d); try again in a while" % code, "http"
        if code >= 500:
            return "GitHub had a problem of its own (HTTP %d); try again in a while" % code, "http"
        return "the server said HTTP %d" % code, "http"
    h = re.search(r"resolve (?:proxy|host):?\s*(\S+)", msg or "")
    if rc in (5, 6):
        return "the Pi couldn't look up %s (its DNS didn't answer)" % (h.group(1) if h else "the server's address"), "net"
    if rc == 7:
        return "the Pi couldn't connect to the server", "net"
    if rc == 28:
        return "the server stopped answering (it timed out)", "net"
    if rc == 18:
        return "the connection closed before the whole file came", "net"
    if rc in (35, 60):
        return "the secure connection failed (is the Pi's clock right?)", "net"
    if rc in (52, 56):
        return "the connection was cut off", "net"
    return (msg or "curl exit code %d" % rc)[-200:], "other"


def net_open(rq, timeout=10, tries=3):
    """urllib.request.urlopen, trying again (after 1 s, then 2 s) when the name couldn't be looked up or the
    connection was refused: a moment's hiccup on the Pi's network. A timeout or an answer from the server isn't
    tried again."""
    import urllib.request
    import urllib.error
    for n in range(tries):
        try:
            return urllib.request.urlopen(rq, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError as e:
            r = e.reason
            if n + 1 >= tries or isinstance(r, (socket.timeout, TimeoutError)) or "timed out" in str(r):
                raise
            time.sleep(n + 1)


def _vtuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def gh_version(repo, cache, fresh=False, what="a new version"):
    """The VERSION file on the main branch of a GitHub repo -> (version, page with the changes, error).
    Only that public file is read: nothing about this Pi is sent. The page's own checks are cached for an hour.
    fresh (Check for updates / Check again) asks GitHub now: through its API, which answers with what's on main
    this second (raw.githubusercontent.com keeps a copy for up to 5 minutes after a push, whatever the request
    says), and the raw file if the API doesn't answer. A repo or VERSION file that isn't there yet says so."""
    now = time.time()
    age = now - cache["t"]
    keep = 3600 if cache["v"] else 120          # a failed check is asked again after 2 minutes, not an hour
    if (age < keep and not fresh or age < 15 and cache.get("fresh")) and (cache["v"] or cache["err"]):
        return cache["v"], cache["url"], cache["err"]
    import urllib.request
    import urllib.error
    v, err, missing, kind = None, None, 0, None
    urls = [("%s/%s/main/VERSION" % (UPDATE_RAW, repo), {})]
    if fresh:
        urls.insert(0, ("%s/repos/%s/contents/VERSION?ref=main" % (UPDATE_API, repo), {"Accept": "application/vnd.github.raw"}))
    for url, hdr in urls:
        try:
            h = {"User-Agent": "pi-manager", "Cache-Control": "no-cache"}
            h.update(hdr)
            with net_open(urllib.request.Request(url, headers=h)) as r:
                txt = r.read(256).decode("utf-8", "replace").strip()
            m = re.match(r"^v?(\d{1,3}\.\d{1,3}\.\d{1,3})$", txt)
            v = m.group(1) if m else None
            err, kind = (None, None) if v else ("its VERSION file doesn't hold a version", "other")
        except urllib.error.HTTPError as e:
            missing += e.code == 404
            err, kind = net_why(e)
        except Exception as e:  # noqa
            err, kind = net_why(e)
        if v or kind == "net":                  # (the other address goes through the same network)
            break
    if not v and missing == len(urls):
        msg = "%s has no VERSION file on its main branch yet (or the repository isn't public yet)." % repo
    elif v:
        msg = None
    elif kind == "net":
        msg = "Couldn't reach GitHub to check for %s: %s. %s" % (what, err, NET_CHECK)
    else:
        msg = "Couldn't check GitHub for %s: %s." % (what, err)
    cache.update(t=now, v=v, fresh=fresh, url="https://github.com/%s/commits/main" % repo, err=msg, net=kind == "net" and not v)
    return cache["v"], cache["url"], cache["err"]


def pm_latest(fresh=False):
    """The newest Pi-Manager: the VERSION file on the main branch of UPDATE_REPO."""
    return gh_version(UPDATE_REPO, _pm_latest, fresh)


def ventoy_latest():
    """The newest Ventoy release on GitHub (cached for an hour). -> (version or None, error or None)
    The releases page's redirect first: it isn't counted against the API's 60 questions an hour. The API if not."""
    now = time.time()
    if now - _vt_latest["t"] < 3600 and (_vt_latest["v"] or _vt_latest["err"]):
        return _vt_latest["v"], _vt_latest["err"]
    import urllib.request
    v, err = None, None
    try:
        rq = urllib.request.Request(VENTOY_SRC["latest_page"], headers={"User-Agent": "pi-manager"})
        with net_open(rq) as r:
            m = re.search(r"/tag/v?(\d+\.\d+\.\d+)$", r.geturl())
        v = m.group(1) if m else None
        err, kind = (None, None) if v else ("GitHub didn't say", "other")
    except Exception as e:  # noqa
        err, kind = net_why(e)
    if not v and kind != "net":
        try:
            rq = urllib.request.Request(VENTOY_SRC["latest_api"], headers={"User-Agent": "pi-manager", "Accept": "application/vnd.github+json"})
            with net_open(rq) as r:
                tag = json.loads(r.read(1 << 20) or b"{}").get("tag_name") or ""
            m = re.match(r"^v?(\d+\.\d+\.\d+)$", tag)
            v = m.group(1) if m else None
        except Exception as e:  # noqa
            err, kind = net_why(e)
    _vt_latest.update(t=now if v else now - 3600 + 120, v=v,     # a failed check is asked again after 2 minutes
                      err=None if v else ("Couldn't reach GitHub to check for a new Ventoy: %s.%s" % (err, " " + NET_CHECK if kind == "net" else "")))
    return _vt_latest["v"], _vt_latest["err"]


# -- what changed: the CHANGELOG.md on the main branch, read as a plain file (raw.githubusercontent.com), which isn't
#    counted against the API's 60 questions an hour. "## 2.22.5" starts a version's part.
_changes = {}


def gh_changes(repo, installed, fresh=False, only=None):
    """-> {"items": [{"version", "text"}], "newer": n, "url", "error"}: the versions newer than installed (or, with
    none newer, the newest few), newest first. only: just that version (an update in the activity log); items is
    empty when the changelog doesn't list it."""
    now = time.time()
    c = _changes.get(repo)
    if not c or now - c["t"] > (60 if fresh else 600):
        import urllib.request
        import urllib.error
        txt, err = None, None
        try:
            rq = urllib.request.Request("%s/%s/main/CHANGELOG.md" % (UPDATE_RAW, repo), headers={"User-Agent": "pi-manager"})
            with net_open(rq) as r:
                txt = r.read(1 << 20).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            err = ("%s has no CHANGELOG.md on its main branch yet." % repo) if e.code == 404 else ("Couldn't get the changelog: %s." % net_why(e)[0])
        except Exception as e:  # noqa
            why, kind = net_why(e)
            err = "Couldn't reach GitHub for the changelog: %s.%s" % (why, " " + NET_CHECK if kind == "net" else "")
        items = []
        for part in re.split(r"(?m)^##\s+", txt or "")[1:]:
            head, _, body = part.partition("\n")
            m = re.match(r"v?(\d{1,3}\.\d{1,3}\.\d{1,3})\b(.*)", head.strip())
            if m:
                items.append({"version": m.group(1), "title": m.group(2).strip(" -\u2013\u2014()"), "text": body.strip()[:8000]})
        if txt is not None and not items:                # read, but nothing in it to show (empty, or no "## x.y.z" parts)
            err = "%s's CHANGELOG.md doesn't list any versions yet." % repo
        c = _changes[repo] = {"t": now, "items": items, "err": err if not items else None}
    inst = _vtuple(installed) if installed else (0,)
    newer = [x for x in c["items"] if _vtuple(x["version"]) > inst]
    if only:
        return {"items": [x for x in c["items"] if x["version"] == only][:1], "newer": len(newer), "error": c["err"], "only": only,
                "url": "https://github.com/%s/blob/main/CHANGELOG.md" % repo}
    return {"items": (newer or c["items"][:5])[:30], "newer": len(newer), "error": c["err"],
            "url": "https://github.com/%s/blob/main/CHANGELOG.md" % repo}


def _pkg_names():
    return [c[0] for c in COMPONENTS]


_pkg_cache = {"key": None, "v": None}


def packages_state():
    """packages_state_now(), reused until dpkg's database or apt's package lists change (it takes a few seconds)."""
    try:
        key = (os.stat("/var/lib/dpkg/status").st_mtime_ns, apt_lists_time())
    except OSError:
        key = None
    if key and _pkg_cache["key"] == key and _pkg_cache["v"] is not None:
        return _pkg_cache["v"]
    v = packages_state_now()
    _pkg_cache.update(key=key, v=v)
    return v


def packages_state_now():
    """Installed and candidate (what apt would install) versions, from dpkg and apt's local package lists."""
    names = _pkg_names()
    inst = {}
    try:
        r = subprocess.run(["dpkg-query", "-W", "-f", "${Package}\t${Version}\t${db:Status-Status}\n"] + names,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, env={"PATH": TOOL_PATH, "LC_ALL": "C"})
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            f = line.split("\t")
            if len(f) == 3 and f[2] == "installed":
                inst[f[0].split(":")[0]] = f[1]
    except (OSError, subprocess.SubprocessError):
        return None
    cand = {}
    try:
        r = subprocess.run(["apt-cache", "policy"] + names, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
                           env={"PATH": TOOL_PATH, "LC_ALL": "C"})
        cur = None
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            if line and not line.startswith(" ") and line.endswith(":"):
                cur = line[:-1].split(":")[0]
            elif cur and line.strip().startswith("Candidate:"):
                c = line.split(":", 1)[1].strip()
                cand[cur] = None if c == "(none)" else c
    except (OSError, subprocess.SubprocessError):
        pass
    out = []
    have7 = "7zip" in inst
    for pkg, label, role in COMPONENTS:
        if pkg not in inst and (pkg in ("p7zip-full",) and have7 or pkg == "7zip" and "p7zip-full" in inst):
            continue                                   # one 7-Zip is enough
        if pkg not in inst and pkg not in cand:
            continue                                   # not in this OS's package lists at all
        if pkg not in inst and pkg == "p7zip-full" and cand.get("7zip"):
            continue
        out.append({"pkg": pkg, "label": label, "role": role, "installed": inst.get(pkg), "candidate": cand.get(pkg),
                    "optional": pkg in OPTIONAL})
    return out


def apt_lists_time():
    t = 0
    try:
        for de in os.scandir("/var/lib/apt/lists"):
            if de.name.endswith(("InRelease", "Release")):
                t = max(t, de.stat().st_mtime)
    except OSError:
        pass
    return int(t) or None


# -- How much disk space each add-on that isn't installed would take (the Versions card, since 2.27.0). apt says
#    what it would add, dependencies included, in a simulated install (apt-get -s: no root needed, nothing changes):
#    one for everything missing, so a dependency two add-ons share counts once in the total, and each add-on's own
#    share is what it needs out of that. Sizes are apt's Installed-Size (approximate, as apt says) and download Size.
#    SD Imager and ISOImager: the size of their script on GitHub (one plain-file question an hour, not the API).
#    Worked out in the background and kept until dpkg or apt's package lists change.
_size_state = {"key": None, "v": None, "busy": False, "tools": {}}


def _apt_text(argv, timeout=120):
    r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=timeout,
                       env={"PATH": TOOL_PATH, "LC_ALL": "C", "LANG": "C"})
    return r.returncode, r.stdout.decode("utf-8", "replace")


def _apt_sim(pkgs):
    """-> the packages apt would add to install pkgs (new ones only: an upgrade it would also do isn't counted)."""
    code, out = _apt_text(["apt-get", "-s", "-q", "--no-install-recommends", "install"] + list(pkgs))
    if code != 0:
        errs = [l[3:].strip() for l in out.splitlines() if l.startswith("E:")]
        raise ValueError((errs[-1] if errs else "apt-get -s stopped with code %d" % code)[:200])
    return {m.group(1).split(":")[0] for m in re.finditer(r"(?m)^Inst (\S+) (?!\[)", out)}


def _apt_deps(names):
    """{package: the packages it depends on (pre-depends too; every alternative, and what provides a virtual one)}"""
    code, out = _apt_text(["apt-cache", "depends", "--no-recommends", "--no-suggests", "--no-conflicts", "--no-breaks",
                           "--no-replaces", "--no-enhances"] + sorted(names))
    g, cur, virt = {}, None, False
    for line in out.splitlines():
        if line and not line.startswith(" "):
            cur, virt = line.strip().split(":")[0], False
            g.setdefault(cur, set())
            continue
        m = re.match(r"^ [ |](?:Pre)?Depends: (<)?([^>\s]+)", line)
        if m and cur:
            g[cur].add(m.group(2).split(":")[0])
            virt = bool(m.group(1))
        elif virt and cur and line.startswith("    "):
            g[cur].add(line.strip().split(":")[0])
        else:
            virt = False
    return g


def _apt_sizes(names):
    """{package: (installed bytes, download bytes)} for the version apt would install."""
    if not names:
        return {}
    code, out = _apt_text(["apt-cache", "show", "--no-all-versions"] + sorted(names))
    sz, cur = {}, None
    for line in out.splitlines():
        if line.startswith("Package:"):
            cur = line.split(":", 1)[1].strip()
            sz.setdefault(cur, [None, None])
        elif cur and line.startswith("Installed-Size:"):
            sz[cur][0] = int(line.split(":", 1)[1].strip() or 0) * 1024
        elif cur and line.startswith("Size:"):
            sz[cur][1] = int(line.split(":", 1)[1].strip() or 0)
    return {k: tuple(v) for k, v in sz.items() if v[0] is not None and v[1] is not None}


def apt_install_sizes(missing):
    """-> {"pkgs": {pkg: {"size", "dl", "n"} or {"err"}}, "all": {"size", "dl", "n"} or None, "err"}"""
    out = {"pkgs": {}, "all": None, "err": None}
    if not missing:
        return out
    if not tool("apt-get") or not tool("apt-cache"):
        out["err"] = "apt isn't available here, so the sizes aren't known."
        return out
    per = {}
    try:
        union = _apt_sim(missing)
        g = _apt_deps(union)
        for p in missing:
            seen, todo = set(), [p]
            while todo:
                x = todo.pop()
                if x in seen or x not in union:
                    continue
                seen.add(x)
                todo.extend(g.get(x, ()))
            per[p] = seen
    except (ValueError, OSError, subprocess.SubprocessError):
        union = set()                                    # one of them can't be installed: ask about each on its own
        for p in missing:
            try:
                per[p] = _apt_sim([p])
                union |= per[p]
            except (ValueError, OSError, subprocess.SubprocessError) as e:
                out["pkgs"][p] = {"err": "apt can't work it out (%s)" % str(e)[:150]}
    try:
        sz = _apt_sizes(union)
    except (ValueError, OSError, subprocess.SubprocessError):
        sz = {}

    def tot(names):
        if not names or any(n not in sz for n in names):
            return None
        return {"size": sum(sz[n][0] for n in names), "dl": sum(sz[n][1] for n in names), "n": len(names)}
    good = set()
    for p, names in per.items():
        t = tot(names) if p in names else None
        out["pkgs"][p] = t or {"err": "apt doesn't list a size for everything it needs"}
        if t:
            good |= names
    out["all"] = tot(good)
    return out


def _tool_size(key):
    """The size of a GitHub tool's script on its main branch (Content-Length of the plain file). -> (bytes, error)"""
    import urllib.request
    T = GH_TOOLS[key]
    try:
        rq = urllib.request.Request("%s/%s/main/%s" % (UPDATE_RAW, T["repo"], T["path"]), method="HEAD",
                                    headers={"User-Agent": "pi-manager", "Accept-Encoding": "identity"})
        with urllib.request.urlopen(rq, timeout=10) as r:
            n = int(r.headers.get("Content-Length") or 0)
        return (n, None) if n > 0 else (None, "GitHub didn't say how big it is")
    except Exception as e:  # noqa
        return None, "Couldn't ask GitHub (%s)" % str(e)[:100]


def _sizes_bg(key, missing, tools_need):
    try:
        if _size_state["key"] != key:
            try:
                v = apt_install_sizes(missing)
            except Exception as e:  # noqa
                v = {"pkgs": {}, "all": None, "err": "Couldn't work out the sizes (%s)." % e.__class__.__name__}
            _size_state.update(key=key, v=v)
        for k in tools_need:
            c = _size_state["tools"].get(k)
            if not c or time.time() - c["t"] > 3600:
                n, err = _tool_size(k)
                _size_state["tools"][k] = {"t": time.time(), "size": n, "err": err}
    finally:
        _size_state["busy"] = False


def install_sizes(pk, vt_missing):
    """What the Versions card shows about sizes: from the cache, with the work started in the background when
    something changed (pending: ask again in a few seconds)."""
    missing = sorted(p["pkg"] for p in (pk or []) if not p["installed"] and p["candidate"])
    tools_need = [k for k in sorted(GH_TOOLS) if not os.access(GH_TOOLS[k]["bin"], os.X_OK)]
    key = (tuple(missing), _pkg_cache.get("key"))
    now = time.time()
    st = _size_state
    fresh = st["key"] == key and all(k in st["tools"] and now - st["tools"][k]["t"] <= 3600 for k in tools_need)
    if not fresh and not st["busy"]:
        st["busy"] = True
        threading.Thread(target=_sizes_bg, args=(key, missing, tools_need), daemon=True).start()
    try:
        fs = os.statvfs("/usr")
        free = fs.f_bavail * fs.f_frsize
    except OSError:
        free = None
    tools = {}
    for k in tools_need:
        c = st["tools"].get(k)
        tools[k] = {"size": c["size"], "err": c["err"]} if c else None
    return {"apt": st["v"] if st["key"] == key else None, "tools": tools, "pending": not fresh, "free": free,
            "ventoy": {"size": VENTOY_PIN["unpacked"], "dl": VENTOY_PIN["size"], "version": VENTOY_PIN["version"]} if vt_missing else None}


upd_job = {}          # the one package / Ventoy update job (root helper)


# Each update job says where it is, for Notifications and for its row on the Versions card (since 2.27.0):
#   item  which row it's working on: "self", "ventoy", "sdimager", "isoimager" or "apt" (the packages in pkgs)
#   step  check, download, verify, install or restart; phase is the same in words, as it happens
#   pct   a real percentage when one is known (apt's own, bytes of a download whose size the server sent, files
#         checked), else None; done/total: bytes downloaded and the download's size (total None when not sent)
#   items, itemsDone: every row a job covers (Install all covers several) and the ones finished so far
def _upd_step(j, step, phase, item=None, pct=None):
    if item is not None and item != j.get("item"):
        if j.get("item") and j["item"] not in j.setdefault("itemsDone", []):
            j["itemsDone"].append(j["item"])
        j["item"] = item
    j["step"], j["phase"], j["pct"], j["done"], j["total"] = step, phase, pct, None, None


def _upd_run(j, fn):
    try:
        fn(j)
        j["state"] = "done"
        if j.get("item") and j["item"] not in j.setdefault("itemsDone", []):
            j["itemsDone"].append(j["item"])
    except Fail as e:
        j["state"], j["error"] = "error", e.msg
    except Exception as e:  # noqa
        log("update failed:", repr(e))
        j["state"], j["error"] = "error", "The update failed (%s)." % (os_msg(e) if isinstance(e, OSError) else e.__class__.__name__)
    j["pct"] = None
    j["ended"] = time.time()


APT_STATUS_RE = re.compile(r"^(dlstatus|pmstatus|pmerror|pmconffile|media-change):([^:]*):(-?[0-9.]+):(.*)$")


def _apt_pct(x):
    try:
        return max(0, min(100, int(float(x))))
    except ValueError:
        return None


def _apt(j, argv, what, timeout, verb=None):
    """Run apt-get as root with its machine-readable progress (APT::Status-Fd) on the same output, so the job
    shows apt's own steps and percentages as they happen: downloading file n of m, then unpacking and setting up
    each package. verb: "Installing" or "Updating" (None: refreshing the package lists)."""
    if not tool(argv[0]):
        raise Fail(501, "%s isn't installed on the Pi." % argv[0])
    argv = [argv[0], "-o", "APT::Status-Fd=1"] + list(argv[1:])
    _upd_step(j, "check", "Reading the package lists\u2026", item=j.get("item") if verb is None else "apt")
    p = popen_root(argv, extra_env={"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "l"}, tie=False)
    late = []
    timer = threading.Timer(timeout, lambda: (late.append(1), p.kill()))
    timer.daemon = True
    timer.start()
    lines, fetched = [], False
    try:
        for raw in iter(p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\n").split("\r")[-1].rstrip()
            m = APT_STATUS_RE.match(line)
            if not m:
                if line.strip():
                    lines.append(line)
                    if len(lines) > 400:
                        del lines[:200]
                    j["log"] = "\n".join(lines)[-6000:]
                    if line.startswith("Reading package lists") and fetched and verb is None:
                        _upd_step(j, "install", "Reading the new package lists\u2026")
                continue
            kind, pkg, pct, msg = m.group(1), m.group(2), _apt_pct(m.group(3)), m.group(4).strip()
            if kind == "dlstatus":
                fetched = True
                n = re.match(r"Retrieving file (\d+) of (\d+)", msg)
                part = ("file %s of %s" % n.groups()) if n else msg[:80]
                if verb is None:
                    _upd_step(j, "download", "Refreshing the package lists: " + part, pct=pct or None)
                else:
                    _upd_step(j, "download", "Downloading the packages: " + part, pct=pct)
            elif kind == "pmstatus":
                msg = re.sub(r"\s*\([^)]*\)$", "", msg)          # "Unpacking zstd (arm64)" -> "Unpacking zstd"
                what = "%s the packages" % (verb or "Installing")
                _upd_step(j, "install", "%s: %s" % (what, msg[:100]) if msg and msg != "Running dpkg" else what + "\u2026", pct=pct)
            elif kind == "pmerror":
                lines.append("error: %s: %s" % (pkg, msg))
                j["log"] = "\n".join(lines)[-6000:]
        p.wait()
    finally:
        timer.cancel()
    out = "\n".join(lines)
    j["log"] = out[-6000:]
    if late:
        raise Fail(504, "%s took too long (over %d minutes), so it was stopped." % (what, timeout // 60))
    if p.returncode != 0:
        busy = re.search(r"Could not get lock|is held by process|Unable to acquire the dpkg frontend lock", out)
        raise Fail(409 if busy else 500, ("apt is busy with something else right now (another update?). Try again in a few minutes."
                                          if busy else "%s failed: %s" % (what, out.strip().splitlines()[-1][:300] if out.strip() else "exit code %d" % p.returncode)))


def apt_refresh_run(j):
    j["items"] = []
    _apt(j, ["apt-get", "update", "-q"], "apt update", 600)


def apt_upgrade_run(j, pkgs=None):
    j.setdefault("items", ["apt"])
    _apt(j, ["apt-get", "install", "-y", "-q", "--only-upgrade", "--no-install-recommends",
             "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"] + (pkgs or j["pkgs"]), "apt", 1800, "Updating")


def apt_install_run(j, pkgs=None):
    """Install add-ons that aren't there yet (from the dashboard's Versions card)."""
    j.setdefault("items", ["apt"])
    _apt(j, ["apt-get", "install", "-y", "-q", "--no-install-recommends",
             "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"] + (pkgs or j["pkgs"]), "apt", 1800, "Installing")


def _curl_small(curl, url, dst, limit, why=False):
    """-> (ok, curl's message), or with why (ok, what went wrong in words, kind) as curl_why. Tried up to 3 times
    when the network (a name that couldn't be looked up, a refused or cut connection) was the problem."""
    for n in range(3):
        p = popen_root([curl, "-fsSL", "--retry", "2", "--connect-timeout", "20", "--max-time", "120",
                        "--max-filesize", str(limit), "-o", dst, url], extra_env=_proxy_env())
        p.wait()
        msg = p.stdout.read().decode("utf-8", "replace").strip()[-200:]
        if p.returncode not in CURL_NET_RC or n == 2:
            break
        time.sleep(2 * (n + 1))
    if why:
        return (True, "", None) if p.returncode == 0 else (False,) + curl_why(p.returncode, msg)
    return p.returncode == 0, (curl_why(p.returncode, msg)[0] if p.returncode else msg)


def _jlog(j, line):
    """Add a line to an update job's output (the commands it runs and what they found), shown under its row in
    Notifications while it runs."""
    j["log"] = ((j.get("log") or "") + line.rstrip() + "\n")[-6000:]


def _dl_progress(j, dst, hdr):
    """Bytes of dst so far, and the size the server sent for it (the last response's Content-Length in curl's
    header dump, once that response is a 2xx: redirects and a proxy's own answers come first)."""
    try:
        j["done"] = os.path.getsize(dst)
    except OSError:
        j["done"] = 0
    total = None
    try:
        with open(hdr, encoding="latin-1") as fh:
            txt = fh.read(1 << 16)
        blocks = re.split(r"(?mi)^(?=HTTP/\S+\s+\d{3})", txt)
        last = blocks[-1] if blocks else ""
        st = re.match(r"HTTP/\S+\s+(\d{3})", last)
        cl = re.findall(r"(?mi)^content-length:\s*(\d+)\s*$", last)
        cr = re.findall(r"(?mi)^content-range:\s*bytes\s+\d+-\d+/(\d+)\s*$", last)
        if st and st.group(1) == "206" and cr and int(cr[-1]) > 0:      # going on from the middle: the whole size
            total = int(cr[-1])
        elif st and st.group(1).startswith("2") and cl and int(cl[-1]) > 0:
            total = int(cl[-1])
    except OSError:
        pass
    j["total"] = total
    j["pct"] = min(100, int(100 * j["done"] / total)) if total else None


def _curl_watch(j, curl, url, dst, limit, max_time=900):
    """_curl_small for the bigger downloads, with the job's done/total/pct kept up to date while it runs. When the
    network fails (after 2 s, then 4 s) it tries again, going on from where the download stopped if the server
    allows that (it starts again from nothing if not). Every caller checks the file's checksum afterwards."""
    hdr = dst + ".hdr"
    resume, tries = False, 0
    while True:
        tries += 1
        for f in ((hdr,) if resume else (dst, hdr)):
            try:
                os.unlink(f)
            except OSError:
                pass
        p = popen_root([curl, "-fsSL", "--retry", "2", "--connect-timeout", "20", "--max-time", str(max_time),
                        "--max-filesize", str(limit)] + (["-C", "-"] if resume else []) + ["-D", hdr, "-o", dst, url],
                       extra_env=_proxy_env())
        try:
            j["done"], j["total"], j["pct"] = 0, None, None
            while p.poll() is None:
                time.sleep(0.4)
                _dl_progress(j, dst, hdr)
            _dl_progress(j, dst, hdr)
            msg = p.stdout.read().decode("utf-8", "replace").strip()[-200:]
        finally:
            if p.poll() is None:
                p.kill()
            try:
                os.unlink(hdr)
            except OSError:
                pass
        rc = p.returncode
        if rc == 0 or tries >= 4:
            break
        if rc == 33 and resume:              # the server can't go on from the middle: from the start, once
            resume = False
            _jlog(j, "  the server can't go on from the middle; starting the download again")
            continue
        if rc not in CURL_NET_RC + (18,):    # (18: the connection closed before the whole file came)
            break
        try:
            resume = os.path.getsize(dst) > 0
        except OSError:
            resume = False
        _jlog(j, "  %s; trying again in %d s%s" % (curl_why(rc, msg)[0], 2 * tries,
                                                    " from where it stopped (%s)" % _hsize(os.path.getsize(dst)) if resume else ""))
        time.sleep(2 * tries)
    return rc == 0, (curl_why(rc, msg)[0] if rc else msg)


def self_update_status():
    """What the last Pi-Manager update left behind (written by root, readable by the service), or None."""
    try:
        with open(os.path.join(SELF_DIR, "status.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        return st if isinstance(st, dict) else None
    except (OSError, ValueError):
        return None


def _self_status(**kv):
    tmp = os.path.join(SELF_DIR, ".status.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(kv, fh)
    os.chmod(tmp, 0o644)
    os.replace(tmp, os.path.join(SELF_DIR, "status.json"))


SELF_RUNNER = r"""#!/bin/bash
# Written by Pi-Manager to update itself: runs the new release's setup with every setting kept (-k), then
# leaves the result in status.json for the (restarted) Pi-Manager to show.
dir="$1"; ver="$2"; st="$3"
cd "$dir" || exit 1
bash ./setup.sh --keep-settings > "$st/update.log" 2>&1 < /dev/null
rc=$?
python3 - "$st" "$ver" "$rc" <<'PY'
import json, os, sys, time
st, ver, rc = sys.argv[1], sys.argv[2], int(sys.argv[3])
try:
    tail = open(os.path.join(st, "update.log"), encoding="utf-8", errors="replace").read()[-3000:]
except OSError:
    tail = ""
tmp = os.path.join(st, ".status.tmp")
with open(tmp, "w") as fh:
    json.dump({"version": ver, "state": "done" if rc == 0 else "error", "rc": rc, "ended": time.time(), "log": tail}, fh)
os.chmod(tmp, 0o644)
os.replace(tmp, os.path.join(st, "status.json"))
PY
"""


def _zip_extract_safe(zpath, dst):
    """Unpack the release zip into dst: plain files and folders only, nothing outside dst. -> its top folder"""
    tops = set()
    with zipfile.ZipFile(zpath) as zf:
        for m in zf.infolist():
            name = m.filename
            bits = name.rstrip("/").split("/")
            if name.startswith("/") or "\\" in name or any(b in ("", ".", "..") for b in bits):
                raise Fail(400, "The download holds an unexpected path (%s), so it wasn't used." % name[:100])
            mode = (m.external_attr >> 16) & 0o170000
            if mode and mode not in (stat.S_IFREG, stat.S_IFDIR):
                raise Fail(400, "The download holds a link or special file (%s), so it wasn't used." % name[:100])
            tops.add(bits[0])
            out = os.path.join(dst, *bits)
            if name.endswith("/"):
                os.makedirs(out, 0o755, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(out), 0o755, exist_ok=True)
            with zf.open(m) as src, open(out, "wb") as fh:
                for b in iter(lambda: src.read(1 << 20), b""):
                    fh.write(b)
            os.chmod(out, 0o755 if (m.external_attr >> 16) & 0o111 else 0o644)
    if len(tops) != 1:
        raise Fail(400, "The download isn't laid out as expected (one folder at the top), so it wasn't used.")
    return os.path.join(dst, tops.pop())


def _git_blob_sha(path):
    """The id git gives a file's contents (sha1 of "blob <size>\\0" + the bytes)."""
    h = hashlib.sha1()
    h.update(b"blob %d\0" % os.path.getsize(path))
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _get_json(curl, url, dst, what):
    ok, why, kind = _curl_small(curl, url, dst, 8 << 20, why=True)
    if not ok:
        if kind == "net":
            raise Fail(502, "Couldn't reach GitHub for %s: %s. %s" % (what, why, NET_CHECK))
        raise Fail(502, "Couldn't get %s from GitHub: %s. (GitHub allows only 60 of these questions an hour per "
                        "address; try again later.)" % (what, why))
    try:
        with open(dst, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        raise Fail(502, "GitHub's answer about %s didn't make sense. Try again later." % what)
    finally:
        try:
            os.unlink(dst)
        except OSError:
            pass


def self_update_run(j):
    """Update Pi-Manager to the newer version on the main branch of UPDATE_REPO. It takes main's newest commit,
    downloads exactly that commit as a zip, and checks every file in it against the list GitHub gives for that
    commit (each file's git checksum, and no file more or less). Then it starts the new setup with every
    setting kept. Setup restarts Pi-Manager (this helper too), so it runs on its own, outside this process."""
    v = j["version"]
    curl = tool("curl")
    if not curl:
        raise Fail(501, "curl isn't installed on the Pi (sudo apt install curl).")
    os.makedirs(SELF_DIR, 0o755, exist_ok=True)
    os.chown(SELF_DIR, 0, 0)
    os.chmod(SELF_DIR, 0o755)
    for n in os.listdir(SELF_DIR):                      # what an earlier update left behind
        if n.startswith(("x-", ".part", "release")):
            pth = os.path.join(SELF_DIR, n)
            shutil_rmtree(pth) if os.path.isdir(pth) else os.unlink(pth)
    j.setdefault("items", ["self"])                     # Update all keeps its own list (Pi-Manager is its last item)
    _upd_step(j, "check", "Asking GitHub for Pi-Manager %s\u2026" % v, item="self")
    # One question to GitHub's API (it answers only 60 an hour per address): main's list of files with their checksums.
    # The zip of main comes from codeload, which isn't counted. If main moves on in between, the checksums don't match
    # and nothing is used.
    u = "%s/repos/%s/git/trees/main?recursive=1" % (UPDATE_API, UPDATE_REPO)
    _jlog(j, "Updating Pi-Manager %s to %s from %s" % (VERSION, v, UPDATE_REPO))
    _jlog(j, "$ curl -fsSL %s" % u)
    t = _get_json(curl, u, os.path.join(SELF_DIR, ".part-tree"), "its list of files")
    sha = str(t.get("sha") or "") if isinstance(t, dict) else ""
    if not re.match(r"^[0-9a-f]{40}$", sha) or t.get("truncated") or not isinstance(t.get("tree"), list):
        raise Fail(502, "GitHub's list of files for this version is incomplete, so nothing was downloaded.")
    want = {}
    for e in t["tree"]:
        if not isinstance(e, dict) or e.get("type") == "tree":
            continue
        pth, mode, bsha = str(e.get("path") or ""), str(e.get("mode") or ""), str(e.get("sha") or "")
        if e.get("type") != "blob" or mode not in ("100644", "100755") or not re.match(r"^[0-9a-f]{40}$", bsha) \
                or pth.startswith("/") or any(b in ("", ".", "..") for b in pth.split("/")):
            raise Fail(502, "This version holds something other than plain files (%s), so it wasn't used." % pth[:100])
        want[pth] = (bsha, mode == "100755")
    part = os.path.join(SELF_DIR, ".part-zip")
    _jlog(j, "  main is at tree %s, %d files" % (sha[:12], len(want)))
    _upd_step(j, "download", "Downloading Pi-Manager %s\u2026" % v)
    u = "%s/%s/zip/refs/heads/main" % (UPDATE_ZIP, UPDATE_REPO)
    _jlog(j, "$ curl -fsSL -o main.zip %s" % u)
    ok, msg = _curl_watch(j, curl, u, part, 200 << 20)
    if not ok:
        raise Fail(502, "Couldn't download Pi-Manager %s: %s. %s" % (v, msg or "it failed", NET_CHECK))
    _jlog(j, "  %s downloaded" % _hsize(os.path.getsize(part)))
    if os.stat(part).st_uid != 0:
        raise Fail(502, "The download isn't owned by root, so it wasn't used.")
    _upd_step(j, "verify", "Unpacking and checking every file against GitHub's checksums\u2026")
    work = tempfile.mkdtemp(prefix="x-", dir=SELF_DIR)
    os.chmod(work, 0o755)
    top = _zip_extract_safe(part, work)
    os.unlink(part)
    got = {}
    for root, dirs, files in os.walk(top):
        for f in files:
            full = os.path.join(root, f)
            got[os.path.relpath(full, top).replace(os.sep, "/")] = full
    if set(got) != set(want):
        extra = sorted(set(got) ^ set(want))
        raise Fail(502, "The download doesn't hold the files GitHub lists for this version (%s), so it wasn't used. "
                        "If a new version was published just now, check again in a minute." % ", ".join(extra[:3]))
    for i, (rel, full) in enumerate(sorted(got.items())):
        j["pct"] = int(100 * i / len(got))
        if not hmac.compare_digest(_git_blob_sha(full), want[rel][0]):
            raise Fail(502, "%s in the download doesn't match GitHub's checksum for it, so nothing was used. "
                            "If a new version was published just now, check again in a minute." % rel)
        os.chmod(full, 0o755 if want[rel][1] else 0o644)
    try:
        ver = open(os.path.join(top, "VERSION"), encoding="utf-8").read().strip()
    except OSError:
        ver = ""
    if not os.path.isfile(os.path.join(top, "setup.sh")) or not os.path.isfile(os.path.join(top, "filemanager-server.py")):
        raise Fail(502, "The download isn't laid out like Pi-Manager, so it wasn't used.")
    if ver != v:
        raise Fail(409, "GitHub has moved on to %s since the check. Check again, then update." % (ver or "something else"), noAdmin=True)
    _jlog(j, "  all %d files match GitHub's checksums, and VERSION says %s" % (len(got), v))
    runner = os.path.join(SELF_DIR, "run-update.sh")
    with open(runner, "w") as fh:
        fh.write(SELF_RUNNER)
    os.chmod(runner, 0o700)
    try:
        user = pwd.getpwuid(int(CFG["svc_uid"])).pw_name
    except (KeyError, ValueError):
        user = ""
    env = dict(_proxy_env(), PATH=TOOL_PATH, LANG="C", SUDO_USER=user)
    try:
        os.unlink(os.path.join(SELF_DIR, "update.log"))   # an earlier update's: its steps aren't this one's
    except OSError:
        pass
    _self_status(version=v, state="running", started=time.time(), was=VERSION, tree=sha)
    _upd_step(j, "install", "Running Pi-Manager %s's setup (your settings are kept)\u2026" % v)
    _jlog(j, "$ sudo ./setup.sh --keep-settings")
    argv = ["/bin/bash", runner, top, v, SELF_DIR]
    if _systemd():                                      # its own unit: outside this helper's limits, and it outlives our restart
        subprocess.run([tool("systemd-run"), "--quiet", "--collect", "--unit=pi-manager-update-%d" % int(time.time()),
                        "-p", "Description=Pi-Manager update to " + v, "--working-directory=" + top] +
                       ["--setenv=%s=%s" % kv for kv in sorted(env.items())] + ["--"] + argv,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=True)
    else:
        subprocess.Popen(argv, cwd=top, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
    log("admin: Pi-Manager update to", v, "(commit %s) started" % sha[:12])
    _self_follow(j, v)


def _self_follow(j, v):
    """Show the new setup's steps (its "==> ..." lines in update.log) until it restarts Pi-Manager, which ends this
    process: the page then shows the restart. If setup stops before that, its result (status.json) ends the job."""
    logf = os.path.join(SELF_DIR, "update.log")
    t0, seen, pre = time.time(), "", j.get("log") or ""     # (the steps before setup stay at the top)
    while time.time() - t0 < 1800:
        time.sleep(1)
        st = self_update_status() or {}
        if st.get("version") == v and st.get("state") in ("done", "error"):
            j["log"] = (pre + str(st.get("log") or ""))[-6000:]
            if st["state"] == "error":
                raise Fail(500, "Pi-Manager %s's setup stopped with code %s, so the version you had keeps running with its "
                                "settings. Details: sudo cat %s" % (v, st.get("rc"), logf))
            _upd_step(j, "restart", "Setup finished. Pi-Manager restarts now\u2026")
            return
        try:
            with open(logf, encoding="utf-8", errors="replace") as fh:
                txt = ANSI_RE.sub("", fh.read()[-20000:])
        except OSError:
            continue
        steps = re.findall(r"(?m)^==> (.+)$", txt)
        if steps and steps[-1] != seen:
            seen = steps[-1]
            j["phase"] = "Running the new setup: %s" % seen.strip()[:120]
        j["log"] = (pre + txt)[-6000:]
    _upd_step(j, "restart", "The new setup is still running\u2026")


def ventoy_update_run(j):
    """Like the first download, but for a newer release: its checksum comes from GitHub's sha256.txt and must
    match SourceForge's copy, since there's no checksum built into this version of the file manager for it."""
    v = j.get("vtVersion") or j["version"]             # vtVersion: as part of Update all
    curl = tool("curl")
    if not curl:
        raise Fail(501, "curl isn't installed on the Pi (sudo apt install curl).")
    os.makedirs(VENTOY_HOME, 0o755, exist_ok=True)
    os.chown(VENTOY_HOME, 0, 0)
    os.chmod(VENTOY_HOME, 0o755)
    want = "ventoy-%s-linux.tar.gz" % v
    sums = []
    j.setdefault("items", ["ventoy"])
    _upd_step(j, "check", "Getting Ventoy %s's published checksums\u2026" % v, item="ventoy")
    _jlog(j, "Updating Ventoy to %s" % v)
    for url in VENTOY_SRC["sums"]:
        part = os.path.join(VENTOY_HOME, ".sums.part")
        _jlog(j, "$ curl -fsSL %s" % url.format(v=v))
        ok, msg = _curl_small(curl, url.format(v=v), part, 65536)
        got = None
        if ok:
            try:
                for line in open(part, encoding="utf-8", errors="replace"):
                    f = line.split()
                    if len(f) == 2 and f[1].lstrip("*") == want and re.match(r"^[0-9a-f]{64}$", f[0].lower()):
                        got = f[0].lower()
            except OSError:
                pass
        try:
            os.unlink(part)
        except OSError:
            pass
        host = urllib.parse.urlsplit(url).hostname
        if not got:
            raise Fail(502, "Couldn't get Ventoy %s's checksum from %s%s, so it wasn't downloaded. Try again later." % (v, host, (" (" + msg + ")") if msg else ""))
        _jlog(j, "  %s: SHA-256 %s" % (host, got))
        sums.append(got)
    if len(set(sums)) != 1:
        raise Fail(502, "GitHub and SourceForge publish different checksums for Ventoy %s, so it wasn't used." % v)
    part = os.path.join(VENTOY_HOME, ".download.part")
    errs = []
    try:
        for url in VENTOY_SRC["tgz"]:
            try:
                os.unlink(part)
            except OSError:
                pass
            _upd_step(j, "download", "Downloading Ventoy %s from %s\u2026" % (v, urllib.parse.urlsplit(url).hostname))
            _jlog(j, "$ curl -fsSL -o %s %s" % (want, url.format(v=v)))
            ok, msg = _curl_watch(j, curl, url.format(v=v), part, 200 << 20)
            if ok:
                _jlog(j, "  %s downloaded" % _hsize(os.path.getsize(part)))
                break
            _jlog(j, "  " + (msg or "failed"))
            errs.append("%s: %s" % (urllib.parse.urlsplit(url).hostname, msg or "failed"))
        else:
            raise Fail(502, "Couldn't download Ventoy %s. %s. %s" % (v, " / ".join(errs), NET_CHECK))
        _upd_step(j, "verify", "Checking Ventoy %s's SHA-256 checksum\u2026" % v, pct=0)
        h = hashlib.sha256()
        with open(part, "rb") as fh:
            if os.fstat(fh.fileno()).st_uid != 0:
                raise Fail(502, "The Ventoy download isn't owned by root, so it wasn't used.")
            size, n = os.fstat(fh.fileno()).st_size or 1, 0
            for b in iter(lambda: fh.read(1 << 20), b""):
                h.update(b)
                n += len(b)
                j["pct"] = min(100, int(100 * n / size))
        if not hmac.compare_digest(h.hexdigest(), sums[0]):
            raise Fail(502, "The Ventoy %s download doesn't match its published SHA-256 checksum, so it wasn't used." % v)
        _jlog(j, "  the download matches the published SHA-256")
        _upd_step(j, "install", "Unpacking Ventoy %s\u2026" % v)
        _jlog(j, "$ tar -xzf %s -C %s" % (want, VENTOY_HOME))
        _ventoy_extract(part, v)
    finally:
        try:
            os.unlink(part)
        except OSError:
            pass
    inst = ventoy_installed()
    if not inst or inst["version"] != v:
        raise Fail(500, "Ventoy %s was unpacked but doesn't check out, so the old one is still used." % v)
    for n in os.listdir(VENTOY_HOME):                  # keep only the new one
        m = VENTOY_VER_RE.match(n)
        if m and n != "ventoy-" + v:
            shutil_rmtree(os.path.join(VENTOY_HOME, n))
    log("admin: Ventoy updated to", v)


def _cpu_times():
    out = []
    for line in _read("/proc/stat").splitlines():
        if line.startswith("cpu"):
            f = line.split()
            v = [int(x) for x in f[1:9]]
            idle = v[3] + v[4]
            out.append((sum(v), idle))
    return out


THROTTLE_BITS = [(0, "under_voltage"), (1, "freq_capped"), (2, "throttled"), (3, "temp_limit"),
                 (16, "under_voltage_seen"), (17, "freq_capped_seen"), (18, "throttled_seen"), (19, "temp_limit_seen")]


def sysinfo():
    now = time.time()
    d = {"time": int(now), "hostname": socket.gethostname()}
    d["model"] = _read("/proc/device-tree/model") or _read("/sys/firmware/devicetree/base/model") or os.uname().machine
    osr = dict(l.split("=", 1) for l in _read("/etc/os-release").splitlines() if "=" in l)
    d["os"] = osr.get("PRETTY_NAME", "Linux").strip('"')
    d["kernel"] = os.uname().release
    d["arch"] = os_arch()
    d["versions"] = versions()
    try:
        d["uptime"] = int(float(_read("/proc/uptime", "0").split()[0]))
    except (ValueError, IndexError):
        d["uptime"] = 0
    try:
        d["load"] = [float(x) for x in _read("/proc/loadavg").split()[:3]]
    except ValueError:
        d["load"] = []
    d["cores"] = os.cpu_count() or 1

    cur = _cpu_times()
    with lock:
        prev, _prev["cpu"] = _prev["cpu"], cur
    usage = []
    if prev and len(prev) == len(cur):
        for (t1, i1), (t0, i0) in zip(cur, prev):
            dt = t1 - t0
            usage.append(round(100.0 * (1 - (i1 - i0) / dt), 1) if dt > 0 else 0.0)
    d["cpu"] = usage[0] if usage else None
    d["cpuCores"] = usage[1:]

    freqs = []
    for i in range(d["cores"]):
        f = _read("/sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq" % i)
        if f.isdigit():
            freqs.append(int(f) // 1000)
    d["freqMHz"] = max(freqs) if freqs else None
    mx = _read("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
    d["freqMaxMHz"] = int(mx) // 1000 if mx.isdigit() else None

    temp = None
    try:
        zones = sorted(z for z in os.listdir("/sys/class/thermal") if z.startswith("thermal_zone"))
    except OSError:
        zones = []
    for z in zones:
        t = _read("/sys/class/thermal/%s/temp" % z)
        if t.lstrip("-").isdigit():
            if temp is None or "cpu" in _read("/sys/class/thermal/%s/type" % z):
                temp = round(int(t) / 1000.0, 1)
    d["tempC"] = temp

    volts = {}
    v = _cmd(["vcgencmd", "measure_volts", "core"], 5)
    if v and "=" in v:
        try:
            volts["core"] = float(v.split("=")[1].rstrip("V"))
        except ValueError:
            pass
    v = _cmd(["vcgencmd", "pmic_read_adc", "EXT5V_V"], 5)          # Pi 5: the 5 V input
    if v and "=" in v:
        try:
            volts["input"] = float(v.split("=")[-1].rstrip("V"))
        except ValueError:
            pass
    d["volts"] = volts
    th = _cmd(["vcgencmd", "get_throttled"], 5)
    if th and "=" in th:
        try:
            bits = int(th.split("=")[1], 16)
            d["throttle"] = {name: bool(bits >> b & 1) for b, name in THROTTLE_BITS}
        except ValueError:
            d["throttle"] = None
    else:
        d["throttle"] = None

    mem = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            mem[k] = int(parts[0]) * 1024
    d["mem"] = {"total": mem.get("MemTotal", 0), "available": mem.get("MemAvailable", mem.get("MemFree", 0)),
                "cached": mem.get("Cached", 0) + mem.get("Buffers", 0),
                "swapTotal": mem.get("SwapTotal", 0), "swapFree": mem.get("SwapFree", 0)}

    disks, seen = [], set()
    real = {"ext2", "ext3", "ext4", "vfat", "exfat", "btrfs", "xfs", "f2fs", "ntfs", "ntfs3", "fuseblk", "zfs", "nfs", "nfs4", "cifs"}
    for line in _read("/proc/mounts").splitlines():
        f = line.split()
        if len(f) < 3 or f[2] not in real or f[0] in seen:
            continue
        mnt = f[1].replace("\\040", " ")
        try:
            st = os.statvfs(mnt)
        except OSError:
            continue
        seen.add(f[0])
        total = st.f_blocks * st.f_frsize
        if total <= 0:
            continue
        disks.append({"mount": mnt, "device": f[0], "fs": f[2], "total": total,
                      "free": st.f_bavail * st.f_frsize, "used": (st.f_blocks - st.f_bfree) * st.f_frsize})
    d["disks"] = disks

    net = {}
    for line in _read("/proc/net/dev").splitlines()[2:]:
        name, _, rest = line.partition(":")
        name = name.strip()
        f = rest.split()
        if name == "lo" or len(f) < 9 or name.startswith(("veth", "docker", "br-")):
            continue
        net[name] = (int(f[0]), int(f[8]))
    with lock:
        pnet, pt = _prev["net"], _prev["t"]
        _prev["net"], _prev["t"] = net, now
    ifs = []
    ips = {}
    out = _cmd(["ip", "-o", "-4", "addr", "show"], 30) or ""
    for line in out.splitlines():
        f = line.split()
        if len(f) > 3 and f[2] == "inet":
            ips.setdefault(f[1], []).append(f[3].split("/")[0])
    for name, (rx, tx) in sorted(net.items()):
        e = {"name": name, "rx": rx, "tx": tx, "ips": ips.get(name, [])}
        if pnet and name in pnet and now > pt:
            e["rxRate"] = max(0, (rx - pnet[name][0]) / (now - pt))
            e["txRate"] = max(0, (tx - pnet[name][1]) / (now - pt))
        ifs.append(e)
    d["net"] = ifs

    failed = _cmd(["systemctl", "--failed", "--no-legend", "--plain"], 30)
    d["failedUnits"] = [l.split()[0] for l in failed.splitlines() if l.strip()] if failed is not None else None
    return d


# ----------------------------------------------------------------------------- storage, partitions, Ventoy and SD Imager drives
#  Listing works for everyone signed in. Anything that changes a drive (mount, unmount, partition
#  tables, partitions, formatting, flags, resizing, writing an image) runs in the admin helper, needs
#  admin mode, and every destructive step also needs the drive's name typed back plus the
#  fingerprint the page was shown (so a drive that was swapped in the meantime is never touched).
#  The drive the Pi boots from, and any drive the running system uses (/, /boot, /usr, /var, swap,
#  or anything mounted outside /media, /mnt, /srv, /home/...), is never changed.
TOOL_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
USER_AREAS = ("/media/", "/mnt/", "/srv/", "/run/media/", "/home/")
MIB = 1 << 20
FS_TOOLS = {"ext4": "mkfs.ext4", "fat32": "mkfs.vfat", "exfat": "mkfs.exfat", "ntfs": "mkfs.ntfs"}
FS_NAMES = {"ext4": "ext4 (Linux)", "fat32": "FAT32 (works everywhere, files up to 4 GB)",
            "exfat": "exFAT (Windows, macOS, big files)", "ntfs": "NTFS (Windows)"}
LABEL_MAX = {"ext4": 16, "fat32": 11, "exfat": 15, "ntfs": 32}
MSDOS_TYPE = {"ext4": "83", "fat32": "c", "exfat": "7", "ntfs": "7"}
GPT_TYPE = {"ext4": "0FC63DAF-8483-4772-8E79-3D69D8477DE4", "fat32": "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7",
            "exfat": "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7", "ntfs": "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"}
FLAGS = {"gpt": ["boot", "esp", "bios_grub", "legacy_boot", "msftdata", "msftres", "hidden", "lvm", "raid", "swap", "diag"],
         "msdos": ["boot", "esp", "lba", "hidden", "lvm", "raid", "diag"]}
DISK_RE = re.compile(r"^(sd[a-z]{1,2}|mmcblk[0-9]+|nvme[0-9]+n[0-9]+|loop[0-9]+|vd[a-z]{1,2}|xvd[a-z]{1,2}|hd[a-z])\Z")
disk_busy = {}       # disk name -> what is running on it (one change at a time per drive)
images = {}          # image write jobs (root helper)


def tool(name):
    for d in TOOL_PATH.split(":"):
        p = os.path.join(d, name)
        if os.access(p, os.X_OK):
            return p
    return None


def _systemd():
    return os.path.isdir("/run/systemd/system") and tool("systemd-run") is not None


def run_root(argv, timeout=600, input=None, ok=(0,), env=None):
    """Run a disk tool as root. Under systemd it runs as its own short-lived unit, outside the admin
    helper's restrictions (which block mounting and partition changes). -> (code, output)"""
    exe = tool(argv[0]) if not argv[0].startswith("/") else argv[0]
    if not exe:
        raise Fail(501, "%s isn't installed on the Pi. Re-run setup to add the disk tools." % argv[0])
    cmd = [exe] + list(argv[1:])
    if _systemd() and os.geteuid() == 0:
        cmd = [tool("systemd-run"), "--quiet", "--wait", "--pipe", "--collect", "-p", "Description=Pi-Manager disk task",
               "--setenv=LANG=C", "--setenv=PATH=" + TOOL_PATH] + ["--setenv=%s=%s" % kv for kv in (env or {}).items()] + ["--"] + cmd
    try:
        r = subprocess.run(cmd, input=input, stdin=None if input is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=timeout, env=dict({"PATH": TOOL_PATH, "LANG": "C", "LC_ALL": "C"}, **(env or {})))
    except subprocess.TimeoutExpired:
        raise Fail(504, "%s took too long." % argv[0])
    out = r.stdout.decode("utf-8", "replace")
    out = "\n".join(l for l in out.splitlines() if "udevadm" not in l)        # (harmless noise when udev is missing)
    if ok is not None and r.returncode not in ok:
        raise Fail(500, "%s failed: %s" % (os.path.basename(argv[0]), (out.strip()[-400:] or "exit code %d" % r.returncode)))
    return r.returncode, out


def _sys(path, default=""):
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return default


def _unesc(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def mounts():
    """[(kernel name or "", mountpoint, fstype, source)] from mountinfo."""
    res = []
    for line in _sys("/proc/self/mountinfo").splitlines():
        a = line.split(" - ")
        if len(a) != 2:
            continue
        l, r = a[0].split(), a[1].split()
        if len(l) < 5 or len(r) < 2:
            continue
        kn = os.path.basename(os.path.realpath("/sys/dev/block/" + l[2])) if os.path.exists("/sys/dev/block/" + l[2]) else ""
        res.append((kn, _unesc(l[4]), r[0], _unesc(r[1])))
    return res


def parent_disks(kn, seen=None):
    """The whole disks under a block device: partition -> its disk; dm / md -> the disks they sit on."""
    seen = seen if seen is not None else set()
    if not kn or kn in seen:
        return set()
    seen.add(kn)
    base = "/sys/class/block/" + kn
    if os.path.exists(base + "/partition"):
        return parent_disks(os.path.basename(os.path.dirname(os.path.realpath(base))), seen)
    try:
        slaves = os.listdir(base + "/slaves")
    except OSError:
        slaves = []
    if slaves:
        out = set()
        for s in slaves:
            out |= parent_disks(s, seen)
        return out
    return {kn}


def _by_tag(tag, val):
    p = "/dev/disk/by-%s/%s" % (tag, val)
    if os.path.exists(p):
        return os.path.basename(os.path.realpath(p))
    # no udev links: ask blkid (root) or scan partitions' uuids in sysfs-less way
    b = tool("blkid")
    if b:
        try:
            r = subprocess.run([b, "-t", "%s=%s" % (tag.upper(), val), "-o", "device"], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=10)
            dev = r.stdout.decode().split()
            if dev:
                return os.path.basename(os.path.realpath(dev[0]))
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


PROT_CFG = "it is listed in protected_drives in config.json"
PROT_BOOTFILES = "the Pi's boot files (%s) are mounted from it right now"


def swap_devs():
    out = set()
    for line in _sys("/proc/swaps").splitlines()[1:]:
        dev = line.split()[0] if line.split() else ""
        if dev.startswith("/dev/"):
            out.add(os.path.basename(os.path.realpath(dev)))
    return out


def _tag_all(tag, val):
    """Every partition whose PARTUUID or UUID (tag: "partuuid" / "uuid") is val. A copy of a Pi's card (on a USB
    drive, say) has the same ones as the card, and /dev/disk/by-partuuid then names only one of them: whichever
    udev saw last, often the copy."""
    val, out = str(val).lower(), []

    def walk(ds):
        for d in ds:
            if str(d.get(tag) or "").lower() == val:
                out.append(d.get("kname") or d.get("name"))
            walk(d.get("children") or [])
    try:
        walk(_lsblk())
    except (Fail, OSError, subprocess.SubprocessError):
        pass
    if not out:
        kn = _by_tag(tag, val)
        out = [kn] if kn else []
    return out


def protected_disks():
    """{disk name: reason}. Never changed: the boot drive and anything the running system uses."""
    prot = {}
    for n in CFG.get("protected_drives") or []:
        prot[str(n).replace("/dev/", "")] = PROT_CFG
    def mark(kn, why):
        for d in parent_disks(kn):
            prot.setdefault(d, why)
    ms = mounts()
    mounted = {kn for kn, mp, fst, src in ms if kn}
    for kn, mp, fst, src in ms:
        if mp == "/":
            mark(kn, "the Pi starts from this drive")
    # The kernel's root= only when / isn't on a drive that can be seen (an overlay, say): what's really mounted is
    # what counts. A root= that names several partitions (the card and a copy of it) means the mounted one.
    root_seen = any(kn and mp == "/" for kn, mp, fst, src in ms)
    for tok in ([] if root_seen else _sys("/proc/cmdline").split()):
        if tok.startswith("root="):
            v = tok[5:]
            kns = []
            if v.startswith("PARTUUID="):
                kns = _tag_all("partuuid", v[9:])
            elif v.startswith("UUID="):
                kns = _tag_all("uuid", v[5:])
            elif v.startswith("/dev/"):
                kns = [os.path.basename(os.path.realpath(v))]
            if len(kns) > 1:
                kns = [k for k in kns if k in mounted] or kns
            for kn in kns:
                mark(kn, "the Pi starts from this drive")
    # /boot/firmware from another drive than /: a copy of the card (the same partition IDs) that the system's fstab
    # mounted instead of the card's own. Its mounted partition stays untouched, but it isn't the drive the Pi runs from.
    for kn, mp, fst, src in ms:
        if kn and mp in BOOT_MPS:
            mark(kn, PROT_BOOTFILES % mp)
    for kn, mp, fst, src in ms:
        if kn and not mp.startswith(USER_AREAS):
            mark(kn, "the system uses it (mounted at %s)" % mp)
    for line in _sys("/proc/swaps").splitlines()[1:]:
        dev = line.split()[0] if line.split() else ""
        if dev.startswith("/dev/"):
            mark(os.path.basename(os.path.realpath(dev)), "it holds active swap")
    return prot


# -- The Pi's boot files mounted from a copy of the drive it runs from. A copy of the card (an SD card in a USB reader,
#    say) has the same partition IDs, and Raspberry Pi OS's fstab mounts /boot/firmware by its ID: if the copy is
#    plugged in when the Pi starts, it can win, and kernel and firmware updates then go to the copy. The admin helper
#    checks when it starts (After=local-fs.target, so at every boot) and mounts them from the drive the Pi runs from
#    again; the Storage page offers the same as a button. "boot_guard": false in config.json turns the check off.
BOOT_MPS = ("/boot", "/boot/firmware", "/boot/efi")
boot_guard_note = {}                     # what the check at start found and did (admin helper)


def _part_info(kn):
    def walk(ds):
        for d in ds:
            if (d.get("kname") or d.get("name")) == kn:
                return d
            r = walk(d.get("children") or [])
            if r:
                return r
        return None
    try:
        return walk(_lsblk()) or {}
    except (Fail, OSError, subprocess.SubprocessError):
        return {}


def boot_from_copy():
    """-> [{"mp", "fstype", "now", "to"}]: boot mounts that come from another drive than /, where the drive with /
    has a partition with the same PARTUUID (not mounted anywhere): "now" is the copy's partition, "to" the twin."""
    ms = mounts()
    root = next((kn for kn, mp, fst, src in ms if mp == "/" and kn), "")
    rdisks = parent_disks(root) if root else set()
    out = []
    if not rdisks:
        return out
    used = {kn for kn, mp, fst, src in ms if kn}
    for kn, mp, fst, src in ms:
        if not kn or mp not in BOOT_MPS or parent_disks(kn) & rdisks:
            continue
        pu = str(_part_info(kn).get("partuuid") or "")
        if not pu:
            continue
        twins = [k for k in _tag_all("partuuid", pu) if k != kn and parent_disks(k) & rdisks]
        if len(twins) == 1 and twins[0] not in used:
            out.append({"mp": mp, "fstype": fst, "now": kn, "to": twins[0]})
    return out


class _dpkg_hold:
    """Hold dpkg's locks (as apt does) while the boot files move, so no package can be installing kernel or firmware
    files meanwhile. Busy: Fail 409."""
    LOCKS = ("/var/lib/dpkg/lock-frontend", "/var/lib/dpkg/lock")

    def __enter__(self):
        self.fds = []
        for f in self.LOCKS:
            if not os.path.exists(f):
                continue
            fd = os.open(f, os.O_RDWR)
            self.fds.append(fd)
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self.__exit__()
                raise Fail(409, "Packages are being installed or updated right now (they may be writing the boot files), "
                                "so nothing was moved. Try again when that's finished.")
        return self

    def __exit__(self, *a):
        for fd in self.fds:
            try:
                os.close(fd)                 # (closing drops the lock)
            except OSError:
                pass
        self.fds = []


def _mount_opts(mp):
    """The options a mount has now (its own and its file system's), to mount the other partition the same way."""
    for line in _sys("/proc/self/mountinfo").splitlines():
        a = line.split(" - ")
        if len(a) != 2:
            continue
        l, r = a[0].split(), a[1].split()
        if len(l) >= 6 and len(r) >= 3 and _unesc(l[4]) == mp:
            opts = l[5].split(",")
            opts += [o for o in r[2].split(",") if o not in opts and o not in ("rw", "ro")]
            return ",".join(o for o in opts if re.match(r"^[A-Za-z0-9_=.-]+$", o)) or "defaults"
    return "defaults"


def _boot_newer(b):
    """Files on the copy's boot partition newer than (or missing from) the ones now mounted: what the Pi may have
    installed onto the copy since it started. Read with the copy mounted read-only for a moment. -> [names] or None"""
    tmp = None
    try:
        tmp = tempfile.mkdtemp(prefix="bootcopy-", dir="/run" if os.path.isdir("/run") else None)
        code, out = run_root(["mount", "-t", b["fstype"], "-o", "ro", "/dev/" + b["now"], tmp], ok=None, timeout=60)
        if code:
            return None
        try:
            newer = []
            for root, dirs, files in os.walk(tmp):
                for f in files:
                    src = os.path.join(root, f)
                    rel = os.path.relpath(src, tmp)
                    dst = os.path.join(b["mp"], rel)
                    try:
                        st = os.lstat(src)
                        dt = os.lstat(dst) if os.path.lexists(dst) else None
                    except OSError:
                        continue
                    if dt is None or (st.st_mtime > dt.st_mtime + 2 and (st.st_size != dt.st_size or _file_differs(src, dst))):
                        newer.append(rel)
            return sorted(newer)
        finally:
            run_root(["umount", tmp], ok=None, timeout=60)
    except (Fail, OSError):
        return None
    finally:
        if tmp:
            try:
                os.rmdir(tmp)
            except OSError:
                pass


def _file_differs(a, b):
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(1 << 20), fb.read(1 << 20)
                if x != y:
                    return True
                if not x:
                    return False
    except OSError:
        return True


def boot_move(b):
    """Mount b["mp"] from the drive the Pi runs from (b["to"]) instead of the copy (b["now"]): with dpkg's locks
    held, unmount it (refused while anything has a file open there) and mount the twin with the same options; if
    that fails, mount the copy again. -> what happened, in words"""
    if upd_job.get("state") == "running":
        raise Fail(409, "An update is running, so the boot files weren't moved. Try again when it's finished.")
    with _dpkg_hold():
        opts = _mount_opts(b["mp"])
        run_root(["sync"], ok=None, timeout=120)
        code, out = run_root(["umount", b["mp"]], ok=None, timeout=60)
        if code:
            raise Fail(409, "%s is in use right now (%s), so it was left as it is. Try again in a minute."
                       % (b["mp"], (out.strip().splitlines() or ["busy"])[-1][:200]))
        code, out = run_root(["mount", "-t", b["fstype"], "-o", opts, "/dev/" + b["to"], b["mp"]], ok=None, timeout=60)
        if code:
            c2, o2 = run_root(["mount", "-t", b["fstype"], "-o", opts, "/dev/" + b["now"], b["mp"]], ok=None, timeout=60)
            raise Fail(500, "Couldn't mount %s from /dev/%s (%s), so %s" % (
                b["mp"], b["to"], (out.strip().splitlines() or ["mount failed"])[0].strip()[:200],
                "it's mounted from the copy again." if not c2 else "it isn't mounted now: restart the Pi with the copy unplugged."))
    log("admin: %s moved from /dev/%s (a copy) to /dev/%s, on the drive the Pi runs from" % (b["mp"], b["now"], b["to"]))
    msg = "The Pi's boot files (%s) are mounted from /dev/%s again, on the drive it runs from, instead of /dev/%s on the copy." % (
        b["mp"], b["to"], b["now"])
    newer = _boot_newer(b)
    if newer:
        msg += (" %d file%s on the copy's boot partition %s newer (%s), so the Pi may have installed kernel or firmware updates "
                "onto the copy since it started. To put them on this drive too: sudo apt install --reinstall raspi-firmware "
                "linux-image-$(uname -r)" % (len(newer), "" if len(newer) == 1 else "s", "is" if len(newer) == 1 else "are",
                                             ", ".join(newer[:3]) + (", \u2026" if len(newer) > 3 else "")))
    return msg


def boot_guard():
    """At start (admin helper): if the boot files come from a copy, mount them from the drive the Pi runs from. Tries
    for a few minutes when packages are busy or the folder is in use."""
    if CFG.get("boot_guard") is False:
        return
    time.sleep(3)
    for n in range(10):
        try:
            found = boot_from_copy()
        except Exception as e:  # noqa
            log("boot check failed:", e)
            return
        if not found:
            return
        try:
            for b in found:
                boot_guard_note.update(t=time.time(), ok=True, msg=boot_move(b))
            return
        except Fail as e:
            boot_guard_note.update(t=time.time(), ok=False, msg="The Pi's boot files are mounted from a copy of the drive it "
                                                                 "runs from, and moving them back didn't work yet: " + e.msg)
            log("boot check:", e.msg)
        time.sleep(30)


def _kind(d):
    n = d["name"]
    if n.startswith("mmcblk"):
        return "sd"
    if n.startswith("nvme"):
        return "nvme"
    if n.startswith("loop"):
        return "image"
    t = (d.get("tran") or "").lower()
    return "usb" if t == "usb" else ("sata" if t in ("sata", "ata") else ("virtual" if n.startswith(("vd", "xvd")) else "disk"))


def fingerprint(d):
    raw = "|".join(str(d.get(k) or "") for k in ("name", "size", "model", "serial", "ptuuid"))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


LSBLK_COLS = "NAME,PATH,KNAME,PKNAME,TYPE,SIZE,FSTYPE,LABEL,UUID,PARTLABEL,PARTTYPE,PARTUUID,PTTYPE,PTUUID,MODEL,VENDOR,SERIAL,TRAN,RM,HOTPLUG,RO"


def _lsblk(dev=None):
    exe = tool("lsblk")
    if not exe:
        raise Fail(501, "lsblk isn't available.")
    args = [exe, "-J", "-b", "-o", LSBLK_COLS] + ([dev] if dev else [])
    r = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, env={"PATH": TOOL_PATH, "LANG": "C"})
    if r.returncode and not dev:
        raise Fail(500, "lsblk failed: " + r.stderr.decode("utf-8", "replace").strip()[-200:])
    try:
        return json.loads(r.stdout.decode("utf-8", "replace") or "{}").get("blockdevices") or []
    except ValueError:
        return []


def _probe(path):
    """blkid's low-level probe (root only): fills in what lsblk misses when udev hasn't caught up (or isn't there)."""
    b = tool("blkid")
    if not b or os.geteuid() != 0:
        return {}
    try:
        r = subprocess.run([b, "-p", "-o", "export", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
                           env={"PATH": TOOL_PATH, "LANG": "C"})
    except (OSError, subprocess.SubprocessError):
        return {}
    kv = dict(l.split("=", 1) for l in r.stdout.decode("utf-8", "replace").splitlines() if "=" in l)
    kv = {k: re.sub(r"\\(.)", r"\1", v) for k, v in kv.items()}          # export format escapes spaces etc.
    return {"fstype": kv.get("TYPE"), "label": kv.get("LABEL"), "uuid": kv.get("UUID"), "pttype": kv.get("PTTYPE"),
            "ptuuid": kv.get("PTUUID"), "partlabel": kv.get("PART_ENTRY_NAME"), "partuuid": kv.get("PART_ENTRY_UUID"),
            "parttype": kv.get("PART_ENTRY_TYPE")}


def _fill(rec, path, keys):
    if any(not rec.get(k) for k in keys):
        for k, v in _probe(path).items():
            if k in keys and v and not rec.get(k):
                rec[k] = v


PM_OPS = {"table": "new partition table", "create": "new partition", "delete": "delete", "format": "format",
          "resize": "resize", "flag": "flag"}


def pm_part(disk, d):
    try:
        n = int(d.get("partn"))
    except (TypeError, ValueError):
        raise Fail(400, "Choose a partition.")
    for p in disk["parts"]:
        if p["partn"] == n:
            return p
    raise Fail(404, "That partition isn't there any more.", refresh=True)


def pm_op(disk, d):
    """One Partition Manager change on a drive already checked (disk_for_change) and claimed."""
    op = d.get("op")
    if op == "table":
        kind = d.get("table")
        if kind not in ("gpt", "msdos"):
            raise Fail(400, "Choose GPT or MBR.")
        busy = [p for p in disk["parts"] if p.get("inUse")]
        if busy:
            raise Fail(403, "%s can't get a new partition table while the running system uses %s." % (disk["name"], ", ".join(p["path"] for p in busy)), noAdmin=True)
        for p in disk["parts"]:
            run_root(["wipefs", "-a", p["path"]], ok=None)        # old file system signatures
        run_root(["wipefs", "-a", disk["path"]])
        run_root(["parted", "-s", disk["path"], "mklabel", kind])
        _reread(disk)
        _wait_parts(disk["name"], 0)
        return {}
    if op == "create":
        fs = d.get("fs") or ""
        if fs and fs not in FS_TOOLS:
            raise Fail(400, "Choose a file system.")
        try:
            start, end = int(d.get("start")), int(d.get("end"))
        except (TypeError, ValueError):
            raise Fail(400, "Choose where the partition goes.")
        info = parted_info(disk["path"])
        if not info["table"]:
            raise Fail(400, "%s has no partition table yet. Create one first." % disk["name"])
        s = -(-max(start, MIB) // MIB) * MIB                       # round the start up to 1 MiB
        e = (end + 1) // MIB * MIB - 1                             # and the end down
        if e - s + 1 < MIB:
            raise Fail(400, "The partition must be at least 1 MiB.")
        if not any(f["start"] <= s and e <= f["end"] for f in info["free"]):
            raise Fail(400, "That space isn't free (it overlaps a partition or runs past the end of the drive).")
        if info["table"] == "msdos" and len(info["parts"]) >= 4:
            raise Fail(400, "MBR drives can hold only 4 partitions. Use a GPT table for more.")
        before = {p["partn"] for p in info["parts"]}
        name = _label(fs or "ext4", d.get("label")) or "data"
        hint = {"ext4": "ext4", "fat32": "fat32", "exfat": "ntfs", "ntfs": "ntfs"}.get(fs, "ext4")
        run_root(["parted", "-s", disk["path"], "unit", "B", "mkpart"] +
                 (['"%s"' % name] if info["table"] == "gpt" else ["primary"]) + [hint, str(s), str(e)])   # quoted: names may have spaces
        new = [p["partn"] for p in parted_info(disk["path"])["parts"] if p["partn"] not in before]
        if not new:
            raise Fail(500, "The partition wasn't created.")
        n = new[0]
        _reread(disk)
        _wait_parts(disk["name"], len(before) + 1)
        dev = part_path(disk["name"], n)
        if fs:
            set_part_type(disk, n, fs)
            make_fs(dev, fs, d.get("label"))
        return {"partn": n, "path": dev}
    p = pm_part(disk, d)
    if op == "delete":
        _free_to_change(disk, p, "deleted")
        run_root(["wipefs", "-a", p["path"]], ok=None)
        run_root(["parted", "-s", disk["path"], "rm", str(p["partn"])])
        _reread(disk)
        _wait_parts(disk["name"], len(disk["parts"]) - 1)
        return {}
    if op == "format":
        fs = d.get("fs")
        if fs not in FS_TOOLS:
            raise Fail(400, "Choose a file system.")
        _free_to_change(disk, p, "formatted")
        set_part_type(disk, p["partn"], fs)
        make_fs(p["path"], fs, d.get("label"))
        return {}
    if op == "flag":
        flag, on = d.get("flag"), bool(d.get("on"))
        table = "gpt" if disk.get("pttype") == "gpt" else "msdos"
        if flag not in FLAGS[table]:
            raise Fail(400, "That flag doesn't exist on %s drives." % ("GPT" if table == "gpt" else "MBR"))
        _free_to_change(disk, p, "changed")
        run_root(["parted", "-s", disk["path"], "set", str(p["partn"]), flag, "on" if on else "off"])
        return {}
    if op == "resize":
        try:
            want = int(d.get("size"))
        except (TypeError, ValueError):
            raise Fail(400, "Choose the new size.")
        _free_to_change(disk, p, "resized")
        return pm_resize(disk, p, want)
    raise Fail(400, "Bad request.")


def pm_resize(disk, p, want):
    """Grow or shrink an ext2/3/4 or NTFS partition (file system first when shrinking, last when growing)."""
    fs = p.get("fstype")
    if fs not in ("ext4", "ext3", "ext2", "ntfs"):
        raise Fail(400, "Resizing works for ext4 and NTFS partitions%s." %
                   (" (this one is %s)" % fs if fs else " (this one has no file system)"))
    if not tool("sfdisk"):
        raise Fail(501, "sfdisk isn't installed. Re-run setup to add the disk tools.")
    info = parted_info(disk["path"])
    cur = [x for x in info["parts"] if x["partn"] == p["partn"]][0]
    new_end = (cur["start"] + want) // MIB * MIB - 1
    new_size = new_end - cur["start"] + 1
    if new_size < 8 * MIB:
        raise Fail(400, "That's too small.")
    if new_size == cur["size"]:
        return {"unchanged": True}
    grow = new_size > cur["size"]
    if grow:
        room = [f for f in info["free"] if f["start"] <= cur["end"] + 1 + MIB and f["end"] >= new_end]
        if not any(f["start"] <= cur["end"] + 1 for f in room) and not room:
            raise Fail(400, "There isn't enough free space right after this partition to grow it that much.")
        nxt = [x["start"] for x in info["parts"] if x["start"] > cur["start"]]
        if nxt and new_end >= min(nxt):
            raise Fail(400, "That would run into the next partition.")
        limit = (_gpt_end(disk["size"], disk["logsec"]) if info["table"] == "gpt" else disk["size"]) - 1
        if new_end > limit:
            raise Fail(400, "That's past the end of the drive.")
    sectors = new_size // disk["logsec"]
    if fs.startswith("ext"):
        run_root(["e2fsck", "-f", "-y", p["path"]], ok=(0, 1), timeout=7200)
        if not grow:
            code, out = run_root(["resize2fs", "-P", p["path"]], ok=None)
            m = re.search(r"minimum size of the filesystem:\s*(\d+)", out, re.I)
            bs = run_root(["dumpe2fs", "-h", p["path"]], ok=None)[1]
            b = re.search(r"Block size:\s*(\d+)", bs)
            if m and b and int(m.group(1)) * int(b.group(1)) * 1.05 > new_size:
                raise Fail(400, "The files on it need at least %s. Choose a bigger size." % _hsize(int(int(m.group(1)) * int(b.group(1)) * 1.05)))
            run_root(["resize2fs", p["path"], "%dK" % (new_size // 1024)], timeout=7200)
        run_root(["sfdisk", "--no-reread", "-N", str(p["partn"]), disk["path"]], input=(",%d\n" % sectors).encode())
        _reread(disk)
        _wait_parts(disk["name"])
        if grow:
            run_root(["resize2fs", p["path"]], timeout=7200)
        run_root(["e2fsck", "-f", "-y", p["path"]], ok=(0, 1), timeout=7200)
    else:
        if not tool("ntfsresize"):
            raise Fail(501, "ntfsresize isn't installed (it comes with ntfs-3g). Re-run setup to add the disk tools.")
        if not grow:
            code, out = run_root(["ntfsresize", "-f", "-n", "-s", str(new_size), p["path"]], ok=None)
            if code:
                m = re.search(r"resize at (\d+) bytes", out)
                raise Fail(400, "The files on it need at least %s. Choose a bigger size." % _hsize(int(m.group(1))) if m
                           else "NTFS can't be shrunk to that size: " + out.strip()[-200:])
            run_root(["ntfsresize", "-f", "-f", "-P", "-s", str(new_size), p["path"]], timeout=7200, input=b"y\n")
        run_root(["sfdisk", "--no-reread", "-N", str(p["partn"]), disk["path"]], input=(",%d\n" % sectors).encode())
        _reread(disk)
        _wait_parts(disk["name"])
        if grow:
            run_root(["ntfsresize", "-f", "-f", "-P", p["path"]], timeout=7200, input=b"y\n")
    return {"size": new_size}


def _gpt_end(size, logsec=512):
    return size - 34 * logsec            # the backup GPT lives in the last 33 sectors


def disks():
    """Every drive with its partitions, mounts, usage, free space and whether it may be changed."""
    prot = protected_disks()
    swaps = swap_devs()
    mnt = {}
    for kn, mp, fst, src in mounts():
        if kn:
            mnt.setdefault(kn, []).append(mp)
    out = []
    for d in _lsblk():
        n = d.get("kname") or d.get("name")
        if d.get("type") not in ("disk", "loop") or not DISK_RE.match(n or ""):
            continue
        if n.startswith("loop") and not _sys("/sys/class/block/%s/loop/backing_file" % n):
            continue
        size = int(d.get("size") or 0)
        if size <= 0:
            continue
        logsec = int(_sys("/sys/class/block/%s/queue/logical_block_size" % n, "512") or 512)
        disk = {k: d.get(k) for k in ("name", "path", "model", "vendor", "serial", "tran", "pttype", "ptuuid")}
        _fill(disk, d.get("path") or "/dev/" + n, ("pttype", "ptuuid"))
        if disk.get("pttype") == "dos":
            disk["pttype"] = "msdos"
        disk.update(name=n, size=size, removable=bool(d.get("rm")) or bool(d.get("hotplug")), ro=bool(d.get("ro")),
                    kind=_kind(dict(d, name=n)), logsec=logsec, backing=_sys("/sys/class/block/%s/loop/backing_file" % n) or None)
        disk["model"] = (" ".join(x for x in ((d.get("vendor") or "").strip(), (d.get("model") or "").strip()) if x)
                         or {"sd": "SD card", "image": "Image file", "nvme": "NVMe drive"}.get(disk["kind"], "Drive"))
        disk["protect"] = prot.get(n)
        m = re.match(r"the Pi's boot files \((\S+)\)", disk["protect"] or "")
        disk["bootMount"] = m.group(1) if m else None
        # The drive the Pi runs from and drives the system uses are never changed here (changing the partitions of a
        # running system can stop it from starting, and the kernel can't take a new layout while they're in use):
        # they're shown read-only. SD Imager doesn't back them up either: a copy of a system that's running can come
        # out inconsistent (files change while it's read), so a card is backed up from a USB reader instead.
        disk["sysEdit"] = False
        disk["fp"] = fingerprint(disk)
        disk["mounts"] = mnt.get(n, [])
        parts = []
        for c in d.get("children") or []:
            if c.get("type") != "part":
                continue
            ck = c.get("kname") or c.get("name")
            start = int(_sys("/sys/class/block/%s/start" % ck, "0") or 0) * 512
            p = {k: c.get(k) for k in ("fstype", "label", "uuid", "partlabel", "parttype", "partuuid")}
            _fill(p, c.get("path") or "/dev/" + ck, ("fstype", "label", "uuid", "partlabel", "parttype", "partuuid"))
            p.update(name=ck, path=c.get("path") or "/dev/" + ck, size=int(c.get("size") or 0), start=start,
                     partn=int(_sys("/sys/class/block/%s/partition" % ck, "0") or 0), mounts=mnt.get(ck, []))
            p["systemMount"] = any(not m.startswith(USER_AREAS) for m in p["mounts"])
            p["inUse"] = p["systemMount"] or ck in swaps          # the running system needs it: never changed, even unlocked
            if p["mounts"]:
                try:
                    st = os.statvfs(p["mounts"][0])
                    p["total"], p["avail"] = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
                    p["used"] = (st.f_blocks - st.f_bfree) * st.f_frsize
                except OSError:
                    pass
            parts.append(p)
        parts.sort(key=lambda p: p["start"])
        disk["parts"] = parts
        disk["ventoy"] = any(p["partn"] == 2 and p.get("label") == "VTOYEFI" for p in parts)
        # free space (1 MiB aligned) between partitions
        lo = MIB
        hi = (_gpt_end(size, logsec) if disk.get("pttype") == "gpt" else size)
        hi -= hi % MIB
        free, cur = [], lo
        for p in parts:
            if p["start"] - cur >= MIB:
                free.append({"start": cur, "end": p["start"] - 1, "size": p["start"] - cur})
            cur = max(cur, -(-(p["start"] + p["size"]) // MIB) * MIB)
        if disk.get("pttype") and hi - cur >= MIB:
            free.append({"start": cur, "end": hi - 1, "size": hi - cur})
        disk["free"] = free
        out.append(disk)
    out.sort(key=lambda x: ({"sd": 0, "nvme": 1, "usb": 2, "sata": 3}.get(x["kind"], 5), x["name"]))
    # A drive that's a copy of the one the Pi starts from (the same partition IDs): worth knowing, since with both
    # plugged in when the Pi starts, it may start from the copy, or mix the two.
    boot = [d for d in out if d["protect"] and "starts from" in d["protect"]]
    for d in out:
        if d in boot:
            continue
        ids = {str(p.get("partuuid") or "").lower() for p in d["parts"]} - {""}
        for b in boot:
            bids = {str(p.get("partuuid") or "").lower() for p in b["parts"]} - {""}
            if (d.get("ptuuid") and d.get("ptuuid") == b.get("ptuuid")) or ids & bids:
                d["copyOf"] = b["name"]
                break
    return out


def fs_tools():
    return {fs: bool(tool(t)) for fs, t in FS_TOOLS.items()}


def find_disk(name):
    for d in disks():
        if d["name"] == name:
            return d
    return None


def disk_for_change(d, destructive=True, sys=False, read=False):
    """Look the drive up again, refuse protected ones, and check it is the drive the page was shown. Protected drives
    (the one the Pi runs from, ones the system uses) are never changed. read (with sys): only reading its layout,
    which a system drive allows (not one locked in config.json)."""
    name = str(d.get("dev") or "")
    if not DISK_RE.match(name):
        raise Fail(400, "Choose a drive.")
    disk = find_disk(name)
    if not disk:
        raise Fail(404, "That drive isn't connected any more.", refresh=True)
    if disk["protect"] and not (sys and read and disk["protect"] != PROT_CFG):
        raise Fail(403, "%s can't be changed here: %s.%s" % (name, disk["protect"], " Changing the drive a running system uses could stop it from "
                        "starting; shut the Pi down and change it from another computer." if disk["protect"] != PROT_CFG else ""), noAdmin=True)
    if disk["ro"]:
        raise Fail(403, "%s is read-only (check the lock switch on an SD card)." % name, noAdmin=True)
    if not hmac.compare_digest(str(d.get("fp") or ""), disk["fp"]):
        raise Fail(409, "This drive changed since the page loaded (it may have been swapped). Check it and try again.", refresh=True)
    if destructive and d.get("confirm") != name:
        raise Fail(400, "Type the drive name (%s) to confirm." % name)
    if not ADMIN:
        raise Fail(403, "Changing drives needs admin mode. Unlock admin first.")
    return disk


def _claim(name, what):
    with lock:
        if name in disk_busy:
            raise Fail(409, "%s is busy: %s. Wait for it to finish." % (name, disk_busy[name]))
        disk_busy[name] = what


def _release(name):
    with lock:
        disk_busy.pop(name, None)


def _unmount_all(disk):
    """Unmount every partition of the drive (only ones in /media, /mnt, ... ever get this far)."""
    for p in disk["parts"] + [{"name": disk["name"], "mounts": disk["mounts"]}]:
        for mp in sorted(p["mounts"], key=len, reverse=True):
            if not mp.startswith(USER_AREAS):
                raise Fail(403, "%s is mounted at %s, which the system uses." % (p["name"], mp), noAdmin=True)
            code, out = run_root(["umount", mp], ok=None)
            if code:
                raise Fail(409, "Couldn't unmount %s: %s. Close anything using it (a terminal in that folder, "
                                "a program) and try again." % (mp, out.strip()[-200:].rstrip(".") or "busy"))
            _rm_mountdir(mp)


def _unmount_user(disk):
    """A system drive: unmount only its partitions in /media, /mnt, ...; the ones the system uses stay as they are."""
    for p in disk["parts"]:
        if p.get("inUse"):
            continue
        for mp in sorted(p["mounts"], key=len, reverse=True):
            code, out = run_root(["umount", mp], ok=None)
            if code:
                raise Fail(409, "Couldn't unmount %s: %s. Close anything using it and try again." % (mp, out.strip()[-200:].rstrip(".") or "busy"))
            _rm_mountdir(mp)


def _free_to_change(disk, p, what):
    if p.get("inUse"):
        why = ("mounted at %s" % ", ".join(p["mounts"])) if p["mounts"] else "active swap"
        raise Fail(403, "%s can't be %s: the running system uses it (%s)." % (p["path"], what, why), noAdmin=True)


def _rm_mountdir(mp):
    if mp.startswith("/media/"):
        try:
            os.rmdir(mp)
        except OSError:
            pass


def _wait_parts(disk_name, want=None, timeout=8):
    """After a table change: wait until the kernel shows the partitions (and their /dev nodes)."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            names = [x for x in os.listdir("/sys/class/block/" + disk_name) if x.startswith(disk_name)]
        except OSError:
            names = []
        if all(os.path.exists("/dev/" + x) for x in names) and (want is None or len(names) == want):
            return names
        time.sleep(0.2)
    return None


def _reread(disk):
    """Make the kernel (and /dev) show the drive's current partitions."""
    run_root(["blockdev", "--rereadpt", disk["path"]], ok=None)
    if tool("partprobe"):
        run_root(["partprobe", disk["path"]], ok=None)
    if tool("partx") and (not tool("partprobe") or any(p.get("inUse") for p in disk.get("parts") or [])):
        run_root(["partx", "-u", disk["path"]], ok=None)       # a drive in use: the kernel takes changes partition by partition


def parted_info(path):
    """parted's view: table type, sector size, partitions with flags, and free regions (bytes)."""
    code, out = run_root(["parted", "-s", "-m", path, "unit", "B", "print", "free"], ok=None)
    info = {"table": None, "parts": [], "free": []}
    lines = [l.rstrip(";") for l in out.splitlines()]
    for l in lines:
        f = l.split(":")
        if l.startswith("/dev/") and len(f) >= 6:
            info["table"] = f[5] if f[5] not in ("unknown", "loop") else (None if f[5] == "unknown" else f[5])
            info["logsec"] = int(f[3] or 512)
        elif len(f) >= 5 and f[0].isdigit() and f[1].endswith("B"):
            s, e, sz = int(f[1][:-1]), int(f[2][:-1]), int(f[3][:-1])
            if f[4] == "free":
                info["free"].append({"start": s, "end": e, "size": sz})
            else:
                info["parts"].append({"partn": int(f[0]), "start": s, "end": e, "size": sz, "fs": f[4],
                                      "name": f[5] if len(f) > 5 else "",
                                      "flags": [x.strip() for x in (f[6] if len(f) > 6 else "").split(",") if x.strip()]})
    return info


def part_path(disk_name, partn):
    sep = "p" if disk_name[-1].isdigit() else ""
    return "/dev/%s%s%d" % (disk_name, sep, partn)


def _label(fs, label):
    label = re.sub(r"[^A-Za-z0-9 _.-]", "", str(label or "")).strip()[:LABEL_MAX.get(fs, 16)]
    return label.upper() if fs == "fat32" else label


def make_fs(dev, fs, label):
    if fs not in FS_TOOLS:
        raise Fail(400, "Choose a file system.")
    if not tool(FS_TOOLS[fs]):
        raise Fail(501, "%s isn't installed (it comes with %s). Re-run setup to add the disk tools."
                   % (FS_TOOLS[fs], {"fat32": "dosfstools", "exfat": "exfatprogs", "ntfs": "ntfs-3g"}.get(fs, "e2fsprogs")))
    label = _label(fs, label)
    run_root(["wipefs", "-a", dev])
    uid, gid = int(CFG["svc_uid"]), int(CFG.get("svc_gid", -1))
    if gid < 0 and uid >= 0:
        try:
            gid = pwd.getpwuid(uid).pw_gid
        except KeyError:
            gid = 0
    if fs == "ext4":
        args = ["mkfs.ext4", "-F", "-q"] + (["-L", label] if label else [])
        if uid > 0:
            args += ["-E", "root_owner=%d:%d" % (uid, gid)]          # your user owns the new drive's top folder
        run_root(args + [dev], timeout=3600)
    elif fs == "fat32":
        run_root(["mkfs.vfat", "-F", "32"] + (["-n", label] if label else []) + [dev], timeout=3600)
    elif fs == "exfat":
        run_root(["mkfs.exfat"] + (["-L", label] if label else []) + [dev], timeout=3600)
    elif fs == "ntfs":
        run_root(["mkfs.ntfs", "-f", "-Q"] + (["-L", label] if label else []) + [dev], timeout=3600)


def set_part_type(disk, partn, fs):
    if not tool("sfdisk"):
        return
    table = disk.get("pttype")
    t = GPT_TYPE.get(fs) if table == "gpt" else MSDOS_TYPE.get(fs) if table in ("dos", "msdos") else None
    if t:
        run_root(["sfdisk", "--no-reread", "--no-tell-kernel", "--part-type", disk["path"], str(partn), t], ok=None)


def mount_options(fs):
    uid = int(CFG["svc_uid"])
    gid = pwd.getpwuid(uid).pw_gid if uid > 0 else 0
    if fs in ("vfat", "exfat"):
        return ["-t", fs, "-o", "nosuid,nodev,uid=%d,gid=%d,fmask=0133,dmask=0022" % (uid, gid)]
    if fs == "ntfs":
        if "ntfs3" in _sys("/proc/filesystems"):
            return ["-t", "ntfs3", "-o", "nosuid,nodev,uid=%d,gid=%d,fmask=0133,dmask=0022" % (uid, gid)]
        return ["-t", "ntfs-3g", "-o", "nosuid,nodev,uid=%d,gid=%d,umask=022" % (uid, gid)]
    return ["-o", "nosuid,nodev"]


def mount_point_for(p):
    try:
        user = pwd.getpwuid(int(CFG["svc_uid"])).pw_name
    except (KeyError, ValueError):
        user = "pi"
    base = re.sub(r"[^A-Za-z0-9._-]", "_", p.get("label") or p.get("partlabel") or (p.get("uuid") or "")[:8] or p["name"]).strip("._") or p["name"]
    root = "/media/" + user
    mp = os.path.join(root, base)
    n = 2
    while os.path.exists(mp) and (os.listdir(mp) if os.path.isdir(mp) else True):
        mp = os.path.join(root, "%s-%d" % (base, n))
        n += 1
    return root, mp


# -- jobs that run in the root helper (Ventoy, SD Imager): one list, image/status, image/cancel, image/dismiss
def image_job_public(j):
    return {k: j.get(k) for k in ("id", "kind", "dev", "src", "state", "phase", "done", "total", "written", "speed", "error",
                                  "verify", "sha256", "started", "ended", "mode", "version", "before", "gpt", "secure", "log", "dismissed",
                                  "op", "dev2", "steps", "warnings", "dest", "pct", "speedText", "boots", "rescue")}


# ----------------------------------------------------------------------------- Ventoy (multi-ISO boot USB sticks)
#  Ventoy is set up once on a USB stick: it makes a big exFAT partition (where you copy .iso files as normal
#  files) and a small boot partition (VTOYEFI). We use Ventoy's own Linux installer (Ventoy2Disk.sh), a pinned
#  release whose SHA-256 is checked before it is unpacked into a root-only folder. It runs as root, through
#  the same drive checks as everything else here (never the boot drive, admin mode, type the drive name).
VENTOY_PIN = {"version": "1.1.19", "size": 20287824, "unpacked": 24485888,   # unpacked: its folder's size on disk once set up
              "sha256": "7eaa775fc5ecaef75ee81b5f0e98c976560db8e1d4032190ea8d70144da1e4a9",
              "urls": ["https://github.com/ventoy/Ventoy/releases/download/v1.1.19/ventoy-1.1.19-linux.tar.gz",
                       "https://sourceforge.net/projects/ventoy/files/v1.1.19/ventoy-1.1.19-linux.tar.gz/download"]}
VENTOY_HOME = CFG.get("ventoy_dir") or "/usr/local/lib/pi-manager/ventoy"
VENTOY_VER_RE = re.compile(r"^ventoy-(\d+)\.(\d+)\.(\d+)$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
ventoy_dl = {}       # the one download job (root helper)


def ventoy_support():
    """-> (ok, reason). Ventoy ships tools for 64-bit ARM and PCs only; the ARM ones need a 64-bit system."""
    m = os.uname().machine
    if m in ("aarch64", "arm64"):
        if not os.path.exists("/lib/ld-linux-aarch64.so.1"):
            return False, ("This Pi runs a 32-bit system on a 64-bit kernel. Ventoy's tools need the 64-bit "
                           "Raspberry Pi OS.")
        return True, ""
    if m in ("x86_64", "amd64", "i386", "i686"):
        return True, ""
    if m.startswith("arm"):
        return False, "Ventoy has no 32-bit ARM version. It needs the 64-bit Raspberry Pi OS (and a Pi 3, 4, 5 or Zero 2)."
    return False, "Ventoy doesn't run on this kind of processor (%s)." % m


def _root_only(path):
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return st.st_uid == 0 and not st.st_mode & 0o022 and not stat.S_ISLNK(st.st_mode)


def ventoy_installed():
    """-> {"version", "dir"} of the Ventoy to use (the pinned one if it's there, else the newest), or None.
    Only a root-owned copy that nobody else can change is used, since it runs as root."""
    found = []
    try:
        names = os.listdir(VENTOY_HOME)
    except OSError:
        return None
    if not _root_only(VENTOY_HOME):
        return None
    for n in names:
        m = VENTOY_VER_RE.match(n)
        d = os.path.join(VENTOY_HOME, n)
        if not m or not all(_root_only(p) for p in (d, d + "/Ventoy2Disk.sh", d + "/tool", d + "/tool/VentoyWorker.sh")):
            continue
        ver = _read(d + "/ventoy/version")
        if ver != "%s.%s.%s" % m.groups():
            continue
        found.append((tuple(int(x) for x in m.groups()), ver, d))
    if not found:
        return None
    best = max(found)                                  # the newest (an update from the Dashboard adds a newer one)
    return {"version": best[1], "dir": best[2]}


def ventoy_info():
    ok, why = ventoy_support()
    inst = ventoy_installed()
    j = ventoy_dl.get("job")
    return {"supported": ok, "why": why, "installed": inst and inst["version"], "pin": VENTOY_PIN["version"],
            "downloadSize": VENTOY_PIN["size"], "parted": bool(tool("parted")),
            "download": {k: j.get(k) for k in ("state", "done", "total", "error", "phase")} if j else None}


def _proxy_env():
    return {k: v for k, v in os.environ.items()
            if k.lower() in ("https_proxy", "http_proxy", "no_proxy") or k in ("SSL_CERT_FILE", "CURL_CA_BUNDLE")}


def popen_root(argv, cwd="/", stdin=False, extra_env=None, unit=None, session=False, tie=True):
    """Like run_root, but streams: -> Popen (stdout+stderr together). Under systemd it runs as its own unit
    (named `unit` if given, so it can be stopped with systemctl kill); otherwise, with session=True, in a
    process group of its own (stopped with killpg). tie=False: it isn't stopped if this process ends (apt, which
    must never be cut off half-way)."""
    env = {"PATH": TOOL_PATH, "LANG": "C", "LC_ALL": "C"}
    env.update(extra_env or {})
    cmd = list(argv)
    if _systemd() and os.geteuid() == 0:
        cmd = [tool("systemd-run"), "--quiet", "--wait", "--pipe", "--collect", "-p", "Description=Pi-Manager disk task",
               "--working-directory=" + cwd] + (["--unit=" + unit] if unit else []) + \
            ["--setenv=%s=%s" % kv for kv in sorted(env.items())] + ["--"] + cmd
    return subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, preexec_fn=_die_with_parent if tie else None, start_new_session=session)


def _ventoy_extract(tgz, ver):
    """Unpack the checked release into VENTOY_HOME/ventoy-<ver>, refusing anything that isn't plain files,
    folders and links that stay inside it."""
    top = "ventoy-" + ver
    tmp = tempfile.mkdtemp(prefix=".x-", dir=VENTOY_HOME)
    try:
        with tarfile.open(tgz, "r:gz") as tf:
            for m in tf:
                name = m.name[2:] if m.name.startswith("./") else m.name
                name = name.rstrip("/")
                if name in ("", "."):
                    continue
                bits = name.split("/")
                if bits[0] != top or any(b in ("", ".", "..") for b in bits) or m.name.startswith("/"):
                    raise Fail(400, "The Ventoy download holds an unexpected path (%s)." % m.name[:100])
                dst = os.path.join(tmp, *bits)
                if m.isdir():
                    os.makedirs(dst, 0o755, exist_ok=True)
                elif m.isreg():
                    os.makedirs(os.path.dirname(dst), 0o755, exist_ok=True)
                    src = tf.extractfile(m)
                    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                                 0o755 if m.mode & 0o111 else 0o644)
                    with os.fdopen(fd, "wb") as out:
                        while True:
                            b = src.read(1 << 20)
                            if not b:
                                break
                            out.write(b)
                elif m.issym():
                    tgt = os.path.normpath(os.path.join(os.path.dirname("/".join(bits)), m.linkname))
                    if m.linkname.startswith("/") or not (tgt == top or tgt.startswith(top + "/")):
                        raise Fail(400, "The Ventoy download holds a link that points outside it (%s)." % m.name[:100])
                    os.makedirs(os.path.dirname(dst), 0o755, exist_ok=True)
                    os.symlink(m.linkname, dst)
                else:
                    raise Fail(400, "The Ventoy download holds an unexpected item (%s)." % m.name[:100])
        if not os.path.isfile(os.path.join(tmp, top, "Ventoy2Disk.sh")) or _read(os.path.join(tmp, top, "ventoy/version")) != ver:
            raise Fail(400, "The Ventoy download doesn't look like Ventoy %s." % ver)
        for dp, dns, fns in os.walk(tmp):
            for n in dns + fns:
                p = os.path.join(dp, n)
                os.lchown(p, 0, 0)
                if not os.path.islink(p):
                    os.chmod(p, os.lstat(p).st_mode & 0o755)
        os.chown(tmp, 0, 0)
        final = os.path.join(VENTOY_HOME, top)
        if os.path.lexists(final):
            old = final + ".old-" + secrets.token_hex(4)
            os.rename(final, old)
            shutil_rmtree(old)
        os.rename(os.path.join(tmp, top), final)
    finally:
        shutil_rmtree(tmp)


def shutil_rmtree(p):
    import shutil
    shutil.rmtree(p, ignore_errors=True)


def ventoy_download_run(j):
    end = "error"
    part = os.path.join(VENTOY_HOME, ".download.part")
    try:
        os.makedirs(VENTOY_HOME, 0o755, exist_ok=True)
        os.chown(VENTOY_HOME, 0, 0)
        os.chmod(VENTOY_HOME, 0o755)
        curl = tool("curl")
        if not curl:
            raise Fail(501, "curl isn't installed on the Pi (sudo apt install curl).")
        errs = []
        for url in VENTOY_PIN["urls"]:
            try:
                os.unlink(part)
            except OSError:
                pass
            j["phase"], j["done"] = "downloading", 0
            p = popen_root([curl, "-fsSL", "--retry", "2", "--connect-timeout", "20", "--max-time", "1800",
                            "--max-filesize", str(VENTOY_PIN["size"] + 4096), "-o", part, url], extra_env=_proxy_env())
            while p.poll() is None:
                try:
                    j["done"] = os.path.getsize(part)
                except OSError:
                    pass
                time.sleep(0.5)
            msg = p.stdout.read().decode("utf-8", "replace").strip()
            if p.returncode == 0:
                break
            errs.append("%s: %s" % (urllib.parse.urlsplit(url).hostname, msg[-200:] or "curl exit code %d" % p.returncode))
        else:
            raise Fail(502, "Couldn't download Ventoy. " + " / ".join(errs) + " (Is the Pi online?)")
        j["phase"] = "checking"
        h = hashlib.sha256()
        with open(part, "rb") as fh:
            st = os.fstat(fh.fileno())
            if st.st_uid != 0 or st.st_size != VENTOY_PIN["size"]:
                raise Fail(502, "The Ventoy download has the wrong size (%s), so it wasn't used." % _hsize(st.st_size))
            for b in iter(lambda: fh.read(1 << 20), b""):
                h.update(b)
        if not hmac.compare_digest(h.hexdigest(), VENTOY_PIN["sha256"]):
            raise Fail(502, "The Ventoy download doesn't match the official SHA-256 checksum, so it wasn't used.")
        j["phase"] = "unpacking"
        _ventoy_extract(part, VENTOY_PIN["version"])
        end = "done"
        log("admin: Ventoy", VENTOY_PIN["version"], "installed to", VENTOY_HOME)
    except Fail as e:
        j["error"] = e.msg
    except (OSError, tarfile.TarError, EOFError, zlib.error) as e:
        j["error"] = "Installing Ventoy failed: %s" % (os_msg(e) if isinstance(e, OSError) else str(e) or e.__class__.__name__)
    finally:
        try:
            os.unlink(part)
        except OSError:
            pass
        j["ended"] = time.time()
        j["state"] = end


def _ventoy_trim(vdir):
    try:                                     # Ventoy2Disk.sh appends to log.txt in its folder on every run
        if os.path.getsize(vdir + "/log.txt") > 1 << 20:
            os.truncate(vdir + "/log.txt", 0)
    except OSError:
        pass


def ventoy_list(vdir, path):
    """Ventoy2Disk.sh -l: -> {"version", "gpt", "secure"} or None if the drive has no Ventoy."""
    _ventoy_trim(vdir)
    p = popen_root(["/bin/sh", vdir + "/Ventoy2Disk.sh", "-l", path], cwd=vdir)
    try:
        out, _ = p.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        p.kill()
        raise Fail(504, "Ventoy took too long to read %s." % path)
    out = ANSI_RE.sub("", out.decode("utf-8", "replace"))
    m = re.search(r"Ventoy Version in Disk:\s*(\S+)", out)
    if not m:
        if "Ventoy Version: NA" in out:
            return None
        raise Fail(500, "Ventoy couldn't read %s: %s" % (path, out.strip()[-300:] or "no output"))
    return {"version": m.group(1), "gpt": bool(re.search(r"Partition Style\s*:\s*GPT", out)),
            "secure": bool(re.search(r"Secure Boot Support\s*:\s*YES", out))}


VENTOY_PHASES = [("Format partition 1", "formatting"), ("writing data to disk", "writing"), ("sync data", "syncing"),
                 ("esp partition processing", "finishing"), ("update esp partition", "finishing")]


def ventoy_run(j):
    end = "error"
    try:
        vdir = j.pop("vdir")
        j["phase"] = "checking"
        have = ventoy_list(vdir, j["path"])
        j["before"] = have and have["version"]
        if j["mode"] == "update":
            if not have:
                raise Fail(400, "%s doesn't have Ventoy on it (any more). Use Install instead." % j["dev"])
            args = ["-u", "-s" if have["secure"] else "-S"]
            j["gpt"], j["secure"] = have["gpt"], have["secure"]
        else:
            args = ["-I", "-s" if j["secure"] else "-S", "-L", j["label"]] + (["-g"] if j["gpt"] else []) \
                + (["-r", str(j["reserve"])] if j["reserve"] else [])
        j["phase"] = "writing" if j["mode"] == "update" else "partitioning"
        p = popen_root(["/bin/sh", vdir + "/Ventoy2Disk.sh"] + args + [j["path"]], cwd=vdir, stdin=True)
        p.stdin.write(b"y\ny\ny\n")
        p.stdin.close()
        buf, t0 = [], time.time()
        for raw in iter(p.stdout.readline, b""):
            line = ANSI_RE.sub("", raw.decode("utf-8", "replace")).rstrip()
            if not line.strip():
                continue
            buf.append(line)
            j["log"] = "\n".join(buf[-60:])
            for key, ph in VENTOY_PHASES:
                if key in line:
                    j["phase"] = ph
            if time.time() - t0 > 1800:
                p.kill()
                raise Fail(504, "Ventoy took more than 30 minutes and was stopped.")
        p.wait()
        out = "\n".join(buf)
        if p.returncode or "successfully finished" not in out:
            bad = [l for l in buf if re.search(r"(?i)error|fail|not |can't|cannot|refus|no enough|over 2TB|4K", l)
                   and "log.txt" not in l]
            raise Fail(500, "Ventoy didn't finish: %s" % ((bad[-1] if bad else (buf[-1] if buf else "no output")).strip()[:300]))
        j["phase"] = "verifying"
        try:
            _reread({"path": j["path"]})
            _wait_parts(j["dev"], timeout=6)
        except Fail:
            pass
        got = ventoy_list(vdir, j["path"])
        if not got or got["version"] != j["version"]:
            raise Fail(500, "Ventoy said it finished, but %s doesn't show Ventoy %s afterwards." % (j["dev"], j["version"]))
        j["gpt"], j["secure"] = got["gpt"], got["secure"]
        end = "done"
        log("admin: Ventoy", j["mode"], j["version"], "on", j["path"])
    except Fail as e:
        j["error"] = e.msg
    except OSError as e:
        j["error"] = "Ventoy failed: %s" % os_msg(e)
    finally:
        _release(j["dev"])
        j["ended"] = time.time()
        j["state"] = end


# ----------------------------------------------------------------------------- SD Imager (sdimager)
#  sdimager is a separate bash tool from its own repo (SDIMG_REPO), installed from GitHub from the dashboard's
#  Versions card or the SD Imager page to /usr/local/sbin (since 2.23.0 it no longer comes in Pi-Manager's zip). It backs up a Pi card from a USB reader to a small image of just the used space, writes an
#  image back (optionally growing it to fill the card), shrinks a full-size .img and verifies images. Here it
#  always runs with --yes (the page asks first: typing the drive name for a restore). The drive the Pi starts from,
#  and every protected drive, is refused before it starts, for a backup too (never --allow-mounted: a live copy of a
#  running system can be inconsistent).
SDIMG_BIN = CFG.get("sdimager_bin") or "/usr/local/sbin/sdimager"
SDIMG_MARK = os.path.join(os.path.dirname(CONFIG_FILE), "sdimager.sha256")   # SHA-256 of the copy Pi-Manager installed (root-only; the uninstaller checks it)
SDIMG_OPS = ("backup", "restore", "shrink", "verify")
SDIMG_IMG_EXT = (".img", ".img.gz", ".img.xz", ".img.zst")


def tool_version(path):
    """The VERSION="x.y.z" line of a copy of sdimager or isoimager (read, never run)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8192).decode("utf-8", "replace")
    except OSError:
        return None
    m = re.search(r'^VERSION="(\d+\.\d+\.\d+)"', head, re.M)
    return m.group(1) if m else None


sdimg_version = tool_version
SDIMG_REPO = str(CFG.get("sdimager_repo") or "amec0e/SDImager")    # new versions of SD Imager: the main branch of this repo
SDIMG_REPO_PATH = "linux/sdimager"      # where the script is in that repo (since 2.22.6); its VERSION file stays at the top
_sd_latest = {"t": 0, "v": None, "url": None, "err": None}

# ISOImager (isoimager, since 2.26.0): the same kind of tool for ISO files, from its own repo, installed the same way.
ISOIMG_BIN = CFG.get("isoimager_bin") or "/usr/local/sbin/isoimager"
ISOIMG_MARK = os.path.join(os.path.dirname(CONFIG_FILE), "isoimager.sha256")  # SHA-256 of the copy Pi-Manager installed (root-only)
ISOIMG_REPO = str(CFG.get("isoimager_repo") or "amec0e/ISOImager")  # new versions of ISOImager: the main branch of this repo
ISOIMG_REPO_PATH = "linux/isoimager"
_iso_latest = {"t": 0, "v": None, "url": None, "err": None}

# The tools Pi-Manager installs from their own GitHub repos: what the page calls them, where they go and come from.
GH_TOOLS = {
    "sdimager": {"name": "SD Imager", "cmd": "sdimager", "bin": SDIMG_BIN, "mark": SDIMG_MARK, "repo": SDIMG_REPO,
                 "path": SDIMG_REPO_PATH, "cache": _sd_latest, "tmp": "x-sd-"},
    "isoimager": {"name": "ISOImager", "cmd": "isoimager", "bin": ISOIMG_BIN, "mark": ISOIMG_MARK, "repo": ISOIMG_REPO,
                  "path": ISOIMG_REPO_PATH, "cache": _iso_latest, "tmp": "x-iso-"},
}


def tool_installed(key):
    t = GH_TOOLS[key]
    return tool_version(t["bin"]) if os.access(t["bin"], os.X_OK) else None


def tool_info(key, remote=False, fresh=False):
    """What's installed and (remote) the newest on the tool's repo's main branch.
    remote: there is one on GitHub to install, or newer than the installed one, so Install / Update takes it."""
    t = GH_TOOLS[key]
    inst = tool_installed(key)
    out = {"installed": inst, "path": t["bin"], "repo": t["repo"], "repoPath": t["path"]}
    if remote:
        lv, url, err = gh_version(t["repo"], t["cache"], fresh, "a new " + t["name"])
        out.update(latest=lv, url=url, latestErr=err, remote=bool(lv and (not inst or _vtuple(lv) > _vtuple(inst))))
    return out


def gh_missing(name, repo, cache):
    """The error when the newest version of a tool couldn't be found out just before installing it."""
    if cache.get("net"):
        return Fail(502, "%s wasn't installed. %s" % (name, cache.get("err") or "Couldn't reach GitHub. " + NET_CHECK), noAdmin=True)
    return Fail(502, "Couldn't find %s on GitHub (%s), so nothing was installed. %s" % (name, repo, cache.get("err") or NET_CHECK),
                noAdmin=True)


def sdimg_info(remote=False, fresh=False):
    return tool_info("sdimager", remote, fresh)


def isoimg_info(remote=False, fresh=False):
    return tool_info("isoimager", remote, fresh)


def tool_github_run(j, key, v):
    """Install a tool from the main branch of its repo: main's file list from GitHub (every folder, one API
    question), and its script and the top-level VERSION from main's zip, each checked against GitHub's git checksum
    for it. The script's own VERSION line, the VERSION file and the version you chose must all agree."""
    T = GH_TOOLS[key]
    N, repo = T["name"], T["repo"]
    curl = tool("curl")
    if not curl:
        raise Fail(501, "curl isn't installed on the Pi (sudo apt install curl).")
    os.makedirs(SELF_DIR, 0o755, exist_ok=True)
    os.chown(SELF_DIR, 0, 0)
    work = tempfile.mkdtemp(prefix=T["tmp"], dir=SELF_DIR)
    try:
        j.setdefault("items", [key])
        _upd_step(j, "check", "Asking GitHub for %s %s\u2026" % (N, v), item=key)
        # one API question (main's list of files and their checksums); the files come in the zip of main from codeload
        u = "%s/repos/%s/git/trees/main?recursive=1" % (UPDATE_API, repo)
        _jlog(j, "%s %s: %s from %s" % ("Updating" if tool_installed(key) else "Installing", N, v, repo))
        _jlog(j, "$ curl -fsSL %s" % u)
        t = _get_json(curl, u, os.path.join(work, "tree"), N + "'s list of files")
        sha = str(t.get("sha") or "") if isinstance(t, dict) else ""
        if not re.match(r"^[0-9a-f]{40}$", sha):
            raise Fail(502, "GitHub didn't send %s's list of files. Try again later." % N)
        _jlog(j, "  main is at tree %s, %d files" % (sha[:12], len(t.get("tree") or [])))
        tree = {str(e.get("path")): e for e in (t.get("tree") or []) if isinstance(e, dict)}
        name = T["path"]
        if tree.get(name, {}).get("type") != "blob" or tree.get("VERSION", {}).get("type") != "blob":
            raise Fail(502, "The main branch of %s doesn't have %s and a VERSION file at its top%s, so nothing was installed."
                       % (repo, name, " (GitHub's list of its files was cut short)" if t.get("truncated") else ""))
        part = os.path.join(work, "main.zip")
        _upd_step(j, "download", "Downloading %s %s\u2026" % (N, v))
        u = "%s/%s/zip/refs/heads/main" % (UPDATE_ZIP, repo)
        _jlog(j, "$ curl -fsSL -o main.zip %s" % u)
        ok, msg = _curl_watch(j, curl, u, part, 64 << 20)
        if not ok:
            raise Fail(502, "Couldn't download %s %s: %s. %s" % (N, v, msg or "it failed", NET_CHECK))
        _jlog(j, "  %s downloaded" % _hsize(os.path.getsize(part)))
        if os.stat(part).st_uid != 0:
            raise Fail(502, "The download isn't owned by root, so it wasn't used.")
        _upd_step(j, "verify", "Checking %s %s against GitHub's checksums\u2026" % (N, v))
        top = _zip_extract_safe(part, os.path.join(work, "x"))
        got = {}
        for n in (name, "VERSION"):
            want, dst = str(tree[n].get("sha") or ""), os.path.join(top, *n.split("/"))
            if not re.match(r"^[0-9a-f]{40}$", want):
                raise Fail(502, "GitHub's list of %s's files has no checksum for %s." % (N, n))
            if not os.path.isfile(dst) or os.path.islink(dst) or not hmac.compare_digest(_git_blob_sha(dst), want):
                raise Fail(502, "%s's %s doesn't match GitHub's checksum for it, so nothing was installed. "
                                "If a new version was published just now, check again in a minute." % (N, n))
            _jlog(j, "  %s matches GitHub's checksum (%s)" % (n, want[:12]))
            got[n] = dst
        fv = open(got["VERSION"], encoding="utf-8", errors="replace").read().strip().lstrip("v")
        sv = tool_version(got[name])
        if fv != v:
            raise Fail(409, "%s on GitHub is now %s, not %s. Check again, then update." % (N, fv or "?", v))
        if sv != v:
            raise Fail(502, "%s's VERSION file on GitHub says %s, but its script says %s, so it wasn't installed." % (N, fv, sv or "nothing"))
        _jlog(j, "  the VERSION file and the script both say %s" % v)
        _upd_step(j, "install", "Installing %s %s to %s\u2026" % (N, v, T["bin"]))
        _jlog(j, "$ install -o root -g root -m 0755 %s %s" % (name.split("/")[-1], T["bin"]))
        code, out = run_root(["install", "-o", "root", "-g", "root", "-m", "0755", got[name], T["bin"]], timeout=60, ok=None)
        if out.strip():
            _jlog(j, out.strip()[-2000:])
        if code == 0:
            _jlog(j, "  %s %s is installed" % (N, v))
        if code != 0:
            raise Fail(500, "Couldn't install %s: %s" % (T["cmd"], out.strip().splitlines()[-1][:300] if out.strip() else "exit code %d" % code))
        try:                                             # so the uninstaller knows this copy is Pi-Manager's (and unchanged)
            with open(T["mark"] + ".tmp", "w") as fh:
                fh.write(hashlib.sha256(open(got[name], "rb").read()).hexdigest() + "\n")
            os.chmod(T["mark"] + ".tmp", 0o600)
            os.replace(T["mark"] + ".tmp", T["mark"])
        except OSError:
            pass
        _ver_cache["t"] = 0
    finally:
        shutil_rmtree(work)


def sdimg_github_run(j):
    """Install SD Imager from the main branch of SDIMG_REPO (tool_github_run)."""
    tool_github_run(j, "sdimager", j.get("sdVersion") or j["version"])


def isoimg_github_run(j):
    """Install ISOImager from the main branch of ISOIMG_REPO (tool_github_run)."""
    tool_github_run(j, "isoimager", j.get("isoVersion") or j["version"])


def sdimg_phase(line):
    """sdimager prints '== Step' lines: turn them into a short phase."""
    t = line[3:].strip()
    return t[:120]


def sdimg_run(j):
    end = "error"
    p = None
    try:
        p = popen_root([SDIMG_BIN] + j.pop("argv"), unit=j["unit"], session=True)
        j["pid"] = p.pid
        buf, warns, t0 = [], [], time.time()
        for raw in iter(p.stdout.readline, b""):
            line = ANSI_RE.sub("", raw.decode("utf-8", "replace")).rstrip()
            if not line.strip():
                continue
            buf.append(line)
            j["log"] = "\n".join(buf[-80:])
            if line.startswith("== "):
                j["phase"] = sdimg_phase(line)
                j["steps"] = j.get("steps", 0) + 1
            elif line.startswith("WARNING:"):
                warns.append(line[8:].strip())
            elif line.startswith("ERROR:"):
                j["error"] = line[6:].strip()[:400]
            if time.time() - t0 > 6 * 3600:
                sdimg_stop(j)
                raise Fail(504, "SD Imager ran for more than 6 hours and was stopped.")
        p.wait()
        j["warnings"] = warns[-5:]
        if p.returncode == 0:
            end = "done"
            j["error"] = None
            log("admin: sdimager", j["op"], "finished:", j["src"])
        elif j["cancel"] or p.returncode in (130, 143):
            end = "cancelled"
            j["error"] = "Stopped. SD Imager cleaned up after itself."
        else:
            if not j.get("error"):
                bad = [l for l in buf if re.search(r"(?i)error|fail|cannot|refus", l)]
                j["error"] = "SD Imager stopped: %s" % ((bad[-1] if bad else (buf[-1] if buf else "exit code %d" % p.returncode)).strip()[:300])
    except Fail as e:
        j["error"] = e.msg
    except OSError as e:
        j["error"] = "SD Imager failed to start: %s" % os_msg(e)
    finally:
        if j.get("dev"):
            _release(j["dev"])
        if j.get("dev2"):
            _release(j["dev2"])
        j["ended"] = time.time()
        j["state"] = end


def sdimg_stop(j):
    """Stop a running sdimager the way Ctrl-C would: it cleans up (loop devices, read-only flag, half-made image)."""
    j["cancel"] = True
    if _systemd() and os.geteuid() == 0:
        run_root(["systemctl", "kill", "--signal=SIGTERM", j["unit"] + ".service"], timeout=20, ok=None)
    elif j.get("pid"):
        try:
            os.killpg(j["pid"], signal.SIGTERM)
        except OSError:
            pass


def _sdimg_file(rel, exts, what):
    """An existing image file the page chose -> absolute path (no symbolic links on the way)."""
    parts = clean_rel(rel)
    if not parts:
        raise Fail(400, "Choose %s." % what)
    if not parts[-1].lower().endswith(exts):
        raise Fail(400, "Choose a %s file." % " / ".join(exts))
    with Entry(parts) as en:
        st = en.lstat()
        if st is None:
            raise Fail(404, "%s doesn't exist." % parts[-1])
        if stat.S_ISLNK(st.st_mode):
            raise Fail(400, "That is a symbolic link, which this file manager will not follow.")
        if not stat.S_ISREG(st.st_mode):
            raise Fail(400, "That isn't a regular file.")
    return os.path.join(ROOT, *parts), parts


def _sdimg_disk(d, write):
    """The drive for a job: never protected (the boot drive and drives the system uses), to read or to write."""
    name = str(d.get("dev") or "")
    if not DISK_RE.match(name):
        raise Fail(400, "Choose a drive.")
    disk = find_disk(name)
    if not disk:
        raise Fail(404, "That drive isn't connected any more.", refresh=True)
    if disk["protect"]:
        raise Fail(403, "%s can't be used here: %s." % (name, disk["protect"]), noAdmin=True)
    if not hmac.compare_digest(str(d.get("fp") or ""), disk["fp"]):
        raise Fail(409, "This drive changed since the page loaded (it may have been swapped). Check it and try again.", refresh=True)
    if write:
        if disk["ro"]:
            raise Fail(403, "%s is read-only (check the lock switch on an SD card)." % name, noAdmin=True)
        if d.get("confirm") != name:
            raise Fail(400, "Type the drive name (%s) to confirm." % name)
    return disk


def _sdimg_extra(d):
    try:
        mib = int(d.get("extra", 1024))
    except (TypeError, ValueError):
        raise Fail(400, "Free space to leave should be a whole number of MiB.")
    if not 64 <= mib <= 65536:
        raise Fail(400, "Free space to leave should be between 64 MiB and 64 GiB.")
    return "%dM" % mib

# ----------------------------------------------------------------------------- ISOImager (isoimager, since 2.26.0)
#  isoimager is the owner's own bash tool for ISO files, from its own repo (ISOIMG_REPO), installed like SD Imager.
#  The page runs four of its commands: write (an ISO to a USB stick; always with --yes, since the page asks first and
#  makes you type the drive name), verify (a checksum, a checksum file, a signature, a key, a stick), create (an ISO
#  from files and folders) and backup (a CD or DVD to an ISO). Its messages go to stderr ("== Step", "WARNING:",
#  "ERROR:"), and it only shows progress when that is a terminal, so it runs on a pseudo-terminal here. Exit codes:
#  0 good, 3 error or failed check, 130 / 143 / 129 stopped. It is stopped like sdimager: SIGTERM to every process of its unit (or its
#  process group), never SIGKILL, so it cleans up (mounts, loop devices, a half-made ISO).
ISOIMG_OPS = ("write", "verify", "create", "backup")
ISO_HEX_RE = re.compile(r"^(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{56}|[0-9a-fA-F]{64}|[0-9a-fA-F]{96}|[0-9a-fA-F]{128})\Z")
ISO_FPR_RE = re.compile(r"^[0-9A-Fa-f]{16,40}\Z")
ISO_DD_RE = re.compile(r"^(\d+) bytes\b.*copied, ([0-9.,]+) s, ([0-9.,]+ ?[kKMGT]?i?B/s)")
ISO_PCT_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?) ?%")
ROM_RE = re.compile(r"^sr[0-9]{1,2}\Z")
# progress that isn't a "\r" line: dd's closing totals, and ddrescue's status block (it moves the cursor up and
# rewrites whole lines)
ISO_NOISE_RE = re.compile(r"^\s*(?:\d+\+\d+ records (?:in|out)$|ipos:|opos:|non-tried:|non-trimmed:|non-scraped:|rescued:|"
                          r"pct rescued:|time since last|bad-sector:|Press Ctrl-C|Copying non-tried|Trimming failed|Scraping failed|"
                          r"Retrying bad|Current status|Initial status)")
ISO_RESCUED_RE = re.compile(r"pct rescued:\s*([0-9.]+)%")


def optical_drives():
    """CD / DVD drives (type rom): ISOImager's Back up tab. size is 0 when there's no disc in it."""
    out = []
    try:
        devs = _lsblk()
    except Fail:
        return out
    for d in devs:
        n = d.get("kname") or d.get("name") or ""
        if d.get("type") != "rom" or not ROM_RE.match(n):
            continue
        model = " ".join(x for x in ((d.get("vendor") or "").strip(), (d.get("model") or "").strip()) if x) or "CD/DVD drive"
        out.append({"name": n, "path": d.get("path") or "/dev/" + n, "model": model, "size": int(d.get("size") or 0),
                    "label": d.get("label") or "", "fstype": d.get("fstype") or "", "tran": d.get("tran") or ""})
    out.sort(key=lambda x: x["name"])
    return out


def popen_root_pty(argv, unit=None, extra_env=None):
    """popen_root on a pseudo-terminal (stdout and stderr), so the tool shows its progress. -> (Popen, master fd).
    Under systemd, systemd-run --pipe hands the terminal to the unit as its stdout and stderr."""
    # HOME: isoimager reads it (set -u) to find a keyring for signature checks; a unit has none of its own
    env = {"PATH": TOOL_PATH, "LANG": "C", "LC_ALL": "C", "TERM": "dumb", "COLUMNS": "200", "LINES": "50", "HOME": "/root"}
    env.update(extra_env or {})
    cmd = list(argv)
    if _systemd() and os.geteuid() == 0:
        cmd = [tool("systemd-run"), "--quiet", "--wait", "--pipe", "--collect", "-p", "Description=Pi-Manager disk task",
               "--working-directory=/"] + (["--unit=" + unit] if unit else []) + \
            ["--setenv=%s=%s" % kv for kv in sorted(env.items())] + ["--"] + cmd
    mfd, sfd = os.openpty()
    try:
        import termios
        at = termios.tcgetattr(sfd)
        at[1] &= ~termios.ONLCR                        # plain \n, as the tool writes it
        at[3] &= ~termios.ECHO
        termios.tcsetattr(sfd, termios.TCSANOW, at)
    except Exception:  # noqa
        pass
    try:
        p = subprocess.Popen(cmd, cwd="/", env=env, stdin=subprocess.DEVNULL, stdout=sfd, stderr=sfd,
                             preexec_fn=_die_with_parent, start_new_session=True)
    except BaseException:
        os.close(mfd)
        raise
    finally:
        os.close(sfd)
    return p, mfd


def _pty_chunks(mfd):
    """Pieces of the tool's output from the pseudo-terminal, split at \\n and \\r: (text, ended_with_cr)."""
    buf = b""
    while True:
        try:
            data = os.read(mfd, 65536)
        except OSError as e:
            if e.errno == errno.EINTR:
                continue
            data = b""                                   # EIO: every writer has closed the terminal
        if not data:
            break
        buf += data
        while True:
            m = re.search(rb"[\r\n]", buf)
            if not m:
                break
            piece, sep, buf = buf[:m.start()], buf[m.start():m.end()], buf[m.end():]
            yield piece.decode("utf-8", "replace"), sep == b"\r"
        if len(buf) > 65536:
            yield buf.decode("utf-8", "replace"), False
            buf = b""
    if buf:
        yield buf.decode("utf-8", "replace"), False


def isoimg_step_total(j, phase):
    """How many bytes the step that just started reads, when Pi-Manager knows it, so dd's byte count becomes a
    percentage: the ISO (writing it byte for byte, reading the stick back, hashing it) or the disc (backup)."""
    p = phase.lower()
    if j["op"] == "backup":
        return j.get("discSize") if p.startswith("copying ") or p.startswith("reading the disc") else None
    if (p.startswith("writing ") or p == "reading the stick back and comparing" or p.startswith("checking the iso against")
            or p.startswith("sha-256 of the iso") or p.startswith("comparing the iso with")):
        return j.get("isoSize")
    return None


def isoimg_run(j):
    end = "error"
    p = mfd = None
    try:
        p, mfd = popen_root_pty([ISOIMG_BIN] + j.pop("argv"), unit=j["unit"], extra_env=j.pop("env", None))
        j["pid"] = p.pid
        buf, warns, t0, total = [], [], time.time(), None
        for raw, cr in _pty_chunks(mfd):
            line = ANSI_RE.sub("", raw).rstrip()
            if not line.strip():
                continue
            m = ISO_DD_RE.match(line.strip())
            if m or cr or ISO_NOISE_RE.match(line):      # a progress line: kept as the job's progress, not in the log
                rm = ISO_RESCUED_RE.search(line)
                if rm:
                    j["pct"] = min(99, int(float(rm.group(1))))
                elif m:
                    j["written"] = int(m.group(1))
                    j["speedText"] = m.group(3).replace(" ", "")
                    if total:
                        j["pct"] = min(99, int(100 * j["written"] / total))
                elif cr:
                    pm = ISO_PCT_RE.search(line)
                    if pm:
                        j["pct"] = min(99, int(float(pm.group(1))))
                if time.time() - t0 > 6 * 3600:
                    sdimg_stop(j)
                continue
            buf.append(line)
            j["log"] = "\n".join(buf[-120:])
            s = line.strip()
            if line.startswith("== "):
                j["phase"] = sdimg_phase(line)
                j["steps"] = j.get("steps", 0) + 1
                j["pct"], j["written"], j["speedText"] = None, 0, None
                total = isoimg_step_total(j, j["phase"])
            elif line.startswith("WARNING:"):
                warns.append(line[8:].strip())
            elif line.startswith("ERROR:"):
                j["error"] = line[6:].strip()[:400].replace(" If you are really sure, add --force.",
                                                             " Pi-Manager only writes USB sticks and drives up to 2 TB.").replace(
                    " (add --overwrite to replace it)", ". Tick Replace an ISO with the same name to replace it.")
            elif re.match(r"^[0-9a-f]{64}  \S", s) and not j.get("sha256"):
                j["sha256"] = s[:64]                       # verify with nothing to compare prints the ISO's SHA-256
            elif re.match(r"^SHA-256 [0-9a-f]{64}\b", s):
                j["sha256"] = s[8:72]                      # create and backup: the new ISO's SHA-256
            elif "boots:" in s and j["op"] == "create":
                j["boots"] = s.split("boots:", 1)[1].strip()[:200]
            if time.time() - t0 > 6 * 3600:
                sdimg_stop(j)
                raise Fail(504, "ISOImager ran for more than 6 hours and was stopped.")
        p.wait()
        j["warnings"] = warns[-5:]
        if p.returncode == 0:
            end = "done"
            j["error"] = None
            log("admin: isoimager", j["op"], "finished:", j["src"])
        elif j["cancel"] or p.returncode in (129, 130, 143):
            end = "cancelled"
            j["error"] = "Stopped. ISOImager cleaned up after itself."
        else:
            if not j.get("error"):
                # its own closing lines say only that it failed: the line before them says why (a check that
                # didn't pass, a bad signature, a key it doesn't have, a stick that doesn't hold the ISO)
                skip = re.compile(r"(?i)failed \(exit code \d+\)|warning\(s\) during this run|did not pass the checks|"
                                  r"unfinished image|^download the publisher|^(expected|iso):")
                why = [re.sub(r"^(WARNING|ERROR):\s*", "", l.strip()) for l in buf if not skip.search(l.strip()) and re.search(
                    r"(?i)\bnot\b|\bbad\b|error|fail|cannot|can't|could not|refus|revoked|differ|damaged", l)]
                if j["op"] == "backup" and warns and not why:   # --rescue: parts of the disc stayed unreadable
                    j["error"] = warns[-1][:400]
                else:
                    j["error"] = ((why[-1] if why else (buf[-1].strip() if buf else "exit code %d" % p.returncode))[:300]).rstrip(".") + "."
                    j["error"] = j["error"][0].upper() + j["error"][1:]
                    if "is not in the keys used" in j["error"]:
                        j["error"] += " Add the publisher's public key (from their website) and verify again."
    except Fail as e:
        j["error"] = e.msg
    except OSError as e:
        j["error"] = "ISOImager failed to start: %s" % os_msg(e)
    finally:
        if mfd is not None:
            try:
                os.close(mfd)
            except OSError:
                pass
        if p is not None and p.poll() is None:
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
        for k in ("dev", "dev2"):
            if j.get(k):
                _release(j[k])
        j["pct"] = 100 if end == "done" else j.get("pct")
        j["ended"] = time.time()
        j["state"] = end


def _iso_file(rel, what, exts=None):
    """An existing file the page chose (an ISO, a checksum file, a signature, a key) -> (absolute path, parts)."""
    parts = clean_rel(rel)
    if not parts:
        raise Fail(400, "Choose %s." % what)
    if exts and not parts[-1].lower().endswith(exts):
        raise Fail(400, "Choose a %s file for %s." % (" / ".join(exts), what))
    with Entry(parts) as en:
        st = en.lstat()
        if st is None:
            raise Fail(404, "%s doesn't exist." % parts[-1])
        if stat.S_ISLNK(st.st_mode):
            raise Fail(400, "%s is a symbolic link, which this file manager will not follow." % parts[-1])
        if not stat.S_ISREG(st.st_mode):
            raise Fail(400, "%s isn't a regular file." % parts[-1])
    return os.path.join(ROOT, *parts), parts


def _iso_out(d, exts=(".iso",)):
    """Where create and backup save the ISO: an existing folder and a new name. ISOImager also writes NAME.sha256
    (and .part / .map while it works), as root: none of them may be a symbolic link."""
    folder = clean_rel(d.get("p"))
    name = clean_name(str(d.get("name") or ""))
    if not name.lower().endswith(exts):
        raise Fail(400, "The ISO's name should end in .iso.")
    guard_write(folder + [name])
    fd = open_dir(folder)
    try:
        for n in (name, name + ".sha256", name + ".part", name + ".map"):
            try:
                st = os.stat(n, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(st.st_mode):
                raise Fail(400, "%s is a symbolic link, which this file manager will not follow." % n)
            if n == name and not stat.S_ISREG(st.st_mode):
                raise Fail(400, "%s exists and isn't a file." % n)
    finally:
        os.close(fd)
    return os.path.join(ROOT, *(folder + [name])), folder + [name]


# What goes in a new ISO (since 2.27.0): the files and folders ticked in the Create tab's picker. The page sends a
# list of paths; nothing in it is trusted. Each one is checked here like the Files page checks a path (inside the
# managed folder, no "..", never through or at a symbolic link, never /proc, /sys or /dev), and must be a file or
# a folder this server can open. A path inside a folder that's also picked is dropped (the folder takes it all).
ISO_PICK_MAX = 1000                # paths in one pick
ISO_PICK_WALK = 200000             # files and folders counted for the size before it stops counting
ISO_PICK_SECONDS = 8


ISOIMG_MULTI_MIN = "1.1.0"         # the first ISOImager whose create takes several inputs (and --keep-folder)


_isoimg_multi_seen = {}


def isoimg_multi():
    """Does the installed ISOImager's create take several files and folders? It says its version itself (asked once
    for each copy of it on disk: the picker asks on every tick)."""
    if not ISOIMG_MULTI_MIN or not os.access(ISOIMG_BIN, os.X_OK):
        return False
    try:
        st = os.stat(ISOIMG_BIN)
    except OSError:
        return False
    key = (ISOIMG_BIN, st.st_ino, st.st_size, st.st_mtime_ns)
    if key not in _isoimg_multi_seen:
        _isoimg_multi_seen.clear()
        _isoimg_multi_seen[key] = _isoimg_multi_ask()
    return _isoimg_multi_seen[key]


def _isoimg_multi_ask():
    try:
        r = subprocess.run([ISOIMG_BIN, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           timeout=10, env={"PATH": TOOL_PATH, "LANG": "C", "LC_ALL": "C", "HOME": "/root"})
        m = re.search(r"(\d+\.\d+\.\d+)", r.stdout.decode("utf-8", "replace"))
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(m and _vtuple(m.group(1)) >= _vtuple(ISOIMG_MULTI_MIN))


def iso_create_inputs(pk, whole=False):
    """The ticked items -> (ISOImager create's options, its inputs). ISOImager 1.1.0 and later put each input at the
    ISO's top under its own name (FOLDER/. puts what's inside the folder there instead); the page always passes
    --keep-folder to them, so a folder means the folder itself. One folder: what's inside it goes at the top (an
    unpacked installer still boots), or with whole, the folder itself. Older ISOImagers take one folder only, and
    always put what's inside it at the top."""
    multi = isoimg_multi()
    if pk["folder"] and not whole:
        path = os.path.join(ROOT, *pk["items"][0])
        return (["--keep-folder"], [path + "/."]) if multi else ([], [path])
    if not multi:
        raise Fail(501, "Your ISOImager takes one folder at a time and puts what's inside it in the ISO. Update ISOImager "
                        "(Dashboard \u2192 Versions) to put several files and folders, or a folder as itself, in one ISO.", noAdmin=True)
    if pk["clash"]:
        raise Fail(400, "Two ticked items are both called %s, and everything goes at the top of the ISO under its own "
                        "name. Untick one of them." % pk["clash"])
    return ["--keep-folder"], [os.path.join(ROOT, *x) for x in pk["items"]]


def iso_pick(items, out_parts=None, count=True):
    """-> {"items": [parts...], "base": parts, "folder": True if it's one folder (its contents go at the ISO's top),
    "files", "dirs", "bytes", "capped", "unreadable"}. out_parts: where the ISO will be saved, which mustn't be
    in the pick."""
    if not isinstance(items, list) or not items:
        raise Fail(400, "Tick the files and folders to put in the ISO.")
    if len(items) > ISO_PICK_MAX:
        raise Fail(400, "That's more than %d ticked items. Tick their folder instead." % ISO_PICK_MAX)
    picked = []
    for it in items:
        parts = clean_rel(it if isinstance(it, str) else "")
        if not parts:
            raise Fail(400, "The top folder itself can't go in an ISO. Tick what's in it.")
        if parts not in picked:
            picked.append(parts)
    picked.sort(key=len)
    kept = []
    for parts in picked:
        if not any(parts[:len(k)] == k for k in kept):
            kept.append(parts)
    kinds = {}
    for parts in kept:
        with Entry(parts) as en:
            st = en.lstat()
            if st is None:
                raise Fail(404, "/%s isn't there any more." % rel_str(parts), refresh=True)
            if stat.S_ISLNK(st.st_mode):
                raise Fail(400, "/%s is a symbolic link, which this file manager will not follow." % rel_str(parts))
            if stat.S_ISDIR(st.st_mode):
                os.close(open_dir(parts))                # through no link, not /proc etc., and it can be opened
                kinds[tuple(parts)] = "dir"
            elif stat.S_ISREG(st.st_mode):
                try:
                    os.close(os.open(en.name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=en.dfd))
                except OSError as e:
                    raise Fail(403, "/%s can't be read (%s)." % (rel_str(parts), os_msg(e)))
                kinds[tuple(parts)] = "file"
            else:
                raise Fail(400, "/%s isn't a file or a folder." % rel_str(parts))
    if out_parts:
        for parts in kept:
            if out_parts[:len(parts)] == parts:
                raise Fail(400, "The ISO can't be saved inside what goes in it (/%s). Save it somewhere else." % rel_str(parts))
    one = len(kept) == 1 and kinds[tuple(kept[0])] == "dir"
    if one:
        base = kept[0]
    else:
        base = kept[0][:-1]
        for parts in kept[1:]:
            n = 0
            while n < len(base) and n < len(parts) - 1 and base[n] == parts[n]:
                n += 1
            base = base[:n]
    seen, clash = {}, None               # each goes at the ISO's top under its own name (Windows sees A and a as one)
    for parts in kept:
        k = parts[-1].lower()
        if k in seen and not clash:
            clash = parts[-1]
        seen[k] = 1
    out = {"items": kept, "base": base, "folder": one, "files": 0, "dirs": 0, "bytes": 0, "capped": False, "unreadable": 0,
           "clash": clash}
    if not count:
        return out
    t0, seen = time.time(), 0
    for parts in kept:
        if kinds[tuple(parts)] == "file":
            with Entry(parts) as en:
                st = en.lstat()
            out["files"] += 1
            out["bytes"] += st.st_size if st else 0
            continue
        out["dirs"] += 1
        fd = open_dir(parts)
        try:
            for _root, dirs, files, rfd in os.fwalk(".", dir_fd=fd, follow_symlinks=False,
                                                     onerror=lambda e: out.__setitem__("unreadable", out["unreadable"] + 1)):
                out["dirs"] += len(dirs)
                for f in files:
                    try:
                        st = os.stat(f, dir_fd=rfd, follow_symlinks=False)
                    except OSError:
                        out["unreadable"] += 1
                        continue
                    out["files"] += 1
                    if stat.S_ISREG(st.st_mode):
                        out["bytes"] += st.st_size
                seen += len(dirs) + len(files)
                if seen > ISO_PICK_WALK or time.time() - t0 > ISO_PICK_SECONDS:
                    out["capped"] = True
                    break
        finally:
            os.close(fd)
        if out["capped"]:
            break
    return out


def _iso_owner_env(parts):
    """The new ISO and its .sha256 get the owner and group of the folder they're saved in, like everything else made
    in admin mode (isoimager gives its files to SUDO_UID:SUDO_GID)."""
    fd = open_dir(parts[:-1])
    try:
        st = os.fstat(fd)
    finally:
        os.close(fd)
    return {"SUDO_UID": str(st.st_uid), "SUDO_GID": str(st.st_gid)}


def _iso_check_arg(d, key, what):
    """A published checksum (hex) or a checksum file -> the argument for ISOImager, or None."""
    v = str(d.get(key) or "").strip()
    if not v:
        return None
    if ISO_HEX_RE.match(v):
        return v.lower()
    if re.match(r"^[0-9a-fA-F\s]+\Z", v) and "/" not in v:
        raise Fail(400, "That checksum isn't the right length. A SHA-256 is 64 hex digits.")
    return _iso_file(v, what)[0]


def _iso_rom(d):
    name = str(d.get("dev") or "")
    if not ROM_RE.match(name):
        raise Fail(400, "Choose a CD/DVD drive.")
    drv = next((x for x in optical_drives() if x["name"] == name), None)
    if not drv:
        raise Fail(404, "That drive isn't connected any more.", refresh=True)
    if not drv["size"]:
        raise Fail(400, "There's no disc in %s (or the drive can't read it yet). Put one in, wait a few seconds and try again." % name, noAdmin=True)
    return drv


# ----------------------------------------------------------------------------- network (Network tab)
# What the Pi listens on, who is connected right now, the firewall (ufw), and the usual ways a Pi ends up
# reachable from outside your network. The programs behind other users' sockets can only be seen as root, and
# the admin helper runs in an empty network of its own (PrivateNetwork), so it reads everything with
# NET_DUMP_PY run as root outside its sandbox (run_root). Without the helper this service reads what it can
# itself: every socket, but only its own user's programs, and not the firewall.
# Fixes are planned by net_plan(). The page shows each fix's exact commands; running one sends its id and a
# hash of those commands, and the admin helper plans again and refuses if anything changed since.

NET_DUMP_PY = r'''
import json, os, re, subprocess
def socks():
    out = []
    for p in ("tcp", "tcp6", "udp", "udp6"):
        try:
            with open("/proc/net/" + p) as fh:
                lines = fh.read().splitlines()[1:]
        except OSError:
            continue
        for ln in lines:
            f = ln.split()
            if len(f) < 10:
                continue
            l, r = f[1].split(":"), f[2].split(":")
            out.append([p, f[3], l[0], int(l[1], 16), r[0], int(r[1], 16), int(f[9]), int(f[7])])
    return out
def owners(want):
    o = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        d = "/proc/" + pid
        try:
            fds = os.listdir(d + "/fd")
        except OSError:
            continue
        hit = []
        for fd in fds:
            try:
                t = os.readlink(d + "/fd/" + fd)
            except OSError:
                continue
            if t.startswith("socket:["):
                ino = int(t[8:-1])
                if ino in want and ino not in o:
                    hit.append(ino)
        if not hit:
            continue
        try:
            with open(d + "/comm") as fh:
                comm = fh.read().strip()
        except OSError:
            comm = "?"
        unit = ""
        try:
            with open(d + "/cgroup") as fh:
                for ln in fh:
                    m = re.search(r"/([^/]+\.service)(?:/.*)?\s*$", ln)
                    if m:
                        unit = m.group(1)
        except OSError:
            pass
        try:
            uid = os.stat(d).st_uid
        except OSError:
            uid = -1
        for ino in hit:
            o[ino] = [int(pid), comm, unit, uid]
    return o
def ifaces():
    try:
        r = subprocess.run(["ip", "-j", "-s", "addr"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
        return json.loads(r.stdout or b"[]")
    except Exception:
        return None
def devstats():
    s = {}
    try:
        with open("/proc/net/dev") as fh:
            for ln in fh.read().splitlines()[2:]:
                n, v = ln.split(":", 1)
                v = v.split()
                s[n.strip()] = [int(v[0]), int(v[8])]
    except (OSError, ValueError, IndexError):
        pass
    return s
def wifi():
    w = {}
    try:
        with open("/proc/net/wireless") as fh:
            for ln in fh.read().splitlines()[2:]:
                f = ln.split()
                w[f[0].rstrip(":")] = float(f[3].rstrip("."))
    except (OSError, IndexError, ValueError):
        pass
    return w
def ssid(name):
    for c in (["iwgetid", "-r", name], ["iw", "dev", name, "link"]):
        try:
            r = subprocess.run(c, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
        except Exception:
            continue
        t = r.stdout.decode("utf-8", "replace")
        if c[0] == "iw":
            m = re.search(r"SSID: (.*)", t)
            t = m.group(1) if m else ""
        if t.strip():
            return t.strip()[:64]
    return ""
def gateways():
    gw = {}
    try:
        with open("/proc/net/route") as fh:
            for ln in fh.read().splitlines()[1:]:
                f = ln.split()
                if f[1] == "00000000" and int(f[3], 16) & 2:
                    gw.setdefault(f[0], f[2])
    except (OSError, ValueError, IndexError):
        pass
    return gw
def dump():
    s = socks()
    want = {x[6] for x in s if x[6]}
    return {"sockets": s, "owners": owners(want), "ifaces": ifaces(), "dev": devstats(),
            "wifi": {k: [v, ssid(k)] for k, v in wifi().items()}, "gw": gateways(), "root": os.geteuid() == 0}
'''
_net_ns = {}
exec(compile(NET_DUMP_PY, "<net-dump>", "exec"), _net_ns)
_net_cache = {"t": 0, "v": None}
_fw_cache = {"t": 0, "v": None}
net_job = {}             # the one firewall / router fix running (root helper)
NET_VPN_RE = re.compile(r"^(wg|tun|tap|tailscale|zt|nebula|utun)")
NET_KEEP_UNITS = re.compile(r"^(ssh|sshd|lighttpd|pi-(file)?manager.*|systemd-.*|dbus.*|NetworkManager|dhcpcd|wpa_supplicant.*|"
                            r"networking|ifup@.*|getty@.*|user@.*)\.service\Z")
NET_QUIET_UDP = {68: "DHCP (how the Pi gets its address)", 546: "DHCPv6 (how the Pi gets its IPv6 address)",
                 5353: "mDNS (finding the Pi by name, like raspberrypi.local)", 123: "time sync (NTP)", 323: "time sync (chrony)"}


def net_dump(fresh=False):
    """Sockets, their programs, interfaces. In the admin helper: as root, outside its private network."""
    now = time.time()
    if not fresh and _net_cache["v"] and now - _net_cache["t"] < (15 if ADMIN else 2.5):
        return _net_cache["v"]            # (the page asks every 5 s; programs and addresses change rarely, and each root run is logged)
    if ADMIN:
        code, out = run_root([sys.executable or "python3", "-I", "-c", NET_DUMP_PY + "\nprint(json.dumps(dump()))"], timeout=30, ok=None)
        try:
            v = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise Fail(500, "Couldn't read the network state (%s)." % (out.strip()[-200:] or "exit code %d" % code))
    else:
        v = json.loads(json.dumps(_net_ns["dump"]()))
    _net_cache.update(t=now, v=v)
    return v


def fw_state(fresh=False):
    """ufw's state (root only), plus notes about other firewalls. None where it can't be read."""
    if not ADMIN or os.geteuid() != 0:
        return None
    now = time.time()
    if not fresh and _fw_cache["v"] and now - _fw_cache["t"] < 20:
        return _fw_cache["v"]
    ufw = tool("ufw")
    st = {"ufw": bool(ufw), "active": False, "incoming": "", "outgoing": "", "rows": [], "added": [], "ipv6": True,
          "other": [], "docker": bool(tool("dockerd") or os.path.exists("/run/docker.sock")), "error": None}
    if ufw:
        code, out = run_root([ufw, "status", "verbose"], timeout=60, ok=None)
        if code != 0:
            st["error"] = (out.strip().splitlines() or ["ufw status failed"])[-1][:300]
        st["active"] = bool(re.search(r"^Status: active", out, re.M))
        m = re.search(r"^Default: (\w+) \(incoming\), (\w+) \(outgoing\)", out, re.M)
        if m:
            st["incoming"], st["outgoing"] = m.group(1), m.group(2)
        rows, on = [], False
        for ln in out.splitlines():
            if re.match(r"^-{2,}\s", ln):
                on = True
            elif on and ln.strip():
                rows.append(re.sub(r"\s{2,}", "  ", ln.strip())[:200])
        st["rows"] = rows[:200]
        code, out = run_root([ufw, "show", "added"], timeout=60, ok=None)
        st["added"] = [l.strip() for l in out.splitlines() if l.strip().startswith("ufw ")][:300]
        dflt = _sys("/etc/default/ufw")
        st["ipv6"] = not re.search(r"^IPV6=no\b", dflt, re.M | re.I)
        if not m:                                # switched off: ufw doesn't print the defaults, so read what it will use
            pol = {"ACCEPT": "allow", "DROP": "deny", "REJECT": "reject"}
            for k, key in (("incoming", "INPUT"), ("outgoing", "OUTPUT")):
                mm = re.search(r'^DEFAULT_%s_POLICY="?(\w+)"?' % key, dflt, re.M)
                st[k] = pol.get(mm.group(1).upper(), "") if mm else ""
    nft = tool("nft")
    if nft:
        code, out = run_root([nft, "list", "ruleset"], timeout=30, ok=None)
        if code == 0:
            for m in re.finditer(r"^table (inet|ip|ip6) (\S+) \{(.*?)^\}", out, re.M | re.S):
                body = m.group(3)
                if "ufw" in body or "DOCKER" in body or m.group(2) in ("filter", "nat", "mangle", "raw", "security"):
                    continue                     # ufw's and Docker's own rules (iptables tables), not someone else's firewall
                if re.search(r"hook input", body) and (re.search(r"policy drop", body) or re.search(r"\b(drop|reject)\b", body)):
                    st["other"].append("nftables table %s %s" % (m.group(1), m.group(2)))
    _fw_cache.update(t=now, v=st)
    return st


def _net_hex(h):
    if len(h) == 8:
        return socket.inet_ntop(socket.AF_INET, struct.pack("<I", int(h, 16)))
    b = b"".join(struct.pack("<I", int(h[i:i + 8], 16)) for i in range(0, 32, 8))
    a = socket.inet_ntop(socket.AF_INET6, b)
    return a[7:] if a.startswith("::ffff:") and "." in a else a


def net_where(a):
    """'any' (every address), 'local' (this Pi), 'lan' (private / link-local / VPN-style), or 'internet'."""
    import ipaddress
    try:
        ip = ipaddress.ip_address(a.split("%")[0])
    except ValueError:
        return "internet"
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_unspecified:
        return "any"
    if ip.is_loopback:
        return "local"
    if ip.is_link_local or ip.is_private or (ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10")):
        return "lan"
    if ip.version == 6 and ip in ipaddress.ip_network("2001:db8::/32"):
        return "lan"
    return "internet"


def _net_ifaces(dump):
    """-> (interfaces for the page, LAN networks to trust, VPN interface names, public addresses)."""
    import ipaddress
    out, lans, vpns, public = [], [], [], []
    dev = dump.get("dev") or {}
    wifi = dump.get("wifi") or {}
    gw = dump.get("gw") or {}
    src = dump.get("ifaces")
    if src is None:                               # no `ip`: names and traffic only
        src = [{"ifname": n, "addr_info": [], "operstate": "UNKNOWN"} for n in sorted(dev)]
    for i in src:
        name = str(i.get("ifname") or "")
        if not name:
            continue
        lt = i.get("link_type") or ""
        if name == "lo" or lt == "loopback":
            continue
        kind = ("wifi" if name in wifi or name.startswith("wl") else "vpn" if NET_VPN_RE.match(name) else
                "container" if re.match(r"^(docker|br-|veth|virbr|lxc|cni|flannel)", name) else
                "ethernet" if lt == "ether" or name.startswith(("eth", "en", "usb")) else "other")
        addrs = []
        for a in i.get("addr_info") or []:
            loc, pl, fam = a.get("local"), a.get("prefixlen"), a.get("family")
            if not loc or fam not in ("inet", "inet6"):
                continue
            w = net_where(loc)
            try:
                ip = ipaddress.ip_address(loc)
                net = ipaddress.ip_network("%s/%s" % (loc, pl if pl is not None else (32 if ip.version == 4 else 128)), strict=False)
            except ValueError:
                continue
            tag = w
            if ip.version == 6 and ip.is_link_local:
                tag = "link"
            elif ip.version == 6 and ip.is_global:
                tag = "public6"
            elif ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
                tag = "cgnat"
            addrs.append({"a": loc, "p": pl, "v": ip.version, "tag": tag, "temp": bool(a.get("temporary"))})
            if kind == "vpn":
                continue                          # VPNs are trusted by interface, below
            if tag == "internet" and ip.version == 4:
                public.append(loc)
            elif tag == "public6":
                public.append(loc)
                if kind != "container" and net.prefixlen >= 48:
                    lans.append(str(ipaddress.ip_network("%s/64" % loc, strict=False)) if net.prefixlen < 64 else str(net))
            elif ip.version == 4 and tag in ("lan",) and net.prefixlen >= 8:
                lans.append(str(net))
            elif ip.version == 6 and tag == "lan" and not ip.is_link_local:
                lans.append(str(net))
        if kind == "vpn" and addrs:
            vpns.append(name)
        st = i.get("stats64") or {}
        rx = (st.get("rx") or {}).get("bytes")
        tx = (st.get("tx") or {}).get("bytes")
        if name in dev:
            rx, tx = dev[name]                    # read just now (the rest may be a few seconds old)
        g = gw.get(name)
        out.append({"name": name, "kind": kind, "up": (i.get("operstate") or "").upper() in ("UP", "UNKNOWN") and "UP" in (i.get("flags") or ["UP"]),
                    "mac": i.get("address") if lt == "ether" else "", "addrs": addrs, "rx": rx, "tx": tx,
                    "signal": wifi.get(name, [None])[0], "ssid": wifi.get(name, [None, ""])[1],
                    "gw": _net_hex(g) if g else ""})
    lans.append("fe80::/10")
    seen, uniq = set(), []
    for n in lans:
        if n not in seen:
            seen.add(n)
            uniq.append(n)
    return out, uniq, vpns, public


def _ufw_rule_ports(tok):
    """ufw allow/limit rule tokens -> set of (port, proto or None), or None when it covers every port."""
    spec = None
    i = 2
    while i < len(tok):
        if tok[i] in ("in", "out"):
            i += 1
            continue
        if tok[i] in ("on", "comment", "proto", "from", "to", "port", "app"):
            break
        spec = tok[i]
        break
    if "port" in tok:
        spec = tok[tok.index("port") + 1] if tok.index("port") + 1 < len(tok) else spec
        if "proto" in tok and tok.index("proto") + 1 < len(tok):
            spec = spec + "/" + tok[tok.index("proto") + 1]
    if spec is None:
        return None
    apps = {"openssh": "22/tcp", "www": "80/tcp", "www full": "80,443/tcp", "www secure": "443/tcp", "lighttpd": "80/tcp"}
    spec = apps.get(spec.lower(), spec)
    m = re.match(r"^([\d,:]+)(?:/(tcp|udp))?\Z", spec)
    if not m:
        return {("?" + spec, None)}
    ports = set()
    for part in m.group(1).split(","):
        if ":" in part:
            a, b = part.split(":", 1)
            if a.isdigit() and b.isdigit() and int(b) - int(a) < 70000:
                ports.add((int(a), int(b), m.group(2)))
        elif part.isdigit():
            ports.add((int(part), int(part), m.group(2)))
    return ports


def net_plan(dump, fw, client_ip):
    """Everything the page shows, including the fixes with their exact commands."""
    import ipaddress, shlex
    ifaces, lans, vpns, public = _net_ifaces(dump)
    owners = dump.get("owners") or {}
    socks = dump.get("sockets") or []

    def own(ino):
        o = owners.get(str(ino))
        if not o:
            return None
        try:
            user = pwd.getpwuid(o[3]).pw_name
        except (KeyError, TypeError, OverflowError):
            user = str(o[3])
        return {"pid": o[0], "name": o[1], "unit": o[2], "user": user}

    # The firewall fix trusts every private range, not just the networks the Pi is on, so other VLANs and VPNs
    # (WireGuard, Tailscale and the like) keep working; only addresses from the internet are kept out.
    priv = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7", "fe80::/10"]
    pn = [ipaddress.ip_network(n) for n in priv]
    extra = []
    for n in lans:
        try:
            x = ipaddress.ip_network(n)
        except ValueError:
            continue
        if not any(x.version == q.version and x.subnet_of(q) for q in pn):
            extra.append(n)                             # e.g. the Pi's own public IPv6 /64, shared by your devices
    fw_lans = [n for n in priv + extra if ":" not in n or (fw or {}).get("ipv6", True)]
    lan_nets = []
    for n in lans + fw_lans:
        try:
            lan_nets.append(ipaddress.ip_network(n))
        except ValueError:
            pass

    def in_lan(a):
        try:
            ip = ipaddress.ip_address(a.split("%")[0])
        except ValueError:
            return False
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip.version == n.version and ip in n for n in lan_nets)

    # -- the firewall, as far as ufw goes. With IPV6=no in /etc/default/ufw it refuses IPv6 rules, so they're left out.
    fwv = None
    anywhere = []                                       # ufw rules that let anyone in
    if fw is not None:
        allowed_from = set()
        for line in fw.get("added") or []:
            try:
                tok = shlex.split(line)
            except ValueError:
                continue
            if len(tok) < 3 or tok[0] != "ufw" or tok[1] not in ("allow", "limit") or "out" in tok:
                continue
            if "from" in tok:
                k = tok.index("from")
                if k + 1 < len(tok):
                    allowed_from.add(tok[k + 1])
                continue
            if "on" in tok:
                continue                                # an interface rule (a VPN, say), not "anyone"
            anywhere.append({"rule": line, "ports": _ufw_rule_ports(tok)})
        allowed = []
        for n in allowed_from:
            try:
                allowed.append(ipaddress.ip_network(n, strict=False))
            except ValueError:
                pass

        def covered(n):
            try:
                x = ipaddress.ip_network(n)
            except ValueError:
                return False
            return any(x.version == q.version and x.subnet_of(q) for q in allowed)
        need = [n for n in lans if ":" not in n or fw.get("ipv6", True)]     # the networks the Pi is actually on
        lan_only = bool(fw.get("active") and fw.get("incoming") in ("deny", "reject") and all(covered(n) for n in need))
        fwv = dict(fw, lanOnly=lan_only, anywhere=[a["rule"] for a in anywhere])

    def rule_opens(port, proto):
        hits = []
        for a in anywhere:
            ps = a["ports"]
            if ps is None:
                hits.append(a["rule"])
                continue
            for p in ps:
                if isinstance(p[0], str):
                    continue
                if p[0] <= port <= p[1] and (p[2] in (None, proto)):
                    hits.append(a["rule"])
                    break
        return hits

    # -- listening sockets, one row per program and port
    listen, lports = {}, set()
    for s in socks:
        proto, st, la, lp, ra, rp, ino, uid = s
        base = proto.rstrip("6")
        if base == "tcp" and st != "0A":
            continue
        if base == "udp" and (st != "07" or int(rp) != 0 or not lp):
            continue
        addr = _net_hex(la)
        o = own(ino)
        key = (base, lp, (o or {}).get("name") or "", (o or {}).get("unit") or "")
        r = listen.setdefault(key, {"proto": base, "port": lp, "addrs": [], "owner": o, "v4": False, "v6": False})
        if addr not in r["addrs"]:
            r["addrs"].append(addr)
        r["v6" if ":" in addr else "v4"] = True
        if r["owner"] is None and o:
            r["owner"] = o
        lports.add((base, lp))
    rank = {"local": 0, "lan": 1, "any": 2, "internet": 3}
    rows = []
    for r in listen.values():
        opens = max((net_where(a) for a in r["addrs"]), key=lambda w: rank[w])
        r["open"] = opens
        r["quiet"] = NET_QUIET_UDP.get(r["port"]) if r["proto"] == "udp" else None
        r["rules"] = rule_opens(r["port"], r["proto"]) if fwv else []
        r["fwMode"], r["fwIps"] = _ufw_port_mode(_ufw_port_lines(fw.get("added"), r["port"], r["proto"]),
                                                 [n for n in NET_PRIV if ":" not in n or fw.get("ipv6", True)]) if fwv else ("default", [])
        on = bool(fwv and fwv["active"])
        if opens == "local":
            r["reach"], r["risk"] = "local", "ok"
        elif on and r["fwMode"] == "local":
            r["reach"], r["risk"] = "fw-local", "ok"
        elif on and r["fwMode"] == "private":
            r["reach"], r["risk"] = "lan-fw", "ok"
        elif on and r["fwMode"] == "ips":
            r["reach"], r["risk"] = "fw-ips", "ok"
        elif fwv and fwv["lanOnly"] and not r["rules"]:
            r["reach"], r["risk"] = "lan-fw", "ok"
        elif fwv and fwv["active"] and fwv.get("incoming") in ("deny", "reject") and not r["rules"] and not fwv["lanOnly"]:
            r["reach"], r["risk"] = "fw-rules", "info"
        elif opens == "internet" or ((r["rules"] or opens == "any") and any(":" not in a for a in public)):
            r["reach"], r["risk"] = "internet", "bad"      # (a public IPv6 address alone: the router's IPv6 firewall may still stop it)
        elif r["rules"]:
            r["reach"], r["risk"] = "any", "warn"       # a firewall rule lets anyone in (with a public IPv6 address or a port forward, outsiders too)
        else:                                           # behind a home router, every address means your network:
            r["reach"], r["risk"] = "lan", "ok"         # that's what it's for (a public address is caught above)
        u = (r["owner"] or {}).get("unit") or ""
        r["fixes"] = []
        if fw is not None and r["open"] != "local" and u and not NET_KEEP_UNITS.match(u) and re.match(r"^[A-Za-z0-9@._:-]+\.service\Z", u):
            r["fixes"].append("svc-off:" + u)
        rows.append(r)
    rows.sort(key=lambda r: (-{"bad": 3, "warn": 2, "info": 1, "ok": 0}[r["risk"]], r["port"], r["proto"]))

    # -- connections that are set up right now
    conns = []
    for s in socks:
        proto, st, la, lp, ra, rp, ino, uid = s
        base = proto.rstrip("6")
        if base != "tcp" or st != "01":
            continue
        l, r = _net_hex(la), _net_hex(ra)
        rw = net_where(r)
        if rw == "lan" and not in_lan(r) and not r.startswith(("fe80", "100.")):
            rw = "lan"                              # a private address that isn't on the Pi's own networks (VPN, other subnet)
        conns.append({"l": l, "lp": lp, "r": r, "rp": rp, "where": rw, "dir": "in" if (base, lp) in lports else "out",
                      "owner": own(ino), "you": r == client_ip})
    conns.sort(key=lambda c: ({"internet": 0, "lan": 1, "local": 2}.get(c["where"], 3), c["dir"] != "in", c["lp"]))
    conns = conns[:600]

    # -- fixes, with their exact commands
    fixes = {}

    def fix(fid, title, text, argvs, danger=False, slow=False, kind="fw"):
        sig = hashlib.sha256(json.dumps(argvs).encode()).hexdigest()[:20]
        fixes[fid] = {"id": fid, "title": title, "text": text, "argv": argvs, "danger": danger, "slow": slow, "kind": kind, "sig": sig,
                      "cmds": ["sudo " + " ".join(shlex.quote(x) for x in a) for a in argvs]}

    if fwv is not None and not fwv["ufw"]:
        fix("ufw-install", "Install the firewall (ufw)", "Installs ufw, the usual simple firewall for Raspberry Pi OS and Debian. "
            "Installing it changes nothing yet: it starts switched off.",
            [["apt-get", "install", "-y", "-q", "ufw"]], slow=True)
    if fwv is not None and fwv["ufw"] and not fwv["lanOnly"]:
        cmds = []
        for n in fw_lans:
            cmds.append(["ufw", "allow", "from", n, "comment", "Pi-Manager: private networks"])
        for v in vpns:
            cmds.append(["ufw", "allow", "in", "on", v, "comment", "Pi-Manager: your VPN"])
        cip = client_ip or ""
        if cip and net_where(cip) not in ("local",) and not in_lan(cip):
            try:
                ipaddress.ip_address(cip)
                cmds.append(["ufw", "allow", "from", cip, "comment", "Pi-Manager: the device you set this up from"])
            except ValueError:
                pass
        kept = sorted({c["lp"] for c in conns if c["where"] == "internet" and c["dir"] == "in"})
        for port in kept:                               # forwarded on purpose (someone is using it right now): keep it working
            cmds.append(["ufw", "allow", "%d/tcp" % port, "comment", "Pi-Manager: in use from the internet when the firewall went on"])
        cmds += [["ufw", "default", "deny", "incoming"], ["ufw", "default", "allow", "outgoing"], ["ufw", "--force", "enable"]]
        fix("fw-lan", "Turn on the firewall: only private networks can reach the Pi",
            "Blocks incoming from the internet%s and allows outgoing. Your own networks and VPNs%s still reach the Pi as now. "
            "%sExisting rules are kept."
            % (" (IPv4 only: IPV6=no is set for ufw)" if not fwv.get("ipv6", True) else "",
               (" (%s)" % ", ".join(vpns)) if vpns else "",
               ("Port%s %s %s in use from the internet right now, so %s kept open. " % ("s" if len(kept) > 1 else "", ", ".join(map(str, kept)),
                                                                                        "are" if len(kept) > 1 else "is", "they're" if len(kept) > 1 else "it's"))
               if kept else ""),
            cmds)
    if fwv is not None and fwv["ufw"] and fwv["active"]:
        fix("fw-off", "Turn the firewall off", "{!Switches ufw off.!} Its rules are kept, so turning it on again later puts them back.",
            [["ufw", "disable"]], danger=True)
    if fwv is not None and fwv["active"]:
        for a in anywhere:
            try:
                tok = shlex.split(a["rule"])
            except ValueError:
                continue
            fid = "rule-del:" + hashlib.sha256(a["rule"].encode()).hexdigest()[:10]
            fix(fid, "Remove the rule \u201c%s\u201d" % a["rule"][4:],
                "This ufw rule lets anyone reach %s, not just your network. Removing it leaves those ports open to your network "
                "only (while the firewall lets your network in)." % ("every port" if a["ports"] is None else "it"),
                [["ufw", "delete"] + tok[1:]], danger=True)
    for r in rows:
        for fid in r["fixes"]:
            u = fid.split(":", 1)[1]
            if fid not in fixes:
                fix(fid, "Stop %s and don't start it at boot" % u[:-8],
                    "{!Stops %s now and keeps it from starting when the Pi boots.!} Turn it back on in Services, or with "
                    "sudo systemctl enable --now %s." % (u, u), [["systemctl", "disable", "--now", u]], danger=True, kind="svc")
    if fwv is not None and not tool("upnpc"):
        fix("upnp-install", "Install the router checker (miniupnpc)", "Installs upnpc, which asks your router which ports "
            "programs have opened on it with UPnP. It only reads the list unless you remove an entry.",
            [["apt-get", "install", "-y", "-q", "miniupnpc"]], slow=True, kind="upnp")

    # -- what to look at, most serious first
    alerts = []
    pub4 = [a for a in public if ":" not in a]
    pub6 = [a for a in public if ":" in a]
    if pub4 and fwv and fwv["lanOnly"] and not anywhere:
        alerts.append({"level": "info", "title": "The Pi has a public internet address (%s)" % ", ".join(pub4),
                       "text": "It isn't behind a home router's NAT, but the firewall only lets your network in, so the internet can't "
                               "reach its services.", "fix": None})
    elif pub4:
        alerts.append({"level": "bad", "title": "The Pi has a public internet address (%s)" % ", ".join(pub4),
                       "text": "It isn't behind a home router's NAT, so anything listening on every address can be reached from the "
                               "whole internet.", "fix": "fw-lan" if "fw-lan" in fixes else ("ufw-install" if "ufw-install" in fixes else None)})
    incoming = [c for c in conns if c["where"] == "internet" and c["dir"] == "in"]
    if incoming:
        alerts.append({"level": "warn", "title": "%d connection%s from the internet right now" % (len(incoming), "" if len(incoming) == 1 else "s"),
                       "text": "; ".join("%s to port %d%s" % (c["r"], c["lp"], (" (%s)" % c["owner"]["name"]) if c["owner"] else "")
                                         for c in incoming[:4]) + ". If you forward this port to the Pi on your router on purpose, that's "
                               "expected. If not, check your router's port forwards and UPnP.", "fix": None})
    if fwv is not None and anywhere and fwv["active"]:
        alerts.append({"level": "warn", "title": "%d firewall rule%s let anyone in" % (len(anywhere), "" if len(anywhere) == 1 else "s"),
                       "text": "Rules: " + "; ".join(a["rule"][4:] for a in anywhere[:5]) + ". Ports in these rules are open to every "
                               "address, not just your network.", "fixes": [k for k in fixes if k.startswith("rule-del:")][:5]})
    if pub6 and not (fwv and fwv["lanOnly"] and fwv.get("ipv6", True)):
        alerts.append({"level": "warn", "title": "The Pi has a public IPv6 address",
                       "text": "%s. IPv6 has no NAT: each device gets its own internet address, so whether outsiders can reach the Pi "
                               "depends only on your router's IPv6 firewall. Many routers block incoming IPv6 by default, but not all. "
                               "A firewall on the Pi that only lets your network in makes it safe either way."
                               % ", ".join(pub6[:3]), "fix": "fw-lan" if "fw-lan" in fixes else ("ufw-install" if "ufw-install" in fixes else None)})
    has6 = any(a["v"] == 6 and a["tag"] != "link" for i in ifaces for a in i["addrs"])
    if fwv is not None and fwv["lanOnly"] and not fwv.get("ipv6", True) and has6:
        alerts.append({"level": "warn", "title": "The firewall isn't covering IPv6",
                       "text": "IPV6=no is set in /etc/default/ufw, so its rules only apply to IPv4. Set IPV6=yes there and turn the "
                               "firewall off and on again.", "fix": None})
    if fwv is not None and fwv.get("docker") and fwv["active"]:
        alerts.append({"level": "info", "title": "Docker is installed",
                       "text": "Ports that Docker containers publish (docker run -p) skip ufw's rules and are open to every address. "
                               "Publish them on 127.0.0.1 or your LAN address (for example -p 192.168.1.10:8080:80) to keep them in.",
                       "fix": None})
    if fwv is not None and fwv.get("other"):
        alerts.append({"level": "info", "title": "Another firewall is set up too",
                       "text": "Found: %s. Its rules apply as well as ufw's; the buttons here only change ufw." % ", ".join(fwv["other"][:3]),
                       "fix": None})
    for a in alerts:
        a.setdefault("fixes", [a.pop("fix")] if a.get("fix") else [])
        a.pop("fix", None)
    return {"ifaces": ifaces, "lans": lans, "fwLans": fw_lans, "vpns": vpns, "public": public, "listen": rows, "conns": conns, "fw": fwv,
            "fixes": fixes, "alerts": alerts, "full": bool(dump.get("root")), "upnpc": bool(tool("upnpc")),
            "netPriv": [n for n in NET_PRIV if ":" not in n or (fw or {}).get("ipv6", True)]}


NET_PRIV = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7", "fe80::/10"]
NET_COMMENT_RE = re.compile(r"^[A-Za-z0-9 .,:_()/+@-]{0,60}\Z")
NET_WHO = {"default": "the firewall's main setting", "local": "only this Pi", "private": "private networks only",
           "anyone": "anyone (the internet too, if it can get to the Pi)", "ips": "only certain addresses"}


def _net_addr(v):
    import ipaddress
    v = str(v or "").strip()
    try:
        n = ipaddress.ip_network(v, strict=False)
    except ValueError:
        raise Fail(400, "\u201c%s\u201d isn't an IP address or network (like 192.168.1.40 or 192.168.0.0/24)." % v[:60])
    if n.prefixlen == 0:
        raise Fail(400, "That's every address: choose Anyone instead.")
    return str(n.network_address) if n.num_addresses == 1 else str(n)


def _net_port(v, proto):
    v = str(v if v is not None else "").strip()
    if not v:
        return ""
    m = re.match(r"^(\d{1,5})(?::(\d{1,5}))?\Z", v)
    if not m or not 1 <= int(m.group(1)) <= 65535 or (m.group(2) and not int(m.group(1)) < int(m.group(2)) <= 65535):
        raise Fail(400, "Ports are 1 to 65535, or a range like 8000:8010.")
    if m.group(2) and proto not in ("tcp", "udp"):
        raise Fail(400, "A port range needs TCP or UDP chosen.")
    return v


def _ufw_tok(line):
    import shlex
    try:
        t = shlex.split(line)
    except ValueError:
        return None
    return t if len(t) >= 2 and t[0] == "ufw" else None


def _ufw_family(line, v6=True):
    """Which of ufw's two lists a rule lives in: "v4", "v6" or "both" (no address, or an interface rule)."""
    tok = _ufw_tok(line) or []
    fam = None
    for i, t in enumerate(tok[:-1]):
        if t in ("from", "to"):
            a = tok[i + 1]
            if a != "any":
                fam = "v6" if ":" in a else "v4"
    if fam:
        return fam
    return "both" if v6 else "v4"


def _ufw_port_lines(added, port, proto):
    """The rules that are about exactly this one incoming port (not rules for every port, not outgoing ones)."""
    out = []
    for line in added or []:
        tok = _ufw_tok(line)
        if not tok or tok[1] not in ("allow", "deny", "reject", "limit") or "out" in tok or "on" in tok:
            continue
        ps = _ufw_rule_ports(tok)
        if ps and len(ps) == 1:
            p = next(iter(ps))
            if not isinstance(p[0], str) and p[0] == p[1] == port and p[2] in (None, proto):
                out.append(line)
    return out


def _ufw_port_mode(lines, priv):
    """-> (mode, addresses) for one port's own rules (see net_rule_plan's "port")."""
    if not lines:
        return "default", []
    allows, deny = [], False
    for line in lines:
        tok = _ufw_tok(line) or []
        if len(tok) > 1 and tok[1] in ("deny", "reject"):
            deny = True
        elif len(tok) > 1 and tok[1] in ("allow", "limit"):
            src = tok[tok.index("from") + 1] if "from" in tok and tok.index("from") + 1 < len(tok) else "any"
            allows.append(src)
    if "any" in allows:
        return "anyone", []
    if allows and deny:
        return ("private", []) if set(allows) == set(priv) else ("ips", allows)
    if deny:
        return "local", []
    return "ips", allows


def _net_rule_out(title, text, argvs, danger=False):
    import shlex
    return {"title": title, "text": text, "argv": argvs, "danger": danger, "slow": False,
            "cmds": ["sudo " + " ".join(shlex.quote(x) for x in a) for a in argvs],
            "sig": hashlib.sha256(json.dumps(argvs).encode()).hexdigest()[:20]}


def net_rule_plan(spec, fw, client_ip=""):
    """A firewall change from the page's controls -> the exact ufw commands. The same spec always gives the same
    commands for the same firewall state, so the admin helper can check that it runs what the page showed."""
    import ipaddress
    import shlex
    if not isinstance(spec, dict):
        raise Fail(400, "Bad request.")
    if fw is None:
        raise Fail(503, "The firewall can only be changed through the admin helper, which isn't available.")
    if not fw.get("ufw"):
        raise Fail(400, "Install the firewall (ufw) first: Network \u2192 Firewall.")
    v6 = fw.get("ipv6", True)
    priv = [n for n in NET_PRIV if ":" not in n or v6]
    off = "" if fw.get("active") else " The firewall is off right now, so this applies once you turn it on."
    kind = spec.get("kind")
    if kind == "batch":                      # several changes saved at once (who can reach ports, defaults): one window, run in order
        specs = spec.get("specs")
        if not isinstance(specs, list) or not 1 <= len(specs) <= 40 or any(not isinstance(x, dict) or x.get("kind") not in ("port", "policy") for x in specs):
            raise Fail(400, "Bad request.")
        keys = [(x.get("kind"), x.get("dir") if x.get("kind") == "policy" else "%s/%s" % (x.get("port"), x.get("proto"))) for x in specs]
        if len(set(keys)) != len(keys):
            raise Fail(400, "Bad request.")
        parts = [net_rule_plan(x, fw, client_ip) for x in specs]
        argvs = [a for f in parts for a in f["argv"]]
        text = " ".join("%d. %s: %s" % (i + 1, f["title"], f["text"].replace(off, "").strip()) for i, f in enumerate(parts))
        return _net_rule_out("Save %d firewall changes" % len(parts), text + off, argvs, any(f["danger"] for f in parts))
    if kind == "port":
        try:
            port = int(spec.get("port"))
        except (TypeError, ValueError):
            port = 0
        proto = spec.get("proto")
        who = spec.get("who")
        if not 1 <= port <= 65535 or proto not in ("tcp", "udp") or who not in NET_WHO:
            raise Fail(400, "Bad request.")
        name = re.sub(r"[^A-Za-z0-9._-]", "", str(spec.get("name") or ""))[:30]
        what = "%d/%s%s" % (port, proto, (" (%s)" % name) if name else "")
        cm = "Pi-Manager: %s" % what
        srcs = []
        if who == "ips":
            raw = spec.get("ips") if isinstance(spec.get("ips"), list) else re.split(r"[\s,]+", str(spec.get("ips") or ""))
            for x in raw:
                if str(x).strip():
                    a = _net_addr(x)
                    if a not in srcs:
                        srcs.append(a)
            if not srcs or len(srcs) > 20:
                raise Fail(400, "Enter between 1 and 20 addresses or networks.")
            if not v6 and any(":" in a for a in srcs):
                raise Fail(400, "IPv6 addresses need IPV6=yes in /etc/default/ufw.")
        elif who == "private":
            srcs = priv
        argvs = [["ufw", "delete"] + _ufw_tok(l)[1:] for l in _ufw_port_lines(fw.get("added"), port, proto)]
        if who == "anyone":
            argvs.append(["ufw", "prepend", "allow", "proto", proto, "from", "any", "to", "any", "port", str(port), "comment", cm])
        elif who in ("local", "private", "ips"):
            argvs.append(["ufw", "prepend", "deny", "proto", proto, "from", "any", "to", "any", "port", str(port), "comment", cm])
            for s in reversed(srcs):           # each goes on top, so they end up first, in order, above the block
                argvs.append(["ufw", "prepend", "allow", "proto", proto, "from", s, "to", "any", "port", str(port), "comment", cm])
        if not argvs:
            raise Fail(400, "Port %s already follows the firewall's main setting." % what)
        texts = {"default": "Removes this port's own rules, so the firewall's main setting decides who can reach it.",
                 "local": "{!Blocks it for every other device.!} Programs on the Pi itself can still use it.",
                 "private": "Every device on a private network (your LAN, other VLANs, VPNs) can reach it; nothing from the internet can.",
                 "anyone": "Anyone who can get to the Pi can reach it. At home that's still only your network unless your router forwards the "
                           "port or the Pi has a public IPv6 address.",
                 "ips": "Only %s can reach it; {!every other device is blocked.!}" % ", ".join(srcs)}
        danger = who in ("local", "ips") and port in (22, 80, 443) or who == "anyone"
        if who in ("local", "ips") and port in (80, 443):
            texts[who] += " Careful: this page uses port %d. If your device isn't allowed, you'll lose the page." % port
        return _net_rule_out("Port %s: %s" % (what, NET_WHO[who]), texts[who] + off, argvs, danger)
    if kind == "add":
        d = spec.get("dir")
        act = spec.get("action")
        proto = spec.get("proto") or "any"
        if d == "both":                       # one rule each way, made together
            if act == "limit":
                raise Fail(400, "Limit (slow down repeated connections, like password guessing) is for incoming TCP only.")
            pi = net_rule_plan(dict(spec, dir="in"), fw, client_ip)
            po = net_rule_plan(dict(spec, dir="out"), fw, client_ip)
            return _net_rule_out(pi["title"] + ", both ways", pi["text"].replace(off, "") + " The same rule is added for the Pi's own outgoing connections." + off,
                                 pi["argv"] + po["argv"], pi["danger"] or po["danger"])
        if d not in ("in", "out") or act not in ("allow", "deny", "reject", "limit") or proto not in ("tcp", "udp", "any"):
            raise Fail(400, "Bad request.")
        if act == "limit" and (d != "in" or proto != "tcp"):
            raise Fail(400, "Limit (slow down repeated connections, like password guessing) is for incoming TCP only.")
        port = _net_port(spec.get("port"), proto)
        peer = spec.get("peer") or "any"
        if peer == "any":
            peers = ["any"]
        elif peer == "private":
            peers = priv
        else:
            peers = [_net_addr(peer)]
            if not v6 and ":" in peers[0]:
                raise Fail(400, "IPv6 addresses need IPV6=yes in /etc/default/ufw.")
        cm = str(spec.get("comment") or "").strip()
        if not NET_COMMENT_RE.match(cm):
            raise Fail(400, "Keep the note to 60 letters, numbers and simple punctuation.")
        if act in ("deny", "reject") and peer == "any" and not port:
            raise Fail(400, "That blocks everything %s. Use the default for %s traffic instead." % (
                "coming in" if d == "in" else "going out", "incoming" if d == "in" else "outgoing"))
        argvs = []
        for p in peers:
            a = ["ufw"] + (["prepend"] if act in ("deny", "reject") else []) + [act, d]
            if proto != "any":
                a += ["proto", proto]
            a += ["from", p if d == "in" else "any", "to", "any" if d == "in" else p]
            if port:
                a += ["port", port]
            if cm:
                a += ["comment", cm]
            argvs.append(a)
        who = "anyone" if peer == "any" else "private networks" if peer == "private" else peers[0]
        where = ("port %s" % port if port else "every port") + ("" if proto == "any" else " (%s)" % proto.upper())
        verb = {"allow": "Allow", "deny": "Block", "reject": "Refuse", "limit": "Limit"}[act]
        title = ("%s %s from %s" % (verb, where, who)) if d == "in" else ("%s the Pi reaching %s on %s" % (verb, who, where))
        text = {"allow": "Lets it through.", "deny": "Drops it silently.", "reject": "Turns it away with an error, so the other side knows at once.",
                "limit": "Lets it through, but blocks an address for a while after 6 connections in 30 seconds (slows down password guessing)."}[act]
        if act in ("deny", "reject"):
            text += " Blocks go to the top of the list, so they win over broader allow rules."
        if d == "in" and act in ("deny", "reject") and client_ip:
            try:
                cip = ipaddress.ip_address(client_ip)
                hit = peer == "any" or any(cip.version == ipaddress.ip_network(p).version and cip in ipaddress.ip_network(p) for p in peers)
            except ValueError:
                hit = False
            if hit and (not port or port in ("80", "443")):
                text += " {!Careful: this covers the device you're using, so you may lose this page.!}"
        wide = d == "in" and act in ("allow", "limit") and peer == "any"
        if wide:
            text += (" {!Careful: with no port this opens every port on the Pi to anyone, including the internet if the router forwards to it or the Pi has a public address.!}"
                     if not port else " {!Anyone means the internet too, if the router forwards this port or the Pi has a public address.!}")
        return _net_rule_out(title, text + off, argvs, danger=act in ("deny", "reject") or wide)
    if kind == "delete":
        line = str(spec.get("rule") or "")
        tok = _ufw_tok(line)
        if not tok or line not in (fw.get("added") or []):
            raise Fail(409, "That rule isn't there any more. Look at the list again.", refresh=True)
        return _net_rule_out("Remove the rule \u201c%s\u201d" % line[4:], "Deletes this one rule; the others stay." + off,
                             [["ufw", "delete"] + tok[1:]], danger=tok[1] in ("allow", "limit"))
    if kind == "move":                       # drag and drop in the rule list: take the rule out, put it back in its new place
        line, before = str(spec.get("rule") or ""), spec.get("before")
        added = list(fw.get("added") or [])
        tok = _ufw_tok(line)
        if not tok or line not in added or (before is not None and (str(before) not in added or before == line)):
            raise Fail(409, "The rules changed since the page showed them. Look at the list again.", refresh=True)
        if tok[1] not in ("allow", "deny", "reject", "limit"):
            raise Fail(400, "That rule can't be moved here.")
        rest = [l for l in added if l != line]
        k = rest.index(before) if before is not None else len(rest)
        if added.index(line) == k:
            raise Fail(400, "The rule is already there.")
        fam = lambda l: _ufw_family(l, v6)
        n4 = sum(1 for l in rest if fam(l) in ("v4", "both"))
        n6 = sum(1 for l in rest if fam(l) in ("v6", "both"))
        f = fam(line)
        if f == "v6":
            pos = n4 + 1 + sum(1 for l in rest[:k] if fam(l) in ("v6", "both"))
            room = n4 + n6
        else:
            pos = 1 + sum(1 for l in rest[:k] if fam(l) in ("v4", "both"))
            room = n4
        argvs = [["ufw", "delete"] + tok[1:]]
        argvs.append(["ufw", "insert", str(pos)] + tok[1:] if before is not None and pos <= room else ["ufw"] + tok[1:])
        where = ("above \u201c%s\u201d" % str(before)[4:]) if before is not None else "to the bottom"
        return _net_rule_out("Move \u201c%s\u201d %s" % (line[4:], where),
                             "Takes the rule out and puts it back in its new place. Rules are checked from the top, and the first one "
                             "that matches wins." + off, argvs)
    if kind == "rules":                      # the Rules tab saved in one go: removed rules, then moved ones, then new ones in their places
        added = list(fw.get("added") or [])
        gone = [str(x) for x in (spec.get("gone") or [])]
        final = spec.get("final")
        if not isinstance(final, list) or len(final) > 200 or len(gone) > 200 or any(not isinstance(x, dict) for x in final):
            raise Fail(400, "Bad request.")
        keep = [str(x["rule"]) for x in final if "rule" in x]
        adds = [x["add"] for x in final if "rule" not in x]
        if sorted(keep + gone) != sorted(added) or len(set(keep + gone)) != len(added):
            raise Fail(409, "The rules changed since the page showed them. Look at the list again.", refresh=True)
        if len(adds) > 20 or any(not isinstance(x, dict) or x.get("kind") != "add" for x in adds):
            raise Fail(400, "Bad request.")
        movable = lambda l: (_ufw_tok(l) or ["", ""])[1] in ("allow", "deny", "reject", "limit")
        fam = lambda l: _ufw_family(l, v6)

        def place(prior, present, line):     # where ufw has to put `line` so that it follows the rules in `prior`
            f = fam(line)
            n4 = sum(1 for l in present if fam(l) in ("v4", "both"))
            if f == "v6":
                pos = n4 + 1 + sum(1 for l in prior if fam(l) in ("v6", "both"))
                room = n4 + sum(1 for l in present if fam(l) in ("v6", "both"))
            else:
                pos, room = 1 + sum(1 for l in prior if fam(l) in ("v4", "both")), n4
            return pos if pos <= room else None
        argvs, said, danger = [], [], False
        for line in gone:                    # 1) removed rules
            argvs.append(["ufw", "delete"] + _ufw_tok(line)[1:])
            danger = danger or _ufw_tok(line)[1] in ("allow", "limit")
        if gone:
            said.append("Removes %s." % ", ".join("\u201c%s\u201d" % l[4:] for l in gone))
        cur, moved = [l for l in added if l not in gone], []
        for i, line in enumerate(keep):      # 2) moved rules: each is taken out and put back in its place
            if cur[i] == line:
                continue
            if not movable(line) or not movable(cur[i]):
                raise Fail(400, "That rule can't be moved here.")
            rest = [l for l in cur if l != line]
            k = rest.index(cur[i])
            pos = place(rest[:k], rest, line)
            tok = _ufw_tok(line)
            argvs += [["ufw", "delete"] + tok[1:], ["ufw", "insert", str(pos)] + tok[1:] if pos else ["ufw"] + tok[1:]]
            moved.append(line[4:])
            cur = rest[:k] + [line] + rest[k:]
        if moved:
            said.append("Moves %s to %s new place%s (each is taken out and put back)." % (
                ", ".join("\u201c%s\u201d" % m for m in moved), "its" if len(moved) == 1 else "their", "" if len(moved) == 1 else "s"))
        prior = []                           # 3) new rules, from the top down, each put exactly where it is in the list
        for x in final:
            if "rule" in x:
                prior.append(str(x["rule"]))
                continue
            plan = net_rule_plan(x["add"], fw, client_ip)
            danger = danger or plan["danger"]
            said.append("Adds \u201c%s\u201d: %s" % (plan["title"], plan["text"].replace(off, "").replace(
                " Blocks go to the top of the list, so they win over broader allow rules.", "")))
            for a in plan["argv"]:
                r = [t for t in a[1:] if t != "prepend"]
                line = "ufw " + " ".join(shlex.quote(t) for t in r)
                present = cur
                pos = place(prior, present, line)
                argvs.append(["ufw", "insert", str(pos)] + r if pos else ["ufw"] + r)
                cur = prior + [line] + [l for l in cur if l not in prior]
                prior.append(line)
        if not argvs:
            raise Fail(400, "Nothing has changed.")
        n = len(gone) + len(moved) + len(adds)
        return _net_rule_out("Save %d rule change%s" % (n, "" if n == 1 else "s"),
                             " ".join(said) + " Rules are checked from the top, and the first one that matches wins." + off, argvs, danger)
    if kind == "policy":
        d, pol = spec.get("dir"), spec.get("policy")
        if d not in ("incoming", "outgoing") or pol not in ("allow", "deny", "reject"):
            raise Fail(400, "Bad request.")
        if fw.get(d) == pol:
            raise Fail(400, "That's already the setting.")
        text = {("incoming", "allow"): "Lets anything in that no rule blocks. Behind a home router that's how a Pi normally runs, but the firewall "
                                       "then only stops what you block by hand.",
                ("outgoing", "allow"): "The Pi can reach anything that no rule blocks (the usual setting).",
                ("outgoing", "deny"): "The Pi can't reach anything that no rule allows: updates, data uploads, time sync and "
                                      "downloads stop until you add outgoing allow rules for them.",
                ("outgoing", "reject"): "Like deny, but the Pi's programs get an error at once: updates, data uploads, time sync and "
                                        "downloads stop until you add outgoing allow rules for them."}
        if d == "incoming" and pol != "allow":
            ok = False
            try:
                cip = ipaddress.ip_address(client_ip or "127.0.0.1")
                if cip.is_loopback:
                    ok = True
                for line in fw.get("added") or []:
                    tok = _ufw_tok(line) or []
                    if len(tok) > 2 and tok[1] in ("allow", "limit") and "out" not in tok and "from" in tok:
                        src = tok[tok.index("from") + 1] if tok.index("from") + 1 < len(tok) else ""
                        n = ipaddress.ip_network(src, strict=False) if src not in ("", "any") else None
                        if n and n.version == cip.version and cip in n and not _ufw_rule_ports(tok):
                            ok = True
            except ValueError:
                pass
            if not ok:
                raise Fail(400, "That would block the device you're using, so it wasn't offered. Turn on the firewall with "
                                "\u201conly private networks can reach the Pi\u201d instead: it sets this safely.")
            text[(d, pol)] = ("Blocks everything coming in that no rule allows. Your device is allowed by a rule, so you keep this page."
                              + (" Reject answers with an error instead of staying silent." if pol == "reject" else ""))
        return _net_rule_out("Set the default for %s traffic to %s" % (d, pol), text[(d, pol)] + off,
                             [["ufw", "default", pol, d]], danger=pol != "allow")
    raise Fail(400, "Bad request.")


def _net_public_fix(f):
    return {k: f[k] for k in ("id", "title", "text", "cmds", "danger", "slow", "kind", "sig")}


def _unhtml(t):
    """Routers send descriptions XML-escaped, sometimes twice (\u201c-&amp;gt;\u201d): show them as written."""
    import html
    for _ in range(3):
        u = html.unescape(t)
        if u == t:
            break
        t = u
    return re.sub(r"[\x00-\x1f\x7f]", "", t)


def upnp_list():
    """Port forwards that programs opened on the router with UPnP. -> {found, external, mappings[], error}"""
    up = tool("upnpc")
    if not up:
        raise Fail(501, "The router checker (upnpc, from miniupnpc) isn't installed.", noAdmin=True)
    if ADMIN:
        code, out = run_root([up, "-l"], timeout=40, ok=None)
    else:
        try:
            r = subprocess.run([up, "-l"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=40,
                               env={"PATH": TOOL_PATH, "LANG": "C"})
            code, out = r.returncode, r.stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            raise Fail(504, "The router didn't answer in time.")
    res = {"found": not re.search(r"No IGD UPnP Device found|No valid UPnP Internet Gateway Device", out), "external": "",
           "lan": "", "mappings": [], "router": ""}
    m = re.search(r"ExternalIPAddress = (\S+)", out)
    res["external"] = m.group(1) if m else ""
    m = re.search(r"Local LAN ip address : (\S+)", out)
    res["lan"] = m.group(1) if m else ""
    m = re.search(r"desc: (\S+)", out)
    res["router"] = m.group(1)[:200] if m else ""
    for m in re.finditer(r"^\s*\d+\s+(TCP|UDP)\s+(\d+)->([\d.]+):(\d+)\s+'([^']*)'\s+'([^']*)'\s*(\d*)", out, re.M):
        res["mappings"].append({"proto": m.group(1), "ext": int(m.group(2)), "ip": m.group(3), "port": int(m.group(4)),
                                "desc": _unhtml(m.group(5))[:120], "remote": m.group(6), "lease": int(m.group(7) or 0)})
    return res


_NET_NAMES = {}


def _net_names(ips, wait=2.0):
    """Device names for LAN addresses from the router's DNS (reverse lookup), at most `wait` seconds, cached 10 min."""
    import concurrent.futures
    now, out, todo = time.time(), {}, []
    for ip in ips:
        c = _NET_NAMES.get(ip)
        if c and now - c[1] < 600:
            out[ip] = c[0]
        else:
            todo.append(ip)
    if not todo:
        return out

    def look(ip):
        try:
            n = socket.gethostbyaddr(ip)[0]
        except (OSError, UnicodeError):
            n = ""
        n = n if n != ip and re.match(r"^[A-Za-z0-9][A-Za-z0-9.\-_]{0,100}\Z", n) else ""
        _NET_NAMES[ip] = (n, time.time())
        return n
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(todo)))
    futs = {ex.submit(look, ip): ip for ip in todo[:32]}
    done, _ = concurrent.futures.wait(futs, timeout=wait)
    ex.shutdown(wait=False)
    for f in done:
        out[futs[f]] = f.result()
    return out


_MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}\Z")


def _arp_table():
    """IPv4 address -> MAC from the kernel's neighbour table (/proc/net/arp, readable without root)."""
    out = {}
    try:
        with open("/proc/net/arp") as fh:
            next(fh, None)
            for line in fh:
                f = line.split()
                if len(f) >= 4 and f[2] != "0x0" and _MAC_RE.match(f[3].lower()) and f[3] != "00:00:00:00:00:00":
                    out[f[0]] = f[3].lower()
    except OSError:
        pass
    return out


def _net_macs(ips, dump):
    """MAC addresses for LAN devices (from the neighbour table) and for the Pi's own addresses (from its interfaces).
    A device the Pi hasn't talked to lately isn't in the table: one empty UDP packet to the discard port makes the
    kernel look it up (ARP), then the table is read again. Devices on another network can't be seen: no MAC."""
    import ipaddress
    out = {}
    for i in dump.get("ifaces") or []:
        mac = str(i.get("address") or "").lower()
        if _MAC_RE.match(mac):
            for a in i.get("addr_info") or []:
                if a.get("local") in ips:
                    out[a["local"]] = mac
    arp = _arp_table()
    todo = []
    for ip in ips:
        if ip in out:
            continue
        if ip in arp:
            out[ip] = arp[ip]
            continue
        try:
            if ipaddress.ip_address(ip).is_private:
                todo.append(ip)
        except ValueError:
            pass
    if todo:
        s_ = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for ip in todo[:32]:
                try:
                    s_.sendto(b"", (ip, 9))
                except OSError:
                    pass
        finally:
            s_.close()
        time.sleep(0.6)
        arp = _arp_table()
        for ip in todo:
            if ip in arp:
                out[ip] = arp[ip]
    return out


def _upnp_app(desc, ports=()):
    """The program's own name from a UPnP description, without the addresses it repeats ("Teredo 192.168.1.12:3074->3074 UDP" -> "Teredo")."""
    d = re.sub(r"\[?[0-9a-fA-F:.]*\d+\.\d+\.\d+\.\d+\]?(:\d+)?(\s*-+>\s*\d+)?", " ", desc or "")
    d = re.sub(r"(?i)\b(tcp|udp)\b|\bport\s*\d+\b|\b\d{2,5}\s*-+>\s*\d{2,5}\b", " ", d)
    for n in ports:
        d = re.sub(r"(?<![\d.:])%d(?![\d.:])" % n, " ", d)
    d = re.sub(r"\(\s*\)|\[\s*\]", " ", d)
    d = re.sub(r"(?i)\s+(at|to|on|for|from)(?=\s*(\(|$))", " ", d)
    d = re.sub(r"\s+", " ", d).strip(" -:,;/")
    return d[:80]


def upnp_fixes(res, my_addrs):
    import shlex
    out = []
    for mp in res.get("mappings") or []:
        if mp["ip"] not in my_addrs:
            continue
        argv = ["upnpc", "-d", str(mp["ext"]), mp["proto"]]
        out.append({"id": "upnp-del:%s:%d" % (mp["proto"].lower(), mp["ext"]), "title": "Close port %d on the router" % mp["ext"],
                    "text": "Asks your router to remove the forward from internet port %d (%s) to this Pi's port %d%s. {!The program "
                            "that opened it may open it again when it restarts;!} turn UPnP off in that program, or on the router."
                            % (mp["ext"], mp["proto"], mp["port"], (" (\u201c%s\u201d)" % mp["desc"]) if mp["desc"] else ""),
                    "argv": [argv], "cmds": ["sudo " + " ".join(shlex.quote(x) for x in argv)], "danger": True, "slow": False,
                    "kind": "upnp", "sig": hashlib.sha256(json.dumps([argv]).encode()).hexdigest()[:20], "mapping": mp})
    return out


def net_fix_run(j, argvs, slow):
    out = []
    try:
        for a in argvs:
            j["phase"] = "Running: " + " ".join(a)
            env = {"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "l"} if a[0] == "apt-get" else None
            code, o = run_root(a, timeout=1800 if slow else 120, ok=None, env=env)
            out.append("$ sudo " + " ".join(a) + "\n" + o.strip())
            j["log"] = "\n".join(out)[-8000:]
            if code != 0:
                busy = a[0] == "apt-get" and re.search(r"Could not get lock|is held by process|dpkg frontend lock", o)
                raise Fail(500, "apt is busy with something else right now (another update?). Try again in a few minutes." if busy else
                           "%s failed: %s" % (" ".join(a[:3]), (o.strip().splitlines() or ["exit code %d" % code])[-1][:300]))
        j["state"] = "done"
    except Fail as e:
        j["state"], j["error"] = "error", e.msg
    except Exception as e:  # noqa
        log("network fix failed:", repr(e))
        j["state"], j["error"] = "error", "The fix failed (%s)." % e.__class__.__name__
    j["ended"] = time.time()
    _fw_cache["t"] = 0
    _net_cache["t"] = 0


# ----------------------------------------------------------------------------- terminal
#  A real shell on a pseudo-terminal. The normal one runs as the service user, inside this
#  service's restrictions (so sudo can't work: NoNewPrivileges). A root terminal is started by the
#  admin helper, only while admin mode is unlocked, as its own systemd unit (so it is a normal,
#  unrestricted root shell), and its pty is handed to this service. Typing into a root terminal
#  needs admin mode at that moment; when admin mode ends, it keeps running but you can only watch.
#  Output is kept (last 512 KB) so a page reload or a phone going to sleep doesn't lose anything.
TERM_PER_SESSION = 4
TERM_TOTAL = 10
TERM_BUF = 512 << 10
TERM_IDLE = int(os.environ.get("PFM_TERM_IDLE", 30 * 60))  # nothing typed and nothing printed for this long: closed
TERM_UNWATCHED = int(os.environ.get("PFM_TERM_UNWATCHED", 10 * 60))  # no page has had it open, and nothing printed, for this long: closed
TERM_KEEP_ENDED = 10 * 60    # an ended terminal stays listed (with its output) this long
terms = {}                   # id -> Term
TERM_ENV_KEEP = ("LANG", "LC_ALL", "LC_CTYPE", "TZ")


def _winsize(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _size(d):
    try:
        cols, rows = int(d.get("cols") or 80), int(d.get("rows") or 24)
    except (TypeError, ValueError):
        raise Fail(400, "Bad terminal size.")
    return max(10, min(cols, 500)), max(4, min(rows, 200))


def _login_shell(pw):
    sh = pw.pw_shell or ""
    if not sh.startswith("/") or sh.endswith(("/nologin", "/false")) or not os.access(sh, os.X_OK):
        sh = "/bin/bash" if os.access("/bin/bash", os.X_OK) else "/bin/sh"
    return sh


def _shell_env(pw):
    env = {k: os.environ[k] for k in TERM_ENV_KEEP if k in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    env.update(HOME=pw.pw_dir, USER=pw.pw_name, LOGNAME=pw.pw_name, SHELL=_login_shell(pw), TERM="xterm-256color",
               COLORTERM="truecolor", PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" if pw.pw_uid == 0
               else "/usr/local/bin:/usr/bin:/bin:/usr/local/games:/usr/games", PFM_TERMINAL="1")
    return env


def _ctty():                     # in the child: make the pty our controlling terminal (job control, Ctrl+C)
    for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU, signal.SIGHUP):
        signal.signal(sig, signal.SIG_DFL)          # never pass on "ignore Ctrl+C" from whatever started us
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def _spawn_here(uid, cwd, cols, rows):
    """Start a login shell for `uid` (must be our own user unless we're root) on a new pty -> (master, Popen)."""
    pw = pwd.getpwuid(uid)
    m, sl = os.openpty()
    try:
        _winsize(sl, cols, rows)
        if not (cwd and os.path.isdir(cwd)):
            cwd = pw.pw_dir if os.path.isdir(pw.pw_dir) else "/"
        drop = {}
        if os.geteuid() == 0 and uid != 0:          # the root helper starting your user's shell
            os.fchown(sl, uid, -1)
            drop = {"user": uid, "group": pw.pw_gid, "extra_groups": os.getgrouplist(pw.pw_name, pw.pw_gid)}
        proc = subprocess.Popen([_login_shell(pw), "-l"], stdin=sl, stdout=sl, stderr=sl, cwd=cwd, env=_shell_env(pw),
                                start_new_session=True, preexec_fn=_ctty, close_fds=True, **drop)
    except Exception:
        os.close(m)
        raise
    finally:
        os.close(sl)
    return m, proc


def _abs_dir(rel):
    try:
        parts = clean_rel(rel)
    except Fail:
        return ""
    d = os.path.join(ROOT, *parts) if parts else ROOT
    return d if os.path.isdir(d) else ""


def _nnp():
    try:
        with open("/proc/self/status") as fh:
            return any(l.startswith("NoNewPrivs:") and l.split()[1] == "1" for l in fh)
    except OSError:
        return False


class Term(object):
    def __init__(self, fd, sk, root, proc=None, hold=None, how=""):
        self.id = secrets.token_hex(16)
        self.fd, self.sk, self.root, self.proc, self.hold, self.how = fd, sk, root, proc, hold, how
        self.buf, self.base = bytearray(), 0
        self.cond = threading.Condition()
        self.fdlock = threading.Lock()
        now = time.time()
        self.started = self.t_in = self.t_out = self.t_seen = now
        self.alive, self.closing, self.ended = True, False, 0
        self.cols, self.rows = 80, 24
        fl = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, fl | os.O_NONBLOCK)
        self.n = 1 + max([t.n for t in terms.values() if t.sk == sk] or [0])

    def public(self):
        return {"id": self.id, "n": self.n, "root": self.root, "alive": self.alive, "cols": self.cols, "rows": self.rows,
                "end": self.base + len(self.buf), "how": self.how}

    def add(self, b):
        with self.cond:
            self.buf += b
            if len(self.buf) > TERM_BUF:
                cut = len(self.buf) - TERM_BUF
                del self.buf[:cut]
                self.base += cut
            self.t_out = time.time()
            self.cond.notify_all()

    def pump(self):
        while not self.closing:
            try:
                r, _, _ = select.select([self.fd], [], [], 1.0)
                if not r:
                    continue
                b = os.read(self.fd, 65536)
            except (InterruptedError, BlockingIOError):
                continue
            except OSError:
                b = b""                              # EIO: the shell (and everything on the terminal) has gone
            if not b:
                break
            self.add(b)
        with self.fdlock:
            for fd in (self.hold, self.fd):           # closing the master hangs up the shell (SIGHUP)
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            self.hold = None
            self.fd = -1
        code = None
        if self.proc:
            try:
                os.killpg(self.proc.pid, signal.SIGHUP)
            except OSError:
                pass
            try:
                code = self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                code = self.proc.wait()
        msg = "closed" if self.closing else "ended" + (" (exit code %d)" % code if code not in (None, 0) and code > 0 else "")
        self.add(("\r\n\x1b[2m[Terminal %s]\x1b[0m\r\n" % msg).encode())
        with self.cond:
            self.alive = False
            self.ended = time.time()
            self.cond.notify_all()

    def write(self, data):
        with self.fdlock:
            if self.fd < 0:
                return False
            view = memoryview(data)
            deadline = time.time() + 3
            while view and time.time() < deadline:
                try:
                    n = os.write(self.fd, view)
                    view = view[n:]
                except BlockingIOError:
                    select.select([], [self.fd], [], 0.2)      # the program isn't reading right now
                except OSError:
                    return False
            self.t_in = time.time()
            return not view

    def resize(self, cols, rows):
        with self.fdlock:
            if self.fd >= 0:
                _winsize(self.fd, cols, rows)
                self.cols, self.rows = cols, rows

    def read(self, frm, wait):
        """-> (bytes, next offset, skipped bytes, alive). Waits up to `wait` s when there is nothing new."""
        self.t_seen = time.time()
        with self.cond:
            if frm >= self.base + len(self.buf) and self.alive and wait > 0:
                self.cond.wait(wait)
            end = self.base + len(self.buf)
            frm = min(max(frm, 0), end)
            skipped = max(0, self.base - frm)
            frm = max(frm, self.base)
            data = bytes(self.buf[frm - self.base:])
        self.t_seen = time.time()
        return data, end, skipped, self.alive


def term_start(t):
    with lock:
        terms[t.id] = t
    threading.Thread(target=t.pump, name="term-" + t.id[:6], daemon=True).start()
    return t


def term_close(t):
    t.closing = True
    with t.cond:
        t.cond.notify_all()


def _session_alive(sk):
    rec = auth_rec()
    now = time.time()
    with lock:
        s = sessions.get(sk)
        return bool(s and rec and s["exp"] > now and s.get("ver") == rec["salt"]
                    and (s.get("remember") or now - s.get("last", 0) <= CFG["idle_timeout"]))


def term_reaper():
    while True:
        time.sleep(5)
        now = time.time()
        with lock:
            items = list(terms.values())
        for t in items:
            if t.hold is not None and now - t.started > 10:    # systemd has had time to open the tty by now
                with t.fdlock:
                    if t.hold is not None:
                        try:
                            os.close(t.hold)
                        except OSError:
                            pass
                        t.hold = None
            if not t.alive:
                if now - t.ended > TERM_KEEP_ENDED or not _session_alive(t.sk):
                    with lock:
                        terms.pop(t.id, None)
                continue
            quiet = now - max(t.t_in, t.t_out)
            unwatched = now - max(t.t_seen, t.t_out)
            if not _session_alive(t.sk) or quiet > TERM_IDLE or unwatched > TERM_UNWATCHED:
                log("closing an idle terminal" if _session_alive(t.sk) else "closing a terminal: its sign-in ended")
                term_close(t)


def term_close_session(sk):
    with lock:
        items = [t for t in terms.values() if t.sk == sk]
    for t in items:
        term_close(t)
        with lock:
            terms.pop(t.id, None)


def _recv_fds(sock, want):
    """Read one HTTP response from `sock`, collecting any file descriptors sent with it."""
    data, fds = b"", []
    size = socket.CMSG_SPACE(want * struct.calcsize("i"))
    while True:
        msg, anc, _flags, _addr = sock.recvmsg(65536, size)
        for lvl, typ, cd in anc:
            if lvl == socket.SOL_SOCKET and typ == socket.SCM_RIGHTS:
                fds += list(struct.unpack("%di" % (len(cd) // 4), cd[:len(cd) - len(cd) % 4]))
        if not msg:
            break
        data += msg
        head, sep, body = data.partition(b"\r\n\r\n")
        if sep:
            m = re.search(rb"(?im)^content-length:\s*(\d+)", head)
            if m and len(body) >= int(m.group(1)):
                break
    return data, fds


# ----------------------------------------------------------------------------- HTTP
# A certificate authority's certificate that phones and PCs can install, so their browsers trust this Pi's HTTPS.
# setup.sh puts it here (or nothing): this Pi's own CA in own-port mode, or yours in shared mode. Only the public
# certificate is ever read from it and served, never a key. tls-ca.names (root-only) is there for this Pi's own CA.
CA_FILE = os.path.join(os.path.dirname(CONFIG_FILE), "tls-ca.crt")
CA_OWN = os.path.join(os.path.dirname(CONFIG_FILE), "tls-ca.names")
_ca_memo = [None, None]


def ca_cert():
    """-> (PEM bytes of the certificate alone, its SHA-256 fingerprint "AB:CD:..."), or None when none is offered."""
    try:
        st = os.stat(CA_FILE)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    if _ca_memo[0] == key:
        return _ca_memo[1]
    val = None
    if 0 < st.st_size <= 65536:
        try:
            with open(CA_FILE, "rb") as fh:
                raw = fh.read(65537)
            m = re.search(rb"-----BEGIN CERTIFICATE-----\r?\n([A-Za-z0-9+/=\r\n]+?)-----END CERTIFICATE-----", raw)
            if m and b"PRIVATE KEY" not in raw:
                der = base64.b64decode(re.sub(rb"\s+", b"", m.group(1)), validate=True)
                b64 = base64.b64encode(der)
                pem = b"-----BEGIN CERTIFICATE-----\n" + b"\n".join(b64[i:i + 64] for i in range(0, len(b64), 64)) + b"\n-----END CERTIFICATE-----\n"
                h = hashlib.sha256(der).hexdigest().upper()
                val = (pem, ":".join(h[i:i + 2] for i in range(0, 64, 2)))
        except (OSError, ValueError):
            val = None
    _ca_memo[:] = [key, val]
    return val


CERT_STEPS = (
    ("iPhone or iPad", [
        "Open this page in Safari and tap <b>Download the certificate</b>, then <b>Allow</b>.",
        "Open <b>Settings</b>: tap <b>Profile Downloaded</b> near the top (or go to General &rsaquo; VPN &amp; Device Management), then <b>Install</b>.",
        "Go to Settings &rsaquo; General &rsaquo; About &rsaquo; <b>Certificate Trust Settings</b> and turn on full trust for it.",
    ]),
    ("Android", [
        "Tap <b>Download the certificate</b>.",
        "Open Settings &rsaquo; Security &amp; privacy &rsaquo; More security settings &rsaquo; Encryption &amp; credentials &rsaquo; <b>Install a certificate</b> &rsaquo; <b>CA certificate</b>, and pick the downloaded file. (The names differ a little between phones: search Settings for &ldquo;CA certificate&rdquo;.)",
        "Chrome trusts it straight away. Firefox does too when its setting to use third-party CA certificates is on.",
    ]),
    ("Windows", [
        "Download the certificate and open the file.",
        "<b>Install Certificate</b> &rsaquo; Current User &rsaquo; <b>Place all certificates in the following store</b> &rsaquo; Browse &rsaquo; <b>Trusted Root Certification Authorities</b> &rsaquo; Next &rsaquo; Finish, and answer Yes.",
        "Restart the browser. Edge, Chrome and Firefox all use it.",
    ]),
    ("Mac", [
        "Download the certificate and open the file: Keychain Access adds it.",
        "In Keychain Access, double-click it, open <b>Trust</b>, set <b>When using this certificate</b> to <b>Always Trust</b>, close the window and enter your password.",
        "Safari, Chrome and Firefox use it.",
    ]),
    ("Linux", [
        "System-wide (Debian, Ubuntu, Raspberry Pi OS): <code>sudo cp the-file.crt /usr/local/share/ca-certificates/</code> then <code>sudo update-ca-certificates</code>.",
        "Chrome or Chromium: Settings &rsaquo; Privacy and security &rsaquo; Security &rsaquo; <b>Manage certificates</b>, and import it as an authority you trust for websites.",
        "Firefox: Settings &rsaquo; Privacy &amp; Security &rsaquo; Certificates &rsaquo; <b>View Certificates</b> &rsaquo; Authorities &rsaquo; <b>Import</b>, and tick trusting it to identify websites.",
    ]),
)

MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "pi-manager"
    sys_version = ""

    def log_message(self, *a):
        pass

    # -- helpers
    def _headers(self, code, ctype, length, extra=None, csp=CSP, cache="no-store"):
        self._code = code
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if length is None:                             # sent as it's made (download as zip): it ends when the connection does
            self.send_header("Connection", "close")
            self.close_connection = True
        else:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", csp)
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if ADMIN and getattr(self, "_trk", None) and code < 300:
            self.send_header("X-PFM-Track", json.dumps(self._trk))     # for the signed-in service's file history
        if ADMIN and getattr(self, "_act", None) and code < 300:
            self.send_header("X-PFM-Act", json.dumps(self._act))        # its line for the activity log
        for k, v in (extra or {}).items():
            if isinstance(v, list):
                for x in v:
                    self.send_header(k, x)
            else:
                self.send_header(k, str(v))
        self.end_headers()

    def _track(self, **ev):
        if not hasattr(self, "_trk"):
            self._trk = []
        self._trk.append(ev)

    def _json(self, code, obj, extra=None):
        self._resp = obj
        b = json.dumps(obj).encode()
        self._headers(code, "application/json", len(b), extra)
        if self.command != "HEAD":
            self.wfile.write(b)

    def _text(self, code, msg):
        b = (msg + "\n").encode()
        self._headers(code, "text/plain; charset=utf-8", len(b))
        if self.command != "HEAD":
            self.wfile.write(b)

    def _drain(self):
        if getattr(self, "_consumed", False):
            return
        self._consumed = True
        n = self._clen()
        while n > 0:
            b = self.rfile.read(min(1 << 20, n))
            if not b:
                break
            n -= len(b)

    def _clen(self):
        try:
            return max(0, int(self.headers.get("Content-Length", "0") or 0))
        except ValueError:
            return 0

    def _body_json(self):
        n = self._clen()
        if n > 8 << 20:
            self._drain()
            raise Fail(413, "Request too large.")
        self._consumed = True
        try:
            d = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except Exception:
            raise Fail(400, "Bad request.")
        if not isinstance(d, dict):
            raise Fail(400, "Bad request.")
        self._act_body = d
        return d

    def _ip(self):
        # lighttpd appends the real client to X-Forwarded-For, so the LAST entry is the one to trust
        # (the first can be anything the client sent). We only listen on 127.0.0.1.
        xff = self.headers.get("X-Forwarded-For", "")
        ip = xff.split(",")[-1].strip() if xff else ""
        return ip or (self.client_address[0] if self.client_address else "?")

    def _https(self):
        return self.headers.get("X-Forwarded-Proto", "") == "https"

    def _host_ok(self):
        host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").strip().lower()
        if not host:
            return False
        if host.startswith("["):
            return "]" in host
        name = re.sub(r":\d+\Z", "", host).rstrip(".")
        if re.match(r"^\d{1,3}(\.\d{1,3}){3}\Z", name):
            return True
        return any(hmac.compare_digest(name, str(h).lower()) for h in CFG["allowed_hosts"])

    def _token(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k in ("__Host-pfm", "pfm"):
                return v
        return ""

    def _act_kind(self):
        h = self.headers
        return _act_kind(h.get("User-Agent", ""), h.get("Sec-CH-UA-Platform", ""), h.get("Sec-CH-UA-Mobile", ""), h.get("X-PFM-Touch", "") == "1")

    def _cookie(self, value, max_age):
        if self._https():
            c = "__Host-pfm=%s; Path=/; Secure; HttpOnly; SameSite=Strict" % value
        else:
            c = "pfm=%s; Path=%s/; HttpOnly; SameSite=Strict" % (value, CFG["prefix"])
        if max_age is not None:
            c += "; Max-Age=%d" % max_age
        return c

    def _same_origin(self):
        site = self.headers.get("Sec-Fetch-Site", "")
        if site and site not in ("same-origin", "none"):
            return False
        origin = self.headers.get("Origin", "")
        if origin:
            host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").lower()
            return origin.lower() == ("https://" if self._https() else "http://") + host
        return True

    def _q(self, k):
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get(k, [""])[0]

    # -- dispatch
    def _route(self):
        path = urllib.parse.urlsplit(self.path).path
        pre = CFG["prefix"]
        if path == pre:
            self.send_response(301)
            self.send_header("Location", pre + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None, None
        if not path.startswith(pre + "/"):
            return "notfound", None
        sub = path[len(pre) + 1:]
        if sub.startswith("api/"):
            return "api", sub[4:].rstrip("/")
        return "static", sub

    def _handle(self):
        self._consumed = False
        self._act_body = self._resp = self._act = self._code = self._sess = self._act_admin = None
        if not self._host_ok():
            self._drain()
            return self._text(421, "This file manager doesn't answer to that host name. Use the Pi's IP address, "
                                   "or add the name to allowed_hosts in " + CONFIG_FILE + ".")
        kind, sub = self._route()
        if kind is None:
            return
        if kind == "notfound":
            self._drain()
            return self._text(404, "Not found")
        if kind == "static":
            if sub in ("certificate", "ca.crt"):
                return self._cert(sub)
            return self._static(sub)
        try:
            self._api(sub)
        except Fail as f:
            if self.command in ("POST", "PUT"):
                self._drain()
            d = {"error": f.msg}
            d.update(f.extra)
            self._json(f.code, d)
        except (BrokenPipeError, ConnectionResetError):  # the browser went away (a download stopped part-way): nothing to answer
            self.close_connection = True
        except OSError as e:
            self._json(500 if e.errno not in (errno.EACCES, errno.EPERM) else 403, {"error": "Failed: " + os_msg(e) + "."})
        if not ADMIN:
            try:
                self._activity(sub)
            except Exception as e:  # noqa  (the log must never break a request)
                log("activity log:", repr(e))

    def _activity(self, ep):
        """Write the request to the activity log: every change that worked, plus wrong passwords."""
        if self.command not in ("POST", "PUT") or ep in ACT_SKIP or self._code is None:
            return
        ok = self._code < 400
        if not ok and not (ep in ("login", "admin/unlock") and self._code in (401, 403, 429)):
            return
        if ep in ("upload/finish",) and isinstance(self._resp, dict) and self._resp.get("again"):
            return
        if ep in ("net/fix", "net/rule") and ok and not (isinstance(self._resp, dict) and isinstance(self._resp.get("job"), dict)):
            return                                       # only the plan was shown (or a result dismissed): nothing changed yet
        sess = self._sess or {}
        if ok:
            what = self._act or act_describe(ep, self._act_body, self._resp)
            if ep == "admin/unlock" and isinstance(self._act_body, dict):
                b = self._act_body
                what = ("Unlocked a system drive for one change" if b.get("system")
                        else "Unlocked admin mode for one change" if b.get("once") else "Unlocked admin mode for 10 minutes")
        else:
            what = {"login": "Wrong password at sign-in", "admin/unlock": "Wrong admin password"}[ep]
            if self._code == 429:
                what += " (locked out for a while)"
        csrf = sess.get("csrf") or (self._resp.get("csrf") if isinstance(self._resp, dict) else "") or ""
        unlock = self._act_admin if ep not in ("admin/unlock", "login", "logout") else None
        upd = None
        if ok and ep in ("versions/self", "versions/sdimager", "versions/isoimager") and isinstance(self._act_body, dict):
            v = str(self._act_body.get("version") or "")
            if re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\Z", v):
                upd = {"what": ep.split("/")[1], "version": v}    # its changelog can be opened
        act_add(what, self._ip(), self.headers.get("User-Agent", ""), act_who(csrf), ok, bool(unlock), unlock, upd, self._act_kind())

    do_GET = do_HEAD = do_POST = do_PUT = _handle

    def do_DELETE(self):
        self._text(405, "Method not allowed")

    def _cert(self, sub):
        """The certificate to install on phones and PCs (no sign-in needed: it's public, and only the LAN reaches
        this page), and a page with the steps. Its fingerprint lets you compare it with what setup printed."""
        if self.command not in ("GET", "HEAD"):
            self._drain()
            return self._text(405, "Method not allowed")
        ca = ca_cert()
        if not ca:
            return self._text(404, "This Pi doesn't offer a certificate to install. "
                                   "To get one: sudo bash setup.sh --https (on the Pi), and choose this Pi's own certificate authority.")
        pem, fpr = ca
        host = re.sub(r"[^A-Za-z0-9-]", "", socket.gethostname().split(".")[0])[:40] or "pi"
        if sub == "ca.crt":
            # inline: Firefox and phones offer to install it; other browsers save it under this name
            self._headers(200, "application/x-x509-ca-cert", len(pem),
                          {"Content-Disposition": 'inline; filename="%s-pi-manager-ca.crt"' % host})
            if self.command != "HEAD":
                self.wfile.write(pem)
            return
        own = os.path.exists(CA_OWN)
        steps = "".join("<details><summary>%s</summary><ol>%s</ol></details>" % (t, "".join("<li>%s</li>" % x for x in li))
                        for t, li in CERT_STEPS)
        theme = ""
        mt = re.search(r"(?:^|;)\s*pfm-theme=(light|dark)\b", self.headers.get("Cookie", ""))
        if mt:
            theme = ' data-theme="%s"' % mt.group(1)
        page = (
            '<!DOCTYPE html>\n<html lang="en"%s>\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
            '<meta name="referrer" content="same-origin">\n<meta name="color-scheme" content="dark light">\n'
            '<title>Install this Pi\'s certificate &middot; Pi-Manager</title>\n<link rel="icon" href="data:,">\n'
            '<link rel="stylesheet" href="app.css?v=%s">\n</head>\n<body>\n'
            '<main class="login"><div class="login-card cert-card">\n'
            '<div class="logo" aria-hidden="true"><span></span></div>\n'
            '<h1>Install this Pi\'s certificate</h1>\n'
            '<p class="muted">Install it once on a phone or PC and its browser trusts Pi-Manager on <b>%s</b>: '
            'no more warning that the connection isn\'t private.</p>\n'
            '<a class="btn primary wide" href="ca.crt">Download the certificate</a>\n'
            '<p class="hint">SHA-256 fingerprint:<br><code class="cert-fp">%s</code><br>'
            'Setup showed it on the Pi when it finished. Check that they match before you install it.</p>\n'
            '<p class="hint">%s Only the certificate is offered here, never a key.</p>\n'
            '<h2>How to install it</h2>\n%s\n'
            '<p class="hint"><a href="./">Back to Pi-Manager</a></p>\n'
            '</div></main>\n</body>\n</html>\n'
        ) % (theme, html.escape(VERSION), html.escape(host), fpr, (
            "It belongs to a certificate authority made just for this Pi, which can only vouch for this Pi's own names "
            "and your local network addresses, so it can't be used to pass off any other site."
            if own else "It's the certificate of the authority that signed this Pi's HTTPS certificate."), steps)
        b = page.encode()
        self._headers(200, "text/html; charset=utf-8", len(b))
        if self.command != "HEAD":
            self.wfile.write(b)

    def _static(self, sub):
        if self.command not in ("GET", "HEAD"):
            self._drain()
            return self._text(405, "Method not allowed")
        name = {"": "index.html", "index.html": "index.html", "app.js": "app.js", "app.css": "app.css",
                "vendor/xterm.js": "vendor/xterm.js", "vendor/xterm.css": "vendor/xterm.css",
                "vendor/addon-fit.js": "vendor/addon-fit.js", "vendor/addon-webgl.js": "vendor/addon-webgl.js"}.get(sub)
        if not name:
            return self._text(404, "Not found")
        with open(os.path.join(STATIC, name), "rb") as fh:
            b = fh.read()
        csp, cache = CSP, "no-store"
        if name == "index.html":
            # the terminal (xterm.js) adds <style> elements for its colours and sizes: allow those
            # with a one-time nonce instead of allowing inline styles in general
            nonce = secrets.token_urlsafe(18)
            b = b.replace(b'name="pfm-nonce" content=""', b'name="pfm-nonce" content="' + nonce.encode() + b'"')
            v = VERSION.encode()                         # each version's files have their own address, so no browser or
            b = b.replace(b'href="app.css"', b'href="app.css?v=' + v + b'"').replace(b'src="app.js"', b'src="app.js?v=' + v + b'"')   # proxy can hand out an old copy
            csp = CSP.replace("style-src 'self'", "style-src 'self' 'nonce-%s'" % nonce)
            mt = re.search(r"(?:^|;)\s*pfm-theme=(light|dark)\b", self.headers.get("Cookie", ""))
            if mt:                                       # the light/dark toggle's choice: send the page already in it
                b = b.replace(b'<html lang="en">', b'<html lang="en" data-theme="' + mt.group(1).encode() + b'">', 1)
                b = b.replace(b'name="color-scheme" content="dark light"', b'name="color-scheme" content="' + mt.group(1).encode() + b'"', 1)
        elif name.startswith("vendor/"):
            cache = "private, max-age=604800"
        self._headers(200, MIME[os.path.splitext(name)[1]], len(b), None, csp, cache)
        if self.command != "HEAD":
            self.wfile.write(b)

    def _api(self, ep):
        m = self.command
        self._trk = []
        write = m in ("POST", "PUT")
        if write and not self._same_origin():
            raise Fail(403, "Cross-site request blocked.")
        if ADMIN:
            return self._admin_api(ep)
        tok = self._token()
        sess = get_session(tok, touch=ep not in ("sysinfo", "procs", "services", "term", "term/read", "net", "net/job"))   # polling doesn't keep you signed in
        # admin mode as the request came in, for the activity log: a one-change unlock has ended by the time it's logged
        self._act_admin = (("system" if sess.get("elev_sys") else "once" if sess.get("elev_once") else "timed")
                           if sess and elev_left(sess) else None)

        if ep == "state" and m in ("GET", "HEAD"):
            d = {"auth": bool(sess), "version": VERSION, "passwordSet": bool(auth_rec()),
                 "maxUpload": CFG["max_upload_mb"] << 20, "https": self._https(), "ca": bool(ca_cert())}
            if sess:
                d.update(csrf=sess["csrf"], home=rel_str(clean_rel(CFG["home"])), whole=WHOLE,
                         admin=elev_left(sess), adminOnce=bool(sess.get("elev_once")), adminSys=bool(sess.get("elev_sys")) and elev_left(sess) > 0, adminAvailable=os.path.exists(CFG["admin_socket"]))
            return self._json(200, d)

        if ep == "login" and m == "POST":
            d = self._body_json()
            ip = self._ip()
            if not auth_rec():
                raise Fail(403, "No password is set on the Pi yet. Run: sudo pi-manager-passwd")
            if not self._https():                                       # never take a password over plain http
                raise Fail(403, "Sign in over https:// only.")
            # One password check at a time: otherwise a burst of parallel guesses would all pass the
            # lockout check before the first miss is counted. Waiting requests re-check once it's their turn.
            if not login_gate.acquire(timeout=10):
                raise Fail(429, "Busy. Try again in a few seconds.", retry=5)
            try:
                wait = locked_for(ip)
                if wait > 0:
                    raise Fail(429, "Too many wrong passwords. Try again in %d s." % (int(wait) + 1), retry=int(wait) + 1)
                if password_ok(d.get("password")):
                    with lock:
                        fails.pop(ip, None)
                    end_session(tok)                                    # never reuse an old token
                    t, s = new_session(bool(d.get("remember")))
                    age = int(s["exp"] - time.time()) if s["remember"] else None
                    return self._json(200, {"ok": True, "csrf": s["csrf"]}, {"Set-Cookie": self._cookie(t, age)})
                note_fail(ip)
                log("failed login from", ip)
                time.sleep(0.5 + secrets.randbelow(500) / 1000.0)
                wait = locked_for(ip)
            finally:
                login_gate.release()
            if wait > 0:
                raise Fail(429, "Wrong password. Sign-in is locked for %d s." % (int(wait) + 1), retry=int(wait) + 1)
            raise Fail(401, "Wrong password.")

        if not sess:
            raise Fail(401, "Please sign in.", login=True)
        if write and not hmac.compare_digest(self.headers.get("X-PFM-CSRF", ""), sess["csrf"]):
            raise Fail(403, "Invalid security token. Reload the page.")
        self._sess = sess

        if ep == "activity" and m in ("GET", "HEAD"):
            try:
                limit = int(self._q("limit") or 25)
                page = max(1, int(self._q("page") or 1))
            except ValueError:
                raise Fail(400, "Bad request.")
            if limit not in (25, 50, 100):
                limit = 25
            items, total, size = act_read((page - 1) * limit, limit)
            return self._json(200, {"items": items, "total": total, "size": size, "page": page, "limit": limit,
                                    "pages": max(1, -(-total // limit)), "max": ACT_MAX, "me": act_who(sess["csrf"])})
        if ep == "activity/clear" and m == "POST":
            self._drain()
            if not elev_left(sess):
                raise Fail(403, "Clearing the activity log needs admin mode.")
            with act_lock:
                try:
                    os.unlink(ACT_FILE)
                except FileNotFoundError:
                    pass
            act_add("Cleared the activity log", self._ip(), self.headers.get("User-Agent", ""), act_who(sess["csrf"]), True, True,
                    self._act_admin, None, self._act_kind())
            log("activity log cleared from", self._ip())
            return self._json(200, {"ok": True})

        if ep == "logout" and m == "POST":
            self._drain()
            self._admin_lock(sess)
            term_close_session(_th(tok))
            end_session(tok)
            return self._json(200, {"ok": True}, {"Set-Cookie": self._cookie("", 0)})
        if ep == "admin/unlock" and m == "POST":
            return self._admin_unlock(sess)
        if ep == "admin/lock" and m == "POST":
            d = self._body_json()
            if d.get("once") is not True or sess.get("elev_once") or sess.get("elev_sys"):
                self._admin_lock(sess)                   # once: the page ending a one-change unlock; admin mode
            return self._json(200, {"ok": True, "admin": elev_left(sess)})   # unlocked for 10 minutes stays
        if ep == "versions/job" and os.path.exists(CFG["admin_socket"]):
            return self._to_admin(sess, elev=False)      # updates run in the root helper
        if ep in ("storage", "disk/layout", "image/status", "image/cancel", "image/dismiss", "ventoy/info", "ventoy/disk") and os.path.exists(CFG["admin_socket"]):
            try:
                return self._to_admin(sess, elev=bool(elev_left(sess)))    # read-only or stopping: no admin needed
            except Fail as f:
                if ep not in ("storage", "ventoy/info", "ventoy/disk") or f.code != 503:
                    raise
            return self._dispatch(ep)                    # helper not running: list what we can see ourselves
        if ep == "zip/jobs" and m in ("GET", "HEAD"):
            return self._zip_jobs_all()                  # this service's jobs plus the root service's
        if ep in ("zip/status", "zip/cancel", "zip/dismiss") and self._q("id") not in zips and os.path.exists(CFG["admin_socket"]):
            return self._to_admin(sess, elev=False)      # a zip started in admin mode runs in the root service
        if ep == "term" or ep.startswith("term/"):
            return self._term(ep, sess, _th(tok))       # terminals live in this service, also in admin mode
        if ep == "info" and m in ("GET", "HEAD"):
            return self._info(sess)
        if ep == "net/rule/preview" and m == "POST":
            return self._net_rule_preview()             # pure: turns the page's choice into ufw commands
        if ep in ("net", "net/upnp") and m in ("GET", "HEAD"):
            return self._net() if ep == "net" else self._net_upnp()      # read here, with the root helper's help
        if ep == "net/job" and os.path.exists(CFG["admin_socket"]):
            return self._to_admin(sess, elev=False)      # fixes run in the root service
        if elev_left(sess) and ep not in ("sysinfo", "procs", "services", "accounts", "versions/check", "versions/changes"):
            ends = m == "POST" and (sess.get("elev_sys") or (sess.get("elev_once") and ep in ONCE_ENDS))
            try:
                self._to_admin(sess)                     # admin mode: the root service does it
            finally:
                if ends:                                 # a one-change unlock that started a job (or any change with the
                    self._admin_lock(sess)               # system drives) ends right here, not when the page gets to it
        else:
            self._dispatch(ep)
        if self._trk:                                    # only once the reply went out in full
            flog_apply(self._trk)

    def _info(self, sess):
        """File details from whichever service can see the file, plus the history only this service keeps."""
        if elev_left(sess):
            c = self._admin_conn(self.path, "GET", 0, {"X-PFM-Elev": sess["elev"]})
            try:
                r = c.getresponse()
                code, d = r.status, json.loads(r.read() or b"{}")
            except (OSError, ValueError, http.client.HTTPException):
                raise Fail(503, "Admin mode isn't available right now.")
            finally:
                c.close()
        else:
            code, d = 200, self.info_data()
        if code == 200 and d.get("type") == "file":
            d["history"] = flog_info(d["path"], d.get("dev"), d.get("ino"), d.get("mtime"), d.get("bt"))
        return self._json(code, d)

    # -- admin mode, unprivileged side: pass the request to the root service over its unix socket
    def _admin_conn(self, path, method, length, extra):
        c = UnixHTTP(CFG["admin_socket"])
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for k in FWD_REQ:
                v = self.headers.get(k)
                if v is not None:
                    c.putheader(k, v)
            for k, v in extra.items():
                c.putheader(k, v)
            c.putheader("Content-Length", str(length))
            c.endheaders()
        except OSError:
            c.close()
            raise Fail(503, "Admin mode isn't available right now (the pi-manager-admin service isn't running).")
        return c

    def _admin_unlock(self, sess):
        d = self._body_json()
        once = d.get("once") is True
        system = d.get("system") is True
        body = json.dumps({"password": d.get("password"), "once": once or system, "system": system}).encode()
        c = self._admin_conn(CFG["prefix"] + "/api/admin/unlock", "POST", len(body), {"Content-Type": "application/json"})
        try:
            c.send(body)
            r = c.getresponse()
            res = json.loads(r.read() or b"{}")
        except (OSError, ValueError, http.client.HTTPException):
            raise Fail(503, "Admin mode isn't available right now.")
        finally:
            c.close()
        if r.status != 200 or not res.get("token"):
            raise Fail(r.status if r.status != 200 else 500, res.get("error", "Admin unlock failed."),
                       **{k: v for k, v in res.items() if k == "retry"})
        with lock:
            if system and elev_left(sess) and not sess.get("elev_once") and not sess.get("elev_sys"):
                sess["elev_keep"] = [sess["elev"], sess["elev_exp"]]    # admin mode was on: it carries on after the one change
            elif not system:
                sess.pop("elev_keep", None)
            sess["elev"], sess["elev_exp"] = res["token"], float(res["exp"])
            sess["elev_once"] = once or system
            sess["elev_sys"] = system
        log("admin mode unlocked", "with the system drives for one change" if system else "for one change" if once else "", "from", self._ip())
        return self._json(200, {"ok": True, "admin": elev_left(sess)})

    def _admin_lock(self, sess):
        with lock:
            t = sess.get("elev")
            elev_end(sess)                               # (a system-drive unlock gives back the admin mode that was on)
        if t:
            try:
                c = self._admin_conn(CFG["prefix"] + "/api/admin/lock", "POST", 0, {"X-PFM-Elev": t})
                c.getresponse().read()
                c.close()
            except (Fail, OSError, http.client.HTTPException):
                pass

    def _to_admin(self, sess, elev=True):
        n = self._clen()
        c = self._admin_conn(self.path, self.command, n, {"X-PFM-Elev": sess["elev"]} if elev else {})
        try:
            self._consumed = True
            left = n
            keep = self.command in ("POST", "PUT") and n <= 1 << 20 and "json" in (self.headers.get("Content-Type") or "")
            got = []
            while left > 0:
                b = self.rfile.read(min(1 << 20, left))
                if not b:
                    break
                c.send(b)
                if keep:
                    got.append(b)
                left -= len(b)
            if left:
                raise Fail(400, "The request arrived incomplete.")
            if keep:
                try:
                    self._act_body = json.loads(b"".join(got) or b"{}")
                except ValueError:
                    pass
            try:
                r = c.getresponse()
            except (OSError, http.client.HTTPException):
                raise Fail(503, "Admin mode isn't available right now.")
            stream = r.status == 200 and r.getheader("X-PFM-Stream") == "1" and r.getheader("Content-Length") is None
            length = None if stream else int(r.getheader("Content-Length") or 0)
            extra = {k: r.getheader(k) for k in FWD_RESP if r.getheader(k)}
            if r.status < 300 and r.getheader("X-PFM-Track"):
                try:
                    self._trk = [e for e in json.loads(r.getheader("X-PFM-Track")) if isinstance(e, dict)]
                except ValueError:
                    pass
            if r.status < 300 and r.getheader("X-PFM-Act"):
                try:
                    self._act = str(json.loads(r.getheader("X-PFM-Act")))[:300]
                except ValueError:
                    pass
            self._headers(r.status, r.getheader("Content-Type") or "application/octet-stream", length, extra)
            if self.command == "HEAD":
                return
            if stream:                                   # made as it's sent: pass it on until the root service ends it
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    self.wfile.write(b)
                return
            if self.command in ("POST", "PUT") and length <= 256 << 10 and "json" in (r.getheader("Content-Type") or ""):
                b = r.read(length)                       # small answers: keep a copy for the activity log
                self.wfile.write(b)
                try:
                    self._resp = json.loads(b or b"{}")
                except ValueError:
                    pass
                return
            left = length
            while left > 0:
                b = r.read(min(1 << 20, left))
                if not b:
                    break
                self.wfile.write(b)
                left -= len(b)
        finally:
            c.close()

    # -- admin mode, root side
    def _admin_api(self, ep):
        m = self.command
        REQ.sys = False
        if ep == "admin/unlock" and m == "POST":
            d = self._body_json()
            ip = self._ip()
            rec = _hash_rec(CFG["admin_file"])
            if not rec:
                raise Fail(403, "No admin password is set. Run: sudo pi-manager-passwd --admin")
            if not login_gate.acquire(timeout=10):
                raise Fail(429, "Busy. Try again in a few seconds.", retry=5)
            try:
                wait = admin_locked_for(ip)
                if wait > 0:
                    raise Fail(429, "Too many wrong admin passwords. Try again in %d s." % (int(wait) + 1), retry=int(wait) + 1)
                if password_ok(d.get("password"), rec):
                    with lock:
                        admin_fails.pop(ip, None)
                    t = secrets.token_urlsafe(32)
                    once = d.get("once") is True     # asked for by a pop-up: one change, then the page locks it again
                    system = d.get("system") is True  # the extra unlock for the system drives: always for one change
                    if system:                        # (one backup or one Apply), used up by it (see _admin_api)
                        once = True
                    exp = time.time() + (ONCE_SECONDS if once else ADMIN_MINUTES * 60)
                    with lock:
                        elev_tokens[_th(t)] = exp
                        for k in [k for k in sys_tokens if k not in elev_tokens]:
                            sys_tokens.discard(k)
                        if system:
                            sys_tokens.add(_th(t))
                    if system:
                        log("system drives unlocked for one change from", ip)
                    elif once:
                        log("admin mode unlocked for one change from", ip)
                    else:
                        log("admin mode unlocked for", ADMIN_MINUTES, "minutes from", ip)
                    return self._json(200, {"token": t, "exp": exp})
                admin_note_fail(ip)
                log("wrong admin password from", ip)
                time.sleep(1 + secrets.randbelow(500) / 1000.0)
                wait = admin_locked_for(ip)
            finally:
                login_gate.release()
            if wait > 0:
                raise Fail(429, "Wrong admin password. Admin unlock is locked for %d s." % (int(wait) + 1), retry=int(wait) + 1)
            raise Fail(403, "Wrong admin password.")
        if ep == "term/spawn" and m == "POST":
            return self._term_spawn_root()          # (checks admin mode for root shells itself)
        if ep in ("storage", "disk/layout", "image/status", "image/cancel", "image/dismiss", "ventoy/info", "ventoy/disk", "versions/job", "net/state", "net/job") and not elev_ok(self.headers.get("X-PFM-Elev", "")):
            return self._dispatch(ep)                  # listing drives and layouts, checking/stopping a write: no admin needed
        if ep in ("zip/status", "zip/cancel", "zip/jobs", "zip/dismiss"):   # only the signed-in file manager can reach this socket,
            return self._dispatch(ep)                  # and the job id is a random 64-bit value it was given
        t = self.headers.get("X-PFM-Elev", "")
        if not elev_ok(t):
            raise Fail(403, "Admin mode has ended. Unlock it again.", adminEnded=True)
        REQ.sys = sys_ok(t)
        if REQ.sys and m == "POST" and ep != "admin/lock":
            with lock:                                 # the system-drive unlock covers this one change: it ends now,
                elev_tokens.pop(_th(t), None)          # as it starts (a backup or an Apply carries on to the end;
                sys_tokens.discard(_th(t))             # only a new unlock lets anything else touch a system drive)
        if ep == "admin/lock" and m == "POST":
            self._drain()
            with lock:
                elev_tokens.pop(_th(t), None)
                sys_tokens.discard(_th(t))
            return self._json(200, {"ok": True})
        if ep in ("state", "login", "logout") or ep.startswith("admin/"):
            raise Fail(404, "Unknown request.")
        self._log_admin(ep)
        return self._dispatch(ep)

    def _log_admin(self, ep):
        if self.command in ("POST", "PUT") and ep not in ("upload/chunk", "zip/cancel", "zip/dismiss", "image/dismiss", "net/job", "versions/job", "isoimager/pick"):
            log("admin:", ep, "from", self._ip())

    def _dispatch(self, ep):
        m = self.command
        if m in ("GET", "HEAD"):
            fn = {"list": self.api_list, "download": self.api_download, "zipdl": self.api_zipdl, "info": self.api_info, "read": self.api_read,
                  "sysinfo": self.api_sysinfo, "zip/status": self.api_zip_status, "zip/jobs": self.api_zip_jobs, "unzip/info": self.api_unzip_info, "zip/formats": self.api_zip_formats, "procs": self.api_procs,
                  "services": self.api_services, "services/status": self.api_service_status,
                  "accounts": self.api_accounts, "storage": self.api_storage, "disk/layout": self.api_disk_layout,
                  "image/status": self.api_image_status,
                  "ventoy/info": self.api_ventoy_info, "ventoy/disk": self.api_ventoy_disk, "sdimg/info": self.api_sdimg_info, "isoimager/info": self.api_isoimg_info,
                  "versions/check": self.api_versions_check, "versions/job": self.api_versions_job, "versions/changes": self.api_versions_changes,
                  "net/state": self.api_net_state, "net/job": self.api_net_job}.get(ep)
            if fn:
                return fn()
        if m == "PUT" and ep == "upload/chunk":
            return self.api_chunk()
        if m == "POST":
            fn = {"save": self.api_save, "mkdir": self.api_mkdir, "mkfile": self.api_mkfile, "delete": self.api_delete,
                  "rename": self.api_rename, "chmod": self.api_chmod, "chown": self.api_chown, "upload/start": self.api_up_start,
                  "upload/finish": self.api_up_finish, "upload/cancel": self.api_up_cancel,
                  "zip/start": self.api_zip_start, "zipdl/prepare": self.api_zipdl_prepare, "move": self.api_move, "unzip/start": self.api_unzip_start, "unzip/info": self.api_unzip_info, "zip/cancel": self.api_zip_cancel, "zip/dismiss": self.api_zip_dismiss, "procs/signal": self.api_signal,
                  "services/action": self.api_service_action, "storage/mount": self.api_storage_mount,
                  "storage/unmount": self.api_storage_unmount, "storage/eject": self.api_storage_eject,
                  "storage/bootfix": self.api_storage_bootfix,
                  "disk/table": self.api_disk_table, "disk/create": self.api_disk_create, "disk/delete": self.api_disk_delete,
                  "disk/format": self.api_disk_format, "disk/flag": self.api_disk_flag, "disk/resize": self.api_disk_resize, "disk/apply": self.api_disk_apply,
                  "image/cancel": self.api_image_cancel, "image/dismiss": self.api_image_dismiss,
                  "ventoy/download": self.api_ventoy_download, "ventoy/start": self.api_ventoy_start, "sdimg/start": self.api_sdimg_start, "isoimager/start": self.api_isoimg_start,
                  "isoimager/pick": self.api_isoimg_pick,
                  "versions/refresh": self.api_versions_refresh, "versions/update": self.api_versions_update, "versions/install": self.api_versions_install, "versions/sdimager": self.api_versions_sdimager, "versions/isoimager": self.api_versions_isoimager,
                  "versions/ventoy": self.api_versions_ventoy, "versions/self": self.api_versions_self, "net/fix": self.api_net_fix, "net/rule": self.api_net_rule,
                  "net/job": lambda d: self._json(200, self._job_dismiss(net_job, d)),
                  "versions/job": lambda d: self._json(200, self._job_dismiss(upd_job, d))}.get(ep)
            if fn:
                return fn(self._body_json())
        raise Fail(404, "Unknown request.")

    # -- terminal (unprivileged side)
    def _term_get(self, d, sk):
        t = terms.get(str(d.get("id") or ""))
        if not t or not hmac.compare_digest(t.sk, sk):
            raise Fail(404, "That terminal has closed.", gone=True)
        return t

    def _term(self, ep, sess, sk):
        m = self.command
        if not CFG["terminal"]:
            self._drain()
            raise Fail(404, "The terminal is turned off (\"terminal\": false in " + CONFIG_FILE + ").", off=True)
        if m == "GET" and not hmac.compare_digest(self.headers.get("X-PFM-CSRF", ""), sess["csrf"]):
            raise Fail(403, "Invalid security token. Reload the page.")      # terminal output is never readable cross-site
        if ep == "term" and m == "GET":
            with lock:
                mine = sorted((t for t in terms.values() if t.sk == sk), key=lambda t: t.started)
            pw = pwd.getpwuid(os.getuid())
            return self._json(200, {"terms": [t.public() for t in mine], "user": pw.pw_name, "host": socket.gethostname(),
                                    "rootAvailable": os.path.exists(CFG["admin_socket"]), "sudoBlocked": _nnp()})
        if ep == "term/read" and m == "GET":
            t = self._term_get({"id": self._q("id")}, sk)
            try:
                frm = int(self._q("from") or 0)
            except ValueError:
                frm = 0
            now = time.time()
            for x in list(terms.values()):              # the page is open: all your terminals count as watched
                if x.sk == sk:
                    x.t_seen = now
            data, end, skipped, alive = t.read(frm, 20)
            self._headers(200, "application/octet-stream", len(data),
                          {"X-PFM-Next": end, "X-PFM-Skipped": skipped, "X-PFM-Alive": int(alive),
                           "X-PFM-Write": int(alive and (not t.root or bool(elev_left(sess))))})
            self.wfile.write(data)
            return
        if m != "POST":
            raise Fail(404, "Unknown request.")
        d = self._body_json()
        if ep == "term/open":
            cols, rows = _size(d)
            root = bool(d.get("root"))
            with lock:
                if len([t for t in terms.values() if t.sk == sk and t.alive]) >= TERM_PER_SESSION:
                    raise Fail(429, "You already have %d terminals open. Close one first." % TERM_PER_SESSION)
                if len([t for t in terms.values() if t.alive]) >= TERM_TOTAL:
                    raise Fail(429, "Too many terminals are open on the Pi right now.")
            # no folder given (the Terminal tab's own buttons): the shell's home folder, like a new SSH login
            cwd = _abs_dir(d.get("p")) if isinstance(d.get("p"), str) else ""
            if root:
                if not elev_left(sess):
                    raise Fail(403, "A root terminal needs admin mode. Unlock admin first.", admin=True)
                fd, hold, how = self._term_spawn_via_admin(sess, cols, rows, cwd)
                t = term_start(Term(fd, sk, True, hold=hold, how=how))
                log("root terminal opened from", self._ip())
            else:
                pw = pwd.getpwuid(os.getuid())
                t = None
                if os.path.exists(CFG["admin_socket"]):
                    # started by the admin helper as its own systemd unit, outside this service's
                    # restrictions, so sudo works like it does over SSH
                    try:
                        fd, hold, how = self._term_spawn_via_admin(sess, cols, rows, cwd, user=True)
                        t = Term(fd, sk, False, hold=hold, how=how)
                    except Fail as f:
                        log("terminal: the admin helper couldn't start it (%s); starting it here instead" % f.msg)
                if t is None:
                    try:
                        fd, proc = _spawn_here(os.getuid(), cwd, cols, rows)
                    except OSError as e:
                        raise Fail(500, "Couldn't start a shell: " + os_msg(e) + ".")
                    t = Term(fd, sk, False, proc=proc, how="here")
                hint = "\x1b[2mTerminal on %s as %s." % (socket.gethostname(), pw.pw_name)
                if t.how == "here" and _nnp():
                    hint += " sudo can't work in this one (the admin helper isn't running); a root terminal needs admin unlock."
                t.add((hint + "\x1b[0m\r\n").encode())
                term_start(t)
            t.cols, t.rows = cols, rows
            return self._json(200, t.public())
        t = self._term_get(d, sk)
        if ep == "term/write":
            data = d.get("data")
            if not isinstance(data, str) or len(data) > 65536:
                raise Fail(400, "Bad input.")
            if t.root and not elev_left(sess):
                raise Fail(403, "Admin mode has ended, so this root terminal is view-only. Unlock admin to type in it again.",
                           admin=True, viewOnly=True)
            if not t.alive or not t.write(data.encode("utf-8", "replace")):
                raise Fail(409, "The terminal isn't taking input (it may have ended).")
            return self._json(200, {"ok": True})
        if ep == "term/resize":
            cols, rows = _size(d)
            t.resize(cols, rows)
            return self._json(200, {"ok": True})
        if ep == "term/close":
            term_close(t)
            with lock:
                terms.pop(t.id, None)
            return self._json(200, {"ok": True})
        raise Fail(404, "Unknown request.")

    def _term_spawn_via_admin(self, sess, cols, rows, cwd, user=False):
        body = json.dumps({"cols": cols, "rows": rows, "cwd": cwd, "user": user}).encode()
        req = ("POST %s/api/term/spawn HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
               "X-PFM-Elev: %s\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
               % (CFG["prefix"], "" if user else sess.get("elev", ""), len(body))).encode() + body
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(30)
        fds = []
        try:
            s.connect(CFG["admin_socket"])
            s.sendall(req)
            data, fds = _recv_fds(s, 2)
        except OSError:
            for fd in fds:
                os.close(fd)
            raise Fail(503, "Admin mode isn't available right now (the pi-manager-admin service isn't running).")
        finally:
            s.close()
        head, _, raw = data.partition(b"\r\n\r\n")
        try:
            code = int(head.split(None, 2)[1])
            res = json.loads(raw or b"{}")
        except (IndexError, ValueError):
            code, res = 500, {}
        if code != 200 or not fds:
            for fd in fds:
                os.close(fd)
            raise Fail(code if code != 200 else 500, res.get("error", "Couldn't start the root terminal."),
                       **{k: v for k, v in res.items() if k == "adminEnded"})
        return fds[0], (fds[1] if len(fds) > 1 else None), res.get("how", "")

    # -- terminal (root side): start a root shell on a new pty and hand the pty to the file manager
    def _term_spawn_root(self):
        d = self._body_json()
        cols, rows = _size(d)
        user = d.get("user") is True
        if user:
            uid = int(CFG["svc_uid"])              # only ever the file manager's own user: no admin needed,
            if uid <= 0:                            # it's the same user the file manager already runs as
                raise Fail(400, "No service user is configured.")
        else:
            if not elev_ok(self.headers.get("X-PFM-Elev", "")):
                raise Fail(403, "Admin mode has ended. Unlock it again.", adminEnded=True)
            uid = 0
        pw = pwd.getpwuid(uid)
        cwd = d.get("cwd") if isinstance(d.get("cwd"), str) and os.path.isabs(d.get("cwd")) else ""
        if not (cwd and os.path.isdir(cwd)):
            cwd = pw.pw_dir if os.path.isdir(pw.pw_dir) else "/"
        sysrun = next((x for x in ("/usr/bin/systemd-run", "/bin/systemd-run") if os.access(x, os.X_OK)), None)
        if sysrun and os.path.isdir("/run/systemd/system"):
            # its own unit: a normal root shell, outside this helper's restrictions (network, capabilities)
            m, sl = os.openpty()
            try:
                _winsize(sl, cols, rows)
                if uid:
                    os.fchown(sl, uid, -1)
                env = _shell_env(pw)
                args = [sysrun, "--quiet", "--collect", "--unit=pfm-%s-terminal-%s" % ("user" if uid else "root", secrets.token_hex(4)),
                        "--description=Pi-Manager %s terminal" % ("user" if uid else "root"), "-p", "TTYPath=" + os.ttyname(sl),
                        "-p", "StandardInput=tty-force", "-p", "StandardOutput=tty", "-p", "StandardError=tty",
                        "-p", "TTYVHangup=yes", "-p", "WorkingDirectory=" + cwd,
                        # when the shell ends, only the shell's own unit process is stopped: tmux, screen and nohup
                        # programs started from it keep running (as after closing an SSH session)
                        "-p", "KillMode=process"]
                if uid:
                    args += ["-p", "User=" + pw.pw_name]
                args += ["--setenv=%s=%s" % kv for kv in sorted(env.items())]
                args += [_login_shell(pw), "-l"]
                r = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   timeout=20, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "SYSTEMD_COLORS": "0"})
                if r.returncode:
                    raise Fail(500, "Couldn't start the terminal: " + (r.stdout.decode("utf-8", "replace").strip()[-300:] or "systemd-run failed") + ".")
            except Exception:
                os.close(m)
                os.close(sl)
                raise
            fds, how = [m, sl], "systemd"          # the file manager keeps sl open until systemd has opened the tty
        else:
            m, proc = _spawn_here(uid, cwd, cols, rows)   # no systemd: runs inside this helper's restrictions
            threading.Thread(target=proc.wait, daemon=True).start()
            fds, how = [m], "helper"
        if not uid:
            log("admin: root terminal started (%s) from" % how, self._ip())
        b = json.dumps({"ok": True, "how": how}).encode()
        head = ("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(b)).encode()
        try:
            self.request.sendmsg([head + b], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("%di" % len(fds), *fds))])
        finally:
            for fd in fds:
                os.close(fd)
        self.close_connection = True

    # -- storage
    def api_storage(self):
        return self._json(200, {"disks": disks(), "tools": fs_tools(), "fsNames": FS_NAMES, "labelMax": LABEL_MAX,
                                "flags": FLAGS, "root": ADMIN, "busy": dict(disk_busy), "bootCopy": boot_from_copy(),
                                "bootGuard": dict(boot_guard_note) or None})

    def api_storage_bootfix(self, d):
        found = boot_from_copy()
        if not found:
            return self._json(200, {"ok": True, "already": True, "msg": "The Pi's boot files already come from the drive it runs from."})
        msgs = [boot_move(b) for b in found]
        boot_guard_note.clear()
        return self._json(200, {"ok": True, "msg": " ".join(msgs)})

    def _part_of(self, disk, d):
        try:
            n = int(d.get("partn"))
        except (TypeError, ValueError):
            raise Fail(400, "Choose a partition.")
        for p in disk["parts"]:
            if p["partn"] == n:
                return p
        raise Fail(404, "That partition isn't there any more.", refresh=True)

    def api_storage_mount(self, d):
        disk = disk_for_change(d, destructive=False, sys=True)
        p = self._part_of(disk, d)
        if p["mounts"]:
            return self._json(200, {"ok": True, "mountpoint": p["mounts"][0], "already": True})
        if not p.get("fstype"):
            raise Fail(400, "%s has no file system to mount. Format it in the Partition Manager first." % p["name"])
        if p["fstype"] in ("swap", "LVM2_member", "linux_raid_member", "crypto_LUKS"):
            raise Fail(400, "%s holds %s, which isn't a normal file system." % (p["name"], p["fstype"]))
        root, mp = mount_point_for(p)
        os.makedirs(root, mode=0o755, exist_ok=True)
        made = not os.path.exists(mp)
        os.makedirs(mp, mode=0o755, exist_ok=True)
        code, out = run_root(["mount"] + mount_options(p["fstype"]) + [p["path"], mp], ok=None, timeout=120)
        if code:
            if made:
                _rm_mountdir(mp)
            raise Fail(500, "Couldn't mount %s: %s" % (p["name"], out.strip()[-300:] or "mount failed"))
        log("admin: mounted", p["path"], "at", mp, "from", self._ip())
        return self._json(200, {"ok": True, "mountpoint": mp})

    def api_storage_unmount(self, d):
        disk = disk_for_change(d, destructive=False, sys=True)
        p = self._part_of(disk, d)
        if not p["mounts"]:
            return self._json(200, {"ok": True, "already": True})
        _unmount_all({"name": disk["name"], "mounts": [], "parts": [p]})
        log("admin: unmounted", p["path"], "from", self._ip())
        return self._json(200, {"ok": True})

    def api_storage_eject(self, d):
        disk = disk_for_change(d, destructive=False)
        _claim(disk["name"], "being removed")
        try:
            _unmount_all(disk)
            run_root(["sync"], ok=None)
            powered = False
            if disk["kind"] in ("usb", "sata", "disk"):
                if tool("udisksctl"):
                    powered = run_root(["udisksctl", "power-off", "-b", disk["path"], "--no-user-interaction"], ok=None)[0] == 0
                if not powered and os.path.exists("/sys/block/%s/device/delete" % disk["name"]):
                    powered = run_root(["sh", "-c", 'echo 1 > "/sys/block/$1/device/delete"', "sh", disk["name"]], ok=None)[0] == 0
        finally:
            _release(disk["name"])
        log("admin: safely removed", disk["path"], "from", self._ip())
        return self._json(200, {"ok": True, "poweredOff": powered})

    # -- partition manager
    def api_disk_layout(self):
        disk = disk_for_change({"dev": self._q("dev"), "fp": self._q("fp")}, destructive=False, sys=True, read=True)
        return self._json(200, dict(parted_info(disk["path"]), flagNames=FLAGS))

    def _change(self, d, what, fn):
        disk = disk_for_change(d, sys=True)
        _claim(disk["name"], what)
        try:
            (_unmount_user if disk["protect"] else _unmount_all)(disk)
            res = fn(disk) or {}
        finally:
            _release(disk["name"])
        log("admin:", what, disk["path"], "from", self._ip())
        res.setdefault("ok", True)
        return self._json(200, res)

    def api_disk_table(self, d):
        return self._change(d, "new %s partition table on" % str(d.get("table")).upper(), lambda disk: pm_op(disk, dict(d, op="table")))

    def api_disk_create(self, d):
        return self._change(d, "new partition on", lambda disk: pm_op(disk, dict(d, op="create")))

    def api_disk_delete(self, d):
        return self._change(d, "deleted a partition on", lambda disk: pm_op(disk, dict(d, op="delete")))

    def api_disk_format(self, d):
        return self._change(d, "formatted %s on" % d.get("fs"), lambda disk: pm_op(disk, dict(d, op="format")))

    def api_disk_resize(self, d):
        return self._change(d, "resized a partition on", lambda disk: pm_op(disk, dict(d, op="resize")))

    def api_disk_flag(self, d):
        disk = disk_for_change(d, destructive=False, sys=True)
        _claim(disk["name"], "changing a flag")
        try:
            pm_op(disk, dict(d, op="flag"))
        finally:
            _release(disk["name"])
        log("admin: flag", d.get("flag"), "on" if d.get("on") else "off", "for", disk["path"], d.get("partn"), "from", self._ip())
        return self._json(200, {"ok": True})

    def api_disk_apply(self, d):
        """The Partition Manager's queue, like GParted: every change in order, after one confirmation. Stops at the first
        one that fails and says how many were done. A new partition's number, as the page guessed it, is mapped to the
        real one for the changes after it."""
        ops = d.get("ops")
        if not isinstance(ops, list) or not 1 <= len(ops) <= 40 or any(not isinstance(o, dict) or o.get("op") not in PM_OPS for o in ops):
            raise Fail(400, "Bad request.")
        disk = disk_for_change(d, sys=True)
        _claim(disk["name"], "applying %d change%s" % (len(ops), "" if len(ops) == 1 else "s"))
        done, nmap, results = 0, {}, []
        try:
            (_unmount_user if disk["protect"] else _unmount_all)(disk)
            for o in ops:
                o = dict(o)
                if "partn" in o:
                    try:
                        o["partn"] = nmap.get(int(o["partn"]), int(o["partn"]))
                    except (TypeError, ValueError):
                        raise Fail(400, "Bad request.")
                cur = find_disk(disk["name"])
                if not cur:
                    raise Fail(404, "The drive went away.")
                try:
                    r = pm_op(cur, o) or {}
                except Fail as f:
                    f.extra.update(done=done, step=done + 1)
                    f.msg = "Change %d of %d (%s) failed: %s" % (done + 1, len(ops), PM_OPS[o["op"]], f.msg)
                    raise
                if o["op"] == "create" and "want" in o and r.get("partn"):
                    try:
                        nmap[int(o["want"])] = r["partn"]
                    except (TypeError, ValueError):
                        pass
                results.append(r)
                done += 1
                log("admin: partition queue", "%d/%d" % (done, len(ops)), PM_OPS[o["op"]], disk["path"], "from", self._ip())
        finally:
            _release(disk["name"])
        return self._json(200, {"ok": True, "done": done, "results": results})

    # -- jobs in the root helper (Ventoy, SD Imager)
    def api_image_status(self):
        jid = self._q("id")
        if jid:
            j = images.get(jid)
            if not j:
                raise Fail(404, "Unknown job.")
            return self._json(200, image_job_public(j))
        return self._json(200, {"jobs": [image_job_public(j) for j in images.values()]})

    def api_image_cancel(self, d):
        j = images.get(str(d.get("id") or ""))
        if not j:
            raise Fail(404, "Unknown job.")
        if j.get("kind") == "ventoy" and j["state"] == "running":
            raise Fail(409, "Setting up Ventoy can't be stopped part-way (it takes about a minute). Let it finish.")
        if j.get("kind") in ("sdimg", "isoimager") and j["state"] == "running":
            sdimg_stop(j)                                # (the same for ISOImager: SIGTERM to its unit, it cleans up)
            return self._json(200, {"ok": True})
        j["cancel"] = True
        return self._json(200, {"ok": True})

    def api_image_dismiss(self, d):
        j = images.get(str(d.get("id") or ""))
        if not j:
            raise Fail(404, "Unknown job.")
        if j["state"] == "running":
            raise Fail(409, "That job is still running.")
        j["dismissed"] = True                            # no longer shown in Activity, on any device
        return self._json(200, {"ok": True})

    # -- ISOImager
    def api_isoimg_info(self):
        return self._json(200, dict(isoimg_info(True, self._q("fresh") == "1"), drives=optical_drives(), multi=isoimg_multi()))

    def api_isoimg_pick(self, d):
        """The Create tab's picker: what the ticked items come to (checked here, never taken from the page)."""
        out_parts = None
        if str(d.get("p") or "").strip() or str(d.get("name") or "").strip():
            out_parts = clean_rel(d.get("p")) + [str(d.get("name") or "").strip()]
        r = iso_pick(d.get("items"), out_parts)
        return self._json(200, {"items": [rel_str(x) for x in r["items"]], "base": rel_str(r["base"]), "folder": r["folder"],
                                "files": r["files"], "dirs": r["dirs"], "bytes": r["bytes"], "capped": r["capped"],
                                "unreadable": r["unreadable"], "clash": r["clash"], "multi": isoimg_multi()})

    def api_isoimg_start(self, d):
        if not ADMIN:
            raise Fail(403, "ISOImager needs admin mode. Unlock admin first.")
        if not os.access(ISOIMG_BIN, os.X_OK):
            raise Fail(501, "ISOImager isn't installed. Install it from the dashboard (Versions) or the button on this page.", noAdmin=True)
        op = str(d.get("op") or "")
        if op not in ISOIMG_OPS:
            raise Fail(400, "Unknown job.")
        opts, pos, disk, disk2, src, dest, extra = [], [], None, None, "", None, {}
        if op == "write":
            iso, parts = _iso_file(d.get("iso"), "an ISO", (".iso",))
            chk = _iso_check_arg(d, "check", "the checksum file")
            disk = _sdimg_disk(d, write=True)            # never a protected drive; type its name; not read-only
            opts.append("--yes")
            if chk:
                opts += ["--check", chk]
            if not d.get("verify", True):
                opts.append("--no-verify")
            tmp = clean_rel(d.get("tempdir")) if str(d.get("tempdir") or "").strip() else None
            if tmp:
                os.close(open_dir(tmp))
                opts += ["--tempdir", os.path.join(ROOT, *tmp)]
            pos = [iso, disk["path"]]
            src, dest = "/" + "/".join(parts), disk["name"]
            extra["isoSize"] = os.path.getsize(iso)
        elif op == "verify":
            iso, parts = _iso_file(d.get("iso"), "an ISO", (".iso",))
            chk = _iso_check_arg(d, "check", "the checksum file")
            pos = [iso] + ([chk] if chk else [])
            if str(d.get("sig") or "").strip():
                opts += ["--sig", _iso_file(d.get("sig"), "the signature")[0]]
            if str(d.get("key") or "").strip():
                opts += ["--key", _iso_file(d.get("key"), "the public key")[0]]
            fpr = re.sub(r"\s+", "", str(d.get("fpr") or ""))
            if fpr:
                if not ISO_FPR_RE.match(fpr):
                    raise Fail(400, "A key fingerprint is 16 to 40 hex digits (spaces are fine).")
                opts += ["--fingerprint", fpr.upper()]
            if d.get("files"):
                opts.append("--files")
            if d.get("dev"):
                disk2 = _sdimg_disk(d, write=False)
                if disk2["protect"]:
                    raise Fail(403, "%s can't be used here: %s." % (disk2["name"], disk2["protect"]), noAdmin=True)
                pos.append(disk2["path"])
            src = "/" + "/".join(parts)
            extra["isoSize"] = os.path.getsize(iso)
        elif op == "create":
            out, oparts = _iso_out(d)
            items = d.get("items") if d.get("items") is not None else [d.get("src")]   # (a page from before 2.27.0: one folder)
            pk = iso_pick(items, oparts, count=False)
            label = str(d.get("label") or "").strip()
            if label:
                if len(label) > 32 or re.search(r"[\x00-\x1f\x7f]", label):
                    raise Fail(400, "The disc label can have up to 32 characters.")
                opts += ["--label", label]
            if not d.get("boot", True):
                opts.append("--no-boot")
            if d.get("overwrite"):
                opts.append("--overwrite")
            mo, ins = iso_create_inputs(pk, bool(d.get("whole")))
            opts += mo
            pos = ins + [out]
            src = "/" + rel_str(pk["items"][0]) if len(pk["items"]) == 1 else "%d items in /%s" % (len(pk["items"]), rel_str(pk["base"]))
            dest = "/" + "/".join(oparts)
            extra["env"] = _iso_owner_env(oparts)
        else:
            drv = _iso_rom(d)
            out, oparts = _iso_out(d)
            if d.get("rescue"):
                opts.append("--rescue")
                extra["rescue"] = True
            if not d.get("verify", True):
                opts.append("--no-verify")
            if d.get("overwrite"):
                opts.append("--overwrite")
            pos = [drv["path"], out]
            disk = {"name": drv["name"]}
            src, dest = drv["name"], "/" + "/".join(oparts)
            extra["discSize"] = drv["size"]
            extra["env"] = _iso_owner_env(oparts)
        for dk in (disk, disk2):
            if dk:
                _claim(dk["name"], "ISOImager is using it")
        argv = [op] + opts + ["--"] + pos
        jid = secrets.token_hex(8)
        j = dict({"id": jid, "kind": "isoimager", "op": op, "dev": disk and disk["name"], "dev2": disk2 and disk2["name"], "src": src,
                  "dest": dest, "state": "running", "phase": "Starting…", "done": 0, "total": 0, "written": 0, "speed": 0, "steps": 0,
                  "warnings": [], "error": None, "verify": False, "sha256": None, "cancel": False, "log": "", "pct": None,
                  "unit": "pfm-isoimager-" + jid, "started": time.time(), "ended": None, "argv": argv}, **extra)
        with lock:
            image_prune(time.time())
            images[jid] = j
        log("admin: isoimager", op, src, "from", self._ip())
        threading.Thread(target=isoimg_run, args=(j,), daemon=True).start()
        return self._json(200, image_job_public(j))

    # -- SD Imager
    def api_sdimg_info(self):
        return self._json(200, sdimg_info(True, self._q("fresh") == "1"))

    def api_sdimg_start(self, d):
        if not ADMIN:
            raise Fail(403, "SD Imager needs admin mode. Unlock admin first.")
        if not os.access(SDIMG_BIN, os.X_OK):
            raise Fail(501, "SD Imager isn't installed. Install it from the dashboard (Versions) or the button on this page.", noAdmin=True)
        op = str(d.get("op") or "")
        if op not in SDIMG_OPS:
            raise Fail(400, "Unknown job.")
        argv, disk, disk2, src, dest = [op], None, None, "", None
        if op == "backup":
            disk = _sdimg_disk(d, write=False)
            folder = clean_rel(d.get("p"))
            name = clean_name(str(d.get("name") or ""))
            if not name.lower().endswith(".img"):
                raise Fail(400, "The backup's name should end in .img.")
            if folder:
                fd = open_dir(folder)
                os.close(fd)
            out = os.path.join(ROOT, *(folder + [name]))
            comp = str(d.get("compress") or "")
            if comp not in ("", "gz", "xz", "zstd"):
                raise Fail(400, "Compression should be none, gz, xz or zstd.")
            argv += [disk["path"], out, "--extra", _sdimg_extra(d), "--yes"]
            if comp:
                argv += ["--compress", comp]
            if not d.get("compare", True):
                argv.append("--no-compare")
            if d.get("autoexpand"):
                argv.append("--autoexpand")
            if d.get("overwrite"):
                argv.append("--overwrite")
            src, dest = disk["name"], "/" + "/".join(folder + [name]) + ({"gz": ".gz", "xz": ".xz", "zstd": ".zst"}.get(comp, ""))
        elif op == "restore":
            img, parts = _sdimg_file(d.get("img"), SDIMG_IMG_EXT, "an image")
            disk = _sdimg_disk(d, write=True)
            argv += [img, disk["path"], "--yes"]
            if d.get("expand", True):
                argv.append("--expand")
            if not d.get("verify", True):
                argv.append("--no-verify")
            src, dest = "/" + "/".join(parts), disk["name"]
        elif op == "shrink":
            img, parts = _sdimg_file(d.get("img"), (".img",), "an image")
            argv += [img, "--extra", _sdimg_extra(d), "--yes"]
            if d.get("autoexpand"):
                argv.append("--autoexpand")
            src = "/" + "/".join(parts)
        else:
            img, parts = _sdimg_file(d.get("img"), SDIMG_IMG_EXT, "an image")
            argv.append(img)
            if d.get("dev"):
                disk2 = _sdimg_disk(d, write=False)
                argv.append(disk2["path"])
            src = "/" + "/".join(parts)
        for dk in (disk, disk2):
            if dk:
                _claim(dk["name"], "SD Imager is using it")
        jid = secrets.token_hex(8)
        j = {"id": jid, "kind": "sdimg", "op": op, "dev": disk and disk["name"], "dev2": disk2 and disk2["name"], "src": src, "dest": dest,
             "state": "running", "phase": "Starting…", "done": 0, "total": 0, "written": 0, "speed": 0, "steps": 0, "warnings": [],
             "error": None, "verify": False, "sha256": None, "cancel": False, "log": "", "unit": "pfm-sdimager-" + jid,
             "started": time.time(), "ended": None, "argv": argv}
        with lock:
            image_prune(time.time())
            images[jid] = j
        log("admin: sdimager", " ".join(argv[:3]), "from", self._ip())
        threading.Thread(target=sdimg_run, args=(j,), daemon=True).start()
        return self._json(200, image_job_public(j))

    # -- Ventoy
    def api_ventoy_info(self):
        return self._json(200, ventoy_info())

    def api_ventoy_download(self, d):
        if not ADMIN:
            raise Fail(403, "Adding Ventoy needs admin mode. Unlock admin first.")
        ok, why = ventoy_support()
        if not ok:
            raise Fail(400, why, noAdmin=True)
        with lock:
            j = ventoy_dl.get("job")
            if j and j["state"] == "running":
                raise Fail(409, "Ventoy is already being downloaded.")
            j = ventoy_dl["job"] = {"state": "running", "phase": "starting", "done": 0, "total": VENTOY_PIN["size"],
                                    "error": None, "started": time.time(), "ended": None}
        log("admin: downloading Ventoy", VENTOY_PIN["version"], "from", self._ip())
        threading.Thread(target=ventoy_download_run, args=(j,), daemon=True).start()
        return self._json(200, ventoy_info())

    # -- versions and updates
    def api_versions_changes(self):
        what = self._q("what")
        if what in GH_TOOLS:
            repo = GH_TOOLS[what]["repo"]
            inst = tool_installed(what)
        elif what == "self":
            repo, inst = UPDATE_REPO, VERSION
        else:
            raise Fail(400, "Bad request.")
        only = self._q("version")
        if only and not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\Z", only):
            raise Fail(400, "Bad version.")
        return self._json(200, dict(gh_changes(repo, inst, self._q("fresh") == "1", only or None), repo=repo, installed=inst))

    def api_versions_check(self):
        pk = packages_state()
        vt = ventoy_installed()
        latest, err = ventoy_latest()
        sup, why = ventoy_support()
        fresh = self._q("fresh") == "1"
        pv, purl, perr = pm_latest(fresh)
        su = self_update_status()
        if su and su.get("state") == "done" and _vtuple(str(su.get("version") or "0.0.0")) <= _vtuple(VERSION):   # it worked: nothing to say
            su = None
        return self._json(200, {"fileManager": VERSION, "self": {"latest": pv, "url": purl, "error": perr, "repo": UPDATE_REPO,
                                                                 "newer": bool(pv and _vtuple(pv) > _vtuple(VERSION)),
                                                                 "last": su and {k: su.get(k) for k in ("version", "state", "rc", "started", "ended", "log")}},
                                "packages": pk, "listsTime": apt_lists_time(), "sdimager": sdimg_info(True, fresh),
                                "isoimager": isoimg_info(True, fresh),
                                "sizes": install_sizes(pk, bool(sup and not vt)),
                                "ventoy": {"installed": vt and vt["version"], "latest": latest, "error": err, "supported": sup,
                                           "newer": bool(vt and latest and _vtuple(latest) > _vtuple(vt["version"]))}})

    def _upd_start(self, kind, fn, **extra):
        if not ADMIN:
            raise Fail(403, "Updating needs admin mode. Unlock admin first.")
        with lock:
            j = upd_job.get("job")
            if j and j["state"] == "running":
                raise Fail(409, "An update is already running. Wait for it to finish.")
            if ventoy_dl.get("job", {}).get("state") == "running":
                raise Fail(409, "Ventoy is being downloaded. Wait for it to finish.")
            j = upd_job["job"] = dict({"id": secrets.token_hex(8), "kind": kind, "state": "running", "phase": "Starting…", "error": None,
                                       "log": "", "started": time.time(), "ended": None, "step": "check", "item": None, "pct": None,
                                       "done": None, "total": None, "itemsDone": []}, **extra)
        log("admin: update", kind, extra.get("pkgs") or extra.get("version") or "", "from", self._ip())
        threading.Thread(target=_upd_run, args=(j, fn), daemon=True).start()
        return self._json(200, self._upd_public(j))

    def _upd_public(self, j):
        return {k: j.get(k) for k in ("id", "kind", "state", "phase", "error", "log", "pkgs", "version", "started", "ended", "dismissed",
                                      "step", "item", "pct", "done", "total", "items", "itemsDone")}

    def api_versions_refresh(self, d):
        return self._upd_start("refresh", apt_refresh_run, items=[])

    def api_versions_update(self, d):
        """Update packages; with Update all (since 2.27.7) also Ventoy, SD Imager, ISOImager and Pi-Manager, each given
        as the version the page showed. One job does them in that order, and Pi-Manager always last: its setup
        restarts the site, so everything else is finished first. If one fails, the job stops there (so Pi-Manager
        isn't updated after something that failed)."""
        pk = d.get("pkgs") or []
        names = set(_pkg_names())
        if not isinstance(pk, list) or any(not isinstance(x, str) or x not in names for x in pk):
            raise Fail(400, "Choose packages from the list.")
        pk = sorted(set(pk))
        want = {}
        for key in ("ventoy", "sdimager", "isoimager", "self"):
            v = d.get(key)
            if v is None or v is False:
                continue
            v = str(v)
            if not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\Z", v):
                raise Fail(400, "Bad version.")
            want[key] = v
        if not pk and not want:
            raise Fail(400, "Choose packages from the list.")
        if not want:                                     # packages only, as before
            return self._upd_start("upgrade", apt_upgrade_run, pkgs=pk, items=["apt"])
        if "ventoy" in want:
            ok, why = ventoy_support()
            if not ok:
                raise Fail(400, why, noAdmin=True)
            cur = ventoy_installed()
            if not cur or _vtuple(want["ventoy"]) <= _vtuple(cur["version"]):
                raise Fail(400, "Ventoy %s is already the one in use." % (cur["version"] if cur else "\u2014"), noAdmin=True, refresh=True)
        if "sdimager" in want:
            inst = sdimg_version(SDIMG_BIN) if os.access(SDIMG_BIN, os.X_OK) else None
            if not inst or _vtuple(want["sdimager"]) <= _vtuple(inst):
                raise Fail(400, "SD Imager %s is already installed." % (inst or "\u2014"), noAdmin=True, refresh=True)
        if "isoimager" in want:
            inst = tool_installed("isoimager")
            if not inst or _vtuple(want["isoimager"]) <= _vtuple(inst):
                raise Fail(400, "ISOImager %s is already installed." % (inst or "\u2014"), noAdmin=True, refresh=True)
        if "self" in want and _vtuple(want["self"]) <= _vtuple(VERSION):
            raise Fail(400, "Pi-Manager %s is already the one in use." % VERSION, noAdmin=True, refresh=True)
        order = [k for k in ("ventoy", "sdimager", "isoimager", "self") if k in want]

        def run(j):
            if pk:
                apt_upgrade_run(j, pk)
            if "ventoy" in want:
                ventoy_update_run(j)
            if "sdimager" in want:
                sdimg_github_run(j)
            if "isoimager" in want:
                isoimg_github_run(j)
            if "self" in want:                           # last: its setup restarts Pi-Manager
                self_update_run(j)
        return self._upd_start("all", run, pkgs=pk + [{"self": "pi-manager"}.get(k, k) for k in order], items=(["apt"] if pk else []) + order,
                               version=want.get("self"), vtVersion=want.get("ventoy"), sdVersion=want.get("sdimager"), isoVersion=want.get("isoimager"))

    def api_versions_install(self, d):
        pk = d.get("pkgs") or []
        names = set(_pkg_names())
        if not isinstance(pk, list) or any(not isinstance(x, str) or x not in names for x in pk):
            raise Fail(400, "Choose packages from the list.")
        have = {p["pkg"] for p in (packages_state() or []) if p["installed"]}
        pk = sorted(set(pk) - have)
        sd = bool(d.get("sdimager")) and not os.access(SDIMG_BIN, os.X_OK)
        iso = bool(d.get("isoimager")) and not os.access(ISOIMG_BIN, os.X_OK)
        if not pk and not sd and not iso:
            raise Fail(400, "Those are already installed.", noAdmin=True)
        sv = iv = None
        if sd:                                           # SD Imager comes from its GitHub repo: the newest on main
            sv = sdimg_info(True, True).get("latest")
            if not sv:
                raise gh_missing("SD Imager", SDIMG_REPO, _sd_latest)
        if iso:                                          # and so does ISOImager
            iv = isoimg_info(True, True).get("latest")
            if not iv:
                raise gh_missing("ISOImager", ISOIMG_REPO, _iso_latest)

        def run(j):
            if pk:
                apt_install_run(j, pk)
            if sd:
                sdimg_github_run(j)
            if iso:
                isoimg_github_run(j)
        return self._upd_start("install", run, pkgs=pk + (["sdimager"] if sd else []) + (["isoimager"] if iso else []), sdVersion=sv, isoVersion=iv,
                               items=(["apt"] if pk else []) + (["sdimager"] if sd else []) + (["isoimager"] if iso else []))

    def api_versions_sdimager(self, d):
        """Install or update SD Imager from its own GitHub repo: the version the page showed, or the newest."""
        v = str(d.get("version") or "")
        if not v:
            v = sdimg_info(True, True).get("latest") or ""
            if not v:
                raise gh_missing("SD Imager", SDIMG_REPO, _sd_latest)
        if not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\Z", v):
            raise Fail(400, "Bad version.")
        inst = sdimg_version(SDIMG_BIN) if os.access(SDIMG_BIN, os.X_OK) else None
        if inst and _vtuple(v) <= _vtuple(inst):
            raise Fail(400, "SD Imager %s is already installed." % inst, noAdmin=True)
        return self._upd_start("sdimager", sdimg_github_run, pkgs=["sdimager"], version=v, items=["sdimager"])

    def api_versions_isoimager(self, d):
        """Install or update ISOImager from its own GitHub repo: the version the page showed, or the newest."""
        v = str(d.get("version") or "")
        if not v:
            v = isoimg_info(True, True).get("latest") or ""
            if not v:
                raise gh_missing("ISOImager", ISOIMG_REPO, _iso_latest)
        if not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\Z", v):
            raise Fail(400, "Bad version.")
        inst = tool_installed("isoimager")
        if inst and _vtuple(v) <= _vtuple(inst):
            raise Fail(400, "ISOImager %s is already installed." % inst, noAdmin=True)
        return self._upd_start("isoimager", isoimg_github_run, pkgs=["isoimager"], version=v, items=["isoimager"])

    def api_versions_self(self, d):
        v = str(d.get("version") or "")
        if not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\Z", v):
            raise Fail(400, "Bad version.")
        if _vtuple(v) <= _vtuple(VERSION):
            raise Fail(400, "Pi-Manager %s is already the one in use." % VERSION, noAdmin=True)
        return self._upd_start("self", self_update_run, version=v, items=["self"])

    def api_versions_ventoy(self, d):
        v = str(d.get("version") or "")
        if not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\Z", v):
            raise Fail(400, "Bad version.")
        ok, why = ventoy_support()
        if not ok:
            raise Fail(400, why, noAdmin=True)
        cur = ventoy_installed()
        if cur and _vtuple(v) <= _vtuple(cur["version"]):
            raise Fail(400, "Ventoy %s is already the one in use." % cur["version"])
        return self._upd_start("ventoy", ventoy_update_run, version=v, items=["ventoy"])

    def api_versions_job(self):
        j = upd_job.get("job")
        return self._json(200, {"job": self._upd_public(j) if j else None})

    # -- network
    def _net_helper(self, path):
        c = self._admin_conn(CFG["prefix"] + "/api/" + path, "GET", 0, {})
        try:
            r = c.getresponse()
            body = r.read(16 << 20)
            if r.status != 200:
                return None
            return json.loads(body or b"{}")
        finally:
            c.close()

    def _net(self):
        dump = fw = None
        helper = os.path.exists(CFG["admin_socket"])
        if helper:
            try:
                d = self._net_helper("net/state" + ("?fresh=1" if self._q("fresh") else ""))
                if d:
                    dump, fw = d.get("dump"), d.get("fw")
            except (Fail, OSError, ValueError, http.client.HTTPException):
                pass
        if dump is None:
            dump = net_dump(fresh=bool(self._q("fresh")))
        else:                                    # the helper's copy can be 15 s old: sockets and traffic are read fresh here
            ns = _net_ns
            socks = ns["socks"]()
            mine = ns["owners"]({x[6] for x in socks if x[6]})
            owners = dict(dump.get("owners") or {})
            owners.update({str(k): v for k, v in mine.items()})
            dump = dict(dump, sockets=socks, dev=ns["devstats"]() or dump.get("dev"), owners=owners)
        p = net_plan(dump, fw, self._ip())
        p["fixes"] = {k: _net_public_fix(f) for k, f in p["fixes"].items()}
        p["helper"] = helper
        p["you"] = self._ip()
        p["time"] = time.time()
        return self._json(200, p)

    def _net_upnp(self):
        res = upnp_list()
        dump = net_dump()
        ifs = _net_ifaces(dump)[0]
        mine = {a["a"] for i in ifs for a in i["addrs"]}
        res["fixes"] = [_net_public_fix(f) for f in upnp_fixes(res, mine)]
        res["mine"] = sorted(mine)
        names = _net_names({mp["ip"] for mp in res["mappings"]} - mine)
        macs = _net_macs({mp["ip"] for mp in res["mappings"]}, dump)
        for mp in res["mappings"]:
            mp["name"] = socket.gethostname() if mp["ip"] in mine else names.get(mp["ip"], "")
            mp["mac"] = macs.get(mp["ip"], "")
            mp["app"] = _upnp_app(mp["desc"], {mp["ext"], mp["port"]})
        return self._json(200, res)

    def _net_rule_preview(self):
        d = self._body_json()
        fw = None
        if os.path.exists(CFG["admin_socket"]):
            try:
                st = self._net_helper("net/state" + ("?fresh=1" if d.get("fresh") else ""))
                fw = (st or {}).get("fw")
            except (Fail, OSError, ValueError, http.client.HTTPException):
                pass
        f = net_rule_plan(d.get("spec"), fw, self._ip())
        return self._json(200, {k: f[k] for k in ("title", "text", "cmds", "danger", "sig")})

    def api_net_rule(self, d):
        if not ADMIN:
            raise Fail(403, "Unlock admin to change the firewall.")
        f = net_rule_plan(d.get("spec"), fw_state(fresh=True), self._ip())
        if not hmac.compare_digest(f["sig"], str(d.get("sig") or "")):
            raise Fail(409, "The firewall changed since the page showed that command, so nothing was run. Check the new command and try again.", refresh=True)
        return self._net_job_start("rule", f)

    def _net_job_start(self, fid, f):
        with lock:
            j = net_job.get("job")
            if j and j["state"] == "running":
                raise Fail(409, "Another fix is still running. Wait for it to finish.")
            j = net_job["job"] = {"id": secrets.token_hex(8), "fix": fid, "title": f["title"], "state": "running", "phase": "Starting…",
                                  "error": None, "log": "", "started": time.time(), "ended": None}
        log("admin: network", fid, " | ".join(f["cmds"]), "from", self._ip())
        threading.Thread(target=net_fix_run, args=(j, f["argv"], f["slow"]), daemon=True).start()
        return self._json(200, {"job": {k: j.get(k) for k in ("id", "fix", "title", "state", "phase", "error", "log", "started", "ended")}})

    def api_net_state(self):
        fresh = bool(self._q("fresh"))
        return self._json(200, {"dump": net_dump(fresh), "fw": fw_state(fresh)})

    def api_net_job(self):
        j = net_job.get("job")
        return self._json(200, {"job": {k: j.get(k) for k in ("id", "fix", "title", "state", "phase", "error", "log", "started", "ended", "dismissed")} if j else None})

    @staticmethod
    def _job_dismiss(slot, d):
        """Dismiss in Activity: the finished job stays dismissed on every device (POST net/job or versions/job {dismiss: id})."""
        with lock:
            j = slot.get("job")
            if j and j["id"] == str(d.get("dismiss") or "") and j["state"] != "running":
                j["dismissed"] = True
        return {"ok": True}

    def api_net_fix(self, d):
        if not ADMIN:
            raise Fail(403, "Unlock admin to change the firewall, services or router.")
        fid, sig = str(d.get("id") or ""), str(d.get("sig") or "")
        with lock:
            j = net_job.get("job")
            if j and j["state"] == "running":
                raise Fail(409, "Another fix is still running. Wait for it to finish.")
        if fid.startswith("upnp-del:"):
            res = upnp_list()
            mine = {a["a"] for i in _net_ifaces(net_dump(fresh=True))[0] for a in i["addrs"]}
            fx = {f["id"]: f for f in upnp_fixes(res, mine)}
        else:
            fx = net_plan(net_dump(fresh=True), fw_state(fresh=True), self._ip())["fixes"]
        f = fx.get(fid)
        if not f:
            raise Fail(409, "That fix doesn't apply any more (something changed). Look at the page again.", refresh=True)
        if not hmac.compare_digest(f["sig"], sig):
            raise Fail(409, "Things changed since the page showed that command, so nothing was run. Check the new command and try again.", refresh=True)
        return self._net_job_start(fid, f)

    def api_ventoy_disk(self):
        """Which Ventoy (if any) a drive has, its partition style and Secure Boot setting. Reading it needs root."""
        name = self._q("dev")
        disk = find_disk(name) if DISK_RE.match(name or "") else None
        if not disk:
            raise Fail(404, "That drive isn't connected any more.", refresh=True)
        if disk["protect"]:
            raise Fail(403, "%s can't be changed here: %s." % (name, disk["protect"]), noAdmin=True)
        if not ADMIN or not elev_ok(self.headers.get("X-PFM-Elev", "")):
            return self._json(200, {"dev": name, "known": False, "likely": disk.get("ventoy", False)})
        inst = ventoy_installed()
        if not inst:
            return self._json(200, {"dev": name, "known": False, "likely": disk.get("ventoy", False)})
        with lock:
            if name in disk_busy:
                return self._json(200, {"dev": name, "known": False, "likely": disk.get("ventoy", False), "busy": True})
        got = ventoy_list(inst["dir"], disk["path"])
        return self._json(200, dict({"dev": name, "known": True, "likely": bool(got), "ventoy": got}))

    def api_ventoy_start(self, d):
        if not ADMIN:
            raise Fail(403, "Setting up Ventoy needs admin mode. Unlock admin first.")
        ok, why = ventoy_support()
        if not ok:
            raise Fail(400, why, noAdmin=True)
        inst = ventoy_installed()
        if not inst:
            raise Fail(400, "Ventoy isn't on the Pi yet. Download it first (step 1).", noAdmin=True)
        mode = d.get("mode")
        if mode not in ("install", "update"):
            raise Fail(400, "Choose Install or Update.")
        label = str(d.get("label") or "Ventoy")
        if not re.match(r"^[A-Za-z0-9_-]{1,15}$", label):
            raise Fail(400, "The name can have up to 15 letters, digits, - or _ (no spaces).")
        try:
            reserve = int(d.get("reserve") or 0)
        except (TypeError, ValueError):
            raise Fail(400, "Space to keep free should be a whole number of MiB.")
        gpt = bool(d.get("gpt"))
        disk = disk_for_change(d)
        if mode == "install":
            if disk["size"] < 256 * MIB:
                raise Fail(400, "%s is too small for Ventoy (it needs at least 256 MB)." % disk["name"])
            if reserve < 0 or reserve * MIB > disk["size"] - 256 * MIB:
                raise Fail(400, "That leaves too little room for Ventoy and your ISO files.")
            if not gpt and disk["size"] > 2 * 1024 ** 4:
                raise Fail(400, "%s is bigger than 2 TB, so it needs GPT (MBR can't use it all)." % disk["name"])
            if disk["logsec"] != 512:
                raise Fail(400, "%s uses 4K sectors, which Ventoy doesn't support." % disk["name"])
            if gpt and not tool("parted"):
                raise Fail(501, "GPT needs parted (sudo apt install parted).")
            if not tool("parted") and not tool("fdisk"):
                raise Fail(501, "Ventoy needs parted or fdisk (sudo apt install parted).")
        _claim(disk["name"], "Ventoy is being set up")
        try:
            _unmount_all(disk)
        except Exception:
            _release(disk["name"])
            raise
        jid = secrets.token_hex(8)
        j = {"id": jid, "kind": "ventoy", "dev": disk["name"], "path": disk["path"], "src": "Ventoy " + inst["version"],
             "mode": mode, "version": inst["version"], "gpt": gpt, "secure": bool(d.get("secure", True)), "label": label,
             "reserve": reserve, "state": "running", "phase": "starting", "done": 0, "total": 0, "written": 0, "speed": 0,
             "error": None, "verify": False, "sha256": None, "cancel": False, "log": "", "before": None,
             "started": time.time(), "ended": None, "vdir": inst["dir"]}
        with lock:
            image_prune(time.time())
            images[jid] = j
        log("admin: Ventoy", mode, "on", disk["path"], "from", self._ip())
        threading.Thread(target=ventoy_run, args=(j,), daemon=True).start()
        return self._json(200, image_job_public(j))

    # -- zip / backup
    def api_zip_start(self, d):
        parts = clean_rel(d.get("p"))
        items = d.get("items")
        if not isinstance(items, list) or not items or len(items) > 10000:
            raise Fail(400, "Choose at least one file or folder to zip.")
        items = sorted(set(clean_name(n) for n in items))
        if WHOLE and not parts and any(n in NO_GO for n in items):
            raise Fail(403, "/proc, /sys and /dev hold kernel files and can't be zipped.")
        dest = clean_rel(d.get("dest")) if d.get("dest") is not None else parts
        fmt = str(d.get("format") or "zip")
        level = str(d.get("level") or "normal")
        if fmt not in MAKE_EXT:
            raise Fail(400, "Choose .zip, .tar.gz or .7z.")
        if level not in LEVELS or (level == "store" and fmt == "tar.gz"):
            raise Fail(400, "Choose a compression level.")
        if fmt == "7z" and not sevenzip():
            raise Fail(400, "7-Zip isn't installed on the Pi, so .7z files can't be made. Install it with: sudo apt install 7zip")
        pw = arc_password(d.get("password"))
        enc = "zipcrypto" if d.get("enc") == "zipcrypto" else "aes"
        if pw and fmt == "tar.gz":
            raise Fail(400, ".tar.gz files can't have a password. Choose .7z or .zip for that.")
        if pw and not sevenzip():
            raise Fail(400, "Password-protected archives are made with 7-Zip, which isn't installed on the Pi. Install it with: sudo apt install 7zip")
        if pw and fmt == "zip" and not all(" " <= ch <= "~" for ch in pw):
            raise Fail(400, "A .zip password can only use plain letters, digits, spaces and keyboard symbols (no accents or emoji), "
                            "because zip has no agreed way to store other characters. Choose .7z to use any characters.")
        name = clean_name(d.get("name"))
        if not name.lower().endswith(MAKE_EXT[fmt]):
            name = clean_name(name + MAKE_EXT[fmt])
        guard_write(dest + [name])
        fd = open_dir(parts)
        try:
            for n in items:
                try:
                    os.stat(n, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    raise Fail(404, '"%s" does not exist any more.' % n)
        finally:
            os.close(fd)
        fd = open_dir(dest)
        try:
            try:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
                raise Fail(409, '"%s" already exists in %s. Choose another name.' % (name, "/" + rel_str(dest) if WHOLE else (rel_str(dest) or "the top folder")))
            except FileNotFoundError:
                pass
            if not os.access(".", os.W_OK, dir_fd=fd):
                raise Fail(403, "No permission to save a file in that folder.")
            free = free_space(fd)
            if free < ZIP_SPARE:
                raise Fail(507, "That disk has less than %s free (%s is always kept free for system updates), so nothing "
                                "can be compressed there. Save the archive on another drive." % (_hsize(ZIP_SPARE), _hsize(ZIP_SPARE)))
        finally:
            os.close(fd)
        need = zip_quick_size(parts, items)          # most selections are counted in well under a second
        if need is not None and free < need + ZIP_SPARE:
            raise Fail(507, zip_space_msg(need, free))
        now = time.time()
        with lock:
            zip_prune(now)
            if sum(1 for z in zips.values() if not z.get("finished")) >= ZIP_MAX_RUNNING:
                raise Fail(429, "%d archive jobs are already running. Wait for one to finish." % ZIP_MAX_RUNNING)
            jid = secrets.token_hex(8)
            j = {"id": jid, "state": "scanning", "phase": "scan", "name": name, "dir": rel_str(dest), "fmt": fmt, "level": level,
                 "dirParts": parts, "destParts": dest, "items": items, "files": 0, "dirs": 0, "links": 0,
                 "total": 0, "done": 0, "skipped": [], "skippedN": 0, "skippedSome": False, "error": None,
                 "size": None, "started": now, "finished": None, "cancel": False, "_pw": pw, "enc": enc if pw and fmt == "zip" else None,
                 "locked": bool(pw)}
            zips[jid] = j
        threading.Thread(target=zip_run, args=(j,), name="zip-" + jid, daemon=True).start()
        return self._json(200, zip_public(j))

    # -- move
    def api_move(self, d):
        parts = clean_rel(d.get("p"))
        items = d.get("items")
        if not isinstance(items, list) or not items or len(items) > 10000:
            raise Fail(400, "Choose at least one file or folder to move.")
        items = sorted(set(clean_name(n) for n in items))
        dest = clean_rel(d.get("dest"))
        cp = bool(d.get("copy"))
        if dest == parts and not cp:
            raise Fail(400, "They're already in that folder.")
        targets = {}
        replace = bool(d.get("replace"))
        keep = d.get("keep") is not False
        repl = []
        guard_write(dest + ["x"])
        moved, failed, later = [], [], []
        sfd = open_dir(parts)
        try:
            dfd = open_dir(dest)
            try:
                ddev = os.fstat(dfd).st_dev
                for n in items:
                    try:
                        if not cp:
                            guard_remove(parts + [n])
                        if dest[:len(parts) + 1] == parts + [n]:
                            raise Fail(400, "can't %s a folder into itself" % ("copy" if cp else "move"))
                        try:
                            st = os.stat(n, dir_fd=sfd, follow_symlinks=False)
                        except FileNotFoundError:
                            raise Fail(404, "it doesn't exist any more")
                        if cp and dest == parts:             # a duplicate next to the original
                            targets[n] = _copy_name(dfd, n, stat.S_ISDIR(st.st_mode))
                            later.append(n)
                            continue
                        try:
                            tst = os.stat(n, dir_fd=dfd, follow_symlinks=False)
                        except FileNotFoundError:
                            tst = None
                        if tst is not None:
                            if not replace:
                                raise Fail(409, "something with that name is already there")
                            _replace_check(st, tst, keep)
                            repl.append(n)
                        if st.st_dev != ddev or cp:
                            later.append(n)                 # another disk, or a copy: done by a background job
                            continue
                        try:
                            if tst is not None and keep:
                                _meta_from(sfd, n, tst)
                            os.rename(n, n, src_dir_fd=sfd, dst_dir_fd=dfd)     # keeps owner, permissions and times
                        except OSError as e:
                            if e.errno == errno.EXDEV:      # same device number but a separate mount (bind mounts)
                                later.append(n)
                                continue
                            raise Fail(403 if e.errno in (errno.EACCES, errno.EPERM) else 400,
                                       "no permission" if e.errno in (errno.EACCES, errno.EPERM) else os_msg(e))
                        moved.append(n)
                        self._track(e="mv", p=rel_str(parts + [n]), to=rel_str(dest + [n]))
                    except Fail as f:
                        failed.append({"name": n, "error": f.msg, "code": f.code})
                if later:
                    if not os.access(".", os.W_OK, dir_fd=dfd):
                        failed += [{"name": n, "error": "no permission to write in that folder", "code": 403} for n in later]
                        later = []
                    elif not cp and not os.access(".", os.W_OK, dir_fd=sfd):
                        failed += [{"name": n, "error": "no permission to remove it from this folder", "code": 403} for n in later]
                        later = []
            finally:
                os.close(dfd)
        finally:
            os.close(sfd)
        job = None
        if later:
            now = time.time()
            with lock:
                zip_prune(now)
                if sum(1 for z in zips.values() if not z.get("finished")) >= ZIP_MAX_RUNNING:
                    raise Fail(429, "%d jobs are already running. Wait for one to finish." % ZIP_MAX_RUNNING)
                jid = secrets.token_hex(8)
                j = {"id": jid, "kind": "copy" if cp else "move", "targets": targets, "state": "scanning", "phase": "scan", "name": later[0] if len(later) == 1 else "%d items" % len(later),
                     "dir": rel_str(dest), "dirParts": parts, "destParts": dest, "items": later, "moved": [], "kept": [],
                     "replace": [n for n in later if n in repl], "keep": keep,
                     "files": 0, "dirs": 0, "links": 0, "total": 0, "done": 0, "skipped": [], "skippedN": 0, "skippedSome": False,
                     "error": None, "size": None, "started": now, "finished": None, "cancel": False}
                zips[jid] = j
            threading.Thread(target=move_run, args=(j,), name="move-" + jid, daemon=True).start()
            job = zip_public(j)
        if not moved and not job and failed:
            f = failed[0]
            raise Fail(f["code"], ('"%s": %s.' % (f["name"], f["error"])) if len(failed) == 1 else
                       ("Nothing was copied. " if cp else "Nothing was moved. ") + "; ".join('"%s": %s' % (x["name"], x["error"]) for x in failed[:5]))
        return self._json(200, {"moved": moved, "failed": failed, "job": job, "replaced": [n for n in moved if n in repl]})

    # -- unzip (into a new folder)
    def _zip_target(self, p):
        parts = clean_rel(p)
        if not parts:
            raise Fail(400, "Choose an archive file.")
        name = clean_name(parts[-1])
        kind, stem = arc_type(name)
        if not kind:
            raise Fail(400, "Only %s files can be extracted here." % ARC_NAMES)
        return parts[:-1], name, kind, stem

    def api_unzip_info(self, d=None):
        """What's in an archive, before extracting. POST carries a password (never in the URL, where logs keep it)."""
        parts, name, kind, stem = self._zip_target(d.get("p") if d is not None else self._q("p"))
        pw = arc_password(d.get("password")) if d is not None else None
        if pw and kind in ("zip", "7z") and not sevenzip():
            raise Fail(400, "Password-protected archives are opened with 7-Zip, which isn't installed on the Pi. Install it with: sudo apt install 7zip")
        dfd, fo = _arc_open_file(parts, name)
        arc = None
        try:
            try:
                arc = open_arc(kind, fo, name, pw)
                sc = arc.info(deadline=time.time() + 3)   # a big .tar.gz is only read for 3 seconds here
            except Fail as f:
                if not f.extra.get("needPassword"):
                    raise
                arc = None                                 # names are encrypted too: nothing to show until the password
                return self._json(200, {"name": name, "type": kind, "needPassword": True, "encrypted": True, "namesHidden": True,
                                        "folder": _free_folder_name(dfd, clean_name(stem or "extracted")), "size": os.fstat(fo.fileno()).st_size,
                                        "free": max(0, free_space(dfd) - SPARE), "writable": os.access(".", os.W_OK, dir_fd=dfd),
                                        "files": 0, "dirs": 0, "links": 0, "total": 0, "complete": True, "unsafe": [], "unsafeN": 0, "top": None,
                                        "sevenZip": bool(sevenzip())})
            if pw:
                arc.verify()
            want = sc["top"] or stem or "extracted"
            try:
                want = clean_name(want)
            except Fail:
                want = clean_name(stem or "extracted")
            return self._json(200, {"name": name, "type": kind, "files": sc["files"], "dirs": sc["dirs"], "links": sc["links"],
                                    "total": sc["total"], "complete": sc["complete"], "encrypted": sc["encrypted"] or bool(pw),
                                    "needPassword": bool(sc["encrypted"] and not pw), "passwordOk": bool(pw), "sevenZip": bool(sevenzip()),
                                    "unsafe": sc["unsafe"], "unsafeN": sc["unsafeN"], "top": sc["top"],
                                    "folder": _free_folder_name(dfd, want), "size": os.fstat(fo.fileno()).st_size,
                                    "free": max(0, free_space(dfd) - SPARE), "writable": os.access(".", os.W_OK, dir_fd=dfd)})
        finally:
            if arc is not None:
                arc.close()
            os.close(dfd)

    def api_unzip_start(self, d):
        parts, name, kind, _ = self._zip_target(d.get("p"))
        folder = clean_name(d.get("folder"))
        guard_write(parts + [folder])
        if kind == "7z" and not sevenzip():
            raise Fail(400, "7-Zip isn't installed on the Pi, so .7z files can't be extracted. Install it with: sudo apt install 7zip")
        pw = arc_password(d.get("password")) if kind in ("zip", "7z") else None
        if pw and not sevenzip():
            raise Fail(400, "Password-protected archives are opened with 7-Zip, which isn't installed on the Pi. Install it with: sudo apt install 7zip")
        fd = open_dir(parts)
        try:
            try:
                os.stat(folder, dir_fd=fd, follow_symlinks=False)
                raise Fail(409, '"%s" already exists here. Choose another folder name.' % folder)
            except FileNotFoundError:
                pass
            if not os.access(".", os.W_OK, dir_fd=fd):
                raise Fail(403, "No permission to make a folder here." + ("" if ADMIN else " Unlock admin to extract here."))
        finally:
            os.close(fd)
        now = time.time()
        with lock:
            zip_prune(now)
            if sum(1 for z in zips.values() if not z.get("finished")) >= ZIP_MAX_RUNNING:
                raise Fail(429, "%d archive jobs are already running. Wait for one to finish." % ZIP_MAX_RUNNING)
            jid = secrets.token_hex(8)
            j = {"id": jid, "kind": "unzip", "type": kind, "state": "scanning", "phase": "scan", "name": folder, "zip": name,
                 "dir": rel_str(parts), "dirParts": parts, "destParts": parts, "strip": d.get("strip", True) is not False,
                 "files": 0, "dirs": 0, "links": 0, "total": 0, "done": 0, "skipped": [], "skippedN": 0, "byArchive": False,
                 "skippedSome": False, "error": None, "size": None, "started": now, "finished": None, "cancel": False,
                 "_pw": pw, "locked": bool(pw)}
            zips[jid] = j
        threading.Thread(target=unzip_run, args=(j,), name="unzip-" + jid, daemon=True).start()
        return self._json(200, zip_public(j))

    def api_zip_formats(self):
        return self._json(200, {"7z": bool(sevenzip()), "make": ["zip", "tar.gz"] + (["7z"] if sevenzip() else []),
                                "extract": ARC_NAMES + ("" if sevenzip() else " (.7z needs 7-Zip installed)")})

    def _zip_job(self):
        jid = self._q("id")
        with lock:
            j = zips.get(jid) if re.match(r"^[0-9a-f]{16}\Z", jid) else None
        if not j:
            raise Fail(404, "That zip is not known any more.")
        return j

    def api_zip_status(self):
        return self._json(200, zip_public(self._zip_job()))

    def api_zip_dismiss(self, d):
        j = self._zip_job()
        j["dismissed"] = True                            # no longer listed for pages that reload, on any device
        return self._json(200, {"ok": True})

    def api_zip_jobs(self):
        return self._json(200, {"jobs": zip_recent()})

    def _zip_jobs_all(self):
        """Running and recently finished compress / extract / move / copy jobs, so a reloaded page can show them again.
        Jobs started in admin mode run in the root service: ask it too (like zip/status, no admin needed)."""
        jobs = zip_recent()
        if os.path.exists(CFG["admin_socket"]):
            try:
                c = self._admin_conn(CFG["prefix"] + "/api/zip/jobs", "GET", 0, {})
                try:
                    r = c.getresponse()
                    if r.status == 200:
                        have = {j["id"] for j in jobs}
                        jobs += [j for j in (json.loads(r.read(4 << 20) or b"{}").get("jobs") or [])
                                 if isinstance(j, dict) and j.get("id") not in have]
                finally:
                    c.close()
            except (Fail, OSError, ValueError, http.client.HTTPException):
                pass                                     # helper not running: this service's jobs are still listed
        jobs.sort(key=lambda j: j.get("started") or 0)
        return self._json(200, {"jobs": jobs})

    def api_zip_cancel(self, d):
        j = self._zip_job()
        j["cancel"] = True
        return self._json(200, zip_public(j))


    # -- services
    def api_services(self):
        return self._json(200, services())

    def _unit(self, u):
        u = str(u or "")
        if not u.endswith(".service"):
            u += ".service"
        if not SVC_RE.match(u):
            raise Fail(400, "That isn't a valid service name.")
        return u

    def api_service_status(self):
        u = self._unit(self._q("u"))
        return self._json(200, {"unit": u, "text": service_status(u)})

    def api_service_action(self, d):
        u = self._unit(d.get("unit"))
        a = str(d.get("action") or "")
        if a not in ("restart", "stop", "start"):
            raise Fail(400, "Unknown action.")
        if not ADMIN:
            raise Fail(403, "Unlock admin to restart, stop or start services.")
        msg = service_action(u, a)
        log("admin:", a, u, "from", self._ip())
        return self._json(200, {"ok": True, "message": msg})

    # -- owner and group
    def api_accounts(self):
        users = []
        for pw in pwd.getpwall():
            human = (1000 <= pw.pw_uid < 60000) or pw.pw_uid == 0 or pw.pw_name == "www-data"   # the usual choices
            users.append({"name": pw.pw_name, "uid": pw.pw_uid, "human": human})
        groups = [{"name": g.gr_name, "gid": g.gr_gid} for g in grp.getgrall()]
        users.sort(key=lambda u: (not u["human"], u["uid"] != 0, u["name"]))
        groups.sort(key=lambda g: g["name"])
        return self._json(200, {"users": users, "groups": groups, "me": os.getuid(),
                                "myGroups": sorted(set(os.getgroups()) | {os.getgid()})})

    def api_chown(self, d):
        parts = clean_rel(d.get("p"))
        guard_write(parts)
        if not parts:
            raise Fail(400, "The top folder cannot be changed.")
        uid = gid = -1
        if d.get("owner"):
            try:
                uid = pwd.getpwnam(str(d["owner"])).pw_uid
            except KeyError:
                raise Fail(400, 'There is no user called "%s".' % d["owner"])
        if d.get("group"):
            try:
                gid = grp.getgrnam(str(d["group"])).gr_gid
            except KeyError:
                raise Fail(400, 'There is no group called "%s".' % d["group"])
        rec = bool(d.get("recursive"))
        if rec and WHOLE and len(parts) <= 2:
            raise Fail(403, "Changing the owner of everything inside /%s at once isn't allowed here (too much of the system could break)." % rel_str(parts), noAdmin=True)
        with Entry(parts) as en:
            st = en.lstat()
            if st is None:
                raise Fail(404, "That file or folder does not exist.")
            if stat.S_ISLNK(st.st_mode):
                raise Fail(400, "Symbolic links can't be changed here.")
            try:
                os.chown(en.name, uid, gid, dir_fd=en.dfd, follow_symlinks=False)
            except PermissionError:
                if ADMIN:
                    raise Fail(403, "The owner couldn't be changed (%s)." % "operation not permitted")
                if uid != -1 and uid != st.st_uid:
                    raise Fail(403, "Only admin can give a file to another user. Unlock admin first.")
                raise Fail(403, "You can only change the group of your own files, to a group you belong to. Unlock admin for anything else.")
            done, failed = [1], [0]
            if rec and stat.S_ISDIR(st.st_mode):
                def walk(dfd, name):
                    try:
                        sub = os.open(name, O_DIR, dir_fd=dfd)
                    except OSError:
                        failed[0] += 1
                        return
                    try:
                        for de in list(os.scandir(sub)):
                            try:
                                os.chown(de.name, uid, gid, dir_fd=sub, follow_symlinks=False)   # links: the link itself
                                done[0] += 1
                            except OSError:
                                failed[0] += 1
                                continue
                            if de.is_dir(follow_symlinks=False):
                                walk(sub, de.name)
                    finally:
                        os.close(sub)
                walk(en.dfd, en.name)
        if failed[0]:
            raise Fail(403, "Changed %d item(s), but %d couldn't be changed (no permission)." % (done[0], failed[0]))
        return self._json(200, {"ok": True, "changed": done[0]})

    # -- task manager
    def api_procs(self):
        return self._json(200, processes())

    def api_signal(self, d):
        try:
            pid = int(d.get("pid"))
        except (TypeError, ValueError):
            raise Fail(400, "Bad process id.")
        sig = {"term": signal.SIGTERM, "kill": signal.SIGKILL}.get(str(d.get("sig") or "term"))
        if sig is None:
            raise Fail(400, "Unknown signal.")
        signal_process(pid, sig)
        log("sent", "SIGKILL" if sig == signal.SIGKILL else "SIGTERM", "to process", pid, "from", self._ip())
        return self._json(200, {"ok": True})


    # -- read-only
    def api_sysinfo(self):
        return self._json(200, sysinfo())

    def api_list(self):
        parts = clean_rel(self._q("p"))
        fd = open_dir(parts)
        try:
            gc_parts(fd)
            out = []
            show_hidden = self._q("hidden") == "1"          # hidden (dot) files only when the page asks
            hidden = 0
            for de in os.scandir(fd):
                n = de.name
                if PART_RE.match(n):
                    continue
                if n.startswith(".") and not show_hidden:
                    hidden += 1
                    continue
                try:
                    st = de.stat(follow_symlinks=False)
                except OSError:
                    continue
                mode = st.st_mode
                e = {"name": n, "size": st.st_size, "mtime": int(st.st_mtime), "mode": stat.S_IMODE(mode),
                     "owner": user_name(st.st_uid), "group": group_name(st.st_gid),
                     "type": "dir" if stat.S_ISDIR(mode) else "link" if stat.S_ISLNK(mode) else "file" if stat.S_ISREG(mode) else "other"}
                if e["type"] == "link":
                    try:
                        e["target"] = os.readlink(n, dir_fd=fd)
                    except OSError:
                        e["target"] = "?"
                out.append(e)
            free = free_space(fd)
        finally:
            os.close(fd)
        out.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
        return self._json(200, {"path": rel_str(parts), "entries": out, "free": free, "hidden": hidden})

    def _open_file(self, parts, flags):
        with Entry(parts) as en:
            try:
                fd = os.open(en.name, flags | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=en.dfd)
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise Fail(400, "That is a symbolic link, which this file manager will not follow.")
                if e.errno == errno.ENOENT:
                    raise Fail(404, "That file does not exist.")
                if e.errno in (errno.EACCES, errno.EPERM):
                    raise Fail(403, "No permission to %s this file." % ("write" if flags & (os.O_WRONLY | os.O_RDWR) else "read"))
                raise
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise Fail(400, "Not a regular file.")
        return fd

    def info_data(self):
        parts = clean_rel(self._q("p"))
        with Entry(parts) as en:
            st = en.lstat()
            if st is None:
                raise Fail(404, "That file or folder does not exist.")
            mode = st.st_mode
            kind = "dir" if stat.S_ISDIR(mode) else "link" if stat.S_ISLNK(mode) else "file" if stat.S_ISREG(mode) else "other"
            d = {"path": rel_str(parts), "name": parts[-1], "type": kind, "size": st.st_size, "mode": stat.S_IMODE(mode),
                 "owner": user_name(st.st_uid), "group": group_name(st.st_gid), "mtime": int(st.st_mtime),
                 "ctime": int(st.st_ctime), "atime": int(st.st_atime), "bt": birth_time(en.dfd, en.name),
                 "dev": st.st_dev, "ino": st.st_ino, "links": st.st_nlink}
            d["created"] = d["bt"] // 1000000000 if d["bt"] else None
            if kind == "link":
                try:
                    d["target"] = os.readlink(en.name, dir_fd=en.dfd)
                except OSError:
                    d["target"] = "?"
            elif kind == "other":
                d["what"] = "device" if stat.S_ISBLK(mode) or stat.S_ISCHR(mode) else "pipe" if stat.S_ISFIFO(mode) else "socket" if stat.S_ISSOCK(mode) else "special file"
            elif kind == "dir":
                try:
                    fd = os.open(en.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=en.dfd)
                    try:
                        n, dirs = 0, 0
                        for de in os.scandir(fd):
                            n += 1
                            if n > 100000:
                                break
                            try:
                                dirs += de.is_dir(follow_symlinks=False)
                            except OSError:
                                pass
                        d.update(items=n, folders=dirs)
                    finally:
                        os.close(fd)
                except OSError:
                    d["items"] = None                        # can't look inside without permission
        return d

    def api_info(self):
        return self._json(200, self.info_data())

    def api_download(self):
        parts = clean_rel(self._q("p"))
        fd = self._open_file(parts, os.O_RDONLY)
        with os.fdopen(fd, "rb") as fh:
            size = os.fstat(fd).st_size
            start, end, code = 0, size - 1, 200
            rng = self.headers.get("Range", "")
            mm = re.match(r"^bytes=(\d*)-(\d*)$", rng.strip())
            extra = {}
            if mm and size > 0 and (mm.group(1) or mm.group(2)):
                if mm.group(1):
                    start = int(mm.group(1))
                    end = min(int(mm.group(2)), size - 1) if mm.group(2) else size - 1
                else:
                    start = max(0, size - int(mm.group(2)))
                if start > end or start >= size:
                    return self._json(416, {"error": "Bad range"}, {"Content-Range": "bytes */%d" % size})
                code = 206
                extra["Content-Range"] = "bytes %d-%d/%d" % (start, end, size)
            name = parts[-1]
            ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
            extra["Content-Disposition"] = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name, safe=""))
            extra["Accept-Ranges"] = "bytes"
            length = max(0, end - start + 1)
            if self.command == "GET" and start == 0 and end >= size - 1:     # a whole download (not a resume or a peek)
                st = os.fstat(fd)
                self._track(e="dl", p=rel_str(parts), dev=st.st_dev, ino=st.st_ino, mt=int(st.st_mtime), bt=birth_time(fd, ""))
            self._headers(code, "application/octet-stream", length, extra)
            if self.command == "HEAD":
                return
            fh.seek(start)
            left = length
            while left > 0:
                b = fh.read(min(1 << 20, left))
                if not b:
                    break
                self.wfile.write(b)
                left -= len(b)

    def api_zipdl_prepare(self, d):
        parts = clean_rel(d.get("p"))
        items = d.get("items")
        if not isinstance(items, list) or not items or len(items) > 10000:
            raise Fail(400, "Choose at least one file or folder to download.")
        items = sorted(set(clean_name(n) for n in items))
        if WHOLE and not parts and any(n in NO_GO for n in items):
            raise Fail(403, "/proc, /sys and /dev hold kernel files and can't be downloaded.")
        fd = open_dir(parts)
        try:
            for n in items:
                try:
                    st = os.stat(n, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    raise Fail(404, '"%s" does not exist any more.' % n)
                if stat.S_ISLNK(st.st_mode):
                    raise Fail(400, '"%s" is a symbolic link, which this file manager will not follow. Leave it out of the selection.' % n)
                if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                    raise Fail(400, '"%s" is a special file (a device, pipe or socket), which can\u2019t be downloaded. Leave it out of the selection.' % n)
                if not os.access(n, os.R_OK | (os.X_OK if stat.S_ISDIR(st.st_mode) else 0), dir_fd=fd):
                    raise Fail(403, 'No permission to read "%s".%s' % (n, "" if ADMIN else " Unlock admin mode to download it."))
        finally:
            os.close(fd)
        now = time.time()
        with lock:
            for k in [k for k, v in zipdl_tickets.items() if v["until"] < now]:
                zipdl_tickets.pop(k, None)
            if zipdl_running[0] >= ZIPDL_MAX:
                raise Fail(429, "%d downloads as zip are already being made. Wait for one to finish, then try again." % ZIPDL_MAX)
            t = secrets.token_urlsafe(24)
            zipdl_tickets[t] = {"parts": parts, "items": items, "name": zipdl_name(parts, items), "until": now + ZIPDL_KEEP}
        return self._json(200, {"t": t, "name": zipdl_tickets[t]["name"], "n": len(items)})

    def api_zipdl(self):
        t = str(self._q("t") or "")
        with lock:
            tk = zipdl_tickets.pop(t, None)
            if tk and tk["until"] < time.time():
                tk = None
            if tk and zipdl_running[0] >= ZIPDL_MAX:
                raise Fail(429, "%d downloads as zip are already being made. Wait for one to finish, then try again." % ZIPDL_MAX)
            if tk:
                zipdl_running[0] += 1
        if not tk:
            raise Fail(410, "This download has expired or was already used. Go back to Pi-Manager and press Download as zip again.")
        try:
            src = open_dir(tk["parts"])
            try:
                name = tk["name"]
                ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
                self._headers(200, "application/zip", None, {"Content-Disposition": "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name, safe="")),
                                                             "X-PFM-Stream": "1"})
                if self.command == "HEAD":
                    return
                out, skipped = _ZipOut(self.wfile), []
                try:
                    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                        zipdl_write(zf, src, tk["items"], skipped)
                        if skipped:
                            note = ZIPDL_NOTE if ZIPDL_NOTE not in tk["items"] else "_" + ZIPDL_NOTE
                            zf.writestr(zipfile.ZipInfo(note, _zip_time(time.time())),
                                        ("These weren't included in %s:\n\n" % name + "\n".join(skipped) + "\n").encode("utf-8", "surrogateescape"))
                    out.flush()
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, socket.timeout):
                    log("download as zip: stopped by the browser after", _hsize(out.n))
                except Exception as e:  # noqa  (the answer has started: it can only be cut short, never replaced)
                    log("download as zip failed after", _hsize(out.n), repr(e))
                self.close_connection = True
            finally:
                os.close(src)
        finally:
            with lock:
                zipdl_running[0] -= 1

    def _text_of(self, parts):
        fd = self._open_file(parts, os.O_RDONLY)
        with os.fdopen(fd, "rb") as fh:
            if os.fstat(fd).st_size > CFG["max_edit_bytes"]:
                raise Fail(400, "Too large to edit in the browser. You can still download it.")
            data = fh.read()
        if b"\0" in data:
            raise Fail(400, "Not a text file. You can still download it.")
        try:
            return data, data.decode("utf-8")
        except UnicodeDecodeError:
            raise Fail(400, "Not a UTF-8 text file. You can still download it.")

    def api_read(self):
        parts = clean_rel(self._q("p"))
        data, text = self._text_of(parts)
        with Entry(parts) as en:
            writable = os.access(en.name, os.W_OK, dir_fd=en.dfd)
        return self._json(200, {"path": rel_str(parts), "content": text, "hash": hashlib.sha256(data).hexdigest(),
                                "eol": "crlf" if b"\r\n" in data else "lf", "writable": writable})

    # -- writes
    def api_save(self, d):
        parts = clean_rel(d.get("p"))
        guard_write(parts)
        content = d.get("content")
        if not isinstance(content, str):
            raise Fail(400, "Bad request.")
        if d.get("eol") != "crlf":
            content = content.replace("\r\n", "\n")
        new = content.encode("utf-8", "strict")
        if b"\0" in new:
            raise Fail(400, "Text can't contain NUL characters.")
        fd = self._open_file(parts, os.O_RDWR)
        try:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
            if os.fstat(fd).st_size > CFG["max_edit_bytes"]:
                raise Fail(400, "Too large to edit in the browser.")
            cur = b""
            while True:
                b = os.read(fd, 1 << 20)
                if not b:
                    break
                cur += b
            if not hmac.compare_digest(hashlib.sha256(cur).hexdigest(), str(d.get("hash", ""))):
                raise Fail(409, "The file was changed by something else since you opened it. Your edit was NOT saved; copy it out, then reload.")
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            write_all(fd, new)           # same inode: owner, group and permissions stay as they were
            os.fsync(fd)
        finally:
            os.close(fd)
        return self._json(200, {"ok": True, "hash": hashlib.sha256(new).hexdigest()})

    def api_mkdir(self, d):
        parts = clean_rel(d.get("p"))
        name = clean_name(d.get("name"))
        guard_write(parts + [name])
        fd = open_dir(parts)
        try:
            try:
                os.mkdir(name, 0o775, dir_fd=fd)
            except FileExistsError:
                raise Fail(409, '"%s" already exists.' % name)
            inherit_owner(fd, name)
            sub = os.open(name, O_DIR, dir_fd=fd)
            try:
                os.fchmod(sub, CFG["new_dir_mode"])
            finally:
                os.close(sub)
        finally:
            os.close(fd)
        return self._json(200, {"ok": True})

    def api_mkfile(self, d):
        parts = clean_rel(d.get("p"))
        name = clean_name(d.get("name"))
        guard_write(parts + [name])
        fd = open_dir(parts)
        try:
            try:
                f = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o664, dir_fd=fd)
            except FileExistsError:
                raise Fail(409, '"%s" already exists.' % name)
            os.fchmod(f, CFG["new_file_mode"])
            os.close(f)
            inherit_owner(fd, name)
        finally:
            os.close(fd)
        return self._json(200, {"ok": True, "path": rel_str(parts + [name])})

    def api_delete(self, d):
        parts = clean_rel(d.get("p"))
        guard_remove(parts)
        if ADMIN and WHOLE and d.get("recursive") and len(parts) <= 2:
            raise Fail(403, "In admin mode, whole system folders like /%s can't be deleted in one go." % rel_str(parts))
        with Entry(parts) as en:
            st = en.lstat()
            if st is None:
                raise Fail(404, "That file or folder does not exist.")
            if not stat.S_ISDIR(st.st_mode):
                os.unlink(en.name, dir_fd=en.dfd)
            elif d.get("recursive"):
                count = [0]
                try:
                    rm_tree(en.dfd, en.name, count)
                except OSError as e:
                    raise Fail(403, "Deleted %d item(s), but some could not be removed (%s)." % (count[0], os_msg(e)))
            else:
                try:
                    os.rmdir(en.name, dir_fd=en.dfd)
                except OSError as e:
                    if e.errno == errno.ENOTEMPTY:
                        raise Fail(409, "The folder is not empty.")
                    raise
        self._track(e="rm", p=rel_str(parts))
        return self._json(200, {"ok": True})

    def api_rename(self, d):
        parts = clean_rel(d.get("p"))
        to = str(d.get("to") or "").strip()
        dest = clean_rel(to) if "/" in to else parts[:-1] + [clean_name(to)]
        if not dest:
            raise Fail(400, "Enter a new name or path.")
        clean_name(dest[-1])
        if dest[:len(parts)] == parts:
            raise Fail(400, "Can't move something into itself.")
        guard_remove(parts)
        guard_write(dest)
        with Entry(parts) as src:
            if src.lstat() is None:
                raise Fail(404, "That file or folder does not exist.")
            with Entry(dest) as dst:
                if dst.lstat() is not None:
                    raise Fail(409, 'Something already exists at "%s".' % rel_str(dest))
                os.rename(src.name, dst.name, src_dir_fd=src.dfd, dst_dir_fd=dst.dfd)   # keeps owner/mode/times
        self._track(e="mv", p=rel_str(parts), to=rel_str(dest))
        return self._json(200, {"ok": True})

    def api_chmod(self, d):
        parts = clean_rel(d.get("p"))
        guard_write(parts)
        mode = str(d.get("mode", "")).strip()
        if not re.match(r"^[0-2]?[0-7]{3}\Z", mode):
            raise Fail(400, "Permissions must be octal like 644, 755 or 2775 (setuid is not allowed).")
        m = int(mode, 8)
        with Entry(parts) as en:
            st = en.lstat()
            if st is None:
                raise Fail(404, "That file or folder does not exist.")
            if stat.S_ISLNK(st.st_mode):
                raise Fail(400, "Symbolic links can't be changed here.")
            if m & 0o2000 and not stat.S_ISDIR(st.st_mode):
                raise Fail(400, "The setgid bit is only allowed on folders here.")
            try:
                # lstat above showed it is not a link; chmod by name relative to the checked parent folder
                os.chmod(en.name, m, dir_fd=en.dfd)
            except OSError:
                raise Fail(403, "You can only change permissions of your own files (unlock admin for others).")
        return self._json(200, {"ok": True, "mode": m})

    # -- uploads
    def api_up_start(self, d):
        parts = clean_rel(d.get("p"))
        name = clean_name(d.get("name"))
        try:
            size = int(d.get("size", -1))
        except (TypeError, ValueError):
            size = -1
        overwrite = bool(d.get("overwrite"))
        keep = d.get("keep") is not False             # replacing a file keeps its owner, group and permissions
        guard_write(parts + [name])
        if size < 0:
            raise Fail(400, "Bad file size.")
        limit = CFG["max_upload_mb"] << 20
        if limit and size > limit:
            raise Fail(413, '"%s" is larger than the %d MB limit.' % (name, CFG["max_upload_mb"]))
        fd = open_dir(parts)
        try:
            check_target(fd, name, overwrite)
            with lock:
                for k, u in list(uploads.items()):       # resume the same file into the same folder
                    if u["dir"] == parts and u["name"] == name and u["size"] == size:
                        try:
                            have = part_size(fd, part_name(name, k))
                        except Fail:
                            uploads.pop(k, None)
                            continue
                        u.update(ts=time.time(), overwrite=overwrite, keep=keep)
                        return self._json(200, {"id": k, "received": have, "chunk": CHUNK, "resumed": True})
            if free_space(fd) < size + SPARE:
                raise Fail(507, 'Not enough free space for "%s".' % name)
            uid = secrets.token_hex(8)
            f = os.open(part_name(name, uid), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            os.close(f)
            inherit_owner(fd, part_name(name, uid))
            with lock:
                uploads[uid] = {"dir": parts, "name": name, "size": size, "overwrite": overwrite, "keep": keep, "ts": time.time()}
        finally:
            os.close(fd)
        return self._json(200, {"id": uid, "received": 0, "chunk": CHUNK, "resumed": False})

    def _job(self, uid):
        uid = str(uid or "")
        with lock:
            u = uploads.get(uid) if re.match(r"^[0-9a-f]{16}\Z", uid) else None
        if not u:
            raise Fail(404, "That upload is not known (it may have expired). Start it again.")
        return uid, u

    def api_chunk(self):
        uid, u = self._job(self._q("id"))
        try:
            off = int(self._q("offset"))
        except ValueError:
            raise Fail(400, "Bad request.")
        n = self._clen()
        if n <= 0 or n > 2 * CHUNK:
            raise Fail(413, "Piece too large.")
        fd = open_dir(u["dir"])
        try:
            pname = part_name(u["name"], uid)
            f = os.open(pname, os.O_WRONLY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX)
                have = os.fstat(f).st_size
                if off >= 0 and off + n <= have:                 # a retry of a piece already stored
                    self._drain()
                    return self._json(200, {"received": have})
                if off != have:
                    raise Fail(409, "Out of order.", received=have)
                if have + n > u["size"]:
                    raise Fail(400, "More data than the file size.", received=have)
                if free_space(fd) < n + SPARE:
                    raise Fail(507, "The disk is full.", received=have)
                os.lseek(f, have, os.SEEK_SET)
                self._consumed = True
                left = n
                try:
                    while left:
                        b = self.rfile.read(min(1 << 20, left))
                        if not b:
                            break
                        write_all(f, b)
                        left -= len(b)
                except OSError:
                    left = -1
                if left:                                          # dropped mid-piece: forget the partial piece
                    os.ftruncate(f, have)
                    raise Fail(400, "The piece arrived incomplete.", received=have)
            finally:
                os.close(f)
        finally:
            os.close(fd)
        with lock:
            u["ts"] = time.time()
        return self._json(200, {"received": have + n})

    def api_up_finish(self, d):
        with lock:
            if str(d.get("id") or "") in up_done:
                return self._json(200, {"ok": True, "again": True})
        uid, u = self._job(d.get("id"))
        self._act = "Uploaded " + _act_path("/".join(u["dir"]), u["name"])
        fd = open_dir(u["dir"])
        try:
            pname = part_name(u["name"], uid)
            have = part_size(fd, pname)
            if have != u["size"]:
                raise Fail(409, "The upload is not complete yet.", received=have)
            st = check_target(fd, u["name"], u["overwrite"])
            if st is not None and not u.get("keep", True):
                # "Keep permissions when replacing" is off: the new file takes the old one's place with the
                # permissions and owner of a fresh upload
                f = os.open(pname, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    os.fchmod(f, CFG["new_file_mode"])
                    os.fsync(f)
                finally:
                    os.close(f)
                os.rename(pname, u["name"], src_dir_fd=fd, dst_dir_fd=fd)
            elif st is not None:
                # Replace the contents in place so the existing owner, group and permissions stay.
                try:
                    dst = os.open(u["name"], os.O_WRONLY | os.O_NOFOLLOW, dir_fd=fd)
                except OSError:
                    raise Fail(403, 'No permission to overwrite "%s".' % u["name"])
                src = os.open(pname, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    import fcntl
                    fcntl.flock(dst, fcntl.LOCK_EX)
                    os.ftruncate(dst, 0)
                    while True:
                        b = os.read(src, 1 << 20)
                        if not b:
                            break
                        write_all(dst, b)
                    os.fsync(dst)
                finally:
                    os.close(src)
                    os.close(dst)
                os.unlink(pname, dir_fd=fd)
            else:
                f = os.open(pname, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    os.fchmod(f, CFG["new_file_mode"])
                    os.fsync(f)
                finally:
                    os.close(f)
                try:
                    # link() never replaces an existing file; FAT/exFAT have no hard links, so fall back to rename
                    os.link(pname, u["name"], src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    os.unlink(pname, dir_fd=fd)
                except FileExistsError:
                    raise Fail(409, '"%s" appeared while uploading; not replaced.' % u["name"])
                except OSError:
                    try:
                        os.stat(u["name"], dir_fd=fd, follow_symlinks=False)
                        raise Fail(409, '"%s" appeared while uploading; not replaced.' % u["name"])
                    except FileNotFoundError:
                        os.rename(pname, u["name"], src_dir_fd=fd, dst_dir_fd=fd)
            try:
                st = os.stat(u["name"], dir_fd=fd, follow_symlinks=False)
                self._track(e="up", p=rel_str(u["dir"] + [u["name"]]), dev=st.st_dev, ino=st.st_ino, mt=int(st.st_mtime),
                            bt=birth_time(fd, u["name"]))
            except OSError:
                pass
        finally:
            os.close(fd)
        with lock:
            uploads.pop(uid, None)
            up_done[uid] = time.time()
        return self._json(200, {"ok": True})

    def api_up_cancel(self, d):
        try:
            uid, u = self._job(d.get("id"))
        except Fail:
            return self._json(200, {"ok": True})
        fd = open_dir(u["dir"])
        try:
            try:
                os.unlink(part_name(u["name"], uid), dir_fd=fd)
            except FileNotFoundError:
                pass
        finally:
            os.close(fd)
        with lock:
            uploads.pop(uid, None)
        return self._json(200, {"ok": True})


def elev_left(sess):
    """Seconds of admin mode left for this session (0 = not unlocked)."""
    if not sess or not sess.get("elev"):
        return 0
    left = int(sess.get("elev_exp", 0) - time.time())
    if left <= 0:
        with lock:
            elev_end(sess)
        return elev_left(sess) if sess.get("elev") else 0
    return left


def elev_end(sess):
    """End this session's admin unlock (call with lock held). A system-drive unlock (one change) ending gives back the
    admin mode that was on before it, if that hasn't run out meanwhile."""
    keep = sess.pop("elev_keep", None) if sess.get("elev_sys") else None
    for k in ("elev", "elev_exp", "elev_once", "elev_sys"):
        sess.pop(k, None)
    sess.pop("elev_keep", None)
    if keep and float(keep[1]) > time.time() + 1:
        sess["elev"], sess["elev_exp"] = keep[0], float(keep[1])


FWD_REQ = ("Host", "X-Forwarded-For", "X-Forwarded-Proto", "X-Forwarded-Host", "Origin", "Sec-Fetch-Site",
           "Content-Type", "Range")
FWD_RESP = ("Content-Range", "Content-Disposition", "Accept-Ranges")


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path):
        http.client.HTTPConnection.__init__(self, "localhost", timeout=600)
        self.unix_path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        try:
            s.connect(self.unix_path)
        except OSError:
            s.close()
            raise
        self.sock = s


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


class AdminServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def verify_request(self, request, client_address):
        # only the file manager service (or root) may talk to the root helper
        try:
            _pid, uid, _gid = struct.unpack("3i", request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        except OSError:
            return False
        return uid == 0 or uid == int(CFG["svc_uid"])


if __name__ == "__main__":
    os.umask(0o022)
    if ADMIN:
        if os.geteuid() != 0:
            sys.exit("pi-manager: --admin must run as root")
        path = CFG["admin_socket"]
        os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        old = os.umask(0o177)
        srv = AdminServer(path, H)
        os.umask(old)
        uid = int(CFG["svc_uid"])
        if uid > 0:
            os.chown(path, uid, -1)            # 0600, owned by the service user: nobody else can connect
        log("version", VERSION, "admin helper ready on", path, "(nothing is unlocked)")
        threading.Thread(target=boot_guard, name="boot-guard", daemon=True).start()
        srv.serve_forever()
    load_sessions()
    if not os.path.exists(FLOG_FILE):
        with flog_lock:
            _flog()
            _flog_save()                       # the history starts today
    threading.Thread(target=term_reaper, name="term-reaper", daemon=True).start()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(CFG["port"])
    srv = Server(("127.0.0.1", port), H)
    log("version", VERSION, "serving", ROOT, "on 127.0.0.1:%d under %s/" % (port, CFG["prefix"]))
    srv.serve_forever()
