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
#  "remember me"; the times can be changed under Settings). Only token hashes are kept on disk, and
#  changing the password signs every other device out. More people can be added under Settings: each
#  has a name, a password hash (conf/users.json) and rights (unlock admin mode, use the Terminal), or is a guest:
#  a guest only gets the sharing page (static/share.html) and the one folder chosen for them.
#  They are Pi-Manager's own accounts: the files and commands of all of them are the service user's.
#
#  Every file operation walks the path one folder at a time with O_NOFOLLOW, so a symbolic
#  link can never lead outside (or around) the managed folder, even if it appears mid-request.
#
#  API (under <prefix>/api/):
#    GET  state                         {auth, csrf?, version, maxUpload, names, user, mayAdmin, mayTerm}
#    POST login   {user, password, remember}   sets the session cookie (user: only once people were added)
#    POST signup  {user, password}      the sharing page: ask for access (waits until someone approves it under Settings)
#                                       A guest's session can only use GUEST_GET, GUEST_POST and GUEST_WRITE, in one folder
#    POST logout
#    GET  list?p=                       folder listing
#    GET  download?p=                   the file (attachment, Range supported)
#    GET  read?p=                       text for the editor (UTF-8, <= max_edit_bytes)
#    POST save    {p, content, hash, eol}
#    POST mkdir / mkfile {p, name}   delete {p, recursive}   rename {p, to}   chmod {p, mode}
#    POST upload/start {p, name, size, overwrite} -> {id, received, chunk}  (resumes a match)
#    PUT  upload/chunk?id=&offset=     body = next bytes; 409 {received} if not the next byte
#    POST upload/finish {id}   upload/cancel {id}
#    POST admin/unlock {password, once, system, ask}   admin/lock     (once: for one change, the page locks it right after;
#                                       ask: for one of ASK_ALWAYS, which take the password every time;
#                                         system: the system drives, for one backup or one Apply, ended as it starts)
#    GET  sysinfo                       dashboard: CPU, temperature, voltage, memory, disks, network
#    GET  term                          your terminals;  POST term/open {root, p, cols, rows}
#    GET  term/read?id=&from=           output from byte offset `from` (waits up to 20 s for more)
#    POST term/write {id, data}   term/resize {id, cols, rows}   term/close {id}
#    GET  net[?fresh=1]                  Network tab: ports, connections, firewall, warnings, fixes (with commands)
#    GET  net/upnp                      ports programs opened on the router (UPnP)
#    GET  activity?page=&limit=&cat=&q= the activity log (without the right to admin mode: only your own part)
#    GET  settings   POST settings/password {current, new}   and with admin mode settings/session, settings/users/add,
#                                       /approve, /decline, /delete, /password, /rights;  GET requests   accounts asked for
#    GET  ssh        with admin mode: POST ssh/apply {set}, ssh/preview {set} (what apply would write), ssh/reset, ssh/key/add, /delete, /make, /get, /public, /done, /forget, ssh/backup/make, /restore, /delete
#    GET  storage/power                 which hard disks sleep
#    GET  sdimg/layout?p=               the partitions in an image, with their used and free space (only reads it)
#    GET  versions/check                what's installed and what the last check for updates found (asks nobody by itself)
#    POST versions/checknow {}          look for updates now;  GET versions/checknow   how far that is
#    POST net/fix {id, sig}   GET net/job   run one fix (admin; refused if its commands changed); POST net/job {dismiss: id}
#  Writes need the X-PFM-CSRF header (returned at login and by /state).
# =============================================================================
import base64, calendar, collections, ctypes, datetime, errno, fcntl, fnmatch, grp, html, hashlib, hmac, http.client, io, json, os, pwd, re, secrets, select, signal, socket, stat, struct, subprocess, sys, termios, threading, time
import urllib.parse
import tarfile
import tempfile
import uuid
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socketserver

VERSION = "2.30.0"
CONFIG_FILE = os.environ.get("PFM_CONFIG", "/var/www/html/pi-manager/conf/config.json")
ADMIN = "--admin" in sys.argv[1:]          # the root helper (see the top of this file)
ADMIN_MINUTES = 10
# a one-change unlock ends as soon as one of these has started its job (the job carries on to the end)
ONCE_ENDS = ("ventoy/start", "ventoy/download", "sdimg/start", "isoimager/start", "disk/apply", "versions/isoimager",
             "versions/install", "versions/update", "versions/ventoy", "versions/self")
ONCE_SECONDS = 300      # a pop-up's one-change unlock: the page locks it as soon as the change is done; this is the backstop
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")

CHUNK = 8 << 20                    # upload piece size
SYNC_EVERY = 32 << 20              # an upload is written out to the disk at least this often
SPARE = 256 << 20                  # always leave this much free
PART_RE = re.compile(r"^\..*\.pfm-part-[0-9a-f]{16}\Z", re.S)
BIDI = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069]")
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
SHARE_NEVER = {"etc", "usr", "bin", "sbin", "lib", "lib32", "lib64", "libx32", "root", "lost+found"}     # never a guest's folder
EDIT_NEW_MAX = 1 << 20             # text given along with a new file
GUEST_SPARE = 1 << 30              # a guest's uploads always leave this much of the disk free
# What a guest of the sharing page may ask for. Everything that isn't here is refused, so anything new is too.
GUEST_GET = {"list", "download", "zipdl"}
GUEST_POST = {"logout", "settings/password", "zipdl/prepare"}
# They can look, download, upload, make a file and delete a file. Never: change, replace, rename or move what is there,
# folders, permissions, owners.
GUEST_WRITE = {"mkfile", "delete", "upload/start", "upload/chunk", "upload/finish", "upload/cancel"}
STATE = CFG["state_dir"]
TOKEN_FILE = os.path.join(STATE, "sessions.json")
lock = threading.RLock()
save_lock = threading.Lock()                      # around writing the sessions to disk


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


# More people than one: the main account (auth.json) signs in without a name; the users added under Settings > Users have
# a name and their own password hash in users.json. Both files and settings.json (the automatic sign-out) are written by
# the root helper only; the signed-in service can read them. None of these are Linux accounts: everyone's files, folders
# and terminals belong to the Linux user Pi-Manager runs as.
CONF_DIR = os.path.dirname(CONFIG_FILE)
USERS_FILE = os.path.join(CONF_DIR, "users.json")
SETTINGS_FILE = os.path.join(CONF_DIR, "settings.json")
SSH_SAVED_FILE = os.path.join(CONF_DIR, "ssh-keys.json")          # public halves of the keys made on the SSH page
USER_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,31}\Z")
USER_TAKEN = ("pi-manager", "main", "admin", "root", "administrator")
USERS_MAX = 50
PW_MIN = 10
_confs = {}


def _conf_json(path):
    """A small JSON object from the conf folder ({} when missing or damaged), read again only when it changed."""
    try:
        st = os.stat(path)
    except OSError:
        _confs.pop(path, None)
        return {}
    c = _confs.get(path)
    key = (st.st_mtime_ns, st.st_ino, st.st_size)
    if not c or c[0] != key:
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            d = {}
        c = _confs[path] = (key, d if isinstance(d, dict) else {})
    return c[1]


def users():
    """name -> {salt, hash, iter, admin, terminal, created}: the users added under Settings."""
    return {k: v for k, v in _conf_json(USERS_FILE).items()
            if USER_RE.match(k) and isinstance(v, dict) and v.get("algo") == "pbkdf2_sha256" and v.get("salt") and v.get("hash")}


def account(name):
    return users().get(name) if name else auth_rec()


def may(sess, what):
    """what: "admin" (may unlock admin mode with the admin password) or "terminal". The main account may do both, a
    guest of the sharing page neither."""
    n = (sess or {}).get("user") or ""
    if not n:
        return True
    u = users().get(n) or {}
    return "folder" not in u and u.get(what) is True


def guest(sess):
    """None for someone who uses Pi-Manager itself. For a guest of the sharing page: {"parts": the one folder they get
    (None if there is something wrong with it: then nothing is allowed), "write": may add and delete files}."""
    n = (sess or {}).get("user") or ""
    u = users().get(n) if n else None
    if n and u is None:                                  # (their account is gone or can't be read)
        return {"parts": None, "write": False}
    if u is None or "folder" not in u:
        return None
    try:
        parts = _clean_rel(u["folder"] if isinstance(u["folder"], str) else "..")
        share_ok(parts)
    except Fail:
        parts = None
    return {"parts": parts, "write": u.get("write") is True}


def sess_cfg():
    """-> (idle seconds or 0 for never, session hours, days a remembered device stays signed in)."""
    d = _conf_json(SETTINGS_FILE)

    def pick(k, dflt, lo, hi):
        v = d.get(k)
        return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else dflt
    idle = 0 if d.get("idle") == 0 else pick("idle", CFG["idle_timeout"], 60, 7 * 86400)
    return idle, pick("hours", CFG["session_hours"], 1, 24 * 30), pick("days", CFG["remember_days"], 1, 365)


# When the Pi looks for updates by itself (Settings > Updates): once a day, a week or a month at a time of the Pi's own
# clock, or never. It only looks: installing an update is always someone pressing Update. The root helper does it
# (upd_check_run) and leaves what it found in update-check.json, which is all the Versions card goes by.
UPDCHK_FILE = os.path.join(CONF_DIR, "update-check.json")
SCHED_MODES = ("daily", "weekly", "monthly", "manual")
SCHED_LIMITS = (("hour", 0, 23, 3), ("minute", 0, 59, 0), ("wday", 0, 6, 0), ("mday", 1, 31, 1))     # name, from, to, unless changed
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
CHECK_RETRY, CHECK_RETRIES = 1800, 3                 # a check that couldn't reach anything: again after this long, this often


def _sched(d):
    """A schedule with every value known to be possible: what isn't there or isn't possible becomes the usual (daily, 03:00)."""
    d = d if isinstance(d, dict) else {}
    out = {"mode": d["mode"] if d.get("mode") in SCHED_MODES else "daily"}
    for k, lo, hi, dflt in SCHED_LIMITS:
        v = d.get(k)
        out[k] = v if type(v) is int and lo <= v <= hi else dflt
    return out


def upd_sched():
    d = _conf_json(SETTINGS_FILE).get("updates")
    since = d.get("since") if isinstance(d, dict) else 0
    return dict(_sched(d), since=since if type(since) is int else 0)     # since: when it was last changed


def _sched_words(d):
    s = _sched(d)
    if s["mode"] == "manual":
        return "only when someone presses Check for updates or Check now"
    return "%s at %02d:%02d" % ({"daily": "every day", "weekly": "every " + WEEKDAYS[s["wday"]],
                                 "monthly": "every month on day %d" % s["mday"] + (" (or the last day)" if s["mday"] > 28 else "")}[s["mode"]], s["hour"], s["minute"])


def sched_slots(s, now):
    """-> (the latest time this schedule names that has passed, the next one), or (None, None) for manual. In months that
    are too short for the chosen day, it's their last day. By the Pi's own clock and time zone, summer time included."""
    if s["mode"] == "manual":
        return None, None
    time.tzset()                                     # (the time zone may have been changed since this started)
    today, prev = datetime.date.fromtimestamp(now), None
    for k in range(-32, 33):
        d = today + datetime.timedelta(days=k)
        if s["mode"] == "weekly" and d.weekday() != s["wday"] or \
           s["mode"] == "monthly" and d.day != min(s["mday"], calendar.monthrange(d.year, d.month)[1]):
            continue
        t = time.mktime((d.year, d.month, d.day, s["hour"], s["minute"], 0, 0, 0, -1))
        if t > now:
            return prev, t
        prev = t
    return prev, None


def check_next(s, st, now):
    """When the next check is due (a time that has passed: now), None for manual. s: upd_sched(), st: chk_state()"""
    prev, nxt = sched_slots(s, now)
    if nxt is None:
        return None
    last = _num(st.get("try"))
    if last > now + 300:                             # the clock was ahead then
        last = 0
    if prev and prev > max(last, s["since"] if s["since"] <= now + 300 else 0):
        return prev                                  # its time has come, or came while the Pi was off
    if 0 < _num(st.get("fails")) <= CHECK_RETRIES:
        return min(nxt, last + CHECK_RETRY)
    return nxt


def _num(x):
    return x if type(x) in (int, float) else 0


def chk_state():
    """What the last check found: {"try", "done", "fails", "apt", "aptErr", "gh": {"self" / "isoimager" / "ventoy": {...}}}"""
    return _conf_json(UPDCHK_FILE)


def local_when(t):
    """A time in words by the Pi's own clock: "today at 03:00", "tomorrow at ..." or "Sat 3 Jan at ..." """
    d = datetime.datetime.fromtimestamp(t)
    n = (d.date() - datetime.date.today()).days
    day = {-1: "yesterday", 0: "today", 1: "tomorrow"}.get(n) or "%s %d %s" % (
        WEEKDAYS[d.weekday()][:3], d.day, ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[d.month - 1])
    return "%s at %02d:%02d" % (day, d.hour, d.minute)


def check_info():
    """For the page: the schedule, the last check and the next one."""
    s, st, now = upd_sched(), chk_state(), time.time()
    n = check_next(s, st, now) if os.path.exists(CFG["admin_socket"]) else None
    return {"sched": {k: s[k] for k in s if k != "since"}, "words": _sched_words(s), "done": _num(st.get("done")) or None,
            "next": n and ("in a few minutes" if n <= now + 60 else local_when(n)), "aptErr": st.get("aptErr"),
            "clock": "%s, %s" % (time.strftime("%H:%M"), time.tzname[time.localtime().tm_isdst > 0])}


def new_hash(pw):
    it = int((auth_rec() or {}).get("iter") or 600000)
    salt = secrets.token_bytes(16)
    return {"algo": "pbkdf2_sha256", "iter": it, "salt": salt.hex(), "hash": hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, it).hex()}


# Asking for access on the sharing page (Settings > Users can turn it off). A request is only a name and a password
# hash in the service's own folder: nobody can sign in with it until someone who may unlock admin mode approves it, and the
# root helper then copies it into users.json. Anyone who reaches the page can ask, so: a few tries per device, a cap on how
# many wait, and the same answer whether a name is taken or not.
REQ_FILE = os.path.join(STATE, "requests.json")
REQ_MAX, REQ_MAX_IP, REQ_DAYS = 20, 3, 14
REQ_TRIES, REQ_TRIES_ALL = 5, 30                     # per hour: from one device, from everyone
req_tries = []                                       # [when, ip]
req_lock = threading.Lock()


def signup_on():
    return _conf_json(SETTINGS_FILE).get("signup") is not False and bool(auth_rec()) and os.path.exists(CFG["admin_socket"])


def cleaned():
    """What the last setup removed that older versions had left behind (setup writes it, also when it's run by an update
    from the Versions card). The first time it's seen it goes into the activity log. -> dict or None"""
    c = _conf_json(os.path.join(os.path.dirname(CONFIG_FILE), "cleaned.json"))
    try:
        t = int(c["t"])
        d = {"t": t, "version": str(c["version"])[:20], "removed": [str(x)[:300] for x in c["removed"]][:40], "notes": [str(x)[:300] for x in c["notes"]][:10]}
    except (KeyError, TypeError, ValueError):
        return None
    mark = os.path.join(STATE, "cleaned-seen")
    with cleaned_lock:
        try:
            with open(mark) as fh:
                seen = fh.read(20).strip() == str(t)
        except OSError:
            seen = False
        if not seen:
            try:
                with open(mark, "w") as fh:
                    fh.write(str(t))
            except OSError:
                return d
            act_add("Setup %s removed what older versions left behind" % d["version"] if d["removed"] else "Setup %s checked for what older versions left" % d["version"],
                    kind="", cat="versions", title="Cleaned Up", facts=[["Removed", x] for x in d["removed"]] + [["Note", x] for x in d["notes"]], sys="root", net="local")
    return d if time.time() - t < 14 * 86400 else None


cleaned_lock = threading.Lock()


def req_load():
    """The requests waiting for an answer, oldest first. (Also read by the root helper, so nothing in it is trusted.)"""
    try:
        fd = os.open(REQ_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            d = json.loads(fh.read(1 << 20))
    except (OSError, ValueError):
        return []
    now, res = time.time(), []
    for r in d if isinstance(d, list) else []:
        if (isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("id", "name", "salt", "hash", "ip", "dev")) and isinstance(r.get("iter"), int)
                and re.match(r"^[0-9a-f]{16}\Z", r["id"]) and USER_RE.match(r["name"]) and re.match(r"^[0-9a-f]{32}\Z", r["salt"])
                and re.match(r"^[0-9a-f]{64}\Z", r["hash"]) and 10000 <= r["iter"] <= 5000000
                and isinstance(r.get("t"), (int, float)) and now - REQ_DAYS * 86400 < r["t"] < now + 86400):
            res.append(r)
    return res[:REQ_MAX]


def req_save(rs):
    tmp = REQ_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(rs, fh)
    os.replace(tmp, REQ_FILE)


def req_drop(i):
    with req_lock:
        rs = req_load()
        left = [r for r in rs if r["id"] != i]
        if len(left) != len(rs):
            req_save(left)
        return len(left) != len(rs)


def pw_check(pw):
    if not isinstance(pw, str) or len(pw) < PW_MIN:
        raise Fail(400, "The password needs at least %d characters." % PW_MIN)
    if len(pw) > 1024 or re.search(r"[\x00-\x1f\x7f]", pw):
        raise Fail(400, "The password can't hold control characters, or more than 1024 characters.")


def conf_write(path, d):
    """Write a conf file the service may read but not change (root helper only)."""
    tmp = path + ".new"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=2)
        fh.write("\n")
        fh.flush()
        uid = int(CFG["svc_uid"])
        if uid > 0:
            os.fchown(fd, 0, pwd.getpwuid(uid).pw_gid)
        os.fchmod(fd, 0o640)
        os.fsync(fd)
    os.replace(tmp, path)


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
    with save_lock:                              # one at a time: two would write into the same temporary file
        _save_sessions()


def _save_sessions():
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
# What was done through the page, and what was typed in its terminals: every change, download and opened file, every
# command with its time, and every sign-in, wrong password and admin unlock. Each entry says what kind it is (cat, title)
# and has its own facts (since 2.28.0), so a new folder shows its name, place and owner, and a sign-in shows the device.
# Kept in the state folder, so it survives restarts and reloads; only admin mode can clear it.
ACT_FILE = os.path.join(STATE, "activity.jsonl")
ACT_MAX = 10000                                  # entries kept (the oldest go first)
ACT_BYTES = 4 << 20                              # and at most this much on the Pi (trimmed to 3/4 of it)
act_lock = threading.Lock()
ACT_SKIP = {"upload/start", "upload/chunk", "zip/dismiss", "image/dismiss", "net/job", "versions/job", "isoimager/pick", "net/rule/preview",
            "admin/lock", "term/write", "term/resize", "activity/clear", "versions/checknow", "zip/cancel", "unzip/info"}
ACT_GET = {"download", "read", "ssh/backup/get", "ssh/key/get", "ssh/key/public"}                   # looked at rather than changed: logged too
ACT_CATS = (("files", "File Changes"), ("transfers", "Uploads and Downloads"), ("terminal", "Terminal"), ("signin", "Sign-ins and Admin"),
            ("services", "Services and Processes"), ("network", "Network"), ("ssh", "SSH"), ("drives", "Drives and Images"),
            ("versions", "Installs and Updates"), ("settings", "Settings"))
# request -> (kind, the short title under the line, the line's first words)
ACT_KIND = {
    "save": ("files", "File Edited", "Saved"), "mkdir": ("files", "Directory Added", "Made the folder"),
    "mkfile": ("files", "File Added", "Made the file"), "delete": ("files", "Deleted", "Deleted"), "rename": ("files", "Renamed", "Renamed"),
    "chmod": ("files", "Permissions Changed", "Changed the permissions of"), "chown": ("files", "Owner Changed", "Changed the owner of"),
    "move": ("files", "Moved", "Moved"), "zip/start": ("files", "Archive Made", "Compressed"),
    "unzip/start": ("files", "Archive Extracted", "Extracted"),
    "upload/finish": ("transfers", "File Uploaded", "Uploaded"), "upload/cancel": ("transfers", "Upload Cancelled", "Cancelled an upload"),
    "zipdl/prepare": ("transfers", "Downloaded as a Zip", "Downloaded as a zip:"), "download": ("transfers", "File Downloaded", "Downloaded"),
    "read": ("files", "File Opened", "Opened"),
    "procs/signal": ("services", "Process Stopped", "Sent a signal to a process"), "services/action": ("services", "Service Changed", "Service"),
    "storage/mount": ("drives", "Drive Mounted", "Mounted"), "storage/unmount": ("drives", "Drive Unmounted", "Unmounted"),
    "storage/eject": ("drives", "Drive Ejected", "Ejected"),
    "storage/bootfix": ("drives", "Boot Files Moved", "Mounted the boot files from the drive the Pi runs from"),
    "disk/table": ("drives", "New Partition Table", "New partition table on"), "disk/create": ("drives", "Partition Added", "New partition on"),
    "disk/delete": ("drives", "Partition Deleted", "Deleted a partition on"), "disk/format": ("drives", "Partition Formatted", "Formatted a partition on"),
    "disk/flag": ("drives", "Partition Flag Changed", "Changed a partition flag on"), "disk/resize": ("drives", "Partition Resized", "Resized a partition on"),
    "disk/apply": ("drives", "Partitions Changed", "Applied partition changes to"), "image/cancel": ("drives", "Job Stopped", "Stopped a drive job"),
    "ventoy/download": ("versions", "Ventoy Downloaded", "Downloaded Ventoy"), "ventoy/start": ("drives", "Ventoy", "Set up a Ventoy USB on"),
    "sdimg/start": ("drives", "SD Imager", "SD Imager"), "isoimager/start": ("drives", "ISOImager", "ISOImager"),
    "versions/update": ("versions", "Updated", "Updated"),
    "versions/install": ("versions", "Installed", "Installed"), "versions/isoimager": ("versions", "Installed", "Installed ISOImager"),
    "versions/ventoy": ("versions", "Updated", "Updated Ventoy to"), "versions/self": ("versions", "Updated", "Updated Pi-Manager to"),
    "net/fix": ("network", "Network Changed", "Network change"), "net/rule": ("network", "Firewall Changed", "Firewall change"),
    "login": ("signin", "Signed In", "Successful sign-in"), "logout": ("signin", "Signed Out", "Signed out"),
    "admin/unlock": ("signin", "Admin Unlocked", "Unlocked admin mode"), "term/open": ("terminal", "Terminal Opened", "Opened a terminal"),
    "term/close": ("terminal", "Terminal Closed", "Closed a terminal"),
    "settings/password": ("settings", "Password Changed", "Changed the sign-in password"),
    "signup": ("signin", "Access Requested", "Asked for access to shared files:"),
    "settings/users/approve": ("settings", "Guest Approved", "Gave access to"),
    "settings/users/decline": ("settings", "Request Declined", "Declined the request of"),
    "settings/users/add": ("settings", "User Added", "Added the user"), "settings/users/delete": ("settings", "User Removed", "Removed the user"),
    "settings/users/password": ("settings", "Password Changed", "Changed the password of"),
    "settings/users/rights": ("settings", "User Changed", "Changed what this user may do:"),
    "settings/session": ("settings", "Settings Changed", "Changed the automatic sign-out"),
    "ssh/apply": ("ssh", "SSH Hardening", "Changed the SSH settings"), "ssh/reset": ("ssh", "SSH Hardening", "Removed Pi-Manager's SSH settings"),
    "ssh/key/add": ("ssh", "SSH Key Added", "Added an SSH key for"), "ssh/key/delete": ("ssh", "SSH Key Removed", "Removed an SSH key from"),
    "ssh/key/make": ("ssh", "SSH Key Made", "Made an SSH key for"), "ssh/key/get": ("ssh", "SSH Key Downloaded", "Downloaded the private SSH key of"),
    "ssh/key/done": ("ssh", "SSH Private Key Deleted", "Deleted a private SSH key from the Pi's memory"),
    "ssh/key/public": ("ssh", "SSH Public Key Downloaded", "Downloaded the public half of an SSH key"),
    "ssh/key/forget": ("ssh", "Saved SSH Key Removed", "Removed a public key from the saved SSH keys"),
    "ssh/backup/make": ("ssh", "SSH Backup Made", "Backed up the SSH settings"), "ssh/backup/restore": ("ssh", "SSH Backup Restored", "Restored the SSH settings from"),
    "ssh/backup/delete": ("ssh", "SSH Backup Deleted", "Deleted the SSH backup"), "ssh/backup/get": ("ssh", "SSH Backup Downloaded", "Downloaded the SSH backup"),
}
ACT_VERB = {k: v[2] for k, v in ACT_KIND.items()}


def _act_path(p, name=None):
    p = str(p or "").strip("/")
    if name:
        p = (p + "/" if p else "") + str(name)
    return ("/" + p) if WHOLE else (p or "the top folder")


def act_describe(ep, d, resp, note=None):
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
    if ep == "settings/session" and isinstance(d.get("signup"), bool) and "idle" not in d:
        return "Asking for access on the sharing page: turned " + ("on" if d["signup"] else "off")
    if ep == "settings/session" and isinstance(d.get("updates"), dict):
        return "Changed when to look for updates" + (" (and other settings)" if len(d) > 1 else ": " + _sched_words(d["updates"]))
    if ep == "settings/session" and "ssh_keep" in d and "idle" in d:
        return "Changed the automatic sign-out and how long the Pi keeps a new private SSH key"
    if ep == "settings/session" and "ssh_keep" in d:
        return "Changed how long the Pi keeps a new private SSH key" + (": " + _minsec(d["ssh_keep"]) if type(d["ssh_keep"]) is int else "")
    if ep.startswith("settings/users/") or ep == "signup" or ep in ("ssh/key/add", "ssh/key/delete", "ssh/key/make", "ssh/key/get"):
        return ("%s %s" % (verb, str(d.get("name") or d.get("user") or "")[:40])).strip()
    if ep.startswith("ssh/backup/") and d.get("name"):
        return ("%s %s" % (verb, str(d.get("name"))[:80])).strip()
    if ep == "term/open":
        return "Opened a root terminal" if d.get("root") else verb
    if ep == "services/action":
        w = {"start": "Started", "stop": "Stopped", "restart": "Restarted"}.get(str(d.get("action")), "Changed")
        return "%s the service %s" % (w, str(d.get("unit") or d.get("name") or "")[:120])
    if ep == "procs/signal":
        return "%s %s" % ("Ended the process" if (d.get("sig") or "term") == "term" else "Killed the process",
                          (note or {}).get("name") or ("with PID %s" % str(d.get("pid"))[:12]))
    if items:
        names = [str(x.get("name") if isinstance(x, dict) else x) for x in items]
        bits.append(", ".join(names[:5]) + (" and %d more" % (len(names) - 5) if len(names) > 5 else ""))
        if d.get("p") is not None and not isinstance(d.get("p"), list):
            bits.append(("from " if ep in ("move", "zipdl/prepare", "zip/start") else "in ") + _act_path(d.get("p")))
    elif "p" in d and ep not in ("procs/signal",):
        bits.append(_act_path(d.get("p"), d.get("name") if ep in ("mkdir", "mkfile") else None))
    if d.get("dest") is not None and ep in ("move", "zip/start"):
        bits.append("to " + _act_path(d.get("dest")))
    if ep in ("chmod",) and d.get("mode") is not None:
        bits.append("(%s)" % d.get("mode"))
    if ep in ("chown",) and (d.get("owner") or d.get("group")):
        bits.append("(%s)" % ":".join(str(x) for x in (d.get("owner") or "", d.get("group") or "")))
    for k in ("dev", "disk"):
        if d.get(k) and ep not in ("sdimg/start", "isoimager/start"):
            bits.append("/dev/" + str(d[k]).replace("/dev/", "")[:40])
            break
    if ep in ("sdimg/start", "isoimager/start"):
        op = str(d.get("op") or "")
        bits = [": " + {"backup": "back up", "expand": "add growing on the first start to"}.get(op, op)]
        bits.append(str(resp.get("src") or d.get("img") or d.get("dev") or ""))
        if resp.get("dest"):
            bits.append("to " + str(resp["dest"]))
    if ep in ("versions/update", "versions/install") and isinstance(d.get("pkgs"), list):
        names = [str(x) for x in d["pkgs"][:8]]
        if ep == "versions/install":                    # the GitHub tools come as flags, not package names
            names += ["ISOImager"] if d.get("isoimager") is True else []
        else:                                           # Update all: the other parts come as versions
            names += ["%s %s" % (n, str(d[k])[:12]) for k, n in (("ventoy", "Ventoy"), ("isoimager", "ISOImager"), ("self", "Pi-Manager"))
                      if isinstance(d.get(k), str)]
        bits.append(", ".join(names))
    if ep in ("versions/ventoy", "versions/self", "versions/isoimager") and d.get("version"):
        bits.append(str(d["version"]))
    if ep in ("net/fix", "net/rule"):
        job = resp.get("job") if isinstance(resp.get("job"), dict) else {}
        title = resp.get("title") or job.get("title")
        if title:
            bits.append(": " + str(title))
    if ep == "disk/apply" and isinstance(d.get("ops"), list):
        bits.append("(%d change%s)" % (len(d["ops"]), "" if len(d["ops"]) == 1 else "s"))
    txt = (verb + " " + " ".join(b for b in bits if b)).replace(" : ", ": ").strip()
    return txt[:300]


def _act_mode(m):
    try:
        m = int(str(m), 8)
    except ValueError:
        return str(m)[:12]
    return "%s (%s)" % (stat.filemode(m)[1:], "%04o" % m)


def act_facts(ep, d, resp, note=None):
    """-> (kind, title, [[label, value], ...]): what the entry's card shows, in words that fit this kind of entry."""
    d = d if isinstance(d, dict) else {}
    resp = resp if isinstance(resp, dict) else {}
    note = note if isinstance(note, dict) else {}
    cat, title, _v = ACT_KIND.get(ep) or ("settings", "Change", "")
    f = []

    def add(label, value):
        if value not in (None, "", []):
            f.append([label, str(value)[:600]])

    def where(p, label):
        """A file or folder: its name, the folder it's in, and the full path."""
        p = str(p or "").strip("/")
        head, _s, tail = p.rpartition("/")
        add(label, tail or "/")
        add("Where", _act_path(head) if tail else "")
        add("Full path", _act_path(p))
    items = d.get("items") if isinstance(d.get("items"), list) else None
    names = [str(x.get("name") if isinstance(x, dict) else x) for x in items or []]
    many = ", ".join(names[:30]) + (" and %d more" % (len(names) - 30) if len(names) > 30 else "")
    isdir = note.get("dir")
    if ep in ("mkdir", "mkfile"):
        where((str(d.get("p") or "") + "/" + str(d.get("name") or "")), "Folder" if ep == "mkdir" else "File")
        add("Owner", note.get("owner"))
        add("Permissions", _act_mode(note["mode"]) if note.get("mode") else None)
    elif ep in ("save", "read", "download"):
        where(d.get("p"), "File")
        add("Size", _hsize(note["size"]) if isinstance(note.get("size"), int) else None)
        if ep == "save" and isinstance(note.get("was"), int):
            add("Size before", _hsize(note["was"]))
    elif ep in ("upload/finish", "upload/cancel"):
        if note.get("p"):
            where(note.get("p"), "File")
        add("Size", _hsize(note["size"]) if isinstance(note.get("size"), int) else None)
        add("Replaced a file", "Yes" if note.get("replaced") else None)
    elif ep == "delete":
        if isdir is not None:
            title = "Directory Deleted" if isdir else "File Deleted"
        where(d.get("p"), "Folder" if isdir else "File")
        add("Inside it", "%d files and folders, deleted too" % note["n"] if note.get("n") else None)
        add("Owner", note.get("owner"))
        add("Size", _hsize(note["size"]) if isinstance(note.get("size"), int) and not isdir else None)
    elif ep == "rename":
        new = str(d.get("to") or "")
        old = str(d.get("p") or "").strip("/")
        if "/" in new and new.strip("/").rpartition("/")[0] != old.rpartition("/")[0]:
            title = "Moved"
        add("Old name", _act_path(old))
        add("New name", _act_path(new if "/" in new else (old.rpartition("/")[0] + "/" + new)))
    elif ep in ("chmod", "chown"):
        where(d.get("p"), "Folder" if isdir else "File")
        if ep == "chmod":
            add("New permissions", _act_mode(d.get("mode")))
            add("Before", _act_mode(note["mode"]) if note.get("mode") else None)
        else:
            add("New owner", d.get("owner"))
            add("New group", d.get("group"))
            add("Before", note.get("owner"))
            add("Changed", "%d items" % resp["changed"] if int(resp.get("changed") or 0) > 1 else None)
    elif ep == "move":
        title = "Copied" if d.get("copy") else "Moved"
        add("Items" if len(names) != 1 else "Item", many)
        add("From", _act_path(d.get("p")))
        add("To", _act_path(d.get("dest")))
    elif ep == "zip/start":
        add("Archive", d.get("name"))
        add("Saved in", _act_path(d.get("dest") if d.get("dest") is not None else d.get("p")))
        add("Holds", many)
        add("From", _act_path(d.get("p")))
        add("Password", "Yes" if d.get("password") else None)
    elif ep == "unzip/start":
        where(d.get("p"), "Archive")
        add("Extracted to", _act_path(d.get("dest")) if d.get("dest") is not None else None)
    elif ep == "zipdl/prepare":
        add("Zip file", resp.get("name"))
        add("Holds", many)
        add("From", _act_path(d.get("p")))
    elif ep == "services/action":
        title = {"start": "Service Started", "stop": "Service Stopped", "restart": "Service Restarted"}.get(str(d.get("action")), title)
        add("Service", d.get("unit") or d.get("name"))
        add("Result", resp.get("message"))
    elif ep == "procs/signal":
        add("Process", note.get("name"))
        add("PID", d.get("pid"))
        add("How", "Asked to end (SIGTERM)" if (d.get("sig") or "term") == "term" else "Ended by force (SIGKILL)")
    elif ep == "term/open":
        title = "Root Terminal Opened" if d.get("root") else title
        add("Terminal", resp.get("n"))
        add("Folder", _act_path(d.get("p")) if isinstance(d.get("p"), str) else None)
        add("Commands", "Not recorded: that needs bash, and this shell is " + note["shell"] if note.get("shell") else None)
    elif ep == "term/close":
        add("Terminal", note.get("n"))
        add("Was open for", _took(note["open"]) if note.get("open") else None)
    elif ep in ("sdimg/start", "isoimager/start"):
        op = str(d.get("op") or "")
        title = title + ": " + {"backup": "Back Up", "edit": "Edit Image", "expand": "Grow on First Start"}.get(op, op.capitalize())
        add("From" if resp.get("dest") else "Image", resp.get("src"))
        add("To", resp.get("dest"))
        if op in ("backup", "shrink") and ep.startswith("sd") and d.get("size") is None:
            add("Free space left in it", (_hsize(int(d.get("extra", 1024)) << 20) if int(d.get("extra", 1024)) else "None") if str(d.get("extra", 1024)).isdigit() else None)
        if op == "edit" and isinstance(d.get("sizes"), dict):
            for n, z in list(d["sizes"].items())[:12]:
                add("Partition %s" % str(n)[:4], _hsize(z) if type(z) is int else None)
            add("Grows on the first start", "Yes" if d.get("autoexpand") else None)
        add("Compressed", d.get("compress"))
    elif cat == "drives":
        dev = d.get("dev") or d.get("disk") or resp.get("dev")
        add("Drive", "/dev/" + str(dev).replace("/dev/", "") if dev else None)
        add("Partition", d.get("partn"))
        add("Mounted at", resp.get("mountpoint"))
        add("File system", d.get("fs"))
        add("Table", {"gpt": "GPT", "msdos": "MBR"}.get(str(d.get("table") or "")))
        add("Flag", "%s %s" % (d["flag"], "on" if d.get("on") else "off") if d.get("flag") else None)
        if ep == "disk/apply" and isinstance(d.get("ops"), list):
            for i, o in enumerate(d["ops"][:12]):
                if isinstance(o, dict):
                    add("Change %d" % (i + 1), " ".join(str(x) for x in (PM_OPS.get(o.get("op"), o.get("op")), "partition %s" % o["partn"] if o.get("partn") else "",
                                                                       o.get("fs") or "", _hsize(o["size"]) if isinstance(o.get("size"), int) else "") if x))
    elif ep in ("versions/update", "versions/install"):
        add("Packages", ", ".join(str(x) for x in (d.get("pkgs") or [])[:40]))
        for k, n in (("ventoy", "Ventoy"), ("isoimager", "ISOImager"), ("self", "Pi-Manager")):
            add(n, (d[k] if isinstance(d.get(k), str) else "the newest") if d.get(k) else None)
    elif cat == "versions":
        add("Version", d.get("version"))
    elif cat == "network":
        job = resp.get("job") if isinstance(resp.get("job"), dict) else {}
        add("Change", resp.get("title") or job.get("title"))
        for i, c in enumerate((job.get("cmds") or job.get("commands") or [])[:12]):
            add("Command" if i == 0 else "Then", c if isinstance(c, str) else " ".join(str(x) for x in c) if isinstance(c, list) else None)
    elif ep == "signup":
        add("Name", d.get("name"))
        add("Can sign in", "Not until it's approved under Settings, Users")
    elif ep.startswith("settings/users"):
        add("User", d.get("name"))
        if d.get("folder"):
            add("Guest of the folder", "/" + str(d["folder"]).strip("/"))
            add("May add and delete files", "Yes" if d.get("write") else "No")
        if "admin" in d:
            add("May unlock admin mode", "Yes" if d.get("admin") else "No")
        if "terminal" in d:
            add("May use the Terminal", "Yes" if d.get("terminal") else "No")
    elif ep == "settings/session":
        if isinstance(d.get("signup"), bool):
            add("People can ask for access", "Yes" if d["signup"] else "No")
        if type(d.get("ssh_keep")) is int:
            add("New private SSH keys are kept for", _minsec(d["ssh_keep"]))
        if isinstance(d.get("updates"), dict):
            add("Looks for updates", _sched_words(d["updates"]))
        for k, n in (("idle", "Signed out when idle for"), ("hours", "Signed out at the latest after"), ("days", "Remembered devices stay signed in")):
            if d.get(k) is not None:
                add(n, _span(d[k] * {"idle": 1, "hours": 3600, "days": 86400}[k]) if isinstance(d[k], int) and d[k] else "Never")
    elif ep == "ssh/apply" and isinstance(d.get("set"), dict):
        for k, v in list(d["set"].items())[:16]:
            add(SSH_NAMES.get(k, k), ", ".join(str(x) for x in v) or "Everyone" if isinstance(v, list) else v)
    elif ep.startswith("ssh/key"):
        add("Account", d.get("user") or resp.get("user"))
        add("Key", resp.get("fp") or d.get("fp"))
        add("Name", resp.get("comment"))
    elif ep.startswith("ssh/backup"):
        add("Backup", resp.get("name") or d.get("name"))
    return cat, title, f


ACT_JOBS = {"sdimg/start", "isoimager/start", "ventoy/start", "ventoy/download", "versions/update", "versions/install", "versions/self",
            "versions/ventoy", "versions/isoimager", "zip/start", "unzip/start", "net/fix", "net/rule"}


def _took(s):
    s = int(round(s))
    return "%d s" % s if s < 60 else "%d min %d s" % (s // 60, s % 60) if s < 3600 else "%d h %d min" % (s // 3600, s % 3600 // 60)


def _minsec(s):
    m, s = divmod(int(s), 60)
    return " ".join("%d %s%s" % (n, w, "" if n == 1 else "s") for n, w in ((m, "minute"), (s, "second")) if n) or "0 seconds"


def _span(s):
    s = int(s)
    for n, w in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if s >= n and s % n == 0:
            return "%d %s%s" % (s // n, w, "" if s == n else "s")
    return "%d seconds" % s


# Commands typed in a terminal can hold passwords and keys. The ones that can be recognised (by their name, by the option
# of a well-known program, or by their shape) are replaced with dots before anything is written to the log. Where it's a
# guess, it hides too much rather than too little. It can't know every program: a space in front keeps a command out.
_RED = "\u2022\u2022\u2022"
_V = r"""(?:\$?"(?:[^"\\]|\\.)*"|\$?'[^']*'|(?:[^\s"'|;&<>\\]|\\.)+)"""      # one value: "quoted", 'quoted' or bare
_VQ = r"""(?:"(?:[^"\\]|\\.)*"|'[^']*'|[^\s"'|;&,<>]+)"""                      # the same inside other text: stops at a comma too
_SEC = (r"(?:pass(?:w(?:or)?d|phrase|wd|code)?|pwd|psk|(?<![a-z])(?:pin|otp|sid)|secret|token|bearer|credentials?|cookie|authorization|session[_-]?id|"
        r"(?:api|auth|access|private|secret|account|encryption|master|license|preshared|pre-shared|signing)[_-]?key)")
ACT_RED = [(re.compile(p, re.I | re.S), r) for p, r in (
    # what's put in from here-documents and here-strings
    (r"(<<-?[ \t]*(['\"]?)([\w.-]+)\2[^\n]*\n).*?(\n[ \t]*\3[ \t]*(?=\n|$)|$)", r"\1" + _RED + r"\4"),
    (r"(<<<\s*)" + _V, r"\1" + _RED),
    # a header: Authorization, Cookie and X-...-Key/Token, to the end of its quotes
    (r"((?:authorization|cookie|key|token|secret|auth)\s*:\s*)[^\"'\n]+(?=[\"'])", r"\1" + _RED),
    # NAME=value for shell variables whose name says it (DB_PASS, API_KEY, PW, GITHUB_TOKEN...)
    (r"((?:PASS|PWD|PW|PSK|SECRET|TOKEN|KEY|CREDENTIAL|AUTH)\w*=)" + _V, r"\1" + _RED),
    # password=x, "token": "x", pass=x, --auth-key=x, ?key=x&sig=x
    (r"(" + _SEC + r"[\w-]*[\"']?\s*[=:]\s*)" + _VQ, r"\1" + _RED),
    (r"([?&](?:key|sig|signature|auth|code|access|k|p|pw)=)[^&\s\"']+", r"\1" + _RED),
    (r"(\b(?:pass|env|stdin|psk):)(?=\S)" + _VQ, r"\1" + _RED),
    # --password x, password x (nmcli, rclone, aws configure set aws_secret_access_key x...)
    (r"(--?[\w-]{0,40}" + _SEC + r"[\w-]*\s+)(?!-)" + _V, r"\1" + _RED),
    (r"((?<![\w./-])(?:password|passphrase|pass|psk|secret|token|wep-key\d?|[\w.-]{0,40}_(?:key|token|secret|password))\s+)(?![-|;&<>])" + _V, r"\1" + _RED),
    # the options of well-known programs
    (r"(\b(?:mysql|mysqldump|mysqladmin|mysqlimport|mariadb|mariadb-\w+)\b[^|;&\n]*?\s-p)(?=\S)" + _V, r"\1" + _RED),
    (r"(\bsshpass\s+(?:-\w+\s+)*?-p\s*)" + _V, r"\1" + _RED),
    (r"(\b(?:7z|7za|7zz|7zr|rar|unrar)\b[^|;&\n]*?\s-h?p)(?=\S)" + _V, r"\1" + _RED),
    (r"(\b(?:zip|unzip|zipcloak|mosquitto_pub|mosquitto_sub|mosquitto_rr|ipmitool|sqlcmd|rpcclient)\b[^|;&\n]*?\s-P\s*)" + _V, r"\1" + _RED),
    (r"(\b(?:useradd|usermod|adduser)\b[^|;&\n]*?\s-p\s*)" + _V, r"\1" + _RED),
    (r"(\b(?:docker|podman|helm|nerdctl|buildah|skopeo|oc|az|npm|pnpm|yarn|heroku|doctl)\b[^|;&\n]*?\blogin\b[^|;&\n]*?\s-p\s*)" + _V, r"\1" + _RED),
    (r"(\b(?:redis-cli|ldapsearch|ldapadd|ldapmodify|ldappasswd)\b[^|;&\n]*?\s-[aws]\s*)" + _V, r"\1" + _RED),
    (r"(\bopenssl\b[^|;&\n]*?\s-(?:k|K|passin|passout|pass|hmac)\s+)" + _V, r"\1" + _RED),
    (r"(\b(?:curl|wget|lftp|http|https|xh)\b[^|;&\n]*?\s(?:-u|--user|--proxy-user|-U|-a|--auth)\s*(?:=\s*)?[\"']?[^\s:,\"']+[:,])[^\"'\n]*?(?=[\"']|\s|$)", r"\1" + _RED),
    (r"(\bcurl\b[^|;&\n]*?\s(?:-b|--cookie)\s*)" + _V, r"\1" + _RED),
    (r"(\s(?:-U|--user)[ =]?[\"']?[^\s%\"']+%)[^\s\"']+", r"\1" + _RED),                 # smbclient -U name%password
    (r"(\bhtpasswd\b[^|;&\n]*?\s-\w*b\w*\s(?:[^|;&\n]*\s)?)" + _V + r"(?=\s*(?:$|[|;&\n]))", r"\1" + _RED),
    (r"(\bwpa_passphrase\s+" + _V + r"\s+)" + _V, r"\1" + _RED),
    (r"(\b(?:vault|bw|op|gh|glab|tailscale|cloudflared|ngrok|rclone|wrangler|hcloud|pi-manager-passwd|chpasswd|smbpasswd|mkpasswd|grub-mkpasswd-pbkdf2|vncpasswd|htdigest)"
     r"\s+(?:login|unlock|authtoken|add-authtoken|config add-authtoken|obscure)?\s*)(?!-|login|unlock|up|down|status|config|copy|sync|ls|auth)(?=[^\s|;&]*[\d.$])" + _V, r"\1" + _RED),
    # a password sent into a program that asks for one
    (r"(\b(?:echo|printf)\s+)[^|\n]+(\|[^\n]*?\b(?:sudo\s+(?:-\w+\s+)*-\w*S|chpasswd|passwd|openssl|smbpasswd|cryptsetup|gpg|kinit|su|docker|podman|helm|gh|vncpasswd|ssh-keygen|ssh-add|base64|faillock|"
     r"pass|age|restic|borg|htpasswd|mkpasswd|wpa_passphrase)\b)", r"\1" + _RED + r" \2"),
    # user:password@ and token@ in an address
    (r"(\b[a-z][a-z0-9+.-]*://[^\s/:@\"']*:)[^\s/@\"']+(@)", r"\1" + _RED + r"\2"),
    (r"(\bhttps?://)[^\s/:@\"']{16,}(@)", r"\1" + _RED + r"\2"),
    (r"(\b(?:Bearer|Basic|Token)\s+)[A-Za-z0-9._~+/=-]{8,}", r"\1" + _RED),
    # keys known by their shape
    (r"\b(?:gh[oprsu]_|github_pat_|glpat-|xox[a-z]-|sk-|sk_live_|sk_test_|rk_live_|pk_live_|AIza|ya29\.|hf_|npm_|pypi-|dop_v1_|tskey-|hvs\.|eyJ[\w-]+\.eyJ|SG\.|shpat_|AGE-SECRET-KEY-)[\w.=-]{8,}", _RED),
    (r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", _RED),
    (r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*-----|$)", _RED),
)]


def act_redact(cmd):
    cmd = cmd[:8000]                                     # (what's kept is 4,000)
    for rx, to in ACT_RED:
        cmd = rx.sub(to, cmd)
    return cmd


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


act_running = set()                              # ids of commands that are still going on


def _act_tail(size=256 << 10):
    """-> (offset, [lines as bytes]) of the last part of the log (act_lock held)."""
    with open(ACT_FILE, "rb") as fh:
        n = fh.seek(0, 2)
        off = max(0, n - size)
        fh.seek(off)
        b = fh.read()
    if off:
        cut = b.find(b"\n") + 1
        off, b = off + cut, b[cut:]
    return off, b.splitlines(True)


def _act_retail(off, lines, i, new=None):
    """Take line i out (or put `new` in its place), writing only from there on (act_lock held)."""
    with open(ACT_FILE, "r+b") as fh:
        fh.seek(off + sum(len(l) for l in lines[:i]))
        fh.write((new or b"") + b"".join(lines[i + 1:]))
        fh.truncate()


def act_write(e, merge=None, window=0, stop=None, count=True, weak=False):
    """Add an entry. merge: it takes the place of the entry with the same key less than `window` seconds old, with a count
    (n) and the first time (t0); stop: a key whose newer entry ends that (a sign-in that worked, for wrong passwords).
    count False: the same thing seen twice (a browser asks for one download several times), so no count; weak: it never
    takes the place of one that isn't (a stopped download, of the one that finished)."""
    if merge:
        e["mk"] = merge
    if stop:
        e["sk"] = stop
    if weak:
        e["weak"] = True
    with act_lock:
        try:
            if merge and os.path.exists(ACT_FILE):
                off, lines = _act_tail()
                for i in range(len(lines) - 1, -1, -1):
                    if merge.encode() not in lines[i]:
                        continue
                    try:
                        o = json.loads(lines[i])
                    except ValueError:
                        continue
                    if stop and o.get("sk") == stop and o.get("ok"):
                        break
                    if o.get("mk") == merge:
                        if 0 <= e["t"] - float(o.get("t") or 0) <= window:
                            if weak and not o.get("weak"):
                                return
                            if count:
                                e["n"], e["t0"] = int(o.get("n") or 1) + 1, o.get("t0") or o.get("t")
                            _act_retail(off, lines, i)
                        break
            fd = os.open(ACT_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as fh:
                fh.write(json.dumps(e) + "\n")
            if os.path.getsize(ACT_FILE) > ACT_BYTES:
                with open(ACT_FILE, encoding="utf-8", errors="replace") as fh:
                    keep = fh.readlines()[-ACT_MAX:]
                size, cut = sum(len(l) for l in keep), 0
                while cut < len(keep) and size > ACT_BYTES * 3 // 4:
                    size -= len(keep[cut])
                    cut += 1
                tmp = ACT_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.writelines(keep[cut:])
                os.chmod(tmp, 0o600)
                os.replace(tmp, ACT_FILE)
        except OSError as x:
            log("activity log:", os_msg(x))


def act_update(eid, **kv):
    """Fill in an entry that was written while it was still going on (a command that ran for a while)."""
    with act_lock:
        try:
            off, lines = _act_tail(ACT_BYTES * 2)
            for i in range(len(lines) - 1, -1, -1):
                if eid.encode() in lines[i]:
                    o = json.loads(lines[i])
                    if o.get("id") == eid:
                        o.update(kv)
                        _act_retail(off, lines, i, (json.dumps({k: v for k, v in o.items() if v is not None}) + "\n").encode())
                        return True
        except (OSError, ValueError):
            pass
    return False


def act_add(what, ip="", ua="", who="", ok=True, admin=False, unlock=None, upd=None, kind="", merge=None, window=0, stop=None, count=True, weak=False, **x):
    """unlock: how admin mode was on ("once" or "system": the admin password was accepted for this one change;
    "timed": unlocked for 10 minutes). Only that the password was accepted, never the password. upd: an update
    whose changelog the page can open ({"what": "self" or "isoimager", "version"}). x: cat, title, facts, sys (the system
    user it was done as), user (who was signed in) and whatever else this kind of entry has."""
    scope = x.pop("net", None) or ip_scope(ip)             # (net="local": the Pi itself did it, there is no address)
    # an outside address gets no host name: a reverse lookup would ask a name server its owner may run
    e = {"t": round(time.time(), 1), "what": str(what)[:300], "ip": ip, "host": act_host(ip) if ip and scope == "local" else "",
         "dev": _act_device(ua), "who": who, "ok": bool(ok), "admin": bool(admin), "kind": kind or _act_kind(ua), "net": scope}
    if admin and unlock in ("once", "system", "timed"):
        e["unlock"] = unlock
    if isinstance(upd, dict):
        e["upd"] = upd
    e.update({k: v for k, v in x.items() if v not in (None, "", [])})
    act_write(e, merge, window, stop, count, weak)


ACT_OLD = (("terminal", r"^Opened a terminal"), ("signin", r"sign-in|Signed (in|out)|admin (mode|password)|system drive for one|Unlocked"),
           ("transfers", r"^(Uploaded|Downloaded as|Cancelled an upload)"), ("network", r"^(Network|Firewall) change"),
           ("services", r"^(Service|Sent a signal)"), ("versions", r"^(Refreshed|Updated|Installed|Downloaded Ventoy)"),
           ("drives", r"/dev/|^(SD Imager|ISOImager|Mounted|Unmounted|Ejected|Stopped writing|Applied|New partition|Set up a Ventoy)"),
           ("settings", r"^Cleared"), ("files", r"."))


def act_read(offset=0, limit=25, cat="", q="", user=None):
    """One page of the log, newest first, with the total count and the size of the file on the Pi. cat, q: only this kind,
    only entries that hold this text; user: only this user's."""
    with act_lock:
        try:
            with open(ACT_FILE, encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
            size = os.path.getsize(ACT_FILE)
        except OSError:
            lines, size = [], 0
    lines.reverse()

    def fix(l):
        try:
            e = json.loads(l)
        except ValueError:
            return None
        if not isinstance(e, dict):
            return None
        if e.get("net") not in ("local", "outside"):     # logged before 2.25.0: worked out from its address now
            e["net"] = ip_scope(e.get("ip"))
        if not e.get("cat"):                             # logged before 2.28.0: from its line
            e["cat"] = next(c for c, rx in ACT_OLD if re.search(rx, str(e.get("what") or "?")))
            e["old"] = True
        if e.get("run") and e.get("id") not in act_running:      # Pi-Manager was restarted while it ran
            e.pop("run")
            e["lost"] = True
        for k in ("mk", "sk", "weak"):
            e.pop(k, None)
        return e
    if not cat and not q and user is None:
        return [e for e in map(fix, lines[offset:offset + limit]) if e], len(lines), size
    q = q.lower()
    out = []
    for l in lines:
        e = fix(l)
        if not e or (cat and e["cat"] != cat) or (user is not None and e.get("user") != user):
            continue
        if q and q not in " ".join([str(e.get(k) or "") for k in ("what", "title", "cmd", "ip", "host", "user", "cwd")] +
                                   [str(v) for _k, v in e.get("facts") or []]).lower():
            continue
        out.append(e)
    return out[offset:offset + limit], len(out), size


def new_session(remember, user=""):
    t = secrets.token_urlsafe(32)
    now = time.time()
    _idle, hours, days = sess_cfg()
    exp = now + (days * 86400 if remember else hours * 3600)
    s = {"exp": exp, "last": now, "user": user, "ver": account(user)["salt"], "csrf": secrets.token_urlsafe(24), "remember": bool(remember), "app": VERSION}
    with lock:
        sessions[_th(t)] = s
    save_sessions()
    return t, s


def get_session(t, touch=True):
    if not t:
        return None
    k = _th(t)
    now = time.time()
    idle = sess_cfg()[0]
    with lock:
        s = sessions.get(k)
        if not s:
            return None
        idle_ok = s.get("remember") or not idle or now - s.get("last", 0) <= idle
        rec = account(s.get("user") or "")
        if rec and s.get("ver") != rec["salt"] and s.get("elev_grace", 0) > now:
            s["ver"] = rec["salt"]                       # this very sign-in is changing its own password: it stays signed in
        if not rec or s["exp"] <= now or s.get("ver") != rec["salt"] or not idle_ok:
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
REQ = threading.local()          # per request. Root side: .sys = system drives unlocked for this request.
#                                  Service side: .low = signed in without the right to unlock admin mode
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


# What decides who gets in over SSH, or hands out a private key, takes the admin password each time, also while admin mode is on:
# the page asks for it (admin/unlock with ask), and the token it gets is good for one of these.
ASK_ALWAYS = {"ssh/key/make", "ssh/key/add", "ssh/key/delete", "ssh/key/get", "ssh/apply", "ssh/reset", "ssh/backup/restore"}
ask_tokens = {}         # token hash -> what it was used for ("": nothing yet)


def ask_take(t, what):
    """Use up an unlock for one of ASK_ALWAYS. A download may come in twice (some browsers ask again after their own question)."""
    h = _th(t)
    with lock:
        for k in [k for k in ask_tokens if k not in elev_tokens]:
            ask_tokens.pop(k)
        if h not in ask_tokens or ask_tokens[h] not in ("", what) or (ask_tokens[h] and not what.startswith("ssh/key/get")):
            raise Fail(403, "This needs the admin password each time, also while admin mode is on.", needPw=True)
        ask_tokens[h] = what


def ask_once(t, what, fn):
    """fn() with that unlock. When it fails nothing was done: the same password covers another try, like after a question
    the page asks first."""
    ask_take(t, what)
    try:
        return fn()
    except Fail:
        with lock:
            if _th(t) in ask_tokens:
                ask_tokens[_th(t)] = ""
        raise


def sys_ok(t):
    """The admin unlock behind this token was the extra one for the system drives."""
    return elev_ok(t) and _th(t) in sys_tokens


# ----------------------------------------------------------------------------- safe paths
class Fail(Exception):
    def __init__(self, code, msg, **extra):
        Exception.__init__(self, msg)
        self.code, self.msg, self.extra = code, msg, extra


def _private():
    """Where Pi-Manager keeps its own files (the activity log, who is signed in, the password hashes), as parts of a path."""
    res = []
    for p in (STATE, os.path.dirname(CONFIG_FILE)):
        for q in {os.path.abspath(p), os.path.realpath(p)}:
            r = os.path.relpath(q, ROOT)
            if r != "." and not r.startswith(".."):
                res.append(r.split("/"))
    return res


def guard_private(parts, whole=False):
    """Someone signed in without the right to unlock admin mode can't open or change those through Files. whole: the
    request is about everything in the folder too (a zip, a move, a delete), so a folder above them is refused as well."""
    if getattr(REQ, "low", False) and any(parts[:len(p)] == p or (whole and p[:len(parts)] == parts) for p in PRIVATE):
        raise Fail(403, "That's where Pi-Manager keeps its own files, like the activity log and the passwords. Only a user "
                        "who may unlock admin mode can open it.", noAdmin=True)


def clean_rel(rel):
    """A path from a request -> its parts. A guest's paths start at their own folder, whatever they look like: there is
    no way to write one that leads out of it (".." is refused, and a symbolic link is never followed)."""
    out = _clean_rel(rel)
    j = getattr(REQ, "jail", None)
    if j is not None:
        if not j or any(x.startswith(".") for x in out):
            raise Fail(403, "You can't open that.")
        out = j + out
    guard_private(out)
    return out


def _clean_rel(rel):
    rel = str(rel or "")
    if len(rel) > 4096 or re.search(r"[\x00-\x1f\x7f]", rel):
        raise Fail(400, "Invalid path.")
    out = []
    for seg in rel.split("/"):                    # (a backslash is an ordinary character in a Linux file name)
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
    if getattr(REQ, "jail", None) is not None and name.startswith("."):
        raise Fail(400, "A name can't start with a dot here.")
    if getattr(REQ, "jail", None) is not None and BIDI.search(name):
        raise Fail(400, "That name holds hidden characters that turn text around, so it could pass for another name.")
    if (not name or name in (".", "..") or len(name.encode("utf-8", "surrogateescape")) > 255
            or NAME_BAD.search(name) or PART_RE.match(name)):
        raise Fail(400, "Invalid name: it can't be empty, \".\" or \"..\", contain / or \\ or control characters, or be over 255 bytes.")
    return name


O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


PRIVATE = _private()


def share_ok(parts):
    """May this folder be handed to guests? Not the top, not the system's folders, nothing hidden, and nothing that holds
    Pi-Manager's own files or the home folder with the keys and start-up files of the user it runs as."""
    p = "/" + rel_str(parts)
    if not parts or (WHOLE and len(parts) < 2):
        raise Fail(400, "Choose a folder further down than %s: a guest gets everything inside it." % (p if parts else "the top"))
    if WHOLE and parts[0] in SHARE_NEVER | NO_WRITE:
        raise Fail(400, "/%s belongs to the system and can't be shared." % parts[0])
    if any(x.startswith(".") for x in parts):
        raise Fail(400, "A hidden folder can't be shared.")
    try:
        home = os.path.relpath(os.path.realpath(pwd.getpwuid(int(CFG.get("svc_uid") or os.getuid())).pw_dir), ROOT).split("/")
    except (KeyError, ValueError):
        home = None
    if home and home[:len(parts)] == parts:
        raise Fail(400, "%s holds the settings and keys of the user Pi-Manager runs as. Choose or make a folder inside it." % p)
    if any(parts[:len(x)] == x or x[:len(parts)] == parts for x in PRIVATE):
        raise Fail(400, "%s holds Pi-Manager's own files, so it can't be shared." % p)


def in_jail(parts):
    j = getattr(REQ, "jail", None)
    return j is None or (len(j) > 0 and parts[:len(j)] == j)


def guard_write(parts):
    if WHOLE and parts and parts[0] in NO_WRITE:
        raise Fail(403, "/%s is protected and can't be changed from here." % parts[0])


def guard_remove(parts):
    guard_write(parts)
    guard_private(parts, True)
    if getattr(REQ, "jail", None) is not None and len(parts) <= len(REQ.jail):
        raise Fail(403, "The shared folder itself can't be deleted or renamed.")
    if WHOLE and len(parts) <= 1:
        raise Fail(403, "Top-level folders like /%s can't be deleted, moved or renamed from here." % parts[0])
    if parts == _clean_rel(CFG["home"]):
        raise Fail(403, "Your home folder can't be deleted, moved or renamed from here.")


def keep_line_ends(old, text):
    """The text from the browser's editor, which only knows \\n, with the line ends the file (old, bytes) had: each line that
    is still there keeps its own, and new ones get the kind most lines have. -> bytes"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    was = re.findall(r"([^\r\n]*)(\r\n|\n|\r|\Z)", old.decode("utf-8", "surrogateescape"))
    ends = [e for _, e in was if e]
    if not any(e != "\n" for e in ends):
        return text.encode("utf-8")
    usual = max(("\r\n", "\n", "\r"), key=ends.count)
    lines, n = text.split("\n"), len(was)
    if not was[-1][0] and not was[-1][1] and n > 1 and not was[-2][1]:      # (findall's empty match after a last line without an end)
        n -= 1
    top = 0
    while top < min(n, len(lines)) and was[top][0] == lines[top]:
        top += 1
    low = 0
    while low < min(n, len(lines)) - top and was[n - 1 - low][0] == lines[-1 - low]:
        low += 1
    out = []
    for i, line in enumerate(lines[:-1]):
        k = i if i < top else n - (len(lines) - i) if i >= len(lines) - low else -1
        out.append(line + ((was[k][1] or usual) if k >= 0 else usual))
    return ("".join(out) + lines[-1]).encode("utf-8")


def set_mode(fd, mode):
    """The permissions of a file or folder that was just made. A drive without permissions (FAT or exFAT, mounted for
    everyone) refuses this, and that's fine: it has only the ones it was mounted with."""
    try:
        os.fchmod(fd, mode)
    except OSError as e:
        if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise


def inherit_owner(dfd, name):
    """In admin mode new items would belong to root; give them the owner and group of their folder instead."""
    if ADMIN:
        st = os.fstat(dfd)
        os.chown(name, st.st_uid, st.st_gid, dir_fd=dfd, follow_symlinks=False)


def open_dir(parts):
    """Open ROOT/parts as a directory fd, one component at a time, never following a symlink."""
    if WHOLE and parts and parts[0] in NO_GO:
        raise Fail(403, "/%s holds kernel files and is off limits here." % parts[0])
    if not in_jail(parts) and list(parts) != REQ.jail[:-1]:        # (its parent only to look up the folder's own name)
        raise Fail(403, "You can't open that.")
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
        if not in_jail(parts):
            raise Fail(403, "You can't open that.")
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
        raise Fail(409, '"%s" already exists (turn on "Replace existing files" under Options to replace it).' % name)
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
                if now - st.st_mtime <= 86400:
                    continue
                if stat.S_ISREG(st.st_mode):
                    try:
                        os.unlink(de.name, dir_fd=fd)
                    except OSError:
                        pass
                elif stat.S_ISDIR(st.st_mode):
                    gc_part_dir(fd, de.name)
    except OSError:
        pass
    with lock:
        for k in [k for k, u in uploads.items() if now - u["ts"] > 86400]:
            uploads.pop(k, None)
        for k in [k for k, t in up_done.items() if now - t > 3600]:
            up_done.pop(k, None)


def gc_part_dir(dfd, name):
    """A half-made copy of a folder, left when the Pi or Pi-Manager stopped in the middle. A copy that is still running
    holds a lock on its folder (see _copy_tree), also when the other of our two services runs it."""
    import fcntl
    try:
        d = os.open(name, O_DIR, dir_fd=dfd)
    except OSError:
        return
    try:
        fcntl.flock(d, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rm_tree(dfd, name, [0])
    except OSError:
        pass
    finally:
        os.close(d)


def mounted_in(dfd, name):
    """[(what, where, where below the folder)]: everything mounted on the folder name inside dfd, or anywhere below it. Straight from the kernel's
    list, so network shares and folders mounted a second time (bind) count too."""
    top = os.fsencode(os.readlink("/proc/self/fd/%d" % dfd)).rstrip(b"/") + b"/" + os.fsencode(name)
    res = []
    with open("/proc/self/mountinfo", "rb") as fh:
        for line in fh:
            a = line.rstrip(b"\n").split(b" ")
            try:
                src = a[a.index(b"-", 6) + 2]
            except (ValueError, IndexError):
                src = b""
            at, src = (re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m.group(1), 8)]), x) for x in (a[4], src))
            if at == top or at.startswith(top + b"/"):
                res.append((src.decode("utf-8", "replace").replace("/dev/", "", 1), at.decode("utf-8", "replace"),
                            at[len(top):].decode("utf-8", "replace")))
    return res


def guard_mounted(dfd, name, rel):
    """Deleting a folder must never empty a drive that happens to be mounted in it. The page gets what's mounted (p: as a
    path of ours), to offer Unmount when it's a drive that the Storage page could unmount as well."""
    ms = mounted_in(dfd, name)
    if ms:
        what, at, _sub = ms[0]
        raise Fail(409, 'Not deleted: %s is mounted at %s%s, and deleting the folder would delete the files on it too. '
                        'Unmount it first, then delete the folder.' % (
                            what or "a drive", at, "" if len(ms) == 1 else " (and %d more in this folder)" % (len(ms) - 1)),
                   mounted=[{"at": a, "p": rel + s, "in": a[:len(a) - len(s)]} for _w, a, s in ms])


def rm_tree(dfd, name, count):
    """Delete name inside dfd; folders recursively. Never follows links, never goes into a drive mounted there."""
    st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(name, dir_fd=dfd)
        count[0] += 1
        return
    if st.st_dev != os.fstat(dfd).st_dev and mounted_in(dfd, name):      # (plugged in and mounted while this runs)
        raise OSError(errno.EBUSY, "a drive is mounted on %s" % name)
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


NOT_YOURS = "you don't have permission to change it, so copying it out needs admin mode"


def may_take(dfd, name, st):
    """Getting a file out (download, zip, compress, copy, extract, move to another drive) takes the same right as changing
    it: being able to read it isn't enough. Admin mode may take everything, and a guest what is in the shared folder.
    st: the file's own lstat, never a link's target."""
    if ADMIN or getattr(REQ, "jail", None) is not None or st.st_uid == os.geteuid():      # (its owner can always make it writable)
        return True
    try:
        if os.access(name, os.W_OK, dir_fd=dfd):
            return True
        if not os.fstatvfs(dfd).f_flag & os.ST_RDONLY:
            return False
    except OSError:
        return False
    # A drive nobody can write to at the moment (a disc, a card with its lock on): go by the file's permissions. Discs
    # give nobody the right to write; those files are free to copy.
    m = stat.S_IMODE(st.st_mode)
    return not m & 0o222 or bool(m & 0o002) or bool(m & 0o020 and (st.st_gid == os.getegid() or st.st_gid in os.getgroups()))


def need_take(dfd, name, what):
    """Refuse before anything starts when a chosen file or folder isn't the user's to take."""
    st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    if not stat.S_ISLNK(st.st_mode) and not may_take(dfd, name, st):
        raise Fail(403, 'You don\'t have permission to change "%s", so you can\'t %s it either. %s' % (
            name, what, "That takes admin mode, which your user isn't allowed to unlock." if getattr(REQ, "low", False) else "Unlock admin mode first."))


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
        if not may_take(dfd, name, st):
            return _zip_skip(j, arc, None, NOT_YOURS)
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
    tm = time.localtime(min(max(t, 315532800), 4354646400))   # zip can't store dates before 1980 or after 2107
    return tm[:6]


def _zip_name(arc):
    """A name for a zip, which holds UTF-8 only: a byte that isn't (names from old systems have them) becomes %XX."""
    return re.sub(r"[\udc80-\udcff]", lambda m: "%%%02X" % (ord(m.group(0)) - 0xdc00), arc)


def _space_ok(dst):
    if free_space(dst) < SPARE // 2:
        raise Fail(507, "Stopped: the disk is nearly full (less than %s free). The item being copied is still where it was." % _hsize(SPARE // 2))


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
            zi = zipfile.ZipInfo(_zip_name(arc) + ("/" if kind == "dir" else ""), _zip_time(st.st_mtime))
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

    jail = getattr(REQ, "jail", None) is not None         # a guest: hidden files aren't there for them, nor are links

    def add(kind, dfd, name, arc, st):
        if jail and (kind == "link" or arc.startswith(".") or "/." in arc):
            return
        if kind == "link":
            skipped.append("%s (a symbolic link, which isn't followed)" % arc)
            return
        zi = zipfile.ZipInfo(_zip_name(arc) + ("/" if kind == "dir" else ""), _zip_time(st.st_mtime))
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
            set_mode(f, CFG["new_file_mode"])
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
                set_mode(fo.fileno(), CFG["new_file_mode"])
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
        if not may_take(sdfd, sname, st):
            return _move_skip(j, arc, NOT_YOURS)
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
                        raise Fail(500, '"%s" could not be read (%s). The item it belongs to wasn\'t %s.' % (arc, os_msg(e), "copied" if j.get("kind") == "copy" else "moved"))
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
    try:
        sub = os.open(sname, O_DIR, dir_fd=sdfd)
        try:
            names = sorted(de.name for de in os.scandir(sub))
        except OSError:
            os.close(sub)
            raise
    except OSError as e:                         # like a file that can't be read: left out and named, the rest goes on
        return _move_skip(j, arc + "/", os_msg(e))
    try:
        os.mkdir(dname, 0o700, dir_fd=ddfd)
        dsub = os.open(dname, O_DIR, dir_fd=ddfd)
        try:
            if PART_RE.match(dname):                   # in use: gc_part_dir leaves it alone
                import fcntl
                try:
                    fcntl.flock(dsub, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except OSError:
                    pass
            whole = True
            for n in names:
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


def can_give(cur):
    """Can a new file be given this one's owner and group (see _meta_from)?"""
    return ADMIN or (cur.st_uid == os.geteuid() and (cur.st_gid == os.getegid() or cur.st_gid in os.getgroups()))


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
        part = "" if not j["kept"] else " Copied what could be of %s; the original%s still there." % (
            ", ".join(j["kept"][:5]) + (" and more" if len(j["kept"]) > 5 else ""), " is" if len(j["kept"]) == 1 else "s are")
        if j.get("kind") == "copy":
            end = ("cancelled", "Cancelled. %s" % (("Nothing was copied." if not part else part[1:]) if not j["moved"] else
                   "%d item(s) had already been copied; the half-made copy was removed.%s" % (len(j["moved"]), part)))
        else:
            end = ("cancelled", "Cancelled. %s" % (("Nothing was moved." if not part else part[1:]) if not j["moved"] else
                   "%d item(s) had already been moved; the rest are still where they were.%s" % (len(j["moved"]), part)))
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
    if zi.is_dir() or stat.S_ISDIR(mode) or (zi.filename.endswith("\\") and not zi.file_size):      # (Windows programs that write \\ for /)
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


def _mkdirs(base, parts, make=True):
    """Open base/parts as a dir fd, creating missing folders (unless make is False). Never follows a link."""
    fd = os.dup(base)
    try:
        for seg in parts:
            try:
                if make:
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
                        set_mode(f, _safe_mode(e.mode, "file"))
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
            try:
                os.rename(top, tmpn, src_dir_fd=out, dst_dir_fd=out)
            except FileNotFoundError:                   # only links in it so far (they're made further down): nothing to move up
                tmpn = None
            if tmpn:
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
                            set_mode(df, os.fstat(sf).st_mode & 0o777)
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
        # many archives don't list the folders their files are in: those get the usual permissions, or only you could open them
        unlisted = {key[:i] for key in seen | set(dirs) | {tuple(p) for _, p, _ in links} for i in range(1, len(key))} - set(dirs)
        for key in sorted(unlisted | set(dirs), key=len, reverse=True):
            mode, mtime = dirs.get(key, (0, None))
            try:
                fd = _mkdirs(out, list(key), key in dirs)
            except OSError:
                continue
            try:
                set_mode(fd, _safe_mode(mode, "dir"))
                _set_time(fd, mtime)
            finally:
                os.close(fd)
        if () not in dirs:
            set_mode(out, CFG["new_dir_mode"])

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
    for f in ("/var/lib/dpkg/status", VENTOY_HOME, ISOIMG_BIN):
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
         "isoimager": tool_installed("isoimager")}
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
    ("parted", "parted", "Partition Manager and SD Imager"),
    ("util-linux", "util-linux", "listing and mounting drives"),
    ("e2fsprogs", "e2fsprogs", "ext4 in Partition Manager and SD Imager"),
    ("dosfstools", "dosfstools", "FAT32"),
    ("exfatprogs", "exfatprogs", "exFAT"),
    ("ntfs-3g", "ntfs-3g", "NTFS"),
    ("udisks2", "udisks2", "safely removing drives (optional)"),
    ("mount", "mount", "mounting drives and images"),
    ("openssh-server", "OpenSSH server", "signing in over SSH, and the SSH page"),
    ("openssh-client", "OpenSSH client", "making SSH keys"),
    ("iproute2", "iproute2", "network addresses and connections"),
    ("iw", "iw", "the name of the Wi-Fi network"),
    ("nftables", "nftables", "reading the firewall's rules"),
    ("ufw", "ufw", "the firewall (Network \u2192 Firewall and Rules)"),
    ("miniupnpc", "miniupnpc (upnpc)", "the router check (Network \u2192 Firewall \u2192 Router (UPnP))"),
    ("zstd", "zstd", "zstd-compressed backups in SD Imager"),
    ("xz-utils", "xz", "xz-compressed backups in SD Imager"),
    ("wimtools", "wimtools", "Windows ISOs on USB sticks in ISOImager"),
    ("xorriso", "xorriso", "making ISOs in ISOImager"),
    ("mtools", "mtools", "UEFI-bootable ISOs in ISOImager"),
    ("isolinux", "isolinux", "USB-bootable Linux ISOs in ISOImager"),
    ("genisoimage", "genisoimage", "Windows ISOs with files over 4 GB in ISOImager"),
    ("gnupg", "GnuPG", "checking signatures in ISOImager"),
    ("gddrescue", "GNU ddrescue", "scratched discs in ISOImager (rescue mode)"),
]
OPTIONAL = {"lighttpd-mod-openssl", "p7zip-full", "7zip", "udisks2", "exfatprogs", "ntfs-3g", "dosfstools", "curl", "ufw", "miniupnpc", "zstd", "xz-utils",
            "wimtools", "xorriso", "mtools", "isolinux", "genisoimage", "gnupg", "gddrescue"}
ONLY_IF_HERE = {"mount", "openssh-server", "openssh-client", "iproute2", "iw", "nftables"}    # used when they're there, never offered for installing
# Not used by Pi-Manager itself, but removing one takes a package above with it on some systems (on Debian 12 gdisk takes
# udisks2). Listed on the Versions card while that's so; each may lean on the ones before it.
HELD_UP = ("libblockdev-part2", "libblockdev-part3", "gdisk")
VENTOY_SRC = {"latest_api": "https://api.github.com/repos/ventoy/Ventoy/releases/latest",
              "latest_page": "https://github.com/ventoy/Ventoy/releases/latest",
              "tgz": ["https://github.com/ventoy/Ventoy/releases/download/v{v}/ventoy-{v}-linux.tar.gz",
                      "https://sourceforge.net/projects/ventoy/files/v{v}/ventoy-{v}-linux.tar.gz/download"],
              "sums": ["https://github.com/ventoy/Ventoy/releases/download/v{v}/sha256.txt",
                       "https://sourceforge.net/projects/ventoy/files/v{v}/sha256.txt/download"]}
VENTOY_SRC.update(CFG.get("ventoy_sources") or {})          # (tests point these at a local copy)
_vt_latest = {"key": "ventoy", "t": 0, "v": None, "err": None}
UPDATE_REPO = str(CFG.get("update_repo") or "amec0e/pi-manager")    # new versions of Pi-Manager: the main branch of this repo
_pm_latest = {"key": "self", "t": 0, "v": None, "url": None, "err": None}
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


GH_KEEP = ("t", "ok", "v", "url", "err", "net")      # of what GitHub answered: t when it was asked, ok when it last said a version


def _gh_known(cache, fresh):
    """Bring cache up to what the last check left in update-check.json, if that's newer. -> True when that's the answer:
    always, unless fresh (then only if it was asked less than 15 s ago)."""
    c = (chk_state().get("gh") or {}).get(cache["key"])
    if isinstance(c, dict) and _num(c.get("t")) not in (0, cache["t"], cache.get("seen")):      # (not "later than": clocks jump)
        cache.update({k: c.get(k) for k in GH_KEEP}, seen=c["t"])
        if not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\Z", str(cache["v"])):
            cache["v"] = None
    return not fresh or 0 <= time.time() - cache["t"] < 15


def gh_from_helper(*keys):
    """The root helper has no network of its own (its service file), so there a short job outside it asks GitHub
    ("--ask-github" of this file), as the user Pi-Manager runs as. -> False when this isn't the helper: ask right here."""
    if not ADMIN:
        return False
    err = "the job that asks GitHub didn't work"
    try:
        out = run_root([sys.executable, "-I", os.path.abspath(__file__), "--ask-github", ",".join(keys)], timeout=240,
                       env=dict(_proxy_env(), PFM_CONFIG=CONFIG_FILE))[1]
        got = json.loads([x for x in out.splitlines() if x.startswith("{")][-1])
    except Fail as e:
        got, err = {}, e.msg
    except (IndexError, ValueError):
        got = {}
    for k in keys:
        c = gh_cache(k)
        c.update(got.get(k) or {"t": time.time(), "err": "Couldn't check GitHub: %s." % err.rstrip("."), "net": True})
    return True


def gh_cache(key):
    return {"self": _pm_latest, "ventoy": _vt_latest}.get(key) or GH_TOOLS[key]["cache"]


def ask_github_main(keys):
    """The process of gh_from_helper: asks, prints what GitHub said as one line of JSON."""
    uid = int(CFG["svc_uid"])
    if uid > 0 and os.geteuid() == 0:
        os.setgroups([])
        os.setgid(pwd.getpwuid(uid).pw_gid)
        os.setuid(uid)
    out = {}
    for k in keys:
        if k == "self":
            pm_latest(True)
        elif k == "ventoy":
            ventoy_latest(True)
        elif k in GH_TOOLS:
            tool_info(k, True, True)
        else:
            continue
        out[k] = {x: gh_cache(k).get(x) for x in GH_KEEP}
    print(json.dumps(out), flush=True)
    return 0


def gh_version(repo, cache, fresh=False, what="a new version"):
    """The VERSION file on the main branch of a GitHub repo -> (version, page with the changes, error).
    Without fresh nobody is asked: it's what the last check found. fresh (a check, or just before installing) asks
    GitHub now: through its API, which answers with what's on main this second (raw.githubusercontent.com keeps a copy
    for up to 5 minutes after a push, whatever the request says), and the raw file if the API doesn't answer. Only that
    public file is read: nothing about this Pi is sent. A repo or VERSION file that isn't there yet says so. When GitHub
    can't be reached, the version it said before stays, next to the error."""
    if _gh_known(cache, fresh) or gh_from_helper(cache["key"]):
        return cache["v"], cache.get("url"), cache["err"]
    now = time.time()
    import urllib.request
    import urllib.error
    v, err, missing, kind = None, None, 0, None
    urls = [("%s/repos/%s/contents/VERSION?ref=main" % (UPDATE_API, repo), {"Accept": "application/vnd.github.raw"}),
            ("%s/%s/main/VERSION" % (UPDATE_RAW, repo), {})]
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
    cache.update(t=now, v=v if v or missing == len(urls) else cache["v"], ok=now if v else cache.get("ok"),
                 url="https://github.com/%s/commits/main" % repo, err=msg, net=kind == "net" and not v)
    return cache["v"], cache["url"], cache["err"]


def pm_latest(fresh=False):
    """The newest Pi-Manager: the VERSION file on the main branch of UPDATE_REPO."""
    return gh_version(UPDATE_REPO, _pm_latest, fresh)


def ventoy_latest(fresh=False):
    """The newest Ventoy release on GitHub, as gh_version: only asked with fresh. -> (version or None, error or None)
    The releases page's redirect first: it isn't counted against the API's 60 questions an hour. The API if not."""
    if _gh_known(_vt_latest, fresh) or gh_from_helper("ventoy"):
        return _vt_latest["v"], _vt_latest["err"]
    now = time.time()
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
    _vt_latest.update(t=now, v=v or _vt_latest["v"], ok=now if v else _vt_latest.get("ok"), net=kind == "net" and not v,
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
    return [c[0] for c in COMPONENTS] + list(HELD_UP)


def _held_up(inst, deps):
    """The HELD_UP packages that a listed, installed package can't do without -> [(package, who needs it)]"""
    need = {p: {re.split(r"[\s:(]", x.strip())[0] for x in re.split(r"[,|]", deps.get(p, ""))} for p in inst}
    shown, out = [c[0] for c in COMPONENTS if c[0] in inst], []
    for h in HELD_UP:
        who = [p for p in shown if h in need[p]] if h in inst else []
        if who:
            shown.append(h)
            out.append((h, who))
    return out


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
    inst, deps = {}, {}
    try:
        r = subprocess.run(["dpkg-query", "-W", "-f", "${Package}\t${Version}\t${db:Status-Status}\t${Pre-Depends}, ${Depends}\n"] + names,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, env={"PATH": TOOL_PATH, "LC_ALL": "C"})
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            f = line.split("\t")
            if len(f) == 4 and f[2] == "installed":
                inst[f[0].split(":")[0]] = f[1]
                deps[f[0].split(":")[0]] = f[3]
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
        if pkg not in inst and (pkg not in cand or pkg in ONLY_IF_HERE):
            continue                                   # not in this OS's package lists at all
        if pkg not in inst and pkg == "p7zip-full" and cand.get("7zip"):
            continue
        out.append({"pkg": pkg, "label": label, "role": role, "installed": inst.get(pkg), "candidate": cand.get(pkg),
                    "optional": pkg in OPTIONAL})
    for pkg, who in _held_up(inst, deps):
        out.append({"pkg": pkg, "label": pkg, "role": "%s can't do without it: keep it, removing it would remove %s too" % (
                    " and ".join(who), "them" if len(who) > 1 else "that"), "installed": inst[pkg], "candidate": cand.get(pkg), "optional": True})
    return out


def apt_checked():
    """When apt's package lists were last read, as far as is known: Pi-Manager's own check, or the newest list there is
    (its time is when the server made it, so someone's own "apt update" counts for no more than that)."""
    return int(max(_num(chk_state().get("apt")), apt_lists_time() or 0)) or None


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
#    ISOImager: the size of its script on GitHub (a plain-file question, not the API, once for each version).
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


def _tool_size_known(k):
    """Its size is asked once for each version a check found (after an hour again when GitHub didn't answer)."""
    c = _size_state["tools"].get(k)
    return bool(c) and (c["v"] == GH_TOOLS[k]["cache"]["v"] if c["size"] else 0 <= time.time() - c["t"] <= 3600)


def _sizes_bg(key, missing, tools_need):
    try:
        if _size_state["key"] != key:
            try:
                v = apt_install_sizes(missing)
            except Exception as e:  # noqa
                v = {"pkgs": {}, "all": None, "err": "Couldn't work out the sizes (%s)." % e.__class__.__name__}
            _size_state.update(key=key, v=v)
        for k in tools_need:
            if not _tool_size_known(k):
                n, err = _tool_size(k)
                _size_state["tools"][k] = {"t": time.time(), "size": n, "err": err, "v": GH_TOOLS[k]["cache"]["v"]}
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
    fresh = st["key"] == key and all(_tool_size_known(k) for k in tools_need)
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
#   item  which row it's working on: "self", "ventoy", "isoimager" or "apt" (the packages in pkgs)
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


def _upd_each(j, steps):
    """Run several parts of one job, one after the other: [(row, name, function)]. The downloads from GitHub come first,
    one at a time, and the apt packages after them, all together. A part that fails doesn't stop the others; the job
    then ends saying which ones did. -> True if everything worked."""
    j["fails"], logs = [], []
    for key, name, fn in steps:
        _upd_step(j, "check", "Starting with %s\u2026" % name, item=key)
        j["log"] = ""
        try:
            fn(j)
        except Fail as e:
            j["fails"].append({"item": key, "name": name, "error": e.msg})
            _jlog(j, "  " + e.msg)
        logs.append("== %s\n%s" % (name, (j.get("log") or "").strip()))
        j["log"] = "\n".join(logs)[-12000:]
    bad = {f["item"] for f in j["fails"]}
    j["itemsDone"] = [k for k in j.get("itemsDone", []) if k not in bad]
    return not bad


def _upd_run(j, fn):
    try:
        if chk["run"]:                                   # apt can only do one thing at a time
            _upd_step(j, "check", "Waiting for the check for updates to finish\u2026")
            while chk["run"]:
                time.sleep(0.3)
        fn(j)
        bad = j.get("fails") or []
        if bad:
            ok = [k for k in j.get("items") or [] if k not in {f["item"] for f in bad} and (k in j["itemsDone"] or k == j.get("item"))]
            j["itemsDone"] = ok
            raise Fail(500, " ".join("%s: %s" % (f["name"], f["error"].rstrip(".") + ".") for f in bad) + (" The rest worked." if ok else ""))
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
                    if verb is None and re.match(r"(Hit|Get):\d+ ", line):
                        j["got"] = True                  # at least one source answered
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
    if verb is None:
        j["out"] = out
    if late:
        raise Fail(504, "%s took too long (over %d minutes), so it was stopped." % (what, timeout // 60))
    if p.returncode != 0:
        busy = re.search(r"Could not get lock|is held by process|Unable to acquire the dpkg frontend lock", out)
        raise Fail(409 if busy else 500, ("apt is busy with something else right now (another update?). Try again in a few minutes."
                                          if busy else "%s failed: %s" % (what, out.strip().splitlines()[-1][:300] if out.strip() else "exit code %d" % p.returncode)))


apt_fresh = {"t": 0}                     # when this helper last refreshed the package lists


def apt_update(j, timeout=600):
    """apt-get update. It ends with code 0 also when no server answered, so its messages say how it went. One source of
    several that fails is noted (aptErr); when none could be read, that's an error."""
    err = None
    j["got"] = False
    try:
        _apt(j, ["apt-get", "update", "-q"], "apt update", timeout)
    except Fail as e:
        if e.code != 500:                                # busy, not there, or stopped
            raise
        err = e.msg
    out = j.pop("out", "")
    bad = []
    for m in re.finditer(r"(?m)^[WE]: .*?(?:Failed to fetch |The repository '|GPG error: )(\S+)", out):
        h = urllib.parse.urlsplit(m.group(1)).hostname or m.group(1)
        if h not in bad:
            bad.append(h)
    if not j["got"]:
        raise Fail(502, "The package lists couldn't be refreshed: " + (("no answer from " + ", ".join(bad[:5]) + ". " + NET_CHECK) if bad and not err
                                                                       else err or "apt read no package source."))
    apt_fresh["t"] = time.time()
    chk_save(apt=apt_fresh["t"], aptErr=("Not every package source could be read (%s), so updates from there may be missing here." % ", ".join(bad[:5])) if bad else err)


def _apt_lists(j):
    """Refresh the package lists before installing, unless that was just done. Installing from old lists gets an older
    build of a package, and its update then shows up right away (ntfs-3g 2022.10.3 has had several builds of the same
    version). No internet or a broken source isn't a reason to stop: apt says so itself if it matters."""
    if time.time() - apt_fresh["t"] < 600:
        return
    try:
        _upd_step(j, "check", "Refreshing the package lists\u2026", item="apt")
        apt_update(j)
    except Fail as e:
        if e.code in (409, 501):
            raise
        log("apt update before installing failed:", e.msg)


def apt_upgrade_run(j, pkgs=None):
    j.setdefault("items", ["apt"])
    _apt_lists(j)
    _apt(j, ["apt-get", "install", "-y", "-q", "--only-upgrade", "--no-install-recommends",
             "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"] + (pkgs or j["pkgs"]), "apt", 1800, "Updating")


def apt_install_run(j, pkgs=None):
    """Install add-ons that aren't there yet (from the dashboard's Versions card)."""
    j.setdefault("items", ["apt"])
    _apt_lists(j)
    _apt(j, ["apt-get", "install", "-y", "-q", "--no-install-recommends",
             "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"] + (pkgs or j["pkgs"]), "apt", 1800, "Installing")


# -- looking for updates (Settings > Updates, and Check for updates on the Versions card): GitHub is asked for the newest
#    Pi-Manager, ISOImager and Ventoy, and apt reads its package lists again. Nothing is installed. It runs in the root
#    helper, as a job of its own next to upd_job: an update started meanwhile waits for it, and it never starts during one.
chk = {"run": False, "stage": None, "phase": ""}
chk_wlock = threading.Lock()


def chk_save(**kw):
    if not ADMIN:
        return
    with chk_wlock:
        d = dict(chk_state())
        d.update(kw)
        try:
            conf_write(UPDCHK_FILE, d)
        except OSError as e:
            log("couldn't save what the check for updates found:", os_msg(e))


def upd_check_start(by):
    """by: "schedule" or "button". -> False when it can't start now (one is running, or an update is)"""
    with lock:
        j = upd_job.get("job")
        if chk["run"] or (j and j["state"] == "running") or ventoy_dl.get("job", {}).get("state") == "running" or self_update_finishing():
            return False
        chk.update(run=True, stage="github", phase="Asking GitHub\u2026")
    threading.Thread(target=upd_check_run, args=(by,), name="update-check", daemon=True).start()
    return True


def upd_check_run(by):
    try:
        now, st = time.time(), chk_state()
        prev = sched_slots(upd_sched(), now)[0]
        # a new turn of the schedule starts counting again; the button's failures aren't followed by more tries
        fails = 0 if prev and prev > _num(st.get("try")) else int(_num(st.get("fails")))
        chk_save(**{"try": now, "fails": fails})
        keys = ["self"] + sorted(GH_TOOLS) + (["ventoy"] if ventoy_installed() or ventoy_support()[0] else [])
        caches = [gh_cache(k) for k in keys]
        ask = [k for k in keys if not _gh_known(gh_cache(k), True)]
        if ask:
            gh_from_helper(*ask)
        chk_save(gh={c["key"]: {k: c.get(k) for k in GH_KEEP} for c in caches if c["t"]})
        chk.update(stage="apt", phase="Refreshing the package lists\u2026")
        bad = any(c.get("net") for c in caches)
        if tool("apt-get") and (chk_state().get("aptErr") or not 0 <= time.time() - apt_fresh["t"] < 300):
            j = chk["job"] = {"itemsDone": []}
            try:
                apt_update(j, 300)
            except Fail as e:
                bad = True
                chk_save(aptErr=e.msg)
        chk_save(done=time.time(), fails=0 if not bad else fails + 1 if by == "schedule" else fails)
        log("looked for updates (%s)%s" % (by, ": not everything answered" if bad else ""))
    except Exception as e:  # noqa
        log("the check for updates failed:", repr(e))
        if by == "schedule":
            chk_save(fails=int(_num(chk_state().get("fails"))) + 1)
    finally:
        chk.update(run=False, stage=None, phase="", job=None)


def upd_check_loop():
    """Starts the scheduled checks (root helper). Shortly after the Pi starts its clock and network may not be right yet."""
    try:
        with open("/proc/uptime") as fh:
            up = float(fh.read().split()[0])
    except (OSError, ValueError):
        up = 0
    time.sleep(max(5, 180 - up))
    while True:
        wait = 20
        try:
            now = time.time()
            n = check_next(upd_sched(), chk_state(), now)
            if n is not None and n <= now:
                upd_check_start("schedule")
            elif n is not None:
                wait = max(0.5, min(wait, n - now))
        except Exception as e:  # noqa
            log("the update schedule:", repr(e))
        time.sleep(wait)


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


def self_update_finishing():
    """This version already answers, but the setup that installed it is still at its last steps."""
    st = self_update_status() or {}
    try:
        return st.get("state") == "running" and 0 <= time.time() - float(st.get("started") or 0) < 900
    except (TypeError, ValueError):
        return False


def _dir_in_use(d):
    """True while any running program works from inside this folder."""
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                c = os.readlink("/proc/%s/cwd" % p)
            except OSError:
                continue
            if c == d or c.startswith(d + "/"):
                return True
    return False


def self_update_tidy():
    """The update that installed this version ran from an unpacked copy in SELF_DIR. Once its setup has ended, that goes.
    Only what was there when this helper started, so never the copy of an update started later, and never a folder that
    a running program still works from."""
    try:
        old = [os.path.join(SELF_DIR, n) for n in os.listdir(SELF_DIR) if n.startswith("x-")]
    except OSError:
        return
    for _ in range(120):
        if (self_update_status() or {}).get("state") != "running":
            busy = [d for d in old if _dir_in_use(d)]
            for d in old:
                if d not in busy:
                    shutil_rmtree(d)
            old = busy
        if not old:
            return
        time.sleep(5)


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
        try:
            r = subprocess.run([tool("systemd-run"), "--quiet", "--collect", "--unit=pi-manager-update-%d" % int(time.time()),
                                "-p", "Description=Pi-Manager update to " + v, "--working-directory=" + top] +
                               ["--setenv=%s=%s" % kv for kv in sorted(env.items())] + ["--"] + argv,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
            why = r.stderr.decode("utf-8", "replace").strip()[-200:] or "code %d" % r.returncode if r.returncode else ""
        except (OSError, TypeError) as e:
            why = os_msg(e) if isinstance(e, OSError) else "systemd-run isn't there"
        if why:                                         # (else the page would wait for a setup that never started)
            os.unlink(os.path.join(SELF_DIR, "status.json"))
            raise Fail(500, "The new version's setup couldn't be started (%s), so nothing was changed." % why)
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


def ipv4_addrs():
    """interface -> its IPv4 addresses, asked from the kernel directly. (The `ip` command needs netlink sockets, which this
    service's sandbox doesn't let it open, so the dashboard always said there was no IPv4 address.)"""
    res = {}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            n = 256 * 40
            buf = bytearray(n)
            addr = (ctypes.c_char * n).from_buffer(buf)
            ln = struct.unpack("iP", fcntl.ioctl(sk.fileno(), 0x8912, struct.pack("iP", n, ctypes.addressof(addr))))[0]     # SIOCGIFCONF
        size = 16 + max(struct.calcsize("P") * 2 + 8, 16)            # struct ifreq: the name, then a union with a struct ifmap
        for o in range(0, min(ln, n) - 23, size):
            name = bytes(buf[o:o + 16]).split(b"\0", 1)[0].decode("utf-8", "replace").split(":")[0]
            ip = socket.inet_ntoa(bytes(buf[o + 20:o + 24]))
            if name != "lo" and ip != "0.0.0.0" and ip not in res.setdefault(name, []):
                res[name].append(ip)
    except (OSError, struct.error, ValueError):
        pass
    return res


# What every drive read and wrote a second, over the last 3 minutes: measured here every 2 s, so the dashboard's graph is
# whole whichever page was open. Kept in memory only.
IO_EVERY, IO_KEEP = 2.0, 184.0
_io = {"t": 0.0, "last": {}, "h": {}}
io_lock = threading.Lock()


def io_totals(text=None):
    """drive -> (bytes read, bytes written, ms busy, requests under way) since the Pi started"""
    res = {}
    for line in (_read("/proc/diskstats") if text is None else text).splitlines():
        f = line.split()
        if len(f) >= 14 and DISK_RE.match(f[2]) and not f[2].startswith("loop"):
            res[f[2]] = (int(f[5]) * 512, int(f[9]) * 512, int(f[12]), int(f[11]))
    return res


def io_sample(now=None, cur=None):
    now, cur = time.monotonic() if now is None else now, io_totals() if cur is None else cur
    with io_lock:
        dt, last = now - _io["t"], _io["last"]
        _io["t"], _io["last"] = now, cur
        for n in [n for n in _io["h"] if n not in cur]:              # unplugged
            del _io["h"][n]
        for n, c in cur.items():
            h, o = _io["h"].setdefault(n, collections.deque()), last.get(n)
            if o and dt > 0 and c[0] >= o[0] and c[1] >= o[1]:
                h.append((round(now, 2), int((c[0] - o[0]) / dt), int((c[1] - o[1]) / dt), int(c[2] != o[2] or c[3] > 0)))
            while h and now - h[0][0] > IO_KEEP:
                h.popleft()


def io_loop():
    while True:
        try:
            io_sample()
        except (OSError, ValueError, IndexError):                    # try again in a moment
            pass
        time.sleep(IO_EVERY)


def io_since(t):
    """drive -> its measurements after t (the Pi's clock), all of them when t is from before a restart of the Pi"""
    if not 0 < t <= time.monotonic():
        t = 0
    with io_lock:
        return {n: [x for x in h if x[0] > t] for n, h in _io["h"].items()}


def disk_io():
    """Every drive with what it has read and written since the Pi started, for the dashboard's Storage Activity."""
    res = []
    sysd = set()
    for kn, mnt, _fs, _src in mounts():
        if kn and mnt in ("/", "/boot", "/boot/firmware", "/usr", "/var"):
            sysd |= parent_disks(kn)
    for line in _read("/proc/diskstats").splitlines():
        f = line.split()
        if len(f) < 14 or not DISK_RE.match(f[2]) or f[2].startswith("loop"):
            continue
        n = f[2]
        b = "/sys/block/" + n
        size = _sys(b + "/size", "0")
        if not size.isdigit() or int(size) == 0:                     # an empty card reader
            continue
        usb = "/usb" in os.path.realpath(b)
        kind = ("nvme" if n.startswith("nvme") else "sd" if n.startswith("mmcblk") else
                "hdd" if _sys(b + "/queue/rotational") == "1" and not n.startswith(("vd", "xvd")) else "usb" if usb else "ssd")
        res.append({"name": n, "model": (_sys(b + "/device/model") or _sys(b + "/device/name"))[:60], "size": int(size) * 512, "kind": kind, "usb": usb,
                    "system": n in sysd, "read": int(f[5]) * 512, "write": int(f[9]) * 512, "busy": int(f[12]), "now": int(f[11]),
                    "asleep": _sys(b + "/device/power/runtime_status") == "suspended"})
    return sorted(res, key=lambda d: (not d["system"], d["name"]))


# Is a hard disk spun down? The ATA command CHECK POWER MODE answers that without waking it (what hdparm -C does), also
# through most USB enclosures. Asked only by the root helper, only for hard disks the system doesn't run from, and only
# when nothing was read or written since the last time; a drive that doesn't know the command isn't asked again.
POWER_PY = r"""
import ctypes, fcntl, os, sys
class H(ctypes.Structure):
    _fields_ = [("iid", ctypes.c_int), ("dir", ctypes.c_int), ("cl", ctypes.c_ubyte), ("ml", ctypes.c_ubyte), ("iov", ctypes.c_ushort),
                ("dl", ctypes.c_uint), ("dp", ctypes.c_void_p), ("cp", ctypes.c_void_p), ("sp", ctypes.c_void_p), ("to", ctypes.c_uint),
                ("fl", ctypes.c_uint), ("pid", ctypes.c_int), ("up", ctypes.c_void_p), ("st", ctypes.c_ubyte), ("ms", ctypes.c_ubyte),
                ("mg", ctypes.c_ubyte), ("sl", ctypes.c_ubyte), ("hs", ctypes.c_ushort), ("ds", ctypes.c_ushort), ("rs", ctypes.c_int),
                ("du", ctypes.c_uint), ("inf", ctypes.c_uint)]
def ask(dev):
    cdb = (ctypes.c_ubyte * 16)(0x85, 3 << 1, 0x20, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xE5, 0)
    sb = (ctypes.c_ubyte * 32)()
    h = H(iid=ord("S"), dir=-1, cl=16, ml=32, cp=ctypes.addressof(cdb), sp=ctypes.addressof(sb), to=5000)
    fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
    try:
        fcntl.ioctl(fd, 0x2285, h)
    finally:
        os.close(fd)
    b = bytes(sb)
    if b[0] & 0x7f in (0x72, 0x73) and b[7] >= 14 and b[8] == 9 and not b[21] & 1:
        c = b[13]
    elif b[0] & 0x7f in (0x70, 0x71) and b[12] == 0 and b[13] == 0x1d and not b[4] & 1:
        c = b[6]
    else:
        return "?"
    return "sleeping" if c in (0, 1, 0x40) else "awake"
for n in sys.argv[1:]:
    try:
        print(n, ask("/dev/" + n))
    except Exception:
        print(n, "?")
"""
_power = {"t": 0.0, "v": {}, "io": {}, "no": {}}


def disk_power():
    now = time.time()
    with lock:
        if now - _power["t"] < 45:
            return _power["v"]
        _power["t"] = now
    want, io_, v = [], {}, {}
    for d in disk_io():
        n = d["name"]
        io_[n] = (d["read"], d["write"])
        if d["kind"] != "hdd" or d["system"] or _power["no"].get(n, 0) >= 2:
            continue
        if _power["io"].get(n) not in (None, io_[n]) or n in disk_busy:
            v[n] = "awake"
        else:
            want.append(n)
    if want:
        code, out = run_root([sys.executable or "/usr/bin/python3", "-I", "-c", POWER_PY] + want, timeout=30, ok=None)
        for line in out.splitlines():
            f = line.split()
            if len(f) == 2 and f[0] in want:
                if f[1] == "?":
                    _power["no"][f[0]] = _power["no"].get(f[0], 0) + 1
                else:
                    v[f[0]] = f[1]
                    _power["no"].pop(f[0], None)
    _power["io"], _power["v"] = io_, v
    return v


def sysinfo(io_from=0.0):
    now = time.time()
    d = {"time": int(now), "hostname": socket.gethostname()}
    d["model"] = _read("/proc/device-tree/model") or _read("/sys/firmware/devicetree/base/model") or os.uname().machine
    osr = dict(l.split("=", 1) for l in _read("/etc/os-release").splitlines() if "=" in l)
    d["os"] = osr.get("PRETTY_NAME", "Linux").strip('"')
    d["kernel"] = os.uname().release
    d["arch"] = os_arch()
    d["versions"] = versions()
    d["checked"] = _num(chk_state().get("done")) or None          # an open dashboard shows what a scheduled check found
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
    ips = ipv4_addrs()
    for name, (rx, tx) in sorted(net.items()):
        e = {"name": name, "rx": rx, "tx": tx, "ips": ips.get(name, [])}
        if pnet and name in pnet and now > pt:
            e["rxRate"] = max(0, (rx - pnet[name][0]) / (now - pt))
            e["txRate"] = max(0, (tx - pnet[name][1]) / (now - pt))
        ifs.append(e)
    d["net"] = ifs
    d["io"] = disk_io()
    hist = io_since(io_from)
    for x in d["io"]:
        x["hist"] = hist.get(x["name"], [])
    d["ioT"] = time.monotonic()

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
        if not kn and _unesc(r[1]).startswith("/dev/"):      # btrfs: the device number is made up, the source is the drive
            k = os.path.basename(os.path.realpath(_unesc(r[1])))
            kn = k if os.path.exists("/sys/class/block/" + k) else ""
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
    if (upd_job.get("job") or {}).get("state") == "running":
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


def disk_seq(name):
    """The kernel's own number for this drive: every drive that's plugged in, and every card put in a reader, gets a new
    one (Linux 5.15 and up; "" before that). The name sdb goes to whatever comes next, and cheap sticks share a serial."""
    return _sys("/sys/class/block/%s/diskseq" % name)


def fingerprint(d):
    """What the page was shown, in short: the drive itself and where its partitions are. Every change sends it back, so
    one made for another drive, or for partitions that have been changed since, is refused."""
    raw = "|".join([str(d.get(k) or "") for k in ("name", "size", "model", "serial", "ptuuid")] + [disk_seq(d.get("name"))] +
                   ["%s:%s:%s" % (p["partn"], p["start"], p["size"]) for p in d.get("parts") or []])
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


applied = {}         # how the last few lists of changes ended (the page's id -> result), for a page whose answer got lost


def _applied(rid, **r):
    """Big drives can take hours, and browsers stop waiting for an answer after a few minutes: the page then asks here."""
    if rid:
        with lock:
            applied[rid] = r
            for k in list(applied)[:-20]:
                del applied[k]


def _same_device(name):
    """The other drives in the same USB device (a card reader's other slots, a dock's other bay)"""
    def usb(n):
        p = os.path.realpath("/sys/class/block/%s/device" % n)
        while len(p) > 5:
            if os.path.exists(p + "/idVendor") and os.path.exists(p + "/bDeviceClass"):
                return p
            p = os.path.dirname(p)
        return None
    me = usb(name)
    try:
        return [n for n in os.listdir("/sys/class/block") if me and n != name and DISK_RE.match(n) and usb(n) == me]
    except OSError:
        return []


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
        kind = "primary"
        if info["table"] == "msdos":
            ext = next((x for x in info["parts"] if any(p["partn"] == x["partn"] and p["ext"] for p in disk["parts"])), None)
            if ext and ext["start"] <= s and e <= ext["end"]:
                kind = "logical"           # inside the extended one, where each partition has its own entry just before it
                if any(p["end"] < s and s - p["end"] <= MIB for p in info["parts"]) or s - ext["start"] < MIB:
                    s += MIB
                after = next((f["end"] for f in info["free"] if f["start"] <= s <= f["end"]), e)
                if after < e <= after + 8 * MIB:           # (parted keeps up to 8 MB before the next one for its entry)
                    e = (after + 1) // MIB * MIB - 1
                if e - s + 1 < MIB:
                    raise Fail(400, "That space is too small for a partition.")
            elif sum(1 for p in info["parts"] if p["partn"] <= 4) >= 4:
                raise Fail(400, "MBR drives can hold only 4 partitions. Use a GPT table for more.")
        if kind == "logical" and not any(f["start"] <= s and e <= f["end"] for f in info["free"]) and \
                not any(s <= p["end"] and p["start"] <= e for p in info["parts"] if p["partn"] > 4):
            raise Fail(400, "There isn't enough room there: inside an extended partition, up to 8 MB before the next partition is kept free for the table.")
        if not any(f["start"] <= s and e <= f["end"] for f in info["free"]):
            raise Fail(400, "That space isn't free (it overlaps a partition or runs past the end of the drive).")
        before = {p["start"] for p in info["parts"]}
        name = _label(fs or "ext4", d.get("label")) or "data"
        hint = {"ext4": "ext4", "fat32": "fat32", "exfat": "ntfs", "ntfs": "ntfs"}.get(fs, "ext4")
        parted_run(disk["path"], ["unit", "B", "mkpart"] + (['"%s"' % name] if info["table"] == "gpt" else [kind]) +
                   [hint, str(s), str(e)])                      # quoted: names may have spaces
        new = [p for p in parted_info(disk["path"])["parts"] if p["start"] not in before]
        if not new:
            raise Fail(500, "The partition wasn't created.")
        n = new[0]["partn"]
        _reread(disk)
        _wait_parts(disk["name"], len(before) + 1)
        dev = part_path(disk["name"], n)
        if fs:
            _sure(disk, n, new[0]["start"], new[0]["size"], 500)
            make_fs(dev, fs, d.get("label"))
            set_part_type(disk, n, fs)                         # (after it: older parteds go by the file system they find)
        return {"partn": n, "path": dev, "start": new[0]["start"]}
    p = pm_part(disk, d)
    if p["ext"] and op != "delete" and op != "flag":
        raise Fail(400, "%s is an extended partition: it only holds other ones, so it can't be formatted or resized." % p["path"])
    if op == "delete":
        if p["ext"] and any(x["partn"] > 4 for x in disk["parts"]):
            raise Fail(409, "%s is an extended partition, and deleting it would delete the ones inside it too (%s). Delete those first."
                       % (p["path"], ", ".join(x["path"] for x in disk["parts"] if x["partn"] > 4)))
        _free_to_change(disk, p, "deleted")
        if not p["ext"]:
            _sure(disk, p["partn"], p["start"])
        if [x for x in parted_info(disk["path"])["parts"] if x["partn"] == p["partn"] and x["start"] == p["start"]] == []:
            raise Fail(409, "The partition table of %s changed. Look at it again." % disk["name"], refresh=True)
        run_root(["wipefs", "-a", p["path"]], ok=None)
        parted_run(disk["path"], ["rm", p["partn"]])
        _reread(disk)
        _wait_parts(disk["name"], len(disk["parts"]) - 1)
        return {}
    if op == "format":
        fs = d.get("fs")
        if fs not in FS_TOOLS:
            raise Fail(400, "Choose a file system.")
        _free_to_change(disk, p, "formatted")
        _sure(disk, p["partn"], p["start"])
        make_fs(p["path"], fs, d.get("label"))
        set_part_type(disk, p["partn"], fs)
        return {}
    if op == "flag":
        flag, on = d.get("flag"), bool(d.get("on"))
        table = "gpt" if disk.get("pttype") == "gpt" else "msdos"
        if flag not in FLAGS[table]:
            raise Fail(400, "That flag doesn't exist on %s drives." % ("GPT" if table == "gpt" else "MBR"))
        _free_to_change(disk, p, "changed")
        parted_run(disk["path"], ["set", p["partn"], flag, "on" if on else "off"])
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
    info = parted_info(disk["path"])
    cur = next((x for x in info["parts"] if x["partn"] == p["partn"] and x["start"] == p["start"]), None)
    if not cur:
        raise Fail(409, "The partition table of %s changed. Look at it again." % disk["name"], refresh=True)
    _sure(disk, p["partn"], cur["start"], cur["size"])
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
    if fs.startswith("ext"):
        run_root(["e2fsck", "-f", "-y", p["path"]], ok=(0, 1), timeout=None)
        if not grow:
            code, out = run_root(["resize2fs", "-P", p["path"]], ok=None)
            m = re.search(r"minimum size of the filesystem:\s*(\d+)", out, re.I)
            bs = run_root(["dumpe2fs", "-h", p["path"]], ok=None)[1]
            b = re.search(r"Block size:\s*(\d+)", bs)
            if m and b and int(m.group(1)) * int(b.group(1)) > new_size:
                raise Fail(400, "The files on it need at least %s. Choose a bigger size." % _hsize(-(-int(m.group(1)) * int(b.group(1)) // MIB) * MIB))
            run_root(["resize2fs", p["path"], "%dK" % (new_size // 1024)], timeout=None)
        parted_resize(disk["path"], p["partn"], new_end, info, keep_box=True)
        _reread(disk)
        _wait_parts(disk["name"])
        _sure(disk, p["partn"], cur["start"], new_size, 500)
        if grow:
            run_root(["resize2fs", p["path"]], timeout=None)
        run_root(["e2fsck", "-f", "-y", p["path"]], ok=(0, 1), timeout=None)
    else:
        if not tool("ntfsresize"):
            raise Fail(501, "ntfsresize isn't installed (it comes with ntfs-3g). Re-run setup to add the disk tools.")
        if not grow:
            code, out = run_root(["ntfsresize", "-f", "-n", "-s", str(new_size), p["path"]], ok=None)
            if code:
                m = re.search(r"resize at (\d+) bytes", out)
                raise Fail(400, "The files on it need at least %s. Choose a bigger size." % _hsize(int(m.group(1))) if m
                           else "NTFS can't be shrunk to that size: " + out.strip()[-200:])
            run_root(["ntfsresize", "-f", "-f", "-P", "-s", str(new_size), p["path"]], timeout=None, input=b"y\n")
        parted_resize(disk["path"], p["partn"], new_end, info, keep_box=True)
        _reread(disk)
        _wait_parts(disk["name"])
        _sure(disk, p["partn"], cur["start"], new_size, 500)
        if grow:
            run_root(["ntfsresize", "-f", "-f", "-P", p["path"]], timeout=None, input=b"y\n")
    return {"size": new_size}


def _gpt_end(size, logsec=512):
    return size - 34 * logsec            # the backup GPT lives in the last 33 sectors


def fs_room(path, fs):
    """How full a partition that isn't mounted is, from its file system's own first block: {total, used, avail} or None."""
    try:
        if fs in ("ext2", "ext3", "ext4"):
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            try:
                b = os.pread(fd, 1024, 1024)
            finally:
                os.close(fd)
            if len(b) < 1024 or b[56:58] != b"\x53\xef":
                return None

            def u32(o):
                return struct.unpack_from("<I", b, o)[0]
            hi = u32(0x60) & 0x80                        # 64bit: the counts have a second half
            bs = 1024 << min(u32(24), 6)
            blocks = u32(4) | (u32(0x150) << 32 if hi else 0)
            resv = u32(8) | (u32(0x154) << 32 if hi else 0)
            free = u32(12) | (u32(0x158) << 32 if hi else 0)
            total = blocks - min(u32(0x248), blocks // 4)      # (without what the file system keeps for itself, like df)
            if not 0 < total or free > total:
                return None
            return {"total": total * bs, "used": (total - free) * bs, "avail": max(0, free - resv) * bs}
        if fs == "vfat":
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            try:
                b = os.pread(fd, 512, 0)
                sec, spc, rsv, nf = struct.unpack_from("<HBHB", b, 11)
                if len(b) < 512 or b[510:] != b"\x55\xaa" or sec not in (512, 1024, 2048, 4096) or not spc or struct.unpack_from("<H", b, 22)[0]:
                    return None                          # (FAT12 and FAT16 keep no count of free clusters)
                info = os.pread(fd, 512, struct.unpack_from("<H", b, 48)[0] * sec)
            finally:
                os.close(fd)
            clusters = (struct.unpack_from("<I", b, 32)[0] - rsv - nf * struct.unpack_from("<I", b, 36)[0]) // spc
            free = struct.unpack_from("<I", info, 488)[0]
            if info[:4] != b"RRaA" or free > clusters or clusters <= 0:
                return None
            return {"total": clusters * spc * sec, "used": (clusters - free) * spc * sec, "avail": free * spc * sec}
    except (OSError, struct.error):
        pass
    return None


def _ext_end(dev, start, logsec):
    """Where the extended partition that starts at this byte ends, from the MBR itself -> its last byte, or None"""
    try:
        with open(dev, "rb") as fh:
            b = fh.read(512)
    except OSError:
        return None
    for i in range(446, 510, 16):
        if len(b) == 512 and b[i + 4] in (5, 0xf, 0x85):
            lba, count = struct.unpack_from("<II", b, i + 8)
            if lba * logsec == start:
                return start + count * logsec - 1
    return None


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
            p["ext"] = disk["pttype"] == "msdos" and str(p.get("parttype") or "").lower() in ("0x5", "0xf", "0x85")    # holds the logical ones (5 and up)
            p["systemMount"] = any(not m.startswith(USER_AREAS) for m in p["mounts"])
            p["inUse"] = p["systemMount"] or ck in swaps          # the running system needs it: never changed, even unlocked
            if p["mounts"]:
                try:
                    st = os.statvfs(p["mounts"][0])
                    p["total"], p["avail"] = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
                    p["used"] = (st.f_blocks - st.f_bfree) * st.f_frsize
                except OSError:
                    pass
            else:
                p["room"] = fs_room(p["path"], p.get("fstype"))
            parts.append(p)
        parts.sort(key=lambda p: p["start"])
        ext = next((p for p in parts if p["ext"]), None)
        if ext:
            ext["extEnd"] = _ext_end(disk["path"] or "/dev/" + n, ext["start"], logsec)      # (the kernel gives it a size of 1 KB)
        disk["parts"] = parts
        disk["fp"] = fingerprint(disk)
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
        if ext and ext["extEnd"]:                             # free space that runs across the end of the extended one is two pieces
            cut = (ext["extEnd"] + 1) // MIB * MIB
            free = [g for f in free for g in ([{"start": f["start"], "end": cut - 1, "size": cut - f["start"]},
                                               {"start": cut, "end": f["end"], "size": f["end"] + 1 - cut}]
                                              if f["start"] < cut <= f["end"] else [f]) if g["size"] >= MIB]
            free = [f for f in free if f["size"] >= 2 * MIB or not ext["start"] < f["start"] < cut]     # (1 MB inside it is only room for an entry)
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
        up = upd_job.get("job") or {}
        if up.get("state") == "running" and "self" in (up.get("items") or []):
            raise Fail(409, "Pi-Manager is being updated and restarts at the end. Try again when that's done.")
        disk_busy[name] = what


def _release(name):
    with lock:
        held = disk_held.pop(name, None)
    try:
        if held:
            held.close()
    finally:
        with lock:
            disk_busy.pop(name, None)                # last: until then nothing else starts on this drive


def _drives_idle():
    """Updating Pi-Manager restarts it, which would cut off whatever is being written to a drive."""
    with lock:
        busy = sorted(disk_busy.items())
        img = [j for j in images.values() if j["state"] == "running" and j.get("kind") in ("sdimg", "isoimager")]
    if busy:
        raise Fail(409, "%s is busy (%s), and updating Pi-Manager would cut that off. Update when it's finished." % busy[0], noAdmin=True)
    if img:                                          # (one that only works on a file has no drive in the list above)
        raise Fail(409, "%s is working on %s, and updating Pi-Manager would cut that off. Update when it's finished." % (
            "SD Imager" if img[0]["kind"] == "sdimg" else "ISOImager", str(img[0].get("src") or "").split("/")[-1] or "an image"), noAdmin=True)


def _not_updating():
    with lock:
        up = upd_job.get("job") or {}
        if up.get("state") == "running" and "self" in (up.get("items") or []):
            raise Fail(409, "Pi-Manager is being updated and restarts at the end. Try again when that's done.")


SWAPPED = "%s was unplugged or swapped for another drive, so this was stopped."


class _Held:
    """A drive while something works on it. Keeping it open means its name (sdb) can't go to a drive that's plugged in
    meanwhile, and same() tells whether the name still means this drive (a card reader's name can move on all the same).
    Desktops and udisks are kept from mounting what appears on it while it's being changed."""

    def __init__(self, name, quiet=False):
        self.name, self.seq, self.rule, self.fd = name, disk_seq(name), None, -1
        try:
            self.fd = os.open("/dev/" + name, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            self.rdev = os.fstat(self.fd).st_rdev
        except OSError as e:
            raise Fail(409, "%s can't be opened (%s). It may have been unplugged." % (name, os_msg(e)), refresh=True)
        if quiet:
            self.hush()

    def same(self):
        try:
            return disk_seq(self.name) == self.seq and os.stat("/dev/" + self.name).st_rdev == self.rdev \
                and int(_sys("/sys/class/block/%s/size" % self.name, "0") or 0) > 0
        except (OSError, ValueError):
            return False

    def hush(self):
        if not (tool("udevadm") and os.path.isdir("/run/udev")):
            return
        rule = "%s%s.rules" % (HUSH_RULE, self.name)
        try:
            os.makedirs(os.path.dirname(rule), 0o755, exist_ok=True)
            with open(rule, "w") as fh:
                fh.write('SUBSYSTEM=="block", KERNEL=="%s|%s[0-9]*", ENV{UDISKS_IGNORE}="1", ENV{UDISKS_AUTO}="0"\n'
                         % (self.name, self.name + ("p" if self.name[-1].isdigit() else "")))
            self.rule = rule
            self._udev()
        except (OSError, Fail):
            pass                                  # (only a convenience: whatever gets mounted is unmounted again)

    def _udev(self):
        run_root(["udevadm", "control", "--reload"], ok=None, timeout=30)
        devs = ["/dev/" + self.name] + ["/dev/" + x for x in sorted(_kernel_parts(self.name))]
        run_root(["udevadm", "trigger", "--action=change"] + ["--name-match=" + x for x in devs], ok=None, timeout=30)
        run_root(["udevadm", "settle", "--timeout=10"], ok=None, timeout=30)

    def close(self):
        if self.rule:
            try:
                os.unlink(self.rule)
                self._udev()
            except (OSError, Fail):
                pass
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


HUSH_RULE = "/run/udev/rules.d/99-pi-manager-"
disk_held = {}       # disk name -> _Held, while it's claimed by something that changes it


def hush_tidy():
    """At start: rules a helper that was cut off left behind (they'd hide the drive from the desktop until a restart)."""
    try:
        old = [n for n in os.listdir(os.path.dirname(HUSH_RULE)) if n.startswith(os.path.basename(HUSH_RULE))]
        for n in old:
            os.unlink(os.path.join(os.path.dirname(HUSH_RULE), n))
        if old:
            run_root(["udevadm", "control", "--reload"], ok=None, timeout=30)
            run_root(["udevadm", "trigger", "--action=change", "--subsystem-match=block"], ok=None, timeout=30)
    except (OSError, Fail):
        pass


def _kernel_parts(name):
    """{partition's kernel name: (number, first byte, bytes)} as the running kernel has them, which is what /dev uses"""
    out = {}
    try:
        for x in os.listdir("/sys/class/block/" + name):
            b = "/sys/class/block/%s/%s/" % (name, x)
            if x.startswith(name) and os.path.exists(b + "partition"):
                out[x] = (int(_sys(b + "partition", "0") or 0), int(_sys(b + "start", "0") or 0) * 512, int(_sys(b + "size", "0") or 0) * 512)
    except (OSError, ValueError):
        pass
    return out


def _users_of(disk):
    """What keeps a drive in use, in words: mounts, LVM / RAID / encryption on top, swap. "" if nothing is known."""
    out, kns = [], [disk["name"]] + sorted(_kernel_parts(disk["name"]))
    ms, swaps = mounts(), swap_devs()

    def above(kn, seen):
        try:
            hs = os.listdir("/sys/class/block/%s/holders" % kn)
        except OSError:
            hs = []
        for h in hs:
            if h not in seen:
                seen.append(h)
                above(h, seen)
        return seen
    for kn in kns:
        for m in ms:
            if m[0] == kn:
                out.append("/dev/%s is mounted at %s" % (kn, m[1]))
        if kn in swaps:
            out.append("/dev/%s holds active swap" % kn)
        for h in above(kn, []):
            at = [m[1] for m in ms if m[0] == h]
            out.append("/dev/%s is part of %s (LVM, RAID or encryption)%s" % (
                kn, _sys("/sys/class/block/%s/dm/name" % h) or h, ", mounted at " + ", ".join(at) if at else ""))
    return "; ".join(out)


def _not_in_use(disk, what="changed"):
    """After unmounting: does anything still have the drive? The kernel is asked (an exclusive open fails if so), since
    not everything that uses a drive is a mount of one of its partitions."""
    end = time.time() + 3
    while True:
        try:
            os.close(os.open(disk["path"], os.O_RDONLY | os.O_EXCL | os.O_NONBLOCK | os.O_CLOEXEC))
            return
        except OSError as e:
            if e.errno != errno.EBUSY:
                raise Fail(409, "%s can't be opened (%s). It may have been unplugged." % (disk["name"], os_msg(e)), refresh=True)
        if time.time() > end:
            why = _users_of(disk)
            raise Fail(409, "%s can't be %s: it's still in use%s. Stop that first, then try again."
                       % (disk["name"], what, " (%s)" % why if why else " by a program"))
        time.sleep(0.3)


def _take(disk, what, quiet=True, unmount=True, use="changed"):
    """Claim a drive that was just checked, keep hold of it, make sure it's still the drive (and the partitions) the page
    was shown, and unmount it. -> the drive as it is now. Anything wrong: it's let go again, and nothing was changed."""
    _claim(disk["name"], what)
    try:
        held = _Held(disk["name"])
        with lock:
            disk_held[disk["name"]] = held
        cur = find_disk(disk["name"])
        if not cur or cur["fp"] != disk["fp"] or not held.same():
            raise Fail(409, "This drive changed just now (it may have been swapped). Check it and try again.", refresh=True)
        if cur["protect"]:
            raise Fail(403, "%s can't be used here: %s." % (cur["name"], cur["protect"]), noAdmin=True)
        if unmount:
            _unmount_all(cur)
            _not_in_use(cur, use)
        if quiet:
            held.hush()
        return cur
    except BaseException:
        _release(disk["name"])
        raise


def _still(name):
    held = disk_held.get(name)
    if held and not held.same():
        raise Fail(409, SWAPPED % name, refresh=True)


def _watch_drive(j):
    """While a job works on a drive: if the drive is pulled out or swapped, stop the job, so it can't go on with another."""
    held = [h for h in (disk_held.get(j.get(k)) for k in ("dev", "dev2") if j.get(k)) if h]

    def run():
        while held and j["state"] == "running":
            for h in held:
                if not h.same():
                    j["gone"] = h.name
                    try:
                        sdimg_stop(j)
                    except Fail:
                        pass
                    return
            time.sleep(0.5)
    threading.Thread(target=run, daemon=True).start()


def _gone_msg(j):
    """The end of a job whose drive was pulled out or swapped, in words"""
    if j["kind"] == "ventoy":
        wrote = j["phase"] not in ("starting", "checking")
    else:
        wrote = j.get("op") in ("restore", "write") and re.search(r"(?m)^== (?:Writing |Partitioning )", j.get("log") or "")
    return SWAPPED % j["gone"] + (" The one that was pulled out is incomplete now: write it again before you use it." if wrote
                                  else " Nothing was written to it.")


def _on_disk(path, disk):
    """Is this file or folder on that drive?"""
    path, best, kn = os.path.realpath(path), "", ""
    for k, mp, fst, src in mounts():
        if (path == mp or path.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
            best, kn = mp, k
    return bool(kn) and disk["name"] in parent_disks(kn)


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


def _sure(disk, n, start, size=None, code=409):
    """Right before something is written to partition n: does the kernel's partition n start where it should? After a
    change to the table the kernel can still have the old partitions, and then /dev/sdb2 is somewhere else."""
    end = time.time() + 8
    while True:
        at = next((v for v in _kernel_parts(disk["name"]).values() if v[0] == n), None)
        if at and at[1] == start and (size is None or at[2] == size) and os.path.exists(part_path(disk["name"], n)):
            return
        if time.time() > end:
            raise Fail(code, "The Pi doesn't see partition %d of %s where the partition table has it, so it was left alone. Unplug the "
                            "drive, plug it in again and look at it." % (n, disk["name"]), refresh=True)
        time.sleep(0.2)


def _reread(disk):
    """Make the kernel (and /dev) show the drive's current partitions."""
    run_root(["blockdev", "--rereadpt", disk["path"]], ok=None)
    if tool("partprobe"):
        run_root(["partprobe", disk["path"]], ok=None)


def parted_info(path, direct=False):
    """parted's view: table type, sector size, partitions with flags, and free regions (bytes). direct: in a job's own
    process, so without a unit for it."""
    argv = ["parted", "-s", "-m", path, "unit", "B", "print", "free"]
    code, out = _sd_run(argv, ok=None, quiet=True) if direct else run_root(argv, ok=None)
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
        run_root(args + [dev], timeout=None)
    elif fs == "fat32":
        run_root(["mkfs.vfat", "-F", "32"] + (["-n", label] if label else []) + [dev], timeout=None)
    elif fs == "exfat":
        run_root(["mkfs.exfat"] + (["-L", label] if label else []) + [dev], timeout=None)
    elif fs == "ntfs":
        run_root(["mkfs.ntfs", "-f", "-Q"] + (["-L", label] if label else []) + [dev], timeout=None)


def set_part_type(disk, partn, fs):
    """The partition's type, to match its new file system, set with parted: its "type" command (parted 3.6), and on
    older ones the flag that means the same on GPT, or the entry made again with the same start and end on MBR."""
    table = "gpt" if disk.get("pttype") == "gpt" else "msdos" if disk.get("pttype") in ("dos", "msdos") else None
    t = GPT_TYPE.get(fs) if table == "gpt" else MSDOS_TYPE.get(fs) if table else None
    if not t:
        return
    path, n = disk["path"], str(partn)
    try:
        with keep_disk_id(path):
            code, out = run_root(["parted", "-s", path, "type", n, t if table == "gpt" else "0x%02x" % int(t, 16)], ok=None)
            if code == 0:
                return
            if table == "gpt":
                cur = next((p for p in parted_info(path)["parts"] if p["partn"] == int(n)), None)
                for f in (cur or {}).get("flags", []):
                    if f in ("esp", "boot", "bios_grub", "msftres", "swap", "lvm", "raid", "diag", "msftdata"):
                        run_root(["parted", "-s", path, "set", n, f, "off"], ok=None)
                if fs != "ext4":
                    run_root(["parted", "-s", path, "set", n, "msftdata", "on"], ok=None)
                return
            info = parted_info(path)
            cur = next((p for p in info["parts"] if p["partn"] == int(n)), None)
            nums = {p["partn"] for p in info["parts"]}
            if not cur or int(n) > 4 or any(x not in nums for x in range(1, int(n))):
                return                                   # (made again it would get another number; the type is only a hint)
            hint = {"ext4": "ext4", "fat32": "fat32"}.get(fs, "ntfs")
            run_root(["parted", "-s", "-a", "none", path, "unit", "B", "rm", n, "mkpart", "primary", hint, "%dB" % cur["start"], "%dB" % cur["end"]])
            for f in cur["flags"]:
                if f == "boot":
                    run_root(["parted", "-s", path, "set", n, "boot", "on"], ok=None)
    finally:
        _reread(disk)
        _wait_parts(disk["name"])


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
                                  "op", "dev2", "steps", "warnings", "dest", "pct", "speedText", "boots", "rescue", "size", "result", "nostop")}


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
        _still(j["dev"])                             # (looking at it took a moment: still the same drive?)
        p = popen_root(["/bin/sh", vdir + "/Ventoy2Disk.sh"] + args + [j["path"]], cwd=vdir, stdin=True, unit=j["unit"], session=True)
        j["pid"] = p.pid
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
        j["error"] = _gone_msg(j) if j.get("gone") else e.msg
    except OSError as e:
        j["error"] = "Ventoy failed: %s" % os_msg(e)
    finally:
        _release(j["dev"])
        j["ended"] = time.time()
        j["state"] = end


# ----------------------------------------------------------------------------- SD Imager (built in since 2.28.0)
#  Does what you'd do by hand with GParted, with the same tools GParted runs: parted for the partition table, resize2fs
#  for the file system (its own minimum, the one GParted shows, plus the free space you ask for: nothing hidden on top),
#  e2image to copy only the used blocks and e2fsck to check. GParted itself is a desktop program, so a web page can't
#  drive it. The card is never changed by a backup: it's only read, and the image file is what gets shrunk.
#  Every job runs in a process of its own ("--sdimg-job" of this file, as its own systemd unit, in its own mount
#  namespace), which prints its progress; Stop sends it SIGTERM and it cleans up (mounts, loop devices, a half-made file).
SDIMG_OPS = ("backup", "restore", "edit", "shrink", "expand", "verify")
SDIMG_IMG_EXT = (".img", ".img.gz", ".img.xz", ".img.zst")
SD_COMP = {"gz": ("gzip", ".gz"), "xz": ("xz", ".xz"), "zstd": ("zstd", ".zst")}
SD_EXTRA_MAX = 1 << 20                      # MiB of free space to leave: at most 1 TB
SD_TOOLS = (("parted", "parted"), ("resize2fs", "e2fsprogs"), ("e2fsck", "e2fsprogs"), ("e2image", "e2fsprogs"), ("losetup", "mount"))
SD_SPARSE_FS = ("ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "zfs", "tmpfs", "overlay", "fuseblk", "ntfs3", "nfs", "nfs4")

# What "Grow to fill the card on first boot" adds to an image: a small service that runs once and removes itself.
SD_EXP_NAME = "pi-manager-expand"
SD_EXP_SCRIPT = r"""#!/bin/sh
# Grows the main partition and its file system to fill the card, once, on the first start. Added by Pi-Manager to
# this image; it removes itself (this file, its service and the link to it) when it's done.
T="${1:-/}"
E="${T%/}/etc"
PATH=/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C
export PATH LC_ALL
finish() {
    rm -f "$E/systemd/system/sysinit.target.wants/pi-manager-expand.service" \
          "$E/systemd/system/pi-manager-expand.service" "$E/pi-manager-expand"
    sync
    echo "pi-manager-expand: $1"
    exit 0
}
dev=$(findmnt -nro MAJ:MIN "$T" | head -n 1)
sys=$(readlink -f "/sys/dev/block/$dev")
name=${sys##*/}
[ -r "$sys/partition" ] || finish "the system isn't on a partition, nothing to grow"
num=$(cat "$sys/partition")
up=${sys%/*}
disk=${up##*/}
start=$(cat "$sys/start")
end=$((start + $(cat "$sys/size")))
total=$(cat "$up/size")
for p in "$up"/"$disk"*/start; do
    [ "$(cat "$p")" -gt "$start" ] && finish "another partition comes after $name, nothing to grow"
done
if [ $((total - end)) -gt 4096 ]; then
    if command -v sfdisk >/dev/null; then
        echo ',+' | sfdisk --no-reread --force -N "$num" "/dev/$disk"
        partx -u --nr "$num" "/dev/$disk"
    fi
    now=$((start + $(cat "$sys/size")))
    if [ "$now" -le "$end" ] && command -v parted >/dev/null; then
        # parted can change the card's ID, which the system is found by, so it's put back afterwards
        id=$(mktemp)
        dd if="/dev/$disk" of="$id" bs=1 skip=440 count=6 status=none
        kind=$(blkid -p -s PTTYPE -o value "/dev/$disk")
        printf 'Yes\nFix\nYes\nFix\nYes\nFix\nYes\n' | timeout 120 parted ---pretend-input-tty "/dev/$disk" resizepart "$num" 100%
        [ "$kind" = dos ] && dd if="$id" of="/dev/$disk" bs=1 seek=440 conv=notrunc,fsync status=none
        rm -f "$id"
        now=$((start + $(cat "$sys/size")))
    fi
    if [ "$now" -le "$end" ]; then
        echo "pi-manager-expand: the partition didn't grow; trying again on the next start"
        exit 1
    fi
fi
resize2fs "/dev/$name" || { echo "pi-manager-expand: resize2fs failed; trying again on the next start"; exit 1; }
finish "$name now fills the card"
"""
SD_EXP_UNIT = """[Unit]
Description=Grow the main partition to fill the card (once, added by Pi-Manager)
DefaultDependencies=no
After=systemd-remount-fs.service systemd-udevd.service
Before=sysinit.target shutdown.target cloud-init-local.service cloud-init.service cloud-init-main.service
Conflicts=shutdown.target
ConditionPathIsReadWrite=/

[Service]
Type=oneshot
ExecStart=/bin/sh /etc/pi-manager-expand
TimeoutStartSec=30min
StandardOutput=journal+console

[Install]
WantedBy=sysinit.target
"""


class SdStop(BaseException):
    """SIGTERM: Stop was pressed (or the Pi is shutting down)."""


def _sd_say(line):
    sys.stdout.write(str(line) + "\n")
    sys.stdout.flush()


def _sd_step(text):
    _sd_say("== " + text)


_sd_pt = [0.0]


def _sd_prog(done, total, force=False):
    """Progress of the step that's running: the helper turns it into a percentage and a speed."""
    t = time.time()
    if force or t - _sd_pt[0] >= 0.5 or done >= total:
        _sd_pt[0] = t
        _sd_say("#P %d %d" % (done, max(total, 1)))


class _sd_hold:
    """Stop waits for the end of the block: what it makes and the note that it has to be cleaned up belong together."""
    def __enter__(self):
        self.was = signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGTERM, signal.SIGINT))     # (the tools it runs inherit it)

    def __exit__(self, *_a):
        signal.pthread_sigmask(signal.SIG_SETMASK, self.was)


def _sd_nostop(on):
    """Changing a file system in place must not be cut off half-way: Stop waits until it's done."""
    _sd_say("#N %d" % (1 if on else 0))


def _sd_run(argv, ok=(0,), input=None, watch=None, pass_fds=(), stdin=None, stdout=None, quiet=False):
    """Run a tool in the job -> (code, output). watch(text) gets the output as it comes (progress)."""
    exe = tool(argv[0]) if not argv[0].startswith("/") else argv[0]
    if not exe:
        raise Fail(501, "%s isn't installed on the Pi. Re-run setup to add the disk tools." % argv[0])
    if not quiet:
        _sd_say("$ " + " ".join(a if re.match(r"^[\w@%+=:,./-]+$", a) else "'" + a.replace("'", "'\\''") + "'" for a in argv))
    p = subprocess.Popen([exe] + list(argv[1:]), stdin=stdin if stdin is not None else subprocess.PIPE if input is not None else subprocess.DEVNULL,
                         stdout=stdout if stdout is not None else subprocess.PIPE, stderr=subprocess.PIPE if stdout is not None else subprocess.STDOUT,
                         env={"PATH": TOOL_PATH, "LANG": "C", "LC_ALL": "C"}, pass_fds=pass_fds, preexec_fn=_die_with_parent)
    out = b""
    try:
        if input is not None:
            p.stdin.write(input)
            p.stdin.close()
        fd = (p.stderr if stdout is not None else p.stdout).fileno()
        while True:
            r, _w, _x = select.select([fd], [], [], 0.5)
            b = os.read(fd, 65536) if r else None
            if b == b"":
                break
            if b:
                out = (out + b)[-200000:]
            if watch:
                watch(out)
        p.wait()
    except BaseException:
        p.kill()
        p.wait()
        raise
    text = out.decode("utf-8", "replace")
    if ok is not None and p.returncode not in ok:
        lines = [l.strip() for l in re.split(r"[\r\n\x08]+", text) if l.strip()]
        for l in lines[-6:]:
            _sd_say("  " + l[:300])
        if "No space left" in text:
            raise Fail(507, "%s ran out of space. Free some, or save to a bigger drive." % argv[0])
        raise Fail(500, "%s failed: %s" % (os.path.basename(argv[0]), (lines[-1][:300] if lines else "exit code %d" % p.returncode)))
    return p.returncode, text


def _parted_answer(text):
    """What to answer parted's question (the last thing it printed), or None if it isn't asking anything."""
    t = text.rstrip(" ")
    m = re.search(r"([A-Za-z]+(?:/[A-Za-z]+)+)\?$", t)
    if not m:
        return None
    ways, q = m.group(1).split("/"), t[:m.start()].strip().splitlines()
    q = " ".join(x.strip() for x in q[-4:])
    if "Fix" in ways:
        return "Fix"                                  # the GPT's second copy isn't at the end of the drive
    if "Yes" in ways and re.search(r"Shrinking a partition|being used", q):
        return "Yes"                                  # the file system was made smaller first
    if "OK" in ways and "backup GPT" in q:
        return "OK"
    if "Ignore" in ways and "Retry" not in ways and re.search(r"inform the kernel|properly aligned", q):
        return "Ignore"                               # (the kernel is told right after)
    for w in ("Cancel", "No", "Abort"):
        if w in ways:
            return w
    return ways[-1]


class keep_disk_id:
    """parted gives an MBR drive a new disk ID when its first sector has no boot code (it writes that sector anew), and
    a Raspberry Pi finds its system by that ID (root=PARTUUID=...), so it wouldn't start any more. This puts the ID back
    after every change parted makes to an existing table."""

    def __init__(self, path, direct=False):
        self.path, self.direct, self.old = path, direct, None

    def read(self):
        try:
            with open(self.path, "rb", buffering=0) as fh:
                try:
                    os.posix_fadvise(fh.fileno(), 0, 4096, os.POSIX_FADV_DONTNEED)
                except OSError:
                    pass
                b = fh.read(512)
        except OSError:
            return None
        return b if len(b) == 512 and b[510:] == b"\x55\xaa" and 0xee not in (b[450], b[466], b[482], b[498]) else None

    def __enter__(self):
        b = self.read()
        self.old = b[440:446] if b and any(b[440:444]) else None
        return self

    def __exit__(self, *a):
        b = self.read() if self.old else None
        if b and b[440:446] != self.old:
            argv = ["dd", "of=" + self.path, "bs=1", "seek=440", "conv=notrunc,fsync", "status=none"]
            if self.direct:
                _sd_run(argv, input=self.old, quiet=True)
            else:
                run_root(argv, input=self.old)
        return False


def parted_run(path, args):
    """parted for an ordinary change to an existing table (script mode), keeping the drive's ID."""
    with keep_disk_id(path):
        return run_root(["parted", "-s", path] + [str(a) for a in args])


def parted_change(path, args, direct=False):
    """parted for a change it asks a question about (making a partition smaller), which its script mode refuses.
    direct: already in a job's own process, so no unit of its own is needed."""
    with keep_disk_id(path, direct):
        return _parted_talk(path, args, direct)


def _parted_talk(path, args, direct):
    argv = [tool("parted") or "parted", "---pretend-input-tty", "-a", "none", path] + [str(a) for a in args]
    if not tool("parted"):
        raise Fail(501, "parted isn't installed on the Pi. Re-run setup to add the disk tools.")
    if direct:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             env={"PATH": TOOL_PATH, "LANG": "C", "LC_ALL": "C"}, preexec_fn=_die_with_parent)
    else:
        p = popen_root(argv, stdin=True)
    out, seen, end, n = "", 0, time.time() + 300, 0
    fd = p.stdout.fileno()
    try:
        while True:
            r, _w, _x = select.select([fd], [], [], 1)
            if time.time() > end or n > 20:
                p.kill()
                raise Fail(504, "parted took too long.")
            if not r:
                continue
            b = os.read(fd, 65536)
            if not b:
                break
            out += b.decode("utf-8", "replace").replace("\r", "")
            a = _parted_answer(out[seen:])
            if a:
                seen, n = len(out), n + 1
                try:
                    p.stdin.write((a + "\n").encode())
                    p.stdin.flush()
                except OSError:
                    pass
        p.wait()
    finally:
        try:
            p.stdin.close()
        except OSError:
            pass
        if p.poll() is None:
            p.kill()
            p.wait()
    lines = [re.sub(r"\s+", " ", l).strip() for l in out.splitlines() if l.strip()]
    errs = [l for l in lines if l.startswith("Error:")]
    if p.returncode or errs:
        raise Fail(500, "parted failed: %s" % ((errs or lines or ["exit code %s" % p.returncode])[-1][:300]))
    return out


def parted_resize(path, partn, end, info=None, direct=False, keep_box=False):
    """Move the end of a partition with parted (last byte: end), then check that parted really did it. A logical
    partition's extended partition is made to fit too (bigger first, smaller after; keep_box: it's never made smaller)."""
    info = info or parted_info(path, direct)
    cur = next((x for x in info["parts"] if x["partn"] == partn), None)
    if not cur:
        raise Fail(404, "Partition %s isn't in the partition table." % partn)
    box = None
    if info["table"] == "msdos" and partn > 4:
        box = next((x for x in info["parts"] if x["partn"] <= 4 and x["start"] <= cur["start"] and x["end"] >= cur["end"]), None)
    if box and end > box["end"]:
        parted_change(path, ["unit", "B", "resizepart", box["partn"], "%dB" % end], direct)
    if end != cur["end"]:
        parted_change(path, ["unit", "B", "resizepart", partn, "%dB" % end], direct)
    last = max(x["end"] for x in info["parts"] if x["partn"] > 4 and x["partn"] != partn) if box and any(
        x["partn"] > 4 and x["partn"] != partn for x in info["parts"]) else 0
    if box and max(end, last) < box["end"] and not keep_box:
        parted_change(path, ["unit", "B", "resizepart", box["partn"], "%dB" % max(end, last)], direct)
    now = next((x for x in parted_info(path, direct)["parts"] if x["partn"] == partn), None)
    if not now or now["start"] != cur["start"] or now["end"] != end:
        raise Fail(500, "parted didn't move the end of partition %d to where it should be." % partn)


def gpt_fit(fd, total, ss=512):
    """Put a GPT table's second copy at the end of a drive or image of `total` bytes (parted can't do it when the end
    was cut off). Nothing else in the table changes. -> False if there's no GPT."""
    h = bytearray(os.pread(fd, ss, ss))
    if h[:8] != b"EFI PART":
        return False
    hs = struct.unpack_from("<I", h, 12)[0]
    if not 92 <= hs <= ss:
        raise Fail(400, "The partition table is damaged.")
    crc = struct.unpack_from("<I", h, 16)[0]
    chk = bytearray(h[:hs])
    chk[16:20] = b"\0\0\0\0"
    if zlib.crc32(bytes(chk)) & 0xffffffff != crc:
        raise Fail(400, "The partition table is damaged (its checksum is wrong).")
    old_alt, elba = struct.unpack_from("<Q", h, 32)[0], struct.unpack_from("<Q", h, 72)[0]
    num, esz, ecrc = struct.unpack_from("<III", h, 80)
    if not 1 <= num <= 1024 or not 128 <= esz <= 4096:
        raise Fail(400, "The partition table is damaged.")
    ents = os.pread(fd, num * esz, elba * ss)
    if zlib.crc32(ents) & 0xffffffff != ecrc:
        raise Fail(400, "The partition table is damaged (its checksum is wrong).")
    esec = -(-num * esz // ss)
    last = total // ss - 1
    used = max([struct.unpack_from("<Q", ents, i * esz + 40)[0] for i in range(num) if ents[i * esz:i * esz + 16] != b"\0" * 16] or [0])
    if last - esec - 1 < used:
        raise Fail(500, "There's no room for the second copy of the partition table.")

    def head(me, alt, at):
        x = bytearray(h)
        struct.pack_into("<QQ", x, 24, me, alt)
        struct.pack_into("<Q", x, 48, last - esec - 1)
        struct.pack_into("<Q", x, 72, at)
        x[16:20] = b"\0\0\0\0"
        struct.pack_into("<I", x, 16, zlib.crc32(bytes(x[:hs])) & 0xffffffff)
        return bytes(x)
    os.pwrite(fd, ents.ljust(esec * ss, b"\0"), (last - esec) * ss)
    os.pwrite(fd, head(last, 1, last - esec), last * ss)
    os.pwrite(fd, head(1, last, elba), ss)
    if old_alt < last and old_alt > used and os.pread(fd, 8, old_alt * ss) == b"EFI PART" and old_alt < last - esec:
        os.pwrite(fd, b"\0" * ss, old_alt * ss)       # the old copy, now in the middle of the free space
    m = bytearray(os.pread(fd, ss, 0))
    if m[510:512] == b"\x55\xaa" and m[446 + 4] == 0xee:
        struct.pack_into("<I", m, 446 + 12, min(last, 0xffffffff))
        os.pwrite(fd, bytes(m), 0)
    os.fsync(fd)
    return True


# ----------------------------------------------------------------------------- the partitions inside an image file
#  Read from the file itself, only reading: no loop device, no mount and no root needed, so the page can show an image
#  before anything is unlocked. A job that changes an image reads it again the same way and compares (img_fp).
IMG_GAP = 16 * MIB                          # space between partitions up to this is copied along (some boards start from it)
FAT_SCAN = 128 << 20                        # the largest file allocation table that's read to count what's used
MBR_EXT = (0x05, 0x0f, 0x85)


def _guid(b):
    return str(uuid.UUID(bytes_le=bytes(b)))


def img_table(fd):
    """The partition table: {"table", "size", "raw" (what the fingerprint covers), "parts": [{"n", "start", "size", "type", "name",
    "id"}], "why": why it can't be made again elsewhere, or ""}. Sizes in bytes."""
    size = os.fstat(fd).st_size
    m = os.pread(fd, 512, 0)
    if len(m) < 512 or m[510:] != b"\x55\xaa":
        raise Fail(400, "There's no partition table in it, so it isn't an image of a whole card.")
    ents = [(i + 1, m[446 + i * 16 + 4], *struct.unpack_from("<II", m, 446 + i * 16 + 8)) for i in range(4)]
    ents = [e for e in ents if e[1] and e[3]]
    parts, why, raw = [], "", m
    if any(e[1] == 0xee for e in ents):
        h = os.pread(fd, 512, 512)
        if h[:8] != b"EFI PART":
            raise Fail(400, "Its partition table is damaged, or made for 4 KB sectors, which can't be read here.")
        hs, (elba, num, esz, ecrc) = struct.unpack_from("<I", h, 12)[0], struct.unpack_from("<QIII", h, 72)
        if not 92 <= hs <= 512 or not 1 <= num <= 1024 or not 128 <= esz <= 4096:
            raise Fail(400, "Its partition table is damaged.")
        chk = bytearray(h[:hs])
        chk[16:20] = b"\0\0\0\0"
        e = os.pread(fd, num * esz, elba * 512)
        if zlib.crc32(bytes(chk)) & 0xffffffff != struct.unpack_from("<I", h, 16)[0] or zlib.crc32(e) & 0xffffffff != ecrc:
            raise Fail(400, "Its partition table is damaged (its checksum is wrong).")
        raw = m + h + e
        for i in range(num):
            x = e[i * esz:(i + 1) * esz]
            if x[:16] == b"\0" * 16:
                continue
            a, z = struct.unpack_from("<QQ", x, 32)
            parts.append({"n": i + 1, "start": a * 512, "size": (z + 1 - a) * 512, "type": _guid(x[:16]), "id": _guid(x[16:32]),
                          "name": x[56:128].decode("utf-16-le", "replace").split("\0")[0]})
        table, sig = "gpt", _guid(h[56:72])
        if len(ents) > 1:
            why = "it has two partition tables that belong together (a hybrid MBR)"
        elif elba != 2:
            why = "its partition table is laid out in an unusual way"
    else:
        table, sig = "msdos", "%08x" % struct.unpack_from("<I", m, 440)[0]
        for n, t, a, c in ents:
            parts.append({"n": n, "start": a * 512, "size": c * 512, "type": "%02x" % t, "name": "", "id": "%s-%02x" % (sig, n)})
        ext = [p for p in parts if int(p["type"], 16) in MBR_EXT]
        if ext:
            why = "it has an extended partition"
            at, n, seen = ext[0]["start"], 5, set()
            while at not in seen and n < 64 and at + 512 <= size:       # each logical one has a small table of its own, which points to the next
                seen.add(at)
                b = os.pread(fd, 512, at)
                if b[510:] != b"\x55\xaa":
                    break
                raw += b
                t, a, c = b[450], *struct.unpack_from("<II", b, 454)
                if t and c:
                    parts.append({"n": n, "start": at + a * 512, "size": c * 512, "type": "%02x" % t, "name": "", "id": "%s-%02x" % (sig, n)})
                    n += 1
                t, a, c = b[466], *struct.unpack_from("<II", b, 470)
                if t not in MBR_EXT or not c:
                    break
                at = ext[0]["start"] + a * 512
            parts = [p for p in parts if p not in ext]
    parts.sort(key=lambda p: p["start"])
    if not parts:
        raise Fail(400, "There are no partitions in it.")
    end = 0
    for p in parts:
        if p["size"] <= 0 or p["start"] < max(end, 512):
            raise Fail(400, "Its partition table is damaged (partitions overlap).")
        end = p["start"] + p["size"]
    if end > size:
        raise Fail(400, "The image is cut short: its last partition ends at %s and the file is only %s." % (_hsize(end), _hsize(size)))
    return {"table": table, "size": size, "id": sig, "raw": raw, "parts": parts, "why": why}


def fat32_info(fd, at, size):
    """What's needed of a FAT32 file system at this byte of a file -> dict, or None if it isn't one"""
    b = os.pread(fd, 512, at)
    if len(b) < 512 or b[510:] != b"\x55\xaa":
        return None
    ss, spc, rsv, nf, root, t16 = struct.unpack_from("<HBHBHH", b, 11)
    f16, t32, fsz = struct.unpack_from("<H", b, 22)[0], struct.unpack_from("<I", b, 32)[0], struct.unpack_from("<I", b, 36)[0]
    if ss != 512 or spc not in (1, 2, 4, 8, 16, 32, 64, 128) or not rsv or nf not in (1, 2) or root or f16 or t16 or not fsz or not t32 \
            or t32 * 512 > size:
        return None
    data = t32 - rsv - nf * fsz
    clusters = data // spc
    if clusters < 1 or fsz * 128 < clusters + 2:
        return None
    return {"boot": b, "spc": spc, "rsv": rsv, "nf": nf, "fsz": fsz, "total": t32, "clusters": clusters, "data": rsv + nf * fsz,
            "info": struct.unpack_from("<H", b, 48)[0], "back": struct.unpack_from("<H", b, 50)[0],
            "active": (b[40] & 15) if b[40] & 0x80 else 0}


def fat32_free(fd, at, f):
    """Free clusters, counted in the table itself (the number the file system keeps is only a hint)."""
    n = (f["clusters"] + 2) * 4
    if n > FAT_SCAN:
        return None
    pos, done, free = at + (f["rsv"] + min(f["active"], f["nf"] - 1) * f["fsz"]) * 512, 0, 0
    while done < n:
        b = os.pread(fd, min(4 << 20, n - done), pos + done)
        if not b or len(b) % 4:
            return None
        a = struct.unpack("<%dI" % (len(b) // 4), b)
        free += sum(1 for x in (a if done else a[2:]) if not x & 0x0fffffff)      # (the first two entries aren't clusters)
        done += len(b)
    return free


def _fat_label(b):
    s = bytes(b).decode("latin-1").rstrip()
    return "" if s == "NO NAME" or not s.isprintable() else s


def img_fs(fd, p, size_min=True):
    """What's in a partition of an image: adds "fs", "label", "uuid", "used" and "free" (None: not known), "min" (the smallest it can
    be), "can" ("both", "grow" or "") and "why" it can't be resized."""
    at, size = p["start"], p["size"]
    b = os.pread(fd, 4096, at)
    p.update(fs=None, label="", uuid="", used=None, free=None, min=size, can="", why="", dirty=False)
    s = b[1024:2048]
    if len(s) == 1024 and s[56:58] == b"\x53\xef":
        def u32(o):
            return struct.unpack_from("<I", s, o)[0]
        ro, inc, hi = u32(100), u32(96), u32(96) & 0x80
        bs = 1024 << min(u32(24), 6)
        blocks = u32(4) | (u32(0x150) << 32 if hi else 0)
        free = u32(12) | (u32(0x158) << 32 if hi else 0)
        p["fs"] = "ext4" if inc & 0x2c0 or ro & 0x78 else "ext3" if u32(92) & 4 else "ext2"
        p["label"], p["uuid"] = s[120:136].split(b"\0")[0].decode("utf-8", "replace"), str(uuid.UUID(bytes=s[104:120]))
        if not 0 < blocks * bs <= size or free > blocks:
            p["why"] = "its file system is damaged, or bigger than the partition"
            return p
        p["used"] = (blocks - free) * bs              # (with what the file system needs for itself, like GParted shows it)
        p["free"] = size - p["used"]
        p["bs"] = bs
        p["dirty"] = not struct.unpack_from("<H", s, 58)[0] & 1 or bool(struct.unpack_from("<H", s, 58)[0] & 2) or bool(inc & 4)
        if size_min:
            need = ext_min(fd, at, bs)
            if need is None:
                p["why"] = "the tools on this Pi can't work with its file system (it may be damaged, or made by a newer system)"
                return p
            p["min"] = min(size, max(8 * MIB, -(-need // MIB) * MIB))
        p["can"] = "both"
        return p
    f = fat32_info(fd, at, size)
    if f:
        p.update(fs="vfat", label=_fat_label(f["boot"][71:82]), uuid="%04X-%04X" % struct.unpack("<HH", f["boot"][67:71])[::-1], can="grow")
        n = fat32_free(fd, at, f)
        if n is not None:
            p["free"] = n * f["spc"] * 512 + max(0, size - f["total"] * 512)
            p["used"] = size - p["free"]
        if f["boot"][42:44] != b"\0\0" or f["info"] in (0, 0xffff) or f["info"] >= f["rsv"]:
            p.update(can="", why="its FAT32 file system is laid out in an unusual way")
        return p
    if b[510:512] == b"\x55\xaa" and b[54:59] in (b"FAT12", b"FAT16"):
        p.update(fs="vfat", label=_fat_label(b[43:54]), why="it's an older kind of FAT (%s), which can't be resized here" % b[54:59].decode())
    elif b[3:11] == b"NTFS    ":
        p.update(fs="ntfs", why="NTFS in an image can't be resized here")
    elif b[3:11] == b"EXFAT   ":
        p.update(fs="exfat", why="exFAT can't be resized")
    elif b[4086:4096] in (b"SWAPSPACE2", b"SWAP-SPACE"):
        p.update(fs="swap", why="it's swap space")
    elif b[:4] == b"hsqs":
        p.update(fs="squashfs", why="its file system (squashfs) can't be resized")
    elif b[:6] == b"LUKS\xba\xbe":
        p.update(fs="crypto_LUKS", why="it's encrypted")
    else:
        p["why"] = "there's no file system in it that can be resized here"
    return p


def ext_min(fd, at, bs):
    """The smallest an ext file system can be made (resize2fs's own number), in bytes, or None. -P only reads, and with -f it also
    answers for one that wasn't shut down cleanly."""
    exe = tool("resize2fs")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-f", "-P", "/proc/self/fd/%d?offset=%d" % (fd, at)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           env={"PATH": TOOL_PATH, "LANG": "C", "LC_ALL": "C"}, pass_fds=(fd,), timeout=90)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(rb"minimum size of the filesystem:\s*(\d+)", r.stdout, re.I)
    return int(m.group(1)) * bs if m else None


def ext_grows(fd, at):
    """Does the system in this ext partition already have the first-start growing (add_expand)? Nothing is written."""
    exe = tool("debugfs")
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "-R", "stat /etc/systemd/system/sysinit.target.wants/%s.service" % SD_EXP_NAME, "/proc/self/fd/%d?offset=%d" % (fd, at)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={"PATH": TOOL_PATH, "LANG": "C", "LC_ALL": "C"},
                           pass_fds=(fd,), timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return b"Inode:" in r.stdout


def img_fp(t, st):
    """Which image this is: its size, when it was last changed, its partition table and its file systems' IDs."""
    h = hashlib.sha256(t["raw"])
    h.update(json.dumps([st.st_size, st.st_mtime_ns, [[p["n"], p["start"], p["size"], p["fs"], p["uuid"], p["label"]] for p in t["parts"]]]).encode())
    return h.hexdigest()[:32]


def img_layout(fd, mins=True):
    t, st = img_table(fd), os.fstat(fd)
    for p in t["parts"]:
        img_fs(fd, p, mins)
    t["fp"] = img_fp(t, st)
    return t


def img_plan(t, want, trim=True):
    """Where every partition goes when some get another size (want: {number: bytes}). The order stays. One that grows first
    takes the space after it that no partition uses, and then moves the next ones along by whole MiBs; one that shrinks
    pulls them back. trim: the image ends after the last one. -> ([{"n", "start", "size", "from", "old"}], bytes)"""
    out, prev, old_prev = [], None, None
    for p in t["parts"]:
        start = p["start"]
        if prev is not None:
            d = prev - old_prev
            start += -(-d // MIB * MIB) if d < 0 else -(-max(0, d - (p["start"] - old_prev)) // MIB) * MIB
        size = int(want.get(p["n"], p["size"]))
        out.append({"n": p["n"], "start": start, "size": size, "from": p["start"], "old": p["size"]})
        prev, old_prev = start + size, p["start"] + p["size"]
    end = out[-1]["start"] + out[-1]["size"]
    if t["table"] == "gpt":
        end = -(-end // MIB) * MIB + MIB              # the table's second copy goes at the end
    if not trim and end <= t["size"]:
        end = t["size"]
    return out, end


def img_need(t, plan, end, sparse):
    """Room to make the new image next to the old one, at its fullest."""
    if not sparse:                                    # (this kind of drive also writes the empty parts out)
        return max([end] + [x["start"] + max(x["size"], x["old"]) for x in plan]) + (64 << 20)
    by = {p["n"]: p for p in t["parts"]}
    n = t["parts"][0]["start"] + (64 << 20)
    for x in plan:
        p = by[x["n"]]
        n += p["used"] + max(0, x["size"] - x["old"]) // 50 if p["used"] is not None and str(p["fs"]).startswith("ext") and not p["dirty"] else p["size"]
    return n


def put_table(src, dst, t, plan, end):
    """The original's partition table, with only the starts and sizes changed: disk ID, partition IDs, types, names and flags stay."""
    m = bytearray(os.pread(src, 512, 0))
    if t["table"] == "msdos":
        for x in plan:
            o = 446 + (x["n"] - 1) * 16
            if (x["start"] + x["size"]) // 512 > 0xffffffff:
                raise Fail(400, "This kind of partition table (MBR) can hold 2 TB at most.")
            if (x["start"], x["size"]) != (x["from"], x["old"]):
                m[o + 1:o + 4] = m[o + 5:o + 8] = b"\xfe\xff\xff"       # "too far for cylinders": the sector numbers count
                struct.pack_into("<II", m, o + 8, x["start"] // 512, x["size"] // 512)
        os.pwrite(dst, bytes(m), 0)
        return
    h = bytearray(os.pread(src, 512, 512))
    hs, (elba, num, esz, _c) = struct.unpack_from("<I", h, 12)[0], struct.unpack_from("<QIII", h, 72)
    e = bytearray(os.pread(src, num * esz, elba * 512))
    for x in plan:
        struct.pack_into("<QQ", e, (x["n"] - 1) * esz + 32, x["start"] // 512, (x["start"] + x["size"]) // 512 - 1)
    struct.pack_into("<I", h, 88, zlib.crc32(bytes(e)) & 0xffffffff)
    struct.pack_into("<Q", h, 32, end // 512 - 1)
    h[16:20] = b"\0\0\0\0"
    struct.pack_into("<I", h, 16, zlib.crc32(bytes(h[:hs])) & 0xffffffff)
    os.pwrite(dst, bytes(m), 0)
    os.pwrite(dst, bytes(h), 512)
    os.pwrite(dst, bytes(e), elba * 512)
    gpt_fit(dst, end)                                 # its second copy, at the new end


def img_check(t, want):
    """Can these partitions get these sizes? (want: {number: bytes}, only the ones that change)"""
    by = {p["n"]: p for p in t["parts"]}
    for n, size in want.items():
        p = by.get(n)
        if not p:
            raise Fail(409, "Partition %d isn't in the image any more. Look at it again." % n)
        if size == p["size"]:
            continue
        if not p["can"]:
            raise Fail(400, "Partition %d can't be resized: %s." % (n, p["why"]))
        if size % MIB or size < MIB:
            raise Fail(400, "Choose a size in whole MB.")
        if size < p["size"] and p["can"] != "both":
            raise Fail(400, "Partition %d can only be made bigger." % n)
        if size < p["min"]:
            raise Fail(400, "The files on partition %d need at least %s. Choose a bigger size." % (n, _hsize(p["min"])))
    end = img_plan(t, want)[1]
    if end > 2 << 40:
        raise Fail(400, "The image would be over 2 TB, which is the most it can be here.")


def folder_fstype(fd):
    """The kind of file system this open folder is on (empty: not known)"""
    st, best = os.fstat(fd), ""
    want = "%d:%d" % (os.major(st.st_dev), os.minor(st.st_dev))
    for line in _sys("/proc/self/mountinfo").splitlines():
        a = line.split(" - ")
        if len(a) == 2 and a[0].split()[2] == want:
            best = a[1].split()[0]
    return best


class SdJob:
    """One SD Imager job, in its own process."""

    def __init__(self, spec):
        self.s = spec
        self.loops, self.mnts, self.fds = [], [], []
        self.work = tempfile.mkdtemp(prefix="pi-manager-sd-", dir="/run" if os.access("/run", os.W_OK) else None)
        self.part = None                              # (folder fd, name) of a half-made file to remove
        self.wrote = None                             # the drive, while an image is being written to it
        self.warned = []

    def warn(self, msg):
        self.warned.append(msg)
        _sd_say("WARNING: " + msg)

    # -- loop devices, mounts
    def loop(self, fd, start=0, size=0, ro=False):
        argv = ["losetup", "--find", "--show"] + (["--read-only"] if ro else [])
        if start:
            argv += ["--offset", str(start)]
        if size:
            argv += ["--sizelimit", str(size)]
        with _sd_hold():
            _c, out = _sd_run(argv + ["/proc/%d/fd/%d" % (os.getpid(), fd)], quiet=True)
            dev = out.strip().splitlines()[-1].strip()
            self.loops.append(dev)
        return dev

    def unloop(self, dev):
        if dev in self.loops:
            for n in range(25):                       # (the kernel may still be letting go of it)
                with _sd_hold():                      # (let go of once only: its number may be another job's right after)
                    code, _o = _sd_run(["losetup", "-d", dev], ok=None, quiet=True)
                    if code == 0 or n == 24:
                        self.loops.remove(dev)
                        break
                time.sleep(0.2)

    def mount(self, dev, opts, fs="ext4"):
        d = tempfile.mkdtemp(prefix="m-", dir=self.work)
        with _sd_hold():
            _sd_run(["mount", "-t", fs, "-o", opts + ",nosuid,nodev,noexec", dev, d], quiet=True)
            self.mnts.append(d)
        return d

    def umount(self, d):
        if d in self.mnts:
            for n in range(25):
                with _sd_hold():
                    code, out = _sd_run(["umount", d], ok=None, quiet=True)
                    if code == 0:
                        self.mnts.remove(d)
                        break
                time.sleep(0.2)
            else:
                raise Fail(500, "Couldn't unmount the image: " + out.strip()[-200:])

    def cleanup(self):
        for d in list(self.mnts):
            try:
                _sd_run(["umount", "-l", d], ok=None, quiet=True)
            except Exception:  # noqa
                pass
        for dev in list(self.loops):
            try:
                self.unloop(dev)
            except Exception:  # noqa
                pass
        if self.part:
            try:
                os.unlink(self.part[1], dir_fd=self.part[0])
            except OSError:
                pass
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass
        if self.wrote:                                # stopped half-way: at least the Pi shows what's really on it now
            try:
                self.same(self.wrote)
                self.tell_kernel(self.wrote)
            except Exception:  # noqa
                pass
        for d in os.listdir(self.work):
            try:
                os.rmdir(os.path.join(self.work, d))
            except OSError:
                pass
        try:
            os.rmdir(self.work)
        except OSError:
            pass

    # -- files
    def folder(self, parts):
        fd = open_dir(parts)
        self.fds.append(fd)
        return fd

    def open_img(self, parts, write=False):
        d = self.folder(parts[:-1])
        fd = os.open(parts[-1], (os.O_RDWR if write else os.O_RDONLY) | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=d)
        self.fds.append(fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Fail(400, "That isn't a regular file.")
        return d, fd

    def new_part(self, d, name):
        """An empty file to work in, next to where the result goes; it gets its real name when everything worked."""
        part = name + ".partial"
        try:
            st = os.stat(part, dir_fd=d, follow_symlinks=False)
            if stat.S_ISREG(st.st_mode):
                os.unlink(part, dir_fd=d)             # left behind by a power cut
        except FileNotFoundError:
            pass
        with _sd_hold():
            fd = os.open(part, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=d)
            self.fds.append(fd)
            self.part = (d, part)
        return fd

    def own(self, fd):
        if self.s.get("uid") is not None:
            try:
                os.fchown(fd, int(self.s["uid"]), int(self.s["gid"]))
            except OSError:
                pass                                  # (FAT and exFAT have no owners)

    def hash(self, fd, text):
        _sd_step(text)
        total, pos, h = os.fstat(fd).st_size, 0, hashlib.sha256()
        while True:
            b = os.pread(fd, 4 << 20, pos)
            if not b:
                break
            h.update(b)
            pos += len(b)
            _sd_prog(pos, total)
        return h.hexdigest()

    def sidecar(self, d, name):
        """The SHA-256 in name.sha256, if that file is there."""
        try:
            fd = os.open(name + ".sha256", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=d)
        except OSError:
            return None
        try:
            t = os.read(fd, 4096).decode("utf-8", "replace")
        finally:
            os.close(fd)
        m = re.match(r"\s*([0-9a-fA-F]{64})\b", t)
        return m.group(1).lower() if m else None

    def write_sidecar(self, d, name, digest):
        n = name + ".sha256"
        try:
            os.unlink(n, dir_fd=d)
        except OSError:
            pass
        if digest:
            fd = os.open(n, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=d)
            try:
                write_all(fd, ("%s  %s\n" % (digest, name)).encode("utf-8", "surrogateescape"))
                self.own(fd)
            finally:
                os.close(fd)

    # -- copying
    def copy(self, src, dst, at, n, base=0, total=None, sparse=True):
        """n bytes at `at` from src to dst (the same place), skipping empty stretches."""
        total, zero, done = total or n, bytes(1 << 20), 0
        while done < n:
            b = os.pread(src, min(1 << 20, n - done), at + done)
            if not b:
                raise Fail(500, "The card stopped answering at %s. It may be failing: check it, or try another reader." % _hsize(at + done))
            if not sparse or b != zero[:len(b)]:
                o = 0
                while o < len(b):
                    o += os.pwrite(dst, b[o:], at + done + o)
            done += len(b)
            _sd_prog(base + done, total)

    def layout(self, path):
        info = parted_info(path, True)
        if not info["table"] or not info["parts"]:
            raise Fail(400, "There's no partition table on it, so it isn't a Raspberry Pi system.")
        return info

    def last_part(self, info):
        """The partition that comes last, leaving out an extended one that only holds others."""
        ps = info["parts"]
        real = [p for p in ps if not (info["table"] == "msdos" and p["partn"] <= 4 and any(
            q["partn"] > 4 and p["start"] <= q["start"] and q["end"] <= p["end"] for q in ps))]
        return max(real, key=lambda p: p["end"])

    def ext_head(self, dev):
        code, out = _sd_run(["dumpe2fs", "-h", dev], ok=None, quiet=True)
        g = lambda k: (re.search(r"^%s:\s*(.+?)\s*$" % k, out, re.M) or [None, ""])[1]
        if code or not g("Block count").isdigit():
            return None
        return {"blocks": int(g("Block count")), "free": int(g("Free blocks") or 0), "bs": int(g("Block size")),
                "clean": g("Filesystem state") == "clean" and "needs_recovery" not in g("Filesystem features").split()}

    def fsck(self, dev, fix, text=None):
        """e2fsck -> True if the file system is fine (or was repaired)."""
        if text:
            _sd_step(text)

        def watch(out):
            m = re.findall(rb"^(\d) (\d+) (\d+) ", out[-4000:], re.M)
            if m:
                a, b, c = (int(x) for x in m[-1])
                if c:
                    _sd_prog(int(((a - 1) + min(b / float(c), 1)) * 200), 1000)
        code, out = _sd_run(["e2fsck", "-f", "-y" if fix else "-n", "-C", "1", dev], ok=None, watch=watch)
        lines = [l for l in re.split(r"[\r\n]+", out) if l.strip() and not re.match(r"^\d+ \d+ \d+ ", l)]
        if re.search(r"unsupported feature|get a newer version", out, re.I):
            raise Fail(500, "This file system was made by a newer system than the one on this Pi, and its tools (e2fsprogs) can't work "
                            "with it. Update this Pi, or do this on a Pi with the same or a newer Raspberry Pi OS.")
        for l in lines[-3:]:
            _sd_say("  " + l[:300])
        if code & 0x7c or code < 0:
            return False
        return code == 0 or fix

    def shrink_fs(self, fd, info, p, extra, auto, to=None):
        """Make the last ext partition of the image as small as resize2fs allows, plus `extra` bytes (or exactly `to` bytes).
        Steps and numbers as in GParted: check, resize the file system, then move the partition's end. -> the image's new end (bytes)."""
        dev = self.loop(fd, p["start"], p["size"])
        if not self.fsck(dev, True, "Checking the file system in the image"):
            raise Fail(500, "The file system in the image has errors that e2fsck couldn't repair.")
        if auto:
            self.add_expand(dev)
        _sd_step("Working out the smallest size")
        bs = self.ext_head(dev)["bs"]
        _c, out = _sd_run(["resize2fs", "-P", dev])
        m = re.search(r"minimum size of the filesystem:\s*(\d+)", out, re.I)
        if not m:
            raise Fail(500, "resize2fs didn't say how small the file system can be.")
        need = int(m.group(1)) * bs
        end = -(-(p["start"] + need + extra) // MIB) * MIB           # GParted rounds to a whole MiB too
        size = end - p["start"]
        _sd_say("  smallest size (resize2fs): %d blocks of %d = %s" % (int(m.group(1)), bs, _hsize(need)))
        if to:
            if need > to + 64 * MIB:
                raise Fail(400, "The files need at least %s. Choose a bigger size." % _hsize(-(-need // MIB) * MIB))
            size = max(to, -(-need // MIB) * MIB)
            end = p["start"] + size
            if size > to:
                self.warn("The partition is %s instead of %s, because its files need that much." % (_hsize(size), _hsize(to)))
        else:
            _sd_say("  plus free space: %s" % _hsize(extra))
        if size >= p["size"]:
            _sd_say("  that's no smaller than it is now (%s), so it stays as it is" % _hsize(p["size"]))
            self.unloop(dev)
            return p["end"] + 1, need, False

        def watch(out):
            t = out.rsplit(b"Begin pass", 1)[-1]
            x, d = t.count(b"X"), t.rsplit(b"\n", 1)[-1].count(b"-")
            if x:
                _sd_prog(min(x, 40), max(x + d, 40))
        _sd_step("Shrinking the file system to %s" % _hsize(size))
        _sd_nostop(1)
        _sd_run(["resize2fs", "-p", dev, "%dK" % (size // 1024)], watch=watch)
        if not self.fsck(dev, True, "Checking the smaller file system"):
            raise Fail(500, "The file system has errors after shrinking.")
        self.unloop(dev)
        _sd_step("Moving the partition's end (parted)")
        img = self.loop(fd)
        _sd_say("$ parted IMAGE unit s resizepart %d %ds" % (p["partn"], end // 512 - 1))
        parted_resize(img, p["partn"], end - 1, info, True)
        os.fsync(fd)
        self.unloop(img)
        return end, need, True

    def cut(self, fd, info, end):
        """Cut the image off right after its last partition (a GPT table keeps 1 MiB for its second copy)."""
        total = end + MIB if info["table"] == "gpt" else end
        total = min(total, os.fstat(fd).st_size)
        if total < os.fstat(fd).st_size:
            os.ftruncate(fd, total)
        if info["table"] == "gpt":
            gpt_fit(fd, total)
        os.fsync(fd)
        _sd_nostop(0)
        return total

    def report(self, fd, need=None, extra=None):
        """The numbers GParted would show, to compare."""
        dev = self.loop(fd, ro=True)
        info = parted_info(dev, True)
        self.unloop(dev)
        for p in info["parts"]:
            _sd_say("  partition %d: start %d, end %d, %d sectors (%s)" % (p["partn"], p["start"] // 512, p["end"] // 512, p["size"] // 512, _hsize(p["size"])))
        size = os.fstat(fd).st_size
        _sd_say("  image: %d sectors (%s)" % (size // 512, _hsize(size)))
        _sd_say("#R " + json.dumps({"size": size, "min": need, "extra": extra, "parts": [
            {"n": p["partn"], "start": p["start"] // 512, "end": p["end"] // 512, "size": p["size"]} for p in info["parts"]]}))

    # -- growing on the first start
    def add_expand(self, dev, only=False):
        _sd_step("Adding the first-start growing")
        m = self.mount(dev, "rw")

        def at(parts, make=False):                    # one folder at a time, never through a link: it's someone's system
            fd = os.open(m, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            for x in parts:
                try:
                    if make:
                        try:
                            os.mkdir(x, 0o755, dir_fd=fd)
                        except FileExistsError:
                            pass
                    n = os.open(x, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                except OSError:
                    os.close(fd)
                    return None
                os.close(fd)
                fd = n
            return fd

        def put(d, name, text, mode):
            tmp = "." + name + ".new"
            try:
                os.unlink(tmp, dir_fd=d)
            except OSError:
                pass
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd=d)
            try:
                write_all(fd, text.encode())
                os.fchmod(fd, mode)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.rename(tmp, name, src_dir_fd=d, dst_dir_fd=d)
        fds = []
        try:
            sysd = None
            for x in (["usr", "lib", "systemd"], ["lib", "systemd"]):
                sysd = at(x)
                if sysd is not None:
                    fds.append(sysd)
                    break
            etc, unit = at(["etc"]), at(["etc", "systemd", "system"])
            fds += [x for x in (etc, unit) if x is not None]
            if sysd is None or etc is None or unit is None:
                msg = "The last partition doesn't hold a Raspberry Pi OS system (or another one with systemd), so it can't be made to grow on the first start."
                if only:
                    raise Fail(400, msg)
                self.warn(msg)
                return
            wants = at(["etc", "systemd", "system", "sysinit.target.wants"], True)
            if wants is None:
                raise Fail(500, "Couldn't add the service to the image.")
            fds.append(wants)
            put(etc, SD_EXP_NAME, SD_EXP_SCRIPT, 0o755)
            put(unit, SD_EXP_NAME + ".service", SD_EXP_UNIT, 0o644)
            try:
                os.unlink(SD_EXP_NAME + ".service", dir_fd=wants)
            except OSError:
                pass
            os.symlink("/etc/systemd/system/%s.service" % SD_EXP_NAME, SD_EXP_NAME + ".service", dir_fd=wants)
            _sd_say("  added /etc/%s and %s.service" % (SD_EXP_NAME, SD_EXP_NAME))
        finally:
            for x in fds:
                os.close(x)
            self.umount(m)

    # -- comparing
    def compare_trees(self, a, b, total, words=("the card", "the image", "The backup doesn't match the card: %s%s. The backup wasn't kept."), auto=None):
        """Every file, folder and link of the card (a) against the image (b): kind, owner, rights, size, time, contents."""
        bad, done, count, seen = [], 0, 0, {}
        ours = {"/etc/" + SD_EXP_NAME, "/etc/systemd/system/%s.service" % SD_EXP_NAME, "/etc/systemd/system/sysinit.target.wants",
                "/etc/systemd/system/sysinit.target.wants/%s.service" % SD_EXP_NAME} if (self.s.get("autoexpand") if auto is None else auto) else set()

        def xa(p):
            try:
                return {n: os.getxattr(p, n, follow_symlinks=False) for n in os.listxattr(p, follow_symlinks=False)}
            except OSError:
                return {}
        stack = [b""]
        A, B = os.fsencode(a), os.fsencode(b)
        while stack and len(bad) < 20:
            rel = stack.pop()
            na, nb = set(os.listdir(A + rel or b"/")), set(os.listdir(B + rel or b"/"))
            if not rel:
                na.discard(b"lost+found")
                nb.discard(b"lost+found")
            for n in sorted(na ^ nb):
                q = os.fsdecode(rel + b"/" + n)
                if q not in ours:
                    bad.append(q + (" isn't in " + words[1] if n in na else " isn't on " + words[0]))
            for n in sorted(na & nb):
                q = rel + b"/" + n
                name = os.fsdecode(q)
                if name in ours and n != b"sysinit.target.wants":
                    continue
                sa, sb = os.lstat(A + q), os.lstat(B + q)
                count += 1
                if (sa.st_mode, sa.st_uid, sa.st_gid, sa.st_rdev) != (sb.st_mode, sb.st_uid, sb.st_gid, sb.st_rdev):
                    bad.append(name + " has another owner or other rights")
                    continue
                if xa(A + q) != xa(B + q):
                    bad.append(name + " has other attributes")
                if stat.S_ISDIR(sa.st_mode):
                    stack.append(q)
                elif stat.S_ISLNK(sa.st_mode):
                    if os.readlink(A + q) != os.readlink(B + q):
                        bad.append(name + " points somewhere else")
                elif stat.S_ISREG(sa.st_mode):
                    if sa.st_size != sb.st_size or sa.st_mtime_ns != sb.st_mtime_ns:
                        bad.append(name + " has another size or time")
                        continue
                    if sa.st_nlink > 1:
                        if seen.get(sa.st_ino) == sb.st_ino:
                            continue
                        seen[sa.st_ino] = sb.st_ino
                    with open(A + q, "rb") as fa, open(B + q, "rb") as fb:
                        while True:
                            x, y = fa.read(1 << 20), fb.read(1 << 20)
                            done += len(x)
                            if x != y:
                                bad.append(name + " has other contents")
                                break
                            if not x:
                                break
                            _sd_prog(min(done, total), total)
        if bad:
            for l in bad:
                _sd_say("  " + l)
            raise Fail(500, words[2] % (bad[0], " (and %d more)" % (len(bad) - 1) if len(bad) > 1 else ""))
        _sd_say("  %d files, folders and links are the same" % count)

    def compare_bytes(self, a, b, at, n, base, total):
        done = 0
        while done < n:
            k = min(1 << 20, n - done)
            if os.pread(a, k, at + done) != os.pread(b, k, at + done):
                return at + done
            done += k
            _sd_prog(base + done, total)
        return None

    # -- the jobs
    def disk(self):
        d = find_disk(self.s["dev"])
        if not d or d["fp"] != self.s["fp"]:
            raise Fail(409, "The drive changed or was unplugged.")
        if d["protect"]:
            raise Fail(403, "%s can't be used here: %s." % (d["name"], d["protect"]))
        return d

    def grab(self, flags):
        """The drive, open, and still the one that was chosen. What's opened here stays that drive, whatever is plugged in later."""
        d = self.disk()
        try:
            fd = os.open(d["path"], flags | os.O_CLOEXEC)
        except OSError as e:
            raise Fail(409, "%s is in use or was unplugged (%s)." % (d["name"], os_msg(e)))
        self.fds.append(fd)
        self.disk()
        return d, fd

    def same(self, d):
        """Before the drive is opened by its name again: does the name still mean it?"""
        if disk_seq(d["name"]) != self.s.get("seq", ""):
            raise Fail(409, SWAPPED % d["name"])

    def backup(self):
        s = self.s
        disk, src = self.grab(os.O_RDONLY)
        d = self.folder(s["out"][:-1])
        name = s["out"][-1]
        comp = SD_COMP.get(s.get("compress") or "")
        final = name + (comp[1] if comp else "")
        for n in {name, final}:
            try:
                st = os.stat(n, dir_fd=d, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if n == final and not s.get("overwrite"):
                raise Fail(409, "%s is already there. Choose another name, or tick Replace." % n)
            if n == final and not stat.S_ISREG(st.st_mode):
                raise Fail(409, "%s is already there and isn't a file." % n)
        _sd_step("Reading the card's partitions")
        info = self.layout(disk["path"])
        p = self.last_part(info)
        node = next((x["path"] for x in disk["parts"] if x["partn"] == p["partn"]), None)
        ext = self.ext_head(node) if node and p["fs"] in ("ext2", "ext3", "ext4") else None
        whole = p["end"] + 1
        for x in info["parts"]:
            _sd_say("  partition %d: %s, start %d, end %d, %d sectors" % (x["partn"], x["fs"] or "no file system", x["start"] // 512, x["end"] // 512, x["size"] // 512))
        used, smart = None, False
        if ext:
            smart = ext["clean"] and self.fsck(node, False, "Checking the card's file system (only reading)")
            if smart:
                used = (ext["blocks"] - ext["free"]) * ext["bs"]
            else:
                self.warn("The card wasn't shut down cleanly, or its file system has errors, so all of it was copied (not just the used "
                          "part) and repaired in the image. The card itself wasn't changed.")
        else:
            self.warn("The card's last partition isn't ext4, so the image can't be made smaller than the card.")
        # room where it goes
        vfs = os.fstatvfs(d)
        free, fst = vfs.f_bavail * vfs.f_frsize, self.fstype(d)
        need = p["start"] + (used if smart else p["size"])
        if fst not in SD_SPARSE_FS:
            need = whole
            if fst in ("vfat", "msdos") and whole >= 4 << 30:
                raise Fail(400, "The drive you save to is FAT32, which can't hold files over 4 GB. Save to an ext4, NTFS or exFAT drive.")
        if (smart or fst not in SD_SPARSE_FS) and need + (64 << 20) > free:
            raise Fail(507, "There isn't enough room to save it: it needs about %s and %s is free.%s" % (
                _hsize(need + (64 << 20)), _hsize(free), "" if fst in SD_SPARSE_FS else " (On this kind of drive, %s, the image is as big as the card "
                "until it's shrunk. An ext4 or NTFS drive needs only the used space.)" % (fst or "unknown")))
        fd = self.new_part(d, name)
        full = whole + (MIB if info["table"] == "gpt" else 0)
        os.ftruncate(fd, full)
        _sd_step("Copying the boot files")
        self.copy(src, fd, 0, p["start"])
        if smart:
            _sd_step("Copying the system (the used space)")

            def watch(out):
                m = re.findall(rb"(\d+) / (\d+) blocks", out[-2000:])
                if m:
                    _sd_prog(int(m[-1][0]) * ext["bs"], int(m[-1][1]) * ext["bs"])
            _sd_run(["e2image", "-r", "-a", "-p", "-O", str(p["start"]), node, "/proc/%d/fd/%d" % (os.getpid(), fd)], watch=watch)
            os.ftruncate(fd, full)                    # (e2image cuts the file off after the last block it wrote)
        else:
            _sd_step("Copying the system (all of it)")
            self.copy(src, fd, p["start"], p["size"])
        os.fsync(fd)
        if info["table"] == "gpt":
            gpt_fit(fd, os.fstat(fd).st_size)         # (its second copy wasn't copied from the end of the card)
        extra, need_fs, end = s["extra"] * MIB, None, whole
        if ext:
            end, need_fs, _ch = self.shrink_fs(fd, info, p, extra, bool(s.get("autoexpand")))
        elif s.get("autoexpand"):
            self.warn("Growing on the first start wasn't added: it needs an ext4 system.")
        self.cut(fd, info, end)
        self.report(fd, need_fs, extra)
        if s.get("compare", True):
            _sd_step("Comparing the backup with the card")
            for x in (fd, src):                       # read both again, not what's still in memory from the copying
                if x == fd:
                    os.fsync(x)
                os.posix_fadvise(x, 0, 0, os.POSIX_FADV_DONTNEED)
            try:
                fcntl.ioctl(src, 0x1261)              # BLKFLSBUF
            except OSError:
                pass
            others = [x for x in info["parts"] if x["partn"] != p["partn"] and x["end"] < p["start"]]
            tot = sum(x["size"] for x in others)
            base = 0
            for x in others:
                if self.compare_bytes(src, fd, x["start"], x["size"], base, tot) is not None:
                    raise Fail(500, "The backup doesn't match the card (partition %d is different). The backup wasn't kept." % x["partn"])
                base += x["size"]
            if ext and smart:
                a = self.mount(node, "ro,noload")
                img = self.loop(fd, p["start"], end - p["start"], ro=True)
                b = self.mount(img, "ro,noload")
                self.compare_trees(a, b, used)
                self.umount(b)
                self.umount(a)
                self.unloop(img)
            elif ext:
                self.warn("The files weren't compared one by one, because the image was repaired and the card wasn't.")
            else:
                if self.compare_bytes(src, fd, p["start"], p["size"], 0, p["size"]) is not None:
                    raise Fail(500, "The backup doesn't match the card. The backup wasn't kept.")
        digest = None
        if comp:
            _sd_step("Compressing (%s)" % comp[0])
            self.compress(d, name, final, fd, comp[0])
            fd = self.fds[-1]
        if s.get("compare", True):
            digest = self.hash(fd, "Working out the checksum")
        self.own(fd)
        os.fsync(fd)
        os.rename(self.part[1], final, src_dir_fd=d, dst_dir_fd=d)
        self.part = None
        self.write_sidecar(d, final, digest)
        os.fsync(d)
        size = os.fstat(fd).st_size
        _sd_say("#S %d" % size)
        _sd_say("Saved %s (%s)" % (final, _hsize(size)))

    def fstype(self, dirfd):
        best = folder_fstype(dirfd)
        if not best:
            code, out = _sd_run(["stat", "-f", "-c", "%T", "/proc/%d/fd/%d" % (os.getpid(), dirfd)], ok=None, quiet=True)
            best = {"ext2/ext3": "ext4"}.get(out.strip(), out.strip())
        return best

    def compress(self, d, name, final, src, prog):
        old = self.part
        out = os.open(final + ".partial", os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=d)
        self.fds.append(out)
        argv = {"gzip": ["gzip", "-6", "-n"], "xz": ["xz", "-6", "-T0", "--memlimit-compress=50%"], "zstd": ["zstd", "-q", "-T0", "-6"]}[prog] + ["-c"]
        if prog == "gzip" and tool("pigz"):
            argv[0] = "pigz"
        total = os.fstat(src).st_size
        os.lseek(src, 0, os.SEEK_SET)
        try:
            _sd_run(argv, stdin=src, stdout=out, watch=lambda _o: _sd_prog(os.lseek(src, 0, os.SEEK_CUR), total))
            _sd_step("Checking the compressed file")
            os.lseek(out, 0, os.SEEK_SET)
            csize = os.fstat(out).st_size
            with open(os.devnull, "wb") as null:
                _sd_run([prog, "-t"] if prog != "zstd" else ["zstd", "-q", "-t"], stdin=out, stdout=null.fileno(),
                        watch=lambda _o: _sd_prog(os.lseek(out, 0, os.SEEK_CUR), csize))
        except BaseException:
            os.unlink(final + ".partial", dir_fd=d)
            raise
        os.unlink(old[1], dir_fd=d)
        self.part = (d, final + ".partial")

    def reader(self, fd, name):
        """-> (file object to read the raw image from, the process unpacking it or None)."""
        os.lseek(fd, 0, os.SEEK_SET)
        ext = next((v for v in SD_COMP.values() if name.lower().endswith(v[1])), None)
        if not ext:
            return os.fdopen(os.dup(fd), "rb", buffering=0), None
        if not tool(ext[0]):
            raise Fail(501, "%s isn't installed on the Pi, so this image can't be unpacked. Re-run setup to add it." % ext[0])
        p = subprocess.Popen([tool(ext[0]), "-dc"], stdin=fd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env={"PATH": TOOL_PATH, "LANG": "C"}, preexec_fn=_die_with_parent)
        return p.stdout, p

    def read_n(self, f, n):
        out = b""
        while len(out) < n:
            b = f.read(n - len(out))
            if not b:
                break
            out += b
        return out

    def head_info(self, fd, name):
        """The partition table inside an image (packed or not), read without unpacking all of it."""
        f, p = self.reader(fd, name)
        try:
            head = self.read_n(f, 4 << 20)
        finally:
            f.close()
            if p:
                p.kill()
                p.wait()
                p.stderr.close()
        ends = []
        if head[512:520] == b"EFI PART":
            elba = struct.unpack_from("<Q", head, 512 + 72)[0]
            num, esz = struct.unpack_from("<II", head, 512 + 80)
            for i in range(min(num, 1024)):
                e = head[elba * 512 + i * esz:elba * 512 + (i + 1) * esz]
                if len(e) >= 48 and e[:16] != b"\0" * 16:
                    ends.append(struct.unpack_from("<Q", e, 40)[0] + 1)
            if ends:
                ends = [max(ends) + 34]
        elif head[510:512] == b"\x55\xaa":
            for i in range(4):
                t, st, sz = head[446 + i * 16 + 4], *struct.unpack_from("<II", head, 446 + i * 16 + 8)
                if t and sz:
                    ends.append(st + sz)
        if not ends:
            raise Fail(400, "%s doesn't look like a disk image: there's no partition table in it. Nothing was changed." % name)
        return max(ends) * 512

    def restore(self):
        s = self.s
        disk, dst = self.grab(os.O_RDWR | os.O_EXCL)      # held from the start: checking the image first can take minutes
        d, fd = self.open_img(s["img"])
        name = s["img"][-1]
        _sd_step("Reading the image")
        if disk["logsec"] != 512:
            raise Fail(400, "%s has 4 KB sectors, and card images are made for 512-byte ones, so it wouldn't start." % disk["name"])
        need = self.head_info(fd, name)
        plain = name.lower().endswith(".img")
        fsize = os.fstat(fd).st_size
        if plain and fsize < need - 34 * 512:
            raise Fail(400, "The image is cut short: its partitions need %s and the file is only %s. Nothing was changed." % (_hsize(need), _hsize(fsize)))
        if need > disk["size"]:
            raise Fail(400, "The card is too small: the image needs %s and %s holds %s. Nothing was changed." % (_hsize(need), disk["name"], _hsize(disk["size"])))
        want = self.sidecar(d, name) if s.get("verify", True) else None
        if want and self.hash(fd, "Checking the image against its checksum") != want:
            raise Fail(400, "The image doesn't match its checksum file (%s.sha256), so it's damaged. Nothing was changed." % name)
        _sd_step("Writing the image to the card")
        self.wrote = disk
        f, p = self.reader(fd, name)
        h, pos, synced = hashlib.sha256(), 0, 0
        try:
            while True:
                b = self.read_n(f, 4 << 20)
                if not b:
                    break
                if pos + len(b) > disk["size"]:
                    if any(b[max(0, disk["size"] - pos):]):
                        raise Fail(400, "The image is bigger than the card. The card is incomplete now: write a smaller image to it.")
                    b = b[:max(0, disk["size"] - pos)]
                    if not b:
                        break
                h.update(b)
                o = 0
                try:
                    while o < len(b):
                        o += os.pwrite(dst, b[o:], pos + o)
                    pos += len(b)
                    if pos - synced >= 64 << 20:      # write it through as it goes, so the progress is real
                        os.fdatasync(dst)
                        synced = pos
                except OSError as e:                  # (a drive that was pulled out can answer "no space left")
                    raise self.dead(e, pos)
                at = os.lseek(fd, 0, os.SEEK_CUR) if p else pos
                _sd_prog(min(at, fsize - 1), fsize)
            if p:
                err = p.stderr.read().decode("utf-8", "replace").strip()
                if p.wait():
                    raise Fail(500, "The image is damaged: unpacking it failed (%s). The card is incomplete now." % (err.splitlines() or ["error"])[-1][:200])
        finally:
            f.close()
            if p:
                p.kill()
                p.wait()
                p.stderr.close()
        _sd_step("Finishing the writing")
        try:
            os.fsync(dst)
        except OSError as e:
            raise self.dead(e, pos)
        if s.get("verify", True):
            _sd_step("Checking the card against the image")
            try:
                fcntl.ioctl(dst, 0x1261)              # BLKFLSBUF: read it back from the card, not from memory
            except OSError:
                pass
            os.posix_fadvise(dst, 0, 0, os.POSIX_FADV_DONTNEED)
            h2, at = hashlib.sha256(), 0
            while at < pos:
                try:
                    b = os.pread(dst, min(4 << 20, pos - at), at)
                except OSError as e:
                    raise self.dead(e, at)
                if not b:
                    break
                h2.update(b)
                at += len(b)
                _sd_prog(at, pos)
            if h2.digest() != h.digest():
                raise Fail(500, "The card doesn't hold what was written to it. It's probably failing (or a fake with less space than it says): don't use it.")
            _sd_say("  the card matches the image")
        gpt = gpt_fit(dst, disk["size"])
        os.close(dst)
        self.fds.remove(dst)
        self.same(disk)
        self.tell_kernel(disk)
        self.wrote = None
        if s.get("expand", True):
            self.grow(disk, gpt)
        _sd_run(["sync"], ok=None, quiet=True)
        _sd_say("Restored %s to %s" % (name, disk["name"]))

    def dead(self, e, at):
        why = "" if e.errno == errno.ENOSPC else " (%s)" % os_msg(e)       # (what Linux says for a drive that's gone)
        return Fail(500, "The card stopped answering at about %s%s. It was unplugged, or the card, its reader or the cable is failing. "
                         "The card is incomplete now: restore the image to it again before you use it." % (_hsize(at), why))

    def tell_kernel(self, disk):
        _sd_run(["blockdev", "--rereadpt", disk["path"]], ok=None, quiet=True)
        if tool("partprobe"):
            _sd_run(["partprobe", disk["path"]], ok=None, quiet=True)
        if tool("udevadm"):
            _sd_run(["udevadm", "settle", "-t", "10"], ok=None, quiet=True)

    def grow(self, disk, gpt):
        info = self.layout(disk["path"])
        p = self.last_part(info)
        if p["fs"] not in ("ext2", "ext3", "ext4"):
            return self.warn("The image's last partition isn't ext4, so it wasn't grown to fill the card.")
        _sd_step("Growing the system to fill the card")
        end = disk["size"] - (MIB if gpt else 0)
        if info["table"] == "msdos":
            end = min(end, 0xffffffff * 512)          # MBR: 2 TB at most
        end = end // MIB * MIB
        node = part_path(disk["name"], p["partn"])
        t = time.time() + 10
        while not os.path.exists(node) and time.time() < t:
            time.sleep(0.3)
        if end <= p["end"] + 1:
            return _sd_say("  it already fills the card")
        self.same(disk)
        _sure(disk, p["partn"], p["start"], p["size"], 500)       # (never the old layout's partition of that number)
        if not self.fsck(node, True):
            raise Fail(500, "The image was written, but its file system has errors, so it wasn't grown.")
        parted_resize(disk["path"], p["partn"], end - 1, info, True)
        self.tell_kernel(disk)
        self.same(disk)
        _sure(disk, p["partn"], p["start"], end - p["start"], 500)
        _sd_run(["resize2fs", node])
        self.fsck(node, True)

    def shrink(self):
        s = self.s
        _d, fd = self.open_img(s["img"], True)
        info, p, ext = self.img_ext(fd)
        before = os.fstat(fd).st_size
        if s.get("autoexpand") and not ext:
            raise Fail(400, "The image's last partition isn't ext4.")
        self.space_note(_d)
        self.write_sidecar(_d, s["img"][-1], None)    # an old checksum doesn't fit any more, also if this is stopped part-way
        end, need, _ch = self.shrink_fs(fd, info, p, s["extra"] * MIB, bool(s.get("autoexpand")), s.get("to"))
        after = self.cut(fd, info, end)
        self.report(fd, None if s.get("to") else need, None if s.get("to") else s["extra"] * MIB)
        _sd_say("#S %d" % after)
        _sd_say("%s: %s, was %s" % (s["img"][-1], _hsize(after), _hsize(before)))

    # -- changing the partitions: always in a new image, made from the original, which is only read
    def new_ext(self, src, fd, p, x, auto):
        """An ext partition: its used blocks to the new place, then resized there. -> its final size"""
        n = p["n"]
        a = self.loop(src, p["start"], p["size"], ro=True)
        head = self.ext_head(a)
        ok = bool(head and head["clean"]) and self.fsck(a, False, "Checking partition %d (only reading)" % n)
        _sd_step("Copying partition %d%s" % (n, " (the used space)" if ok else " (all of it)"))
        os.ftruncate(fd, x["start"] + p["size"])
        if ok:
            def watch(out):
                m = re.findall(rb"(\d+) / (\d+) blocks", out[-2000:])
                if m:
                    _sd_prog(int(m[-1][0]) * head["bs"], int(m[-1][1]) * head["bs"])
            _sd_run(["e2image", "-r", "-a", "-p", "-O", str(x["start"]), a, "/proc/%d/fd/%d" % (os.getpid(), fd)], watch=watch)
            os.ftruncate(fd, x["start"] + p["size"])  # (e2image cuts the file off after the last block it wrote)
        else:
            self.dirty.append(n)
            self.shift(src, fd, p["start"], x["start"], p["size"])
        self.unloop(a)
        size = x["size"]
        if ok and size == p["size"] and not auto:
            return size
        dev = self.loop(fd, x["start"], p["size"])
        if not self.fsck(dev, True, "Checking the copy of partition %d" % n):
            raise Fail(500, "The file system in partition %d has errors that e2fsck couldn't repair." % n)
        if auto:
            self.add_expand(dev, True)
        if size < p["size"]:
            _c, out = _sd_run(["resize2fs", "-P", dev])
            m = re.search(r"minimum size of the filesystem:\s*(\d+)", out, re.I)
            if not m:
                raise Fail(500, "resize2fs didn't say how small the file system can be.")
            need = -(-int(m.group(1)) * self.ext_head(dev)["bs"] // MIB) * MIB
            if need > size + 64 * MIB:
                raise Fail(400, "The files on partition %d need at least %s. Choose a bigger size." % (n, _hsize(need)))
            if need > size:                           # (a repair, or the first-start growing, took a little)
                self.warn("Partition %d is %s instead of %s, because its files need that much." % (n, _hsize(need), _hsize(size)))
                size = min(need, p["size"])

        def watch2(out):
            t = out.rsplit(b"Begin pass", 1)[-1]
            c, d = t.count(b"X"), t.rsplit(b"\n", 1)[-1].count(b"-")
            if c:
                _sd_prog(min(c, 40), max(c + d, 40))
        if size != p["size"]:
            _sd_step("%s partition %d to %s" % ("Shrinking" if size < p["size"] else "Growing", n, _hsize(size)))
            if size > p["size"]:
                self.unloop(dev)
                os.ftruncate(fd, x["start"] + size)
                dev = self.loop(fd, x["start"], size)
            _sd_run(["resize2fs", "-p", dev, "%dK" % (size // 1024)], watch=watch2)
        if not self.fsck(dev, True, "Checking partition %d again" % n):
            raise Fail(500, "The file system in partition %d has errors after the change." % n)
        self.unloop(dev)
        return size

    def new_fat(self, src, fd, p, x):
        """A FAT32 partition made bigger: the same file system with a longer table, so every file keeps its place in it, and
        its ID, label and cluster size stay (what a Pi starts from doesn't change)."""
        f = fat32_info(src, p["start"], p["size"])
        if not f:
            raise Fail(500, "Partition %d isn't the FAT32 it was." % p["n"])
        _sd_step("Making partition %d bigger (%s)" % (p["n"], _hsize(x["size"])))
        total, fsz = min(x["size"] // 512, 0xffffffff), f["fsz"]
        while True:
            clusters = (total - f["rsv"] - f["nf"] * fsz) // f["spc"]
            need = -(-(clusters + 2) // 128)
            if need <= fsz:
                break
            fsz = need
        if clusters > 0x0ffffff4:
            raise Fail(400, "Partition %d can't be made that big: its FAT32 has too small clusters for it. Choose a smaller size." % p["n"])
        os.ftruncate(fd, x["start"] + x["size"])
        a, b, keep = p["start"], x["start"], (f["clusters"] + 2) * 4
        self.shift(src, fd, a, b, f["rsv"] * 512)
        for i in range(f["nf"]):
            self.shift(src, fd, a + (f["rsv"] + i * f["fsz"]) * 512, b + (f["rsv"] + i * fsz) * 512, keep)
        data = f["rsv"] + f["nf"] * fsz
        self.shift(src, fd, a + f["data"] * 512, b + data * 512, f["clusters"] * f["spc"] * 512)
        for at in [0] + ([f["back"]] if 0 < f["back"] < f["rsv"] else []):       # the first sector and its spare copy
            s = bytearray(os.pread(fd, 512, b + at * 512))
            if s[510:] != b"\x55\xaa" or s[11:32] != f["boot"][11:32]:
                continue
            struct.pack_into("<I", s, 32, total)
            struct.pack_into("<I", s, 36, fsz)
            if struct.unpack_from("<I", s, 28)[0] == a // 512:
                struct.pack_into("<I", s, 28, b // 512)
            os.pwrite(fd, bytes(s), b + at * 512)
            i = bytearray(os.pread(fd, 512, b + (at + f["info"]) * 512))
            if i[:4] == b"RRaA" and i[484:488] == b"rrAa" and at + f["info"] < f["rsv"]:
                n = struct.unpack_from("<I", i, 488)[0]
                if n <= f["clusters"]:
                    struct.pack_into("<I", i, 488, n + clusters - f["clusters"])
                    os.pwrite(fd, bytes(i), b + (at + f["info"]) * 512)
        self.fats[p["n"]] = (f, fsz)

    def shift(self, src, dst, a, b, n):
        """n bytes from src at a to dst at b, skipping empty stretches"""
        done, zero = 0, bytes(1 << 20)
        while done < n:
            c = os.pread(src, min(1 << 20, n - done), a + done)
            if not c:
                raise Fail(500, "The image couldn't be read at %s." % _hsize(a + done))
            if c != zero[:len(c)]:
                o = 0
                while o < len(c):
                    o += os.pwrite(dst, c[o:], b + done + o)
            done += len(c)
            _sd_prog(done, n)

    def same_bytes(self, x, a, y, b, n):
        done = 0
        while done < n:
            k = min(1 << 20, n - done)
            c = os.pread(x, k, a + done)
            if len(c) != k or c != os.pread(y, k, b + done):
                return False
            done += k
            _sd_prog(done, n)
        return True

    def edit(self):
        """Another size for some partitions of an image, the first-start growing, or both, in a new file."""
        s = self.s
        d, src = self.open_img(s["img"])
        name, st = s["img"][-1], os.fstat(src)
        _sd_step("Checking it's still the image you were shown")
        t = img_layout(src)
        if t["fp"] != s["fp"]:
            raise Fail(409, "The image changed since the page showed it, so nothing was done. Look at it again.")
        if t["why"]:
            raise Fail(400, "Its partitions can't be moved to a new image, because %s." % t["why"])
        by, want = {p["n"]: p for p in t["parts"]}, {int(k): int(v) for k, v in s["sizes"].items()}
        img_check(t, want)
        last = t["parts"][-1]
        auto = bool(s.get("autoexpand"))
        if auto and not str(last["fs"]).startswith("ext"):
            raise Fail(400, "The image's last partition isn't ext4, so it can't grow by itself on the first start.")
        plan, end = img_plan(t, want)
        out = self.folder(s["out"][:-1])
        final, replace = s["out"][-1], bool(s.get("replace"))
        if not replace:
            self.free_name(out, final)
        vfs, fst = os.fstatvfs(out), self.fstype(out)
        need, room = img_need(t, plan, end, fst in SD_SPARSE_FS), vfs.f_bavail * vfs.f_frsize
        if fst in ("vfat", "msdos") and need - (64 << 20) >= 4 << 30:
            raise Fail(400, "The drive you save to is FAT32, which can't hold files over 4 GB. Save to an ext4, NTFS or exFAT drive.")
        if need > room:
            raise Fail(507, "There isn't enough room for the new image: it needs about %s and %s is free. Nothing was changed." % (_hsize(need), _hsize(room)))
        fd = self.new_part(out, final)
        self.dirty, self.fats = [], {}
        first = t["parts"][0]["start"]
        _sd_step("Copying the start of the image")
        os.ftruncate(fd, first)
        self.shift(src, fd, 0, 0, first)
        prev = None
        for i, p in enumerate(t["parts"]):
            plan, _end = img_plan(t, want)            # (again: one that had to be a little bigger moves the next ones)
            x = plan[i]
            if prev:                                  # the small space before it, which some boards start from
                q, y = prev
                gap = min(p["start"] - q["start"] - q["size"], x["start"] - y["start"] - y["size"])
                if 0 < gap <= IMG_GAP:
                    os.ftruncate(fd, x["start"])
                    self.shift(src, fd, q["start"] + q["size"], y["start"] + y["size"], gap)
            if str(p["fs"]).startswith("ext") and p["can"]:
                got = self.new_ext(src, fd, p, x, auto and p is last)
                if got != x["size"]:
                    want[p["n"]] = x["size"] = got
            elif x["size"] != p["size"]:
                self.new_fat(src, fd, p, x)
            else:
                _sd_step("Copying partition %d" % p["n"])
                os.ftruncate(fd, x["start"] + x["size"])
                self.shift(src, fd, p["start"], x["start"], p["size"])
            os.ftruncate(fd, x["start"] + x["size"])  # nothing of a bigger copy stays behind it
            prev = (p, x)
        plan, end = img_plan(t, want)
        _sd_step("Writing the partition table")
        os.ftruncate(fd, end)
        put_table(src, fd, t, plan, end)
        os.fsync(fd)
        self.check_new(src, fd, t, plan, auto)
        self.report(fd)
        side = self.sidecar(d, name) is not None
        digest = self.hash(fd, "Working out the checksum") if side else None
        now = os.fstat(src)
        if (now.st_size, now.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            raise Fail(409, "The image was changed by something else while it was being copied, so the new one wasn't kept.")
        self.own(fd)
        try:
            os.fchmod(fd, stat.S_IMODE(st.st_mode) & 0o777)
        except OSError:
            pass                                      # (FAT and exFAT have no permissions)
        os.fsync(fd)
        for x in (signal.SIGTERM, signal.SIGINT):     # from here it's a moment, and it's one step: Stop comes too late
            signal.signal(x, signal.SIG_IGN)
        if replace:
            try:
                at = os.stat(name, dir_fd=out, follow_symlinks=False)
            except FileNotFoundError:
                at = None
            if not at or (at.st_dev, at.st_ino) != (st.st_dev, st.st_ino):
                raise Fail(409, "Another file is called %s now, so it wasn't replaced. The new image wasn't kept." % name)
        else:
            self.free_name(out, final)
        self.write_sidecar(out, final, None)          # (one that's left of an older image would no longer fit)
        os.rename(self.part[1], final, src_dir_fd=out, dst_dir_fd=out)
        self.part = None
        self.write_sidecar(out, final, digest)
        os.fsync(out)
        _sd_say("#S %d" % end)
        _sd_say("Saved %s (%s)" % (final, _hsize(end)))

    def free_name(self, d, name):
        try:
            os.stat(name, dir_fd=d, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise Fail(409, "%s is already there. Choose another name." % name)

    def check_new(self, src, fd, t, plan, auto):
        """Is everything of the original in the new image, and is it where its table says?"""
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)               # read it back, not what's still in memory
        got = img_layout(fd, False)
        if [(p["n"], p["start"], p["size"], p["type"], p["id"], p["name"], p["fs"], p["uuid"], p["label"]) for p in got["parts"]] != \
                [(p["n"], x["start"], x["size"], p["type"], p["id"], p["name"], p["fs"], p["uuid"], p["label"]) for p, x in zip(t["parts"], plan)] \
                or got["id"] != t["id"]:
            raise Fail(500, "The new image's partitions aren't what they should be. It wasn't kept.")
        bad = "The new image doesn't match the original (partition %d is different). It wasn't kept."
        for p, x in zip(t["parts"], plan):
            n = p["n"]
            if str(p["fs"]).startswith("ext") and p["can"]:
                b = self.loop(fd, x["start"], x["size"], ro=True)
                if not self.fsck(b, False, "Checking partition %d of the new image" % n):
                    raise Fail(500, "Partition %d of the new image has file system errors. It wasn't kept." % n)
                if n in self.dirty:
                    self.warn("Partition %d wasn't shut down cleanly, so it was copied whole and repaired in the new image. Its files weren't compared one by one." % n)
                else:
                    _sd_step("Comparing every file on partition %d with the original" % n)
                    a = self.loop(src, p["start"], p["size"], ro=True)
                    ma, mb = self.mount(a, "ro,noload"), self.mount(b, "ro,noload")
                    self.compare_trees(ma, mb, p["used"], ("the original", "the new image", "The new image doesn't match the original: %s%s. It wasn't kept."),
                                       auto and p is t["parts"][-1])
                    self.umount(mb)
                    self.umount(ma)
                    self.unloop(a)
                self.unloop(b)
                continue
            _sd_step("Comparing partition %d with the original" % n)
            if n not in self.fats:
                if not self.same_bytes(src, p["start"], fd, x["start"], p["size"]):
                    raise Fail(500, bad % n)
                continue
            f, fsz = self.fats[n]                     # the table and the files, each at their new place
            for i in range(f["nf"]):
                if not self.same_bytes(src, p["start"] + (f["rsv"] + i * f["fsz"]) * 512, fd, x["start"] + (f["rsv"] + i * fsz) * 512, (f["clusters"] + 2) * 4):
                    raise Fail(500, bad % n)
            if not self.same_bytes(src, p["start"] + f["data"] * 512, fd, x["start"] + (f["rsv"] + f["nf"] * fsz) * 512, f["clusters"] * f["spc"] * 512):
                raise Fail(500, bad % n)
            if tool("fsck.fat"):
                b = self.loop(fd, x["start"], x["size"], ro=True)
                a = self.loop(src, p["start"], p["size"], ro=True)
                was, _o = _sd_run(["fsck.fat", "-n", a], ok=None, quiet=True)
                now, _o = _sd_run(["fsck.fat", "-n", b], ok=None)
                self.unloop(a)
                self.unloop(b)
                if now and not was:
                    raise Fail(500, "Partition %d of the new image has file system errors. It wasn't kept." % n)

    def space_note(self, d):
        v = os.fstatvfs(d)
        if v.f_bavail * v.f_frsize < 64 << 20:
            raise Fail(507, "The drive the image is on is full. Free at least 64 MB first (moving blocks can need a little room).")

    def img_ext(self, fd):
        _sd_step("Reading the image's partitions")
        if self.s.get("fp") and img_layout(fd, False)["fp"] != self.s["fp"]:
            raise Fail(409, "The image changed since the page showed it, so nothing was done. Look at it again.")
        dev = self.loop(fd, ro=True)
        info = self.layout(dev)
        self.unloop(dev)
        p = self.last_part(info)
        if p["fs"] not in ("ext2", "ext3", "ext4"):
            raise Fail(400, "The image's last partition isn't ext4 (it's %s), so this can't be done with it. Nothing was changed." % (p["fs"] or "without a file system"))
        if os.fstat(fd).st_size < p["end"] + 1:
            raise Fail(400, "The image is cut short: its last partition ends after the end of the file. Nothing was changed.")
        for x in info["parts"]:
            _sd_say("  partition %d: %s, start %d, end %d, %d sectors" % (x["partn"], x["fs"] or "no file system", x["start"] // 512, x["end"] // 512, x["size"] // 512))
        return info, p, True

    def expand(self):
        """Only add the first-start growing to an image: nothing is resized and no partition changes."""
        s = self.s
        _d, fd = self.open_img(s["img"], True)
        _info, p, _e = self.img_ext(fd)
        dev = self.loop(fd, p["start"], p["size"])
        h = self.ext_head(dev)
        if not h:
            raise Fail(400, "The image's last partition has no ext4 file system. Nothing was changed.")
        if h["free"] < min(h["blocks"] // 50, 4096) + 16:     # (ext4 keeps 2%, at most 4096 blocks, for itself)
            raise Fail(400, "The image's system is completely full, so there's no room for the small service this adds. Nothing was changed.")
        _sd_nostop(1)
        self.add_expand(dev, True)
        self.unloop(dev)
        os.fsync(fd)
        self.write_sidecar(_d, s["img"][-1], None)
        _sd_nostop(0)
        _sd_say("%s now grows to fill the card on its first start" % s["img"][-1])

    def verify(self):
        s = self.s
        d, fd = self.open_img(s["img"])
        name = s["img"][-1]
        checked = []
        want = self.sidecar(d, name)
        if want:
            if self.hash(fd, "Checking the image against its checksum") != want:
                raise Fail(400, "The image doesn't match its checksum file (%s.sha256): it's damaged, or it was changed since." % name)
            checked.append("checksum")
        need = self.head_info(fd, name)
        plain = name.lower().endswith(".img")
        if plain:
            if os.fstat(fd).st_size < need - 34 * 512:
                raise Fail(400, "The image is cut short: its partitions need %s and the file is only %s." % (_hsize(need), _hsize(os.fstat(fd).st_size)))
            self.check_parts(fd)
            checked.append("file systems")
        if s.get("dev"):
            disk, src = self.grab(os.O_RDONLY)
            _sd_step("Comparing the image with the card")
        else:
            src = None
            if not plain:
                _sd_step("Unpacking the image to check it (nothing is saved)")
        if src is not None or not plain:
            f, p = self.reader(fd, name)
            fsize, pos = os.fstat(fd).st_size, 0
            try:
                while True:
                    b = self.read_n(f, 4 << 20)
                    if not b:
                        break
                    if src is not None and os.pread(src, len(b), pos) != b:
                        raise Fail(400, "The card is different from the image (%s). A card that was started, or grown to fill the card, never matches."
                                   % ("from about %s in" % _hsize(pos) if pos else "right at its start"))
                    pos += len(b)
                    _sd_prog(min(os.lseek(fd, 0, os.SEEK_CUR) if p else pos, fsize), fsize)
                if p:
                    err = p.stderr.read().decode("utf-8", "replace").strip()
                    if p.wait():
                        raise Fail(400, "The image is damaged: unpacking it failed (%s)." % (err.splitlines() or ["error"])[-1][:200])
            finally:
                f.close()
                if p:
                    p.kill()
                    p.wait()
                    p.stderr.close()
            checked.append("card" if src is not None else "compression")
        _sd_say("The image is fine (%s checked)" % ", ".join(checked))

    def check_parts(self, fd):
        dev = self.loop(fd, ro=True)
        info = self.layout(dev)
        self.unloop(dev)
        boot = None
        for p in info["parts"]:
            _sd_say("  partition %d: %s, start %d, end %d, %d sectors" % (p["partn"], p["fs"] or "no file system", p["start"] // 512, p["end"] // 512, p["size"] // 512))
            if p["fs"] in ("ext2", "ext3", "ext4"):
                part = self.loop(fd, p["start"], p["size"], ro=True)
                h = self.ext_head(part)
                if not self.fsck(part, False, "Checking partition %d (%s)" % (p["partn"], p["fs"])):
                    if h and not h["clean"]:
                        self.warn("Partition %d wasn't shut down cleanly. It's repaired by itself on the first start." % p["partn"])
                    else:
                        raise Fail(400, "Partition %d has file system errors." % p["partn"])
                self.unloop(part)
            elif p["fs"] in ("fat16", "fat32") and boot is None:
                boot = p
                if tool("fsck.fat"):
                    _sd_step("Checking partition %d (boot files)" % p["partn"])
                    part = self.loop(fd, p["start"], p["size"], ro=True)
                    code, out = _sd_run(["fsck.fat", "-n", part], ok=None)
                    self.unloop(part)
                    if code and not re.search(r"dirty bit", out, re.I):
                        raise Fail(400, "Partition %d (the boot files) has file system errors." % p["partn"])
        if boot:
            self.check_boot(fd, info, boot)

    def check_boot(self, fd, info, boot):
        """cmdline.txt says which partition to start from: it has to be one that's in this image."""
        part = self.loop(fd, boot["start"], boot["size"], ro=True)
        try:
            m = self.mount(part, "ro", "vfat")
        except Fail:
            self.unloop(part)
            return
        try:
            line = _read(os.path.join(m, "cmdline.txt"))
        finally:
            self.umount(m)
            self.unloop(part)
        r = re.search(r"\broot=PARTUUID=([0-9a-fA-F-]+)", line)
        if not r:
            return
        dev = self.loop(fd, ro=True)
        try:
            code, out = _sd_run(["blkid", "-p", "-s", "PTUUID", "-o", "value", dev], ok=None, quiet=True)
        finally:
            self.unloop(dev)
        pt = out.strip().lower()
        want = r.group(1).lower()
        if info["table"] == "msdos" and re.match(r"^[0-9a-f]{8}$", pt):
            if want not in ["%s-%02x" % (pt, p["partn"]) for p in info["parts"]]:
                raise Fail(400, "The boot settings (cmdline.txt) point to a partition that isn't in this image (PARTUUID %s), so it wouldn't start." % want)
            _sd_say("  the boot settings point to a partition in the image")


def sdimg_job_main(spec):
    """The process of one job (--sdimg-job): prints progress, exits 0 (done), 1 (failed) or 143 (stopped)."""
    def stop(*_a):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise SdStop()
    j, code = None, 1
    try:
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        with _sd_hold():
            j = SdJob(spec)
        getattr(j, {"backup": "backup", "restore": "restore", "shrink": "shrink", "expand": "expand", "edit": "edit", "verify": "verify"}[spec["op"]])()
        code = 0
    except SdStop:
        code = 143
    except Fail as e:
        _sd_say("ERROR: " + e.msg)
    except OSError as e:
        _sd_say("ERROR: " + ("The drive it's saved to is full." if e.errno == errno.ENOSPC else "The drive stopped answering (%s). Check its cable and try again."
                             % os_msg(e) if e.errno == errno.EIO else "It failed: %s" % os_msg(e)))
    except Exception as e:  # noqa
        import traceback
        _sd_say(traceback.format_exc()[-1500:])
        _sd_say("ERROR: Something went wrong: %s" % (str(e) or e.__class__.__name__))
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if j:
            j.cleanup()
    return code


# ----------------------------------------------------------------------------- tools from their own GitHub repo (ISOImager)
def tool_version(path):
    """The VERSION="x.y.z" line of a copy of isoimager (read, never run)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8192).decode("utf-8", "replace")
    except OSError:
        return None
    m = re.search(r'^VERSION="(\d+\.\d+\.\d+)"', head, re.M)
    return m.group(1) if m else None


# ISOImager (isoimager, since 2.26.0): the owner's own bash tool for ISO files, installed from its repo to /usr/local/sbin.
ISOIMG_BIN = CFG.get("isoimager_bin") or "/usr/local/sbin/isoimager"
ISOIMG_MARK = os.path.join(os.path.dirname(CONFIG_FILE), "isoimager.sha256")  # SHA-256 of the copy Pi-Manager installed (root-only)
ISOIMG_REPO = str(CFG.get("isoimager_repo") or "amec0e/ISOImager")  # new versions of ISOImager: the main branch of this repo
ISOIMG_REPO_PATH = "linux/isoimager"
_iso_latest = {"key": "isoimager", "t": 0, "v": None, "url": None, "err": None}

# The tools Pi-Manager installs from their own GitHub repos: what the page calls them, where they go and come from.
GH_TOOLS = {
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
        out.update(latest=lv, url=url, latestErr=err, checked=t["cache"].get("ok"), remote=bool(lv and (not inst or _vtuple(lv) > _vtuple(inst))))
    return out


def gh_missing(name, repo, cache):
    """The error when the newest version of a tool couldn't be found out just before installing it."""
    if cache.get("net"):
        return Fail(502, "%s wasn't installed. %s" % (name, cache.get("err") or "Couldn't reach GitHub. " + NET_CHECK), noAdmin=True)
    return Fail(502, "Couldn't find %s on GitHub (%s), so nothing was installed. %s" % (name, repo, cache.get("err") or NET_CHECK),
                noAdmin=True)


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


def isoimg_github_run(j):
    """Install ISOImager from the main branch of ISOIMG_REPO (tool_github_run)."""
    tool_github_run(j, "isoimager", j.get("isoVersion") or j["version"])


def sdimg_info():
    """Whether everything SD Imager uses is on the Pi (it's part of Pi-Manager; the tools are ordinary packages)."""
    return {"missing": sorted({pkg for t, pkg in SD_TOOLS if not tool(t)}), "comp": [k for k, v in SD_COMP.items() if tool(v[0])],
            "autoexpand": SD_EXP_NAME, "parted": bool(tool("parted"))}


def sdimg_line(j, line, buf, warns):
    """One line a job printed: progress (#P, #N, #R, #S), a step (== ...), WARNING:, ERROR:, or something for its log."""
    now = time.time()
    if line.startswith("#P "):
        done, total = (int(x) for x in line[3:].split())
        if done < j["done"] or not j.get("stepT"):
            j["stepT"], j["stepD"] = now, done
        j["done"], j["total"], j["pct"] = done, total, round(min(100.0, 100.0 * done / total), 1)
        dt = now - j["stepT"]
        j["speed"] = int((done - j["stepD"]) / dt) if dt > 2 and total > 64 << 20 else 0
        return
    if line.startswith("#N "):
        j["nostop"] = line[3:].strip() == "1"
        return
    if line.startswith("#S "):
        j["size"] = int(line[3:])
        return
    if line.startswith("#R "):
        try:
            j["result"] = json.loads(line[3:])
        except ValueError:
            pass
        return
    buf.append(line)
    del buf[:-200]
    j["log"] = "\n".join(buf[-120:])
    if line.startswith("== "):
        j.update(phase=line[3:].strip()[:120], steps=j.get("steps", 0) + 1, done=0, total=0, pct=None, speed=0, stepT=None)
    elif line.startswith("WARNING:"):
        warns.append(line[8:].strip())
    elif line.startswith("ERROR:"):
        j["error"] = line[6:].strip()[:600]


SD_WRITING = "== Writing the image to the card"


def sdimg_run(j):
    """Start a job's process and follow what it prints."""
    end = "error"
    try:
        argv = [sys.executable, "-I", os.path.abspath(__file__), "--sdimg-job", json.dumps(j.pop("spec"))]
        if tool("unshare"):                          # its mounts stay its own, and go away with it
            argv = [tool("unshare"), "--mount", "--propagation", "private"] + argv
        p = popen_root(argv, unit=j["unit"], session=True, extra_env={"PFM_CONFIG": CONFIG_FILE})
        j["pid"] = p.pid
        buf, warns = [], []
        for raw in iter(p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if line.strip():
                sdimg_line(j, line, buf, warns)
        p.wait()
        j["warnings"] = warns[-5:]
        if p.returncode == 0:
            end = "done"
            j["error"] = None
            log("admin: SD Imager", j["op"], "finished:", j["src"])
        elif j.get("gone"):
            j["error"] = _gone_msg(j)
        elif j["cancel"] or p.returncode in (143, -15):
            end = "cancelled"
            j["error"] = ("Stopped. The card is incomplete now: restore an image to it again before you use it." if j["op"] == "restore" and SD_WRITING in "\n".join(buf)
                          else "Stopped. The original image wasn't touched, and nothing was left behind." if j["op"] == "edit"
                          else "Stopped. The image can still be used, but it may already have been changed." if j["op"] in ("shrink", "expand")
                          else "Stopped. Nothing was left behind.")
        elif not j.get("error"):
            j["error"] = "It stopped before it was finished: %s" % (buf[-1].strip()[:300] if buf else "exit code %s" % p.returncode)
    except Fail as e:
        j["error"] = e.msg
    except (OSError, ValueError) as e:
        j["error"] = "Couldn't start: %s" % (os_msg(e) if isinstance(e, OSError) else e)
    finally:
        for k in ("dev", "dev2"):
            if j.get(k):
                _release(j[k])
        j["ended"] = time.time()
        j["state"] = end


def sdimg_stop(j):
    """Stop a running SD Imager or ISOImager job the way Ctrl-C would: it cleans up (mounts, loop devices, a half-made file)."""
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
        raise Fail(400, "Free space to leave should be a whole number of MB.")
    if not 0 <= mib <= SD_EXTRA_MAX:
        raise Fail(400, "Free space to leave should be between 0 and 1 TB.")
    return mib


# ----------------------------------------------------------------------------- ISOImager (isoimager, since 2.26.0)
#  isoimager is the owner's own bash tool for ISO files, from its own repo (ISOIMG_REPO).
#  The page runs four of its commands: write (an ISO to a USB stick; always with --yes, since the page asks first and
#  makes you type the drive name), verify (a checksum, a checksum file, a signature, a key, a stick), create (an ISO
#  from files and folders) and backup (a CD or DVD to an ISO). Its messages go to stderr ("== Step", "WARNING:",
#  "ERROR:"), and it only shows progress when that is a terminal, so it runs on a pseudo-terminal here. Exit codes:
#  0 good, 3 error or failed check, 130 / 143 / 129 stopped. It is stopped with SIGTERM to every process of its unit (or its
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
                j["phase"] = line[3:].strip()[:120]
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
        elif j.get("gone"):
            j["error"] = _gone_msg(j)
        elif j["cancel"] or p.returncode in (129, 130, 143):
            end = "cancelled"
            j["error"] = "Stopped. " + ("The stick is incomplete now: write it again before you use it." if j["op"] == "write" and re.search(
                r"(?m)^== (?:Writing |Partitioning )", "\n".join(buf)) else "ISOImager cleaned up after itself.")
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
NET_CT_RE = re.compile(r"^(docker|br-|veth|virbr|lxc|cni|flannel)")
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
                "container" if NET_CT_RE.match(name) else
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


UFW_APPS = "/etc/ufw/applications.d"
_ufw_apps = {"sig": None, "v": {}}


def _ufw_app_ports(name):
    """The ports of one of ufw's application profiles ("Lighttpd Full" -> ["80,443/tcp"]), or None when it isn't known."""
    try:
        files = sorted(e.path for e in os.scandir(UFW_APPS) if e.is_file() and not e.name.startswith("."))
        sig = tuple((f, os.stat(f).st_mtime_ns) for f in files)
    except OSError:
        files, sig = [], ()
    if _ufw_apps["sig"] != sig:
        v = {}
        for f in files:
            app = None
            for ln in _sys(f).splitlines():
                m = re.match(r"^\[(.+)\]\s*\Z", ln.strip())
                if m:
                    app = m.group(1).lower()
                m = re.match(r"^ports\s*=\s*(.+)\Z", ln.strip(), re.I)
                if m and app:
                    v[app] = [x.strip() for x in m.group(1).split("|") if x.strip()]
        _ufw_apps.update(sig=sig, v=v)
    known = {"openssh": ["22/tcp"], "www": ["80/tcp"], "www full": ["80,443/tcp"], "www secure": ["443/tcp"]}
    return _ufw_apps["v"].get(name.lower()) or known.get(name.lower())


def _ufw_bare(tok):
    """A rule's words without its comment (which can hold any word)."""
    return tok[:tok.index("comment")] if "comment" in tok[2:] else tok


def _ufw_rule_ports(tok):
    """ufw allow/limit rule tokens -> set of (from port, to port, proto or None), or None when it covers every port."""
    tok = _ufw_bare(tok)
    proto = tok[tok.index("proto") + 1] if "proto" in tok[:-1] else None
    spec, i = None, 2
    while i < len(tok) and tok[i] in ("in", "out", "log", "log-all"):
        i += 1
    if i < len(tok) and tok[i] not in ("on", "proto", "from", "to", "port", "app"):
        spec = tok[i]
    for w in ("port", "app"):                       # "from any port 53" is the other side's port: only what comes after "to" is ours
        at = tok.index("to") if "to" in tok else len(tok)
        if w in tok[at:-1]:
            spec = tok[tok.index(w, at) + 1]
    if spec is None:
        return None
    ports = set()
    for one in (_ufw_app_ports(spec) or [spec]):
        m = re.match(r"^([\d,:]+)(?:/(tcp|udp))?\Z", one)
        if not m:
            return {("?" + spec, None)}
        for part in m.group(1).split(","):
            if ":" in part:
                a, b = part.split(":", 1)
                if a.isdigit() and b.isdigit() and int(b) - int(a) < 70000:
                    ports.add((int(a), int(b), m.group(2) or proto))
            elif part.isdigit():
                ports.add((int(part), int(part), m.group(2) or proto))
    return ports


def _ufw_covers(ports, port, proto):
    """Is this port in a rule's ports? A profile that isn't known could be about any port, so it counts."""
    return ports is None or any(isinstance(p[0], str) or (p[0] <= port <= p[1] and p[2] in (None, proto)) for p in ports)


def _ufw_in_rules(added, inner):
    """The incoming rules in ufw's order: {rule, allow, src (None: any address), ports, inner: only from a VPN or this
    Pi's containers, part: a block that leaves something out (one interface, one of the Pi's addresses)}."""
    out = []
    for line in added or []:
        tok = _ufw_bare(_ufw_tok(line) or [])
        if len(tok) < 3 or tok[1] not in ("allow", "limit", "deny", "reject") or "out" in tok:
            continue
        src = tok[tok.index("from") + 1] if "from" in tok[:-1] else "any"
        dst = tok[tok.index("to") + 1] if "to" in tok[:-1] else "any"
        dev = tok[tok.index("on") + 1] if "on" in tok[:-1] else ""
        sport = "from" in tok and "port" in tok[tok.index("from"):tok.index("to") if "to" in tok else len(tok)]
        out.append({"rule": line, "allow": tok[1] in ("allow", "limit"), "src": None if src == "any" else src, "ports": _ufw_rule_ports(tok),
                    "inner": bool(dev and inner(dev)), "dev": dev, "part": bool(dev or sport or dst != "any")})
    return out


def _ufw_reach(rules, port, proto, incoming):
    """Who the firewall lets in to one port, going through its rules like it does (the first match wins).
    -> ("anyone", the rule), ("default", None) when the main setting lets everyone in, or ("some", [addresses, "VPN wg0"])."""
    srcs = []
    for r in rules:
        if not _ufw_covers(r["ports"], port, proto):
            continue
        if not r["allow"]:
            if r["src"] is None and not r["part"] and not any(isinstance(p[0], str) for p in r["ports"] or ()):
                return "some", srcs                     # blocked for everyone from here on
            continue                                    # a block for some: it only takes away
        if r["src"] is not None:
            srcs.append(r["src"])
        elif r["inner"]:
            if NET_VPN_RE.match(r["dev"]):
                srcs.append("VPN " + r["dev"])
        else:
            return "anyone", r["rule"]
    return ("some", srcs) if incoming in ("deny", "reject") else ("default", None)


# Programs that bring visitors in from the internet over a connection the Pi made itself, so no firewall or port check sees
# them. Known by the program's name (as /proc has it: 15 characters at most). There are others: the page says so.
NET_TUNNELS = (("cloudflared", "Cloudflare Tunnel"), ("ngrok", "ngrok"), ("frpc", "frp"), ("pagekite", "PageKite"), ("playit", "playit.gg"),
               ("rathole", "rathole"), ("zrok", "zrok"), ("localtonet", "Localtonet"), ("inlets", "inlets"), ("remoteit", "remote.it"),
               ("connectd", "remote.it"), ("rpi-connectd", "Raspberry Pi Connect"), ("anydesk", "AnyDesk"), ("teamviewerd", "TeamViewer"),
               ("rustdesk", "RustDesk"))
NET_MESH = (("tailscaled", "Tailscale"), ("zerotier-one", "ZeroTier"))


def _net_remote(owners, known):
    names = {str(o[1]).lower() for o in owners.values()}
    return sorted({label for exe, label in known if any(n == exe or n.startswith(exe + "-") or n.startswith(exe + ".") for n in names)})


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

    def private_src(a):
        """Is a rule's address (or VPN) one of the private networks, or the Pi's own IPv6 network?"""
        if a.startswith("VPN "):
            return True
        try:
            x = ipaddress.ip_network(a, strict=False)
        except ValueError:
            return False
        return any(x.version == q.version and x.subnet_of(q) for q in lan_nets)

    # -- the firewall, as far as ufw goes. With IPV6=no in /etc/default/ufw it refuses IPv6 rules, so they're left out
    # (and it blocks IPv6 altogether, apart from the Pi talking to itself).
    fwv = None
    anywhere, outside, inrules = [], [], []             # ufw rules that let anyone in, and ones that let in certain public addresses
    if fw is not None:
        def inner(dev):                                 # a VPN, or something on the Pi itself: not "anyone"
            return dev == "lo" or bool(NET_VPN_RE.match(dev) or NET_CT_RE.match(dev))
        inrules = _ufw_in_rules(fw.get("added"), inner)
        allowed_from = {r["src"] for r in inrules if r["allow"] and r["src"]}
        anywhere = [r for r in inrules if r["allow"] and r["src"] is None and not r["inner"]]
        outside = [r for r in inrules if r["allow"] and r["src"] and not private_src(r["src"])]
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
        fwv = dict(fw, lanOnly=lan_only, anywhere=[a["rule"] for a in anywhere], outside=[a["rule"] for a in outside])
        need4 = [n for n in need if ":" not in n] or need

        def whole_lan(srcs):                            # do these addresses take in all of the Pi's own network?
            nets = []
            for x in srcs:
                try:
                    nets.append(ipaddress.ip_network(x, strict=False))
                except ValueError:
                    pass
            return all(any(q.version == n.version and n.subnet_of(q) for q in nets) for n in map(ipaddress.ip_network, need4))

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
        r["fwMode"], r["fwIps"] = _ufw_port_mode(_ufw_port_lines(fw.get("added"), r["port"], r["proto"]),
                                                 [n for n in NET_PRIV if ":" not in n or fw.get("ipv6", True)]) if fwv else ("default", [])
        r["rules"], r["from"], r["out"] = [], [], False
        r["dock"] = (r["owner"] or {}).get("name") == "docker-proxy"     # a container's port: Docker's own rules let it past ufw
        on = bool(fwv and fwv["active"]) and not r["dock"]
        how, who = _ufw_reach(inrules, r["port"], r["proto"], fwv.get("incoming")) if on else ("default", None)
        if how == "anyone":
            r["rules"] = [who]
        if opens == "local":
            r["reach"], r["risk"] = "local", "ok"
        elif how == "some":                             # the firewall is on, and only lets these in
            r["from"] = who
            r["out"] = any(not private_src(x) for x in who)
            if not who:                                 # (ufw always lets a few of these through: finding devices, getting an address)
                r["reach"], r["risk"] = ("fw-rules", "info") if r["proto"] == "udp" and (r["port"] == 1900 or r["quiet"]) else ("fw-local", "ok")
            elif not whole_lan(who):
                r["reach"], r["risk"] = "fw-ips", "ok"
            else:
                r["reach"], r["risk"] = ("fw-out", "info") if r["out"] else ("lan-fw", "ok")
        elif opens == "internet" or (opens == "any" and any(":" not in a for a in public)):
            r["reach"], r["risk"] = "internet", "bad"      # (a public IPv6 address alone: the router's IPv6 firewall may still stop it)
        elif r["rules"]:
            r["reach"], r["risk"] = "any", "warn"       # a firewall rule lets anyone in (with a public IPv6 address or a port forward, outsiders too)
        else:                                           # behind a home router, every address means your network:
            r["reach"], r["risk"] = "lan", "ok"         # that's what it's for (a public address is caught above)
        r["six"] = r["reach"] in ("lan", "any") and r["v6"] and opens == "any" and any(":" in a for a in public)   # the router may let IPv6 in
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
            "Blocks incoming connections from every address that isn't private%s and allows outgoing. Your own networks and VPNs%s still "
            "reach the Pi as now. A tunnel or remote-access app on the Pi (like Cloudflare Tunnel) isn't stopped by this. "
            "%sExisting rules are kept."
            % (", and all IPv6 (IPV6=no is set for ufw)," if not fwv.get("ipv6", True) else "",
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
                "This ufw rule lets every address reach %s, not just your network. Removing it leaves those ports open to your network "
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
    tunnels, mesh = _net_remote(owners, NET_TUNNELS), _net_remote(owners, NET_MESH)
    pub4 = [a for a in public if ":" not in a]
    pub6 = [a for a in public if ":" in a]
    if pub4:
        open4 = [r for r in rows if r["reach"] == "internet" and not r["quiet"]]
        if open4:
            shown = ", ".join("%d/%s" % (r["port"], r["proto"]) for r in open4[:8]) + (" and %d more" % (len(open4) - 8) if len(open4) > 8 else "")
            alerts.append({"level": "bad", "title": "The Pi has a public internet address (%s)" % ", ".join(pub4),
                           "text": "It isn't behind a home router's NAT, so unless something in front of the Pi blocks it, the whole internet can "
                                   "reach: %s." % shown, "fix": "fw-lan" if "fw-lan" in fixes else ("ufw-install" if "ufw-install" in fixes else None)})
        else:
            alerts.append({"level": "info", "title": "The Pi has a public internet address (%s)" % ", ".join(pub4),
                           "text": "It isn't behind a home router's NAT. " + (
                               "The firewall on the Pi is what keeps the internet out, so leave it on." if fwv and fwv["active"] else
                               "Nothing on it answers there right now, but a program you start later would. A firewall on the Pi prevents that."),
                           "fix": None if fwv and fwv["active"] else "fw-lan" if "fw-lan" in fixes else ("ufw-install" if "ufw-install" in fixes else None)})
    incoming = [c for c in conns if c["where"] == "internet" and c["dir"] == "in"]
    if incoming:
        alerts.append({"level": "warn", "title": "%d connection%s from the internet right now" % (len(incoming), "" if len(incoming) == 1 else "s"),
                       "text": "; ".join("%s to port %d%s" % (c["r"], c["lp"], (" (%s)" % c["owner"]["name"]) if c["owner"] else "")
                                         for c in incoming[:4]) + ". If you forward this port to the Pi on your router on purpose, that's "
                               "expected. If not, check your router's port forwards and UPnP.", "fix": None})
    if fwv is not None and anywhere and fwv["active"]:
        alerts.append({"level": "warn", "title": "%d firewall rule%s anyone in" % (len(anywhere), " lets" if len(anywhere) == 1 else "s let"),
                       "text": "Rules: " + "; ".join(a["rule"][4:] for a in anywhere[:5]) + ". Ports in these rules are open to every "
                               "address, not just your network.", "fixes": [k for k in fixes if k.startswith("rule-del:")][:5]})
    if fwv is not None and outside and fwv["active"]:
        alerts.append({"level": "info", "title": "%d firewall rule%s in addresses that aren't private" % (len(outside), " lets" if len(outside) == 1 else "s let"),
                       "text": "Rules: " + "; ".join(a["rule"][4:] for a in outside[:5]) + ". Whoever has those addresses can reach these ports "
                               "from the internet, if the router lets them through. Remove the ones you don't need under Rules.", "fix": None})
    if pub6 and not (fwv and fwv["active"] and (fwv["lanOnly"] or not fwv.get("ipv6", True))):
        alerts.append({"level": "warn", "title": "The Pi has a public IPv6 address",
                       "text": "%s. IPv6 has no NAT: each device gets its own internet address, so whether outsiders can reach the Pi "
                               "depends on your router's IPv6 firewall. Many routers block incoming IPv6 by default, but not all. "
                               "A firewall on the Pi that only lets private networks in blocks it either way."
                               % ", ".join(pub6[:3]), "fix": "fw-lan" if "fw-lan" in fixes else ("ufw-install" if "ufw-install" in fixes else None)})
    has6 = any(a["v"] == 6 and a["tag"] != "link" for i in ifaces for a in i["addrs"])
    if fwv is not None and fwv["active"] and not fwv.get("ipv6", True) and has6:
        alerts.append({"level": "info", "title": "The firewall blocks all IPv6",
                       "text": "IPV6=no is set in /etc/default/ufw, so ufw drops everything over IPv6, from your own network too, and its rules "
                               "only work for IPv4. To use IPv6, set IPV6=yes there and turn the firewall off and on again.", "fix": None})
    if tunnels:
        alerts.append({"level": "info", "title": "A program for access from outside is running: %s" % ", ".join(tunnels),
                       "text": "It connects outwards, so the firewall doesn't limit who comes in through it, and those visitors look like the Pi "
                               "itself. What they can reach depends on how you set it up. Don't point it at Pi-Manager: its rule for allowed "
                               "networks wouldn't stop them either.", "fix": None})
    if mesh:
        alerts.append({"level": "info", "title": "%s is running" % " and ".join(mesh),
                       "text": "The devices in that network can reach the Pi from anywhere, as if they were on your own network. Only add devices you "
                               "trust to it." + (" Tailscale's Funnel, if you turned it on, also lets in people from the internet."
                                                 if "Tailscale" in mesh else ""), "fix": None})
    if fwv is not None and fwv.get("docker") and fwv["active"]:
        alerts.append({"level": "info", "title": "Docker is installed",
                       "text": "Ports that Docker containers publish (docker run -p) skip ufw's rules, so the firewall doesn't limit them. "
                               "To keep one on the Pi only, publish it on 127.0.0.1 (for example -p 127.0.0.1:8080:80).",
                       "fix": None})
    if fwv is not None and fwv.get("other"):
        alerts.append({"level": "info", "title": "Another firewall is set up too",
                       "text": "Found: %s. Its rules apply as well as ufw's; the buttons here only change ufw." % ", ".join(fwv["other"][:3]),
                       "fix": None})
    for a in alerts:
        a.setdefault("fixes", [a.pop("fix")] if a.get("fix") else [])
        a.pop("fix", None)
    return {"ifaces": ifaces, "lans": lans, "fwLans": fw_lans, "vpns": vpns, "public": public, "listen": rows, "conns": conns, "fw": fwv,
            "fixes": fixes, "alerts": alerts, "tunnels": tunnels, "full": bool(dump.get("root")), "upnpc": bool(tool("upnpc")),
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
        return _net_rule_out("Apply %d firewall changes" % len(parts), text + off, argvs, any(f["danger"] for f in parts))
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
                 "private": "Every device with a private address (your LAN, other VLANs, VPNs) can reach it. All other addresses are blocked.",
                 "anyone": "Anyone who can get to the Pi can reach it. Behind a home router that's usually only your network, unless the router "
                           "forwards the port or the Pi has a public address (IPv6 often is).",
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
        return _net_rule_out("Apply %d rule change%s" % (n, "" if n == 1 else "s"),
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
    none = re.search(r"No IGD UPnP Device found|No valid UPnP Internet Gateway Device", out, re.I)      # (upnpc writes it both ways)
    if not none and not re.search(r"ExternalIPAddress = |^\s*i protocol ", out, re.M):       # neither a router nor "no router"
        raise Fail(502, "The router check didn't work (%s), so this says nothing about your router." % (out.strip().splitlines() or ["no answer"])[-1][:150])
    res = {"found": not none, "external": "", "lan": "", "mappings": [], "router": "", "cut": False}
    m = re.search(r"ExternalIPAddress = (\S+)", out)
    res["external"] = m.group(1) if m else ""
    m = re.search(r"Local LAN ip address : (\S+)", out)
    res["lan"] = m.group(1) if m else ""
    m = re.search(r"desc: (\S+)", out)
    res["router"] = m.group(1)[:200] if m else ""
    for m in re.finditer(r"^\s*\d+\s+(TCP|UDP)\s+(\d+)->([\d.]+):(\d+)\s+'([^']*)'\s+'([^']*)'\s*(\d*)", out, re.M):
        res["mappings"].append({"proto": m.group(1), "ext": int(m.group(2)), "ip": m.group(3), "port": int(m.group(4)),
                                "desc": _unhtml(m.group(5))[:120], "remote": m.group(6), "lease": int(m.group(7) or 0)})
    m = re.search(r"GetGenericPortMappingEntry\(\) returned (-?\d+)", out)      # 713 and 714: the end of the list. Anything else: refused or cut off
    res["cut"] = bool(m and m.group(1) not in ("713", "714"))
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


# ----------------------------------------------------------------------------- SSH (hardening, keys, backups)
#  The settings chosen on the SSH page go into a file of their own, SSH_DROP, which sshd reads before every other file
#  (the first value of a setting is the one that counts). Before each change the whole configuration is backed up; the
#  new one is checked by sshd itself (sshd -t, and sshd -T for what really applies) and put back if anything is wrong,
#  or if nobody could sign in any more. Host keys are never read, shown or put in a backup. A private key made on this
#  page is only ever kept in memory, until you say it's saved.
SSH_DIR = "/etc/ssh"
SSH_MAIN = SSH_DIR + "/sshd_config"
SSH_D = SSH_DIR + "/sshd_config.d"
SSH_DROP = SSH_D + "/00-pi-manager.conf"
SSH_BACKUPS = "/var/backups/pi-manager-ssh"
SSH_BK_KEEP = 30                                 # backups kept (the oldest go first)
SSH_BK_RE = re.compile(r"^ssh-config-\d{8}-\d{6}(-[a-z-]{1,24})?\.tar\.gz\Z")
YN = ("yes", "no")
SSH_OPTS = (("PermitRootLogin", ("no", "prohibit-password", "yes")), ("PasswordAuthentication", YN), ("KbdInteractiveAuthentication", YN),
            ("PubkeyAuthentication", YN), ("PermitEmptyPasswords", YN), ("MaxAuthTries", (1, 20)), ("LoginGraceTime", (10, 600)),
            ("X11Forwarding", YN), ("AllowTcpForwarding", YN), ("AllowAgentForwarding", YN),
            ("ClientAliveInterval", (0, 3600)), ("ClientAliveCountMax", (0, 20)), ("AllowUsers", None))
SSH_NAMES = {"PermitRootLogin": "Root sign-in", "PasswordAuthentication": "Sign-in with a password", "KbdInteractiveAuthentication": "Password questions (PAM)",
             "PubkeyAuthentication": "Sign-in with a key", "PermitEmptyPasswords": "Empty passwords", "MaxAuthTries": "Tries per connection",
             "LoginGraceTime": "Seconds to sign in", "X11Forwarding": "X11 forwarding", "AllowTcpForwarding": "Tunnels (TCP forwarding)",
             "AllowAgentForwarding": "Agent forwarding", "ClientAliveInterval": "Check a quiet connection every (seconds)",
             "ClientAliveCountMax": "Unanswered checks before it's closed", "AllowUsers": "Only these accounts"}
ssh_lock = threading.Lock()


def _ssh_effective():
    """-> {setting (lower case): value, or a list for the ones that can be there more than once}: what sshd really applies."""
    if not os.path.isdir("/run/sshd"):
        try:
            os.mkdir("/run/sshd", 0o755)         # (sshd's own empty folder: it's missing while sshd isn't running)
        except OSError:
            pass
    rc, out = run_root(["sshd", "-T"], timeout=30, ok=None)
    if rc and "onnection test specification" in out:             # older versions want to know who, once there's a Match block
        rc, out = run_root(["sshd", "-T", "-C", "user=root,host=localhost,addr=127.0.0.1"], timeout=30, ok=None)
    if rc:
        raise Fail(500, "sshd doesn't accept the configuration on the Pi: " + (out.strip()[-300:] or "exit code %d" % rc))
    d = {}
    for line in out.splitlines():
        k, _s, v = line.strip().partition(" ")
        k = k.lower()
        if k in ("allowusers", "denyusers", "allowgroups", "denygroups", "port", "listenaddress", "authorizedkeysfile", "authenticationmethods"):
            d.setdefault(k, []).extend(v.split())
        elif k:
            d.setdefault(k, v.strip())
    if d.get("permitrootlogin") == "without-password":
        d["permitrootlogin"] = "prohibit-password"
    if "kbdinteractiveauthentication" not in d and "challengeresponseauthentication" in d:
        d["kbdinteractiveauthentication"] = d["challengeresponseauthentication"]
    return d


def _ssh_managed():
    """The settings in Pi-Manager's own file."""
    names = {k.lower(): k for k, _v in SSH_OPTS}
    d = {}
    for line in _read(SSH_DROP).splitlines():
        k, _s, v = line.strip().partition(" ")
        if k.lower() in names:
            k = names[k.lower()]
            d[k] = v.split() if k == "AllowUsers" else int(v) if v.strip().isdigit() else v.strip()
    return d


def _ssh_accounts():
    """The accounts people sign in with: root, and the ones made for people, with a shell that works."""
    res = []
    for pw in pwd.getpwall():
        if (pw.pw_uid == 0 or 1000 <= pw.pw_uid < 60000) and pw.pw_shell and not pw.pw_shell.endswith(("/nologin", "/false")) and pw.pw_dir.startswith("/"):
            res.append(pw)
    return sorted(res, key=lambda p: (p.pw_uid != 0, p.pw_name))[:100]


SSH_KEY_TYPES = ("ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
                 "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com", "ssh-mldsa44-ed25519", "ssh-mldsa44-ed25519@openssh.com")


def ssh_key_parse(line):
    """One authorized_keys line -> {type, fp, comment, bits, opts, pub} or None (a comment, or not a key). pub: the line without options."""
    line = line.strip()
    m = None if line.startswith("#") else re.search(r"(?:^|\s)((?:sk-)?(?:ssh|ecdsa)-[a-z0-9@.-]+)\s+([A-Za-z0-9+/]+=*)(?:\s+(.*))?$", line)
    if not m:
        return None
    try:
        raw = base64.b64decode(m.group(2), validate=True)
        n = struct.unpack(">I", raw[:4])[0]
        if raw[4:4 + n].decode("ascii") != m.group(1):
            return None
        bits = None
        if m.group(1) == "ssh-rsa":
            e = struct.unpack(">I", raw[4 + n:8 + n])[0]
            p = 8 + n + e
            ln = struct.unpack(">I", raw[p:p + 4])[0]
            mod = raw[p + 4:p + 4 + ln]
            if len(mod) != ln:
                return None
            bits = int.from_bytes(mod, "big").bit_length()
        elif len(raw) < 40:
            return None
    except (ValueError, struct.error, IndexError):
        return None
    return {"type": m.group(1), "bits": bits, "comment": (m.group(3) or "").strip()[:200], "opts": bool(line[:m.start(1)].strip()),
            "fp": "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("="),
            "pub": " ".join(x for x in (m.group(1), m.group(2), (m.group(3) or "").strip()[:200]) if x)}


def _ssh_keys(pw, files=(".ssh/authorized_keys",)):
    res = []
    for f in files:
        if f == "none":
            continue
        f = f.replace("%%", "\0").replace("%h", pw.pw_dir).replace("%u", pw.pw_name).replace("%U", str(pw.pw_uid)).replace("\0", "%")
        p = f if f.startswith("/") else os.path.join(pw.pw_dir, f)
        try:
            fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as fh:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                txt = fh.read(256 << 10).decode("utf-8", "replace")
        except OSError:
            continue
        for line in txt.splitlines():
            k = ssh_key_parse(line)
            if k and k["fp"] not in [x["fp"] for x in res]:
                res.append(k)
    return res


def _ssh_has_password(name):
    for line in _read("/etc/shadow").splitlines():
        f = line.split(":")
        if f[0] == name and len(f) > 1:
            return bool(f[1]) and f[1][0] not in "!*"
    return False


def ssh_ways(eff):
    """-> {account: ["key", "password"]}: who could sign in with these settings, and how."""
    res = {}
    kbd = eff.get("kbdinteractiveauthentication") == "yes" and eff.get("usepam") == "yes"
    for pw in _ssh_accounts():
        n, ways = pw.pw_name, []
        root = eff.get("permitrootlogin", "prohibit-password") if pw.pw_uid == 0 else "yes"

        def names(k):
            return [x.split("@")[0] for x in eff.get(k) or []]
        try:
            groups = [group_name(g) for g in os.getgrouplist(n, pw.pw_gid)]
        except OSError:
            groups = []

        def among(who, pats):
            return any(fnmatch.fnmatchcase(w, p) for w in who for p in pats)
        if (root == "no" or root == "forced-commands-only" or among([n], names("denyusers")) or among(groups, names("denygroups"))
                or (names("allowusers") and not among([n], names("allowusers"))) or (names("allowgroups") and not among(groups, names("allowgroups")))):
            res[n] = []
            continue
        if eff.get("pubkeyauthentication", "yes") == "yes" and _ssh_keys(pw, eff.get("authorizedkeysfile") or (".ssh/authorized_keys",)):
            ways.append("key")
        if root == "yes" and (eff.get("passwordauthentication") == "yes" or kbd) and _ssh_has_password(n):
            ways.append("password")
        res[n] = ways
    return res


def _ssh_files():
    """Every file of the SSH configuration (sshd's and the ssh command's): path -> (bytes, mode). Never keys."""
    res = {}
    names = [SSH_MAIN, SSH_DIR + "/ssh_config"]
    for d in (SSH_D, SSH_DIR + "/ssh_config.d"):
        try:
            names += [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.endswith(".conf")]
        except OSError:
            pass
    for p in names:
        try:
            st = os.stat(p)
            if stat.S_ISREG(st.st_mode) and st.st_size <= 1 << 20:
                with open(p, "rb") as fh:
                    res[p] = (fh.read(), stat.S_IMODE(st.st_mode))
        except OSError:
            pass
    return res


def _ssh_put(p, data, mode):
    tmp = p + ".pi-manager-new"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fchown(fd, 0, 0)
        os.fchmod(fd, mode & 0o755)
        os.fsync(fd)
    os.replace(tmp, p)


def _ssh_set_files(want, have=None):
    """Make the configuration exactly these files."""
    have = _ssh_files() if have is None else have
    for p in have:
        if p not in want:
            os.unlink(p)
    for p, (data, mode) in want.items():
        if have.get(p) != (data, mode):
            os.makedirs(os.path.dirname(p), 0o755, exist_ok=True)
            _ssh_put(p, data, mode)


def ssh_backup(tag=""):
    files = _ssh_files()
    if SSH_MAIN not in files:
        raise Fail(404, "There is no SSH server configuration on the Pi (%s)." % SSH_MAIN)
    os.makedirs(SSH_BACKUPS, 0o700, exist_ok=True)
    os.chmod(SSH_BACKUPS, 0o700)
    while True:
        t = time.strftime("%Y%m%d-%H%M%S")
        name = "ssh-config-%s%s.tar.gz" % (t, "-" + tag if tag else "")
        if not any(b["name"].startswith("ssh-config-" + t) for b in ssh_backups()):
            break
        time.sleep(0.2)                              # one per second at most: the name is the time it was made
    tmp = os.path.join(SSH_BACKUPS, "." + name)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as raw:
        with tarfile.open(fileobj=raw, mode="w:gz") as tf:
            for p, (data, mode) in files.items():
                ti = tarfile.TarInfo(p.lstrip("/"))
                ti.size, ti.mode, ti.mtime = len(data), mode, int(time.time())
                ti.uname = ti.gname = "root"
                tf.addfile(ti, io.BytesIO(data))
        raw.flush()
        os.fsync(raw.fileno())
    os.replace(tmp, os.path.join(SSH_BACKUPS, name))
    for b in ssh_backups()[SSH_BK_KEEP:]:
        try:
            os.unlink(os.path.join(SSH_BACKUPS, b["name"]))
        except OSError:
            pass
    return name


def ssh_backups():
    """The backups, newest first."""
    res = []
    try:
        for n in os.listdir(SSH_BACKUPS):
            if SSH_BK_RE.match(n):
                st = os.stat(os.path.join(SSH_BACKUPS, n))
                m = re.search(r"\d{6}-([a-z-]+)\.tar", n)
                res.append({"name": n, "size": st.st_size, "t": int(st.st_mtime), "why": m.group(1) if m else ""})
    except OSError:
        pass
    return sorted(res, key=lambda b: b["name"][:26], reverse=True)


# -- making a key pair here. The private half is only ever in memory: ssh-keygen writes it to a folder in /run (memory
#    too) that only root can open, it's read and deleted there at once, and this service holds it until you say it's saved
#    or its time is over (ssh_keep(), Settings > Session and Display). What each kind needs from the Pi's own ssh is asked, not guessed from a version number.
SSH_KINDS = (  # (id, ssh-keygen's options, its name in "ssh -Q key", what sshd must accept)
    ("p384", ("-t", "ecdsa", "-b", "384"), "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp384"),
    ("pq", ("-t", "mldsa44-ed25519"), "ssh-mldsa44-ed25519", "ssh-mldsa44-ed25519"),       # post-quantum and Ed25519 in one
    ("ed25519", ("-t", "ed25519"), "ssh-ed25519", "ssh-ed25519"),
    ("rsa", ("-t", "rsa", "-b", "4096"), "ssh-rsa", "rsa-sha2-512"))
SSH_KEEP, SSH_KEEP_MIN, SSH_KEEP_MAX = 1800, 60, 86400       # seconds; long enough to download it, and never for good
_ssh_fresh = {}                                  # id -> {user, fp, comment, type, file, key, t, got}
_ssh_q = {}


def _ssh_query(what):
    p = tool("ssh") or "ssh"
    try:
        st = os.stat(p)
        key = (what, st.st_ino, st.st_mtime_ns)          # asked again after an update of OpenSSH: it may know more kinds then
    except OSError:
        key = (what, 0, 0)
    if key not in _ssh_q:
        r = subprocess.run([p, "-Q", what], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=10,
                           env={"PATH": TOOL_PATH, "LC_ALL": "C"})
        got = [x.strip().split("@")[0] for x in r.stdout.decode("ascii", "replace").splitlines() if x.strip()]
        if not got:
            return []
        _ssh_q[key] = got
    return _ssh_q[key]


def ssh_crypto(eff):
    """-> what this ssh can do: post-quantum key exchange ("on", "off" by the configuration, "none") and the kinds of keys."""
    def names(k):
        return [x.split("@")[0] for x in str(eff.get(k) or "").split(",") if x]
    pq = re.compile(r"mlkem|sntrup")
    try:
        can, keys = [x for x in _ssh_query("kex") if pq.search(x)], _ssh_query("key")
    except (OSError, subprocess.SubprocessError):
        return {"kex": "none", "with": "", "kinds": []}
    on = [x for x in names("kexalgorithms") if pq.search(x)]
    ok = names("pubkeyacceptedalgorithms") or names("pubkeyacceptedkeytypes")
    return {"kex": "on" if on else "off" if can else "none", "with": (on or [""])[0],
            "kinds": [k[0] for k in SSH_KINDS if k[2] in keys and k[3] in ok] if tool("ssh-keygen") else []}


SSH_USED_RE = re.compile(r"Accepted publickey for (\S+) from (\S+) port \d+ ssh2: \S+ (SHA256:[A-Za-z0-9+/]+)\Z")


def ssh_used_parse(text):
    """journalctl's JSON lines, newest first -> {(account, fingerprint): {t, ip}}: the last time each key got someone in."""
    res = {}
    for line in text.splitlines():
        try:
            d = json.loads(line)
            m = SSH_USED_RE.match(d["MESSAGE"].strip()) if isinstance(d.get("MESSAGE"), str) else None
            if m:
                res.setdefault((m.group(1), m.group(3)), {"t": int(d["__REALTIME_TIMESTAMP"]) // 1000000, "ip": m.group(2)[:60]})
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return res


def ssh_used():
    try:                                         # (_UID=0: only what sshd itself wrote, any account can write to the log under its name)
        r = subprocess.run(["journalctl", "-q", "--no-pager", "-r", "-n", "4000", "-o", "json", "--output-fields=MESSAGE", "_UID=0",
                            "SYSLOG_IDENTIFIER=sshd", "SYSLOG_IDENTIFIER=sshd-session"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=20, env={"PATH": TOOL_PATH, "LC_ALL": "C.UTF-8"})
        return ssh_used_parse(r.stdout.decode("utf-8", "replace"))
    except (OSError, subprocess.SubprocessError):
        return {}


def ssh_keep():
    """How long the Pi keeps the private half of a new key, in seconds."""
    v = _conf_json(SETTINGS_FILE).get("ssh_keep")
    return v if isinstance(v, int) and not isinstance(v, bool) and SSH_KEEP_MIN <= v <= SSH_KEEP_MAX else SSH_KEEP


def ssh_fresh():
    """The keys made here whose private half is still in memory, without it."""
    now = time.monotonic()
    for i, f in list(_ssh_fresh.items()):
        if now - f["t"] > f["keep"]:
            _ssh_fresh.pop(i, None)
    return [dict({k: f[k] for k in ("user", "fp", "comment", "type", "file", "pub", "got")}, id=i, left=int(f["keep"] - (now - f["t"])), keep=f["keep"])
            for i, f in sorted(_ssh_fresh.items(), key=lambda x: -x[1]["t"])]


SSH_SAVED_MAX = 50


def ssh_saved():
    """The public halves of the keys made here, kept so they can be put on an account again: [{line, fp, type, bits, comment, t}].
    Being on this list lets nobody in: only an account's authorized_keys does."""
    out = []
    for x in _conf_json(SSH_SAVED_FILE).get("keys") or []:
        k = ssh_key_parse(x["line"]) if isinstance(x, dict) and isinstance(x.get("line"), str) and x["line"].isprintable() else None
        if k and not k["opts"]:
            out.append(dict(k, line=x["line"], t=x["t"] if isinstance(x.get("t"), int) else 0))
    return out


def ssh_file(comment):
    """What the two files of a key made here are called, before -private and -public."""
    return "ssh-key-" + (re.sub(r"[^A-Za-z0-9_]+", "-", comment)[:50].strip("-") or "pi")


def _ssh_saved_write(keys):
    conf_write(SSH_SAVED_FILE, {"keys": [{"line": k["line"], "t": k["t"]} for k in keys]})


def ssh_public(fp):
    """A public key the Pi has: a saved one, one just made here, or one an account uses -> as ssh_key_parse, or None."""
    for x in ssh_saved() + list(_ssh_fresh.values()):
        if x["fp"] == fp:
            return x
    try:
        files = _ssh_effective().get("authorizedkeysfile")
    except Fail:                                 # a mistake in the settings: look where keys normally are
        files = None
    files = files or (".ssh/authorized_keys",)
    for p in _ssh_accounts():
        for x in _ssh_keys(p, files):
            if x["fp"] == fp:
                return x
    return None


def ssh_forget(fp):
    old = ssh_saved()
    k = [x for x in old if x["fp"] == fp]
    if not k:
        raise Fail(404, "That key isn't on the list any more.")
    _ssh_saved_write([x for x in old if x["fp"] != fp])
    return k[0]


def ssh_key_make(name, kind, label, phrase):
    _ssh_account(name)
    eff = _ssh_effective()
    k = [x for x in SSH_KINDS if x[0] == kind]
    if not k or kind not in ssh_crypto(eff)["kinds"]:
        raise Fail(400, "The SSH on the Pi can't make or use that kind of key.")
    host = socket.gethostname()
    label = label.strip() if isinstance(label, str) else ""
    label = label or "Made on %s, %s" % (host, time.strftime("%Y-%m-%d"))
    if len(label) > 60 or not label.isprintable() or label.startswith("#"):
        raise Fail(400, "The name can have up to 60 ordinary characters.")
    phrase = phrase if isinstance(phrase, str) else ""
    # used exactly as it came or not at all: one that was tidied up here would leave a key nobody can open
    if "\n" in phrase or "\r" in phrase:
        raise Fail(400, "The passphrase has a line break in it. Copy it again without the line break.")
    if not phrase.isprintable():
        raise Fail(400, "The passphrase has a character in it that doesn't show, such as a tab or a special kind of space. All letters, digits, symbols and spaces are fine.")
    if phrase and not 5 <= len(phrase) <= 200:
        raise Fail(400, "A passphrase has 5 to 200 characters, this one has %d. Leave it empty for none." % len(phrase))
    if len(ssh_fresh()) >= 5:
        raise Fail(409, "There are 5 new keys waiting already. Save those and delete them from the Pi first.")
    if len(ssh_saved()) >= SSH_SAVED_MAX:
        raise Fail(409, "The list of saved keys is full (%d). Remove ones you don't need from it first." % SSH_SAVED_MAX)
    work = tempfile.mkdtemp(prefix=".key-", dir=os.path.dirname(CFG["admin_socket"]))        # in /run, for root only
    try:
        p = os.path.join(work, "k")
        # (the passphrase goes in on stdin, twice as ssh-keygen asks: as an option every account could see it)
        r = subprocess.run([tool("ssh-keygen"), "-q"] + list(k[0][1]) + ["-C", label, "-f", p], input=(phrase + "\n" + phrase + "\n").encode(),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120, start_new_session=True, env={"PATH": TOOL_PATH, "LC_ALL": "C.UTF-8"})
        if r.returncode:
            raise Fail(500, "ssh-keygen couldn't make the key (%s)." % ((r.stdout.decode("utf-8", "replace").strip().splitlines() or ["no details"])[-1][:200]))
        with open(p, "rb") as fh:
            key = fh.read(64 << 10)
        with open(p + ".pub", encoding="utf-8") as fh:
            pub = fh.read(64 << 10).strip()
        # open it once with the same passphrase, before anybody relies on it
        r = subprocess.run([tool("ssh-keygen"), "-y", "-f", p], input=(phrase + "\n").encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=60, start_new_session=True, env={"PATH": TOOL_PATH, "LC_ALL": "C.UTF-8"})
        if r.returncode or pub.split()[1] not in r.stdout.decode("utf-8", "replace").split():
            raise Fail(500, "The new key didn't open with that passphrase, so it wasn't kept. Try another passphrase.")
    except subprocess.TimeoutExpired:
        raise Fail(504, "Making the key took too long. Try again.")
    finally:
        shutil_rmtree(work)
    a = ssh_key_add(name, pub)
    try:
        _ssh_saved_write(ssh_saved() + [{"line": pub, "t": int(time.time())}])
    except OSError as e:                             # the key works all the same
        log("admin: couldn't save a public SSH key:", os_msg(e))
    i = secrets.token_hex(8)
    _ssh_fresh[i] = {"user": name, "fp": a["fp"], "comment": a["comment"], "type": a["type"], "file": ssh_file(a["comment"]), "pub": a["pub"], "key": key, "keep": ssh_keep(), "t": time.monotonic(), "got": False}
    t = threading.Timer(_ssh_fresh[i]["keep"] + 1, ssh_fresh)               # gone from memory then, also when nobody looks
    t.daemon = True
    t.start()
    return dict(_ssh_fresh[i], id=i)


def _ssh_unit():
    for u in ("ssh.service", "sshd.service"):
        rc, out, _e = _systemctl(["show", "--property=LoadState,ActiveState,UnitFileState", "--", u])
        d = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
        if rc == 0 and d.get("LoadState") == "loaded":
            sock = _systemctl(["is-active", "--", u.replace(".service", ".socket")])[1].strip() == "active"
            return {"unit": u, "active": d.get("ActiveState") == "active" or sock, "enabled": d.get("UnitFileState") in ("enabled", "alias") or sock, "socket": sock}
    return None


def ssh_reload():
    """Let sshd read its configuration again. Connections that are open stay open."""
    try:
        u = _ssh_unit()
    except Fail:
        return "The new settings count from the next time SSH starts."
    if not u or not u["active"]:
        return "SSH isn't running: the new settings count once it's started."
    rc, _o, err = _systemctl(["reload", "--", u["unit"]], timeout=30)
    if rc and not u["socket"]:                       # (started per connection: the next one reads the new settings anyway)
        raise Fail(500, "sshd couldn't read the new settings: " + (err.strip()[-300:] or "systemctl reload failed"))
    return "They count for new connections. Ones that are open now stay open."


def ssh_state():
    if not tool("sshd") or not os.path.exists(SSH_MAIN):
        return {"installed": False, "backups": ssh_backups()}
    d = {"installed": True, "backups": ssh_backups(), "managed": _ssh_managed(), "error": None, "unit": None, "names": SSH_NAMES}
    try:
        d["unit"] = _ssh_unit()
    except Fail:
        pass
    try:
        eff = _ssh_effective()
    except Fail as e:
        d["error"], eff = e.msg, {}
    d["now"] = {k: (eff.get(k.lower()) or [] if k == "AllowUsers" else int(eff[k.lower()]) if str(eff.get(k.lower())).isdigit() else eff.get(k.lower()))
                for k, _v in SSH_OPTS}
    d["ports"] = eff.get("port") or []
    d["pam"] = eff.get("usepam") == "yes"
    d["crypto"], d["fresh"], used = ssh_crypto(eff), ssh_fresh(), ssh_used()
    d["keep"] = ssh_keep()
    d["saved"] = [dict({k: x[k] for k in ("fp", "type", "bits", "comment", "pub", "t")}, file=ssh_file(x["comment"])) for x in reversed(ssh_saved())]
    ways = ssh_ways(eff) if eff else {}
    d["accounts"] = [{"name": p.pw_name, "root": p.pw_uid == 0, "ways": ways.get(p.pw_name) or [], "password": _ssh_has_password(p.pw_name),
                      "keys": _ssh_keys(p, eff.get("authorizedkeysfile") or (".ssh/authorized_keys",))} for p in _ssh_accounts()]
    for a in d["accounts"]:
        for k in a["keys"]:
            k["used"], k["file"] = used.get((a["name"], k["fp"])), ssh_file(k["comment"])
    fps = []
    for n in ("ed25519", "ecdsa", "rsa"):
        k = ssh_key_parse(_read(SSH_DIR + "/ssh_host_%s_key.pub" % n))
        if k:
            fps.append({"type": n.upper(), "fp": k["fp"]})
    d["host"] = fps
    return d


def ssh_change(make, tag, sure=False):
    """Change the configuration (make() writes the files), checked and undone if sshd refuses it, if it doesn't do what
    was asked, or if nobody could sign in any more. make returns the settings that must apply. -> what to tell the user."""
    with ssh_lock:
        before = _ssh_files()
        try:
            old = ssh_ways(_ssh_effective())
        except Fail:
            old = {}                                 # it's broken now: restoring a backup is a way out
        backup = ssh_backup(tag)
        try:
            want = make() or {}
            rc, out = run_root(["sshd", "-t"], timeout=30, ok=None)
            if rc:
                raise Fail(400, "sshd doesn't accept these settings, so nothing was changed: " + (out.strip()[-300:] or "exit code %d" % rc))
            eff = _ssh_effective()
            for k, v in want.items():
                got = eff.get(k.lower())
                if k == "AllowUsers":
                    same = sorted(set(got or [])) == sorted(set(v))
                else:
                    same = str(got).lower() == str(v).lower()
                if not same:
                    raise Fail(409, "Nothing was changed: %s is also set somewhere else in the SSH configuration, and that one counts "
                                    "(it would stay at %s). Look for it in %s." % (k, " ".join(got) if isinstance(got, list) else got, SSH_MAIN))
            new = ssh_ways(eff)
            if not eff.get("authenticationmethods") or eff["authenticationmethods"] == ["any"]:
                if not any(new.values()):
                    raise Fail(409, "Nothing was changed: nobody could sign in over SSH any more with these settings. Add an SSH key first (Keys tab), "
                                    "or leave signing in with a password on.")
                lost = sorted(n for n in old if old[n] and not new.get(n))
                if lost and not sure:
                    raise Fail(409, "%s can sign in over SSH now, and couldn't any more with these settings." % " and ".join(lost), lost=lost)
            return backup, ssh_reload()
        except BaseException:
            _ssh_set_files(before)
            try:
                os.unlink(os.path.join(SSH_BACKUPS, backup))         # nothing changed, so there's nothing to go back to
            except OSError:
                pass
            raise


def ssh_merge(ask):
    """Pi-Manager's own settings with these changes: {setting: value, or None for back to what the other files say}."""
    if not isinstance(ask, dict) or not ask:
        raise Fail(400, "There is nothing to change.")
    new = _ssh_managed()
    opts = dict(SSH_OPTS)
    names = [p.pw_name for p in _ssh_accounts()]
    for k, v in ask.items():
        if k not in opts:
            raise Fail(400, "Unknown setting.")
        if v is None or v == []:                     # back to what the other files say
            new.pop(k, None)
            continue
        o = opts[k]
        if k == "AllowUsers":
            if not isinstance(v, list) or any(x not in names for x in v):
                raise Fail(400, "Choose accounts from the list.")
            new[k] = sorted(set(v))
        elif isinstance(o[0], int):
            if not isinstance(v, int) or isinstance(v, bool) or not o[0] <= v <= o[1]:
                raise Fail(400, "%s must be a number from %d to %d." % (SSH_NAMES[k], o[0], o[1]))
            new[k] = v
        elif v in o:
            new[k] = v
        else:
            raise Fail(400, "%s can't be set to that." % SSH_NAMES[k])
    return new


def ssh_text(new):
    """What Pi-Manager's own file holds with these settings: the Hardening tab shows it before it's written."""
    text = ("# Written by Pi-Manager (SSH page). sshd reads this file first, and the first value of a setting counts.\n"
            "# Change it on that page, or delete this file and reload ssh to go back to the other files' settings.\n")
    for k, _v in SSH_OPTS:
        if k in new:
            text += "%s %s\n" % (k, " ".join(new[k]) if isinstance(new[k], list) else new[k])
    return text if new else ""


def ssh_main_add(main):
    """The lines the main file needs so that it reads Pi-Manager's own one. Normally none: Debian's reads the whole folder."""
    if re.search(r"(?im)^\s*Include\s+[^#\n]*sshd_config\.d/(\*\.conf|00-pi-manager\.conf)", main):
        return ""
    return "# Added by Pi-Manager: its SSH settings\nInclude %s\n\n" % SSH_DROP


def ssh_apply(new):
    """Write Pi-Manager's own file from these settings (none: take it away)."""
    def make():
        with open(SSH_MAIN, encoding="utf-8", errors="surrogateescape") as fh:
            main = fh.read()
        line = "Include %s" % SSH_DROP
        if new:
            os.makedirs(SSH_D, 0o755, exist_ok=True)
            _ssh_put(SSH_DROP, ssh_text(new).encode(), 0o644)
            add = ssh_main_add(main)
            if add:
                st = os.stat(SSH_MAIN)
                _ssh_put(SSH_MAIN, (add + main).encode("utf-8", "surrogateescape"), stat.S_IMODE(st.st_mode))
        else:
            try:
                os.unlink(SSH_DROP)
            except FileNotFoundError:
                pass
            if line in main:
                st = os.stat(SSH_MAIN)
                _ssh_put(SSH_MAIN, main.replace("# Added by Pi-Manager: its SSH settings\n%s\n\n" % line, "").replace(line + "\n", "").encode("utf-8", "surrogateescape"), stat.S_IMODE(st.st_mode))
        return new
    return make


# Run as the account itself, never as root: its home folder is its own, and a link in there must not lead a root process
# to someone else's file.
SSH_KEY_SCRIPT = r'''
import json, os, stat, sys
d = json.load(sys.stdin)
def no(m):
    print(m); sys.exit(3)
os.umask(0o077)
h = os.path.join(d["home"], ".ssh")
if not os.path.isdir(d["home"]):
    no("Its home folder (%s) doesn't exist." % d["home"])
try:
    os.mkdir(h, 0o700)
except FileExistsError:
    pass
st = os.lstat(h)
if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
    no("%s isn't a folder of this account." % h)
f = os.path.join(h, "authorized_keys")
old = b""
try:
    st = os.lstat(f)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        no("%s is a link, or belongs to another account. Change it by hand." % f)
    with open(f, "rb") as fh:
        old = fh.read()
except FileNotFoundError:
    pass
if d["op"] == "add":
    new = old + (b"\n" if old and not old.endswith(b"\n") else b"") + d["line"].encode() + b"\n"
else:
    drop = d["lines"]
    new = b"".join(l for l in old.splitlines(True) if l.decode("utf-8", "replace").strip() not in drop)
    if new == old:
        no("That key isn't there any more.")
t = f + ".pi-manager-new"
try:
    os.unlink(t)
except FileNotFoundError:
    pass
fd = os.open(t, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, "wb") as fh:
    fh.write(new); fh.flush(); os.fsync(fd)
os.replace(t, f)
if os.stat(h).st_mode & 0o022:
    os.chmod(h, 0o700)
'''


def _ssh_account(name):
    for pw in _ssh_accounts():
        if pw.pw_name == name:
            return pw
    raise Fail(404, "There is no account called %s that can sign in." % str(name)[:40])


def _ssh_as(pw, d):
    d["home"] = pw.pw_dir
    try:
        r = subprocess.run([sys.executable or "/usr/bin/python3", "-I", "-c", SSH_KEY_SCRIPT], input=json.dumps(d).encode(), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=30, env={"PATH": TOOL_PATH, "LANG": "C.UTF-8"}, cwd="/",
                           **({"user": pw.pw_uid, "group": pw.pw_gid, "extra_groups": []} if pw.pw_uid else {}))
    except subprocess.TimeoutExpired:
        raise Fail(504, "Changing the keys took too long.")
    if r.returncode:
        raise Fail(409 if r.returncode == 3 else 500, r.stdout.decode("utf-8", "replace").strip()[:300] or
                   "The keys couldn't be changed (%s)." % ((r.stderr.decode("utf-8", "replace").strip().splitlines() or ["no details"])[-1][:200]))


def ssh_key_add(name, text):
    pw = _ssh_account(name)
    text = str(text or "").strip()
    if "PRIVATE KEY" in text:
        raise Fail(400, "That is a private key. Never paste it anywhere: it stays on your own device. Paste the public one (the file ending in .pub).")
    if "\n" in text or "\r" in text or len(text) > 16384:
        raise Fail(400, "Paste one public key: a single line, like ssh-ed25519 AAAA\u2026 name.")
    k = ssh_key_parse(text)
    try:
        can = _ssh_query("key")
    except (OSError, subprocess.SubprocessError):
        can = []
    if k and not k["opts"] and (k["type"].startswith("ssh-mldsa") or k["type"] in SSH_KEY_TYPES) and can and k["type"].split("@")[0] not in can:
        raise Fail(400, "The SSH on the Pi is too old for this kind of key (%s). Make one of the kind ECDSA P-384 or Ed25519 instead." % k["type"][:60])
    if not k or k["opts"] or k["type"] not in SSH_KEY_TYPES or re.search(r"[\x00-\x1f\x7f]", text):
        raise Fail(400, "That isn't a public SSH key. It is a single line, like ssh-ed25519 AAAA\u2026 name (the file ending in .pub).")
    if k["bits"] is not None and k["bits"] < 2048:
        raise Fail(400, "That RSA key has only %d bits, which is too weak. Make a new one with: ssh-keygen -t ed25519" % k["bits"])
    if k["fp"] in [x["fp"] for x in _ssh_keys(pw)]:
        raise Fail(409, "%s already has that key." % name)
    _ssh_as(pw, {"op": "add", "line": text})
    return k


def ssh_key_delete(name, fp, sure):
    pw = _ssh_account(name)
    lines, comment = [], ""
    for line in _read(os.path.join(pw.pw_dir, ".ssh/authorized_keys")).splitlines():
        k = ssh_key_parse(line)
        if k and k["fp"] == fp:
            lines.append(line.strip())
            comment = k["comment"]
    if not lines:
        raise Fail(404, "That key isn't there any more.")
    if not sure:
        try:
            eff = _ssh_effective()
            left = [k for k in _ssh_keys(pw) if k["fp"] != fp]
            if ssh_ways(eff).get(name) == ["key"] and not left:
                raise Fail(409, "It is the only way %s can sign in over SSH." % name, lost=[name])
        except Fail as e:
            if e.extra.get("lost"):
                raise
    _ssh_as(pw, {"op": "delete", "lines": lines})
    return comment


def ssh_restore(name, sure):
    path = os.path.join(SSH_BACKUPS, name)
    want = {}
    try:
        with tarfile.open(path, "r:gz") as tf:
            for ti in tf:
                p = "/" + ti.name.lstrip("/")
                ok = p in (SSH_MAIN, SSH_DIR + "/ssh_config") or (os.path.dirname(p) in (SSH_D, SSH_DIR + "/ssh_config.d") and re.match(r"^[^/]{1,200}\.conf\Z", os.path.basename(p)))
                if not ok or not ti.isreg() or ti.size > 1 << 20:
                    raise Fail(400, "That backup holds something that isn't part of the SSH configuration, so it isn't used.")
                want[p] = (tf.extractfile(ti).read(), ti.mode & 0o755)
    except FileNotFoundError:
        raise Fail(404, "That backup isn't there any more.")
    except (OSError, EOFError, tarfile.TarError, zlib.error):
        raise Fail(400, "That backup is damaged and can't be read.")
    if SSH_MAIN not in want:
        raise Fail(400, "That backup has no sshd_config in it.")
    return ssh_change(lambda: _ssh_set_files(want), "before-restore", sure)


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


# Commands typed in a terminal go into the activity log. bash itself says when one starts and how it ended: PS0 (printed
# as a command starts) and PROMPT_COMMAND (run before each prompt) print a mark holding a random value only this terminal
# knows; the marks are taken out before the page sees them. What is typed anywhere else (passwords for sudo, answers to
# questions, text in an editor) is never recorded, nor are commands bash was asked to keep out of its history (typed with
# a space in front), only that there was one.
MARK_RE = re.compile(r"^[0-9a-f]{16}\Z")
MARK = "\x1b]7373;"
MARK_MAX = 64 << 10


def _mark_env(mark):
    hist = "$(HISTTIMEFORMAT= builtin history 1)"
    return {"PS0": "\\e]7373;%s;C;$$;%s\\a" % (mark, hist),
            "PROMPT_COMMAND": "printf '\\033]7373;%s;D;%%s;%%s;%%s\\037%%s\\007' \"$?\" \"$$\" \"$PWD\" \"%s\"" % (mark, hist)}


def _shell_env(pw, mark=""):
    env = {k: os.environ[k] for k in TERM_ENV_KEEP if k in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    env.update(HOME=pw.pw_dir, USER=pw.pw_name, LOGNAME=pw.pw_name, SHELL=_login_shell(pw), TERM="xterm-256color",
               COLORTERM="truecolor", PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" if pw.pw_uid == 0
               else "/usr/local/bin:/usr/bin:/bin:/usr/local/games:/usr/games", PFM_TERMINAL="1")
    if mark and os.path.basename(_login_shell(pw)) == "bash":
        env.update(_mark_env(mark))
    return env


def _ctty():                     # in the child: make the pty our controlling terminal (job control, Ctrl+C)
    for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU, signal.SIGHUP):
        signal.signal(sig, signal.SIG_DFL)          # never pass on "ignore Ctrl+C" from whatever started us
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def _spawn_here(uid, cwd, cols, rows, mark=""):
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
        proc = subprocess.Popen([_login_shell(pw), "-l"], stdin=sl, stdout=sl, stderr=sl, cwd=cwd, env=_shell_env(pw, mark),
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
    def __init__(self, fd, sk, root, proc=None, hold=None, how="", mark="", ctx=None):
        self.mark = (MARK + mark + ";").encode() if mark else b""
        self.ctx = ctx or {}                         # who opened it, for its commands in the activity log
        self.mhold, self.mheld = b"", 0.0            # the start of what may be a mark, and since when
        self.since = bytearray()                     # what was shown since the last prompt began
        self.cwd, self.last, self.cmds = "", {}, {}  # folder; shell's pid -> its last history number; pid -> its command that's running
        self.why = ""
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
        self.user = "root" if root else user_name(os.getuid())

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

    def feed(self, b):
        """Show what the terminal printed, without the marks."""
        if not self.mark:
            return self.add(b)
        b = self.mhold + b
        self.mhold = b""
        while b:
            i = b.find(self.mark)
            if i < 0:
                k = next((k for k in range(min(len(self.mark) - 1, len(b)), 0, -1) if b.endswith(self.mark[:k])), 0)
                self.mhold, b = b[len(b) - k:], b[:len(b) - k]
                if b:
                    self.show(b)
                break
            j = b.find(b"\x07", i)
            if i:
                self.show(b[:i])
            if j < 0:
                if len(b) - i <= MARK_MAX:
                    self.mhold = b[i:]
                break
            try:
                self.marked(b[i + len(self.mark):j].decode("utf-8", "replace"))
            except Exception as e:  # noqa  (the log must never break a terminal)
                log("terminal commands:", repr(e))
            b = b[j + 1:]
        if self.mhold and not self.mheld:
            self.mheld = time.time()
        elif not self.mhold:
            self.mheld = 0.0

    def show(self, b):
        if len(self.since) < 64 << 10:
            self.since += b
        self.add(b)

    def marked(self, m):
        kind, _s, rest = m.partition(";")
        now = time.time()

        def hist(t):
            h = re.match(r"\s*(\d+)[ *] ?(.*)", t, re.S)
            return (int(h.group(1)), h.group(2).replace("\r\n", "\n").rstrip()) if h else (None, "")
        if kind == "D":                              # a prompt: the last command of this shell (if any) has ended
            code, pid, rest = rest.split(";", 2)
            cwd, _s, h = rest.partition("\x1f")
            self.cwd = cwd[:1000]
            self.last[pid] = hist(h)[0]
            del self.since[:]
            c = self.cmds.pop(pid, None)
            if c:
                code = int(code) if code.isdigit() else None
                for p in [p for p, x in self.cmds.items() if x["t"] >= c["t"]]:
                    self.cmd_end(self.cmds.pop(p), now, code)        # the "exit" of a shell that ran inside this one
                self.cmd_end(c, now, code)
        elif kind == "C":
            pid, _s, h = rest.partition(";")
            num, cmd = hist(h)
            if num is None or num == self.last.get(pid):
                # not added to the history: the same command as the last one again (its text is on the screen), or one
                # typed with a space in front to keep it out
                flat = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|[\s\x00-\x1f]", "", bytes(self.since).decode("utf-8", "replace"))
                if not (num and cmd and re.sub(r"[\s\x00-\x1f]", "", cmd) in flat):
                    cmd = None
            if cmd and cmd[0].isspace():                 # a space in front, in a shell that keeps those in its history
                cmd = None
            self.cmds.pop(pid, None)
            if len(self.cmds) < 50:
                self.cmds[pid] = {"t": now, "cmd": cmd, "cwd": self.cwd, "id": secrets.token_hex(8), "in": False}

    def cmd_entry(self, c, **more):
        red = act_redact(c["cmd"]) if c["cmd"] else None
        first = (red or "").split("\n")[0]
        what = "A command kept out of the history" if red is None else first[:300] + (" \u2026" if len(red) > len(first[:300]) else "")
        x = dict(self.ctx, cat="terminal", title="Command", id=c["id"], cwd=c["cwd"], term=self.n, sys=self.user, **more)
        if red is None:
            x["hidden"] = True
        else:
            x["cmd"] = red[:4000]
        e = {"t": round(c["t"], 1), "what": what, "ok": True, "admin": self.root}
        e.update({k: v for k, v in x.items() if v not in (None, "", [])})
        return e

    def cmd_end(self, c, now, code):
        dur = round(now - c["t"], 1)
        if c["in"]:
            act_running.discard(c["id"])
            act_update(c["id"], run=None, exit=code, dur=dur)
        else:
            act_write(self.cmd_entry(c, exit=code, dur=dur))

    def cmd_tick(self):
        """A command that isn't over within a second is written down while it runs."""
        now = time.time()
        for c in list(self.cmds.values()):
            if not c["in"] and now - c["t"] >= 1:
                c["in"] = True
                act_running.add(c["id"])
                act_write(self.cmd_entry(c, run=True))

    def pump(self):
        while not self.closing:
            try:
                r, _, _ = select.select([self.fd], [], [], 0.05 if self.mhold else 0.5 if self.cmds else 1.0)
                if self.cmds:
                    self.cmd_tick()
                if not r:
                    if self.mhold and (len(self.mhold) < len(self.mark) or time.time() - self.mheld > 5):
                        b, self.mhold, self.mheld = self.mhold, b"", 0.0     # it wasn't a mark after all
                        self.show(b)
                    continue
                b = os.read(self.fd, 65536)
            except (InterruptedError, BlockingIOError):
                continue
            except OSError:
                b = b""                              # EIO: the shell (and everything on the terminal) has gone
            if not b:
                break
            self.feed(b)
        for c in list(self.cmds.values()):           # the shell ended (exit) or was closed while these ran
            self.cmd_end(c, time.time(), None)
        self.cmds.clear()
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
        if self.ctx and self.why != "page":           # (closed from the page: that request is logged itself)
            e = {"t": round(self.ended, 1), "what": "Terminal %d ended" % self.n, "ok": True, "admin": self.root}
            e.update(self.ctx, cat="terminal", title="Terminal Closed", sys=self.user, facts=[
                ["Terminal", str(self.n)], ["Why", self.why or "The shell ended" + (" (exit code %d)" % code if code else "")],
                ["Was open for", _took(self.ended - self.started)]])
            act_write({k: v for k, v in e.items() if v not in (None, "", [])})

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


def term_close(t, why="page"):
    t.why = t.why or why
    t.closing = True
    with t.cond:
        t.cond.notify_all()


def _session_alive(sk):
    now = time.time()
    idle = sess_cfg()[0]
    with lock:
        s = sessions.get(sk)
        rec = account(s.get("user") or "") if s else None
        return bool(s and rec and s["exp"] > now and (s.get("ver") == rec["salt"] or s.get("elev_grace", 0) > now) and may(s, "terminal")
                    and (s.get("remember") or not idle or now - s.get("last", 0) <= idle))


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
                on = _session_alive(t.sk)
                log("closing an idle terminal" if on else "closing a terminal: its sign-in ended")
                term_close(t, "Nobody was using it" if on else "Its sign-in ended")


def term_close_session(sk):
    with lock:
        items = [t for t in terms.values() if t.sk == sk]
    for t in items:
        term_close(t, "Signed out")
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
        if ADMIN and getattr(self, "_note", None) and code < 300:
            self.send_header("X-PFM-Note", json.dumps(self._note))      # and what its card needs to know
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
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if k == "p" and "p64" in q:                      # a name that isn't UTF-8: lighttpd refuses its bytes in an address
            try:
                return base64.urlsafe_b64decode(q["p64"][0]).decode("utf-8", "surrogateescape")
            except ValueError:
                raise Fail(400, "Invalid path.")
        return q.get(k, [""])[0]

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
        self._act_body = self._resp = self._act = self._code = self._sess = self._act_admin = self._note = None
        self._guest_root = ""
        self._cut, self._root, self._t0 = False, False, time.time()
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
        except (BrokenPipeError, ConnectionResetError):  # the browser went away (a download stopped part-way): nothing to answer
            self.close_connection = self._cut = True
        except Exception as e:  # noqa
            if self._code is not None:                   # part of the answer is out already (a drive pulled during a download):
                log("cut off:", sub, repr(e))            # end it here, so the browser sees that it isn't whole
                self.close_connection = self._cut = True
            elif isinstance(e, Fail):
                if self.command in ("POST", "PUT"):
                    self._drain()
                d = {"error": e.msg}
                d.update(e.extra)
                self._json(e.code, d)
            elif isinstance(e, OSError):
                self._json(500 if e.errno not in (errno.EACCES, errno.EPERM) else 403, {"error": "Failed: " + os_msg(e) + "."})
            else:
                import traceback
                log("error in", sub + ":", traceback.format_exc())
                self.close_connection = True
                self._json(500, {"error": "Something went wrong on the Pi (%s). Details: sudo journalctl -u pi-manager -u pi-manager-admin -n 50" % type(e).__name__})
        if not ADMIN:
            try:
                self._activity(sub)
            except Exception as e:  # noqa  (the log must never break a request)
                log("activity log:", repr(e))

    def _activity(self, ep):
        """Write the request to the activity log: what was changed, downloaded or opened, wrong passwords, and what failed
        on the Pi's side."""
        get = self.command == "GET" and ep in ACT_GET
        if self._code is None or ep not in ACT_KIND or not (get or (self.command in ("POST", "PUT") and ep not in ACT_SKIP)):
            return
        ok, code = self._code < 400, self._code
        resp = self._resp if isinstance(self._resp, dict) else {}
        body = self._act_body if isinstance(self._act_body, dict) else {}
        root = self._guest_root
        if root and ("p" in body or ep in ("mkfile", "delete", "zipdl/prepare")):      # a guest's paths start at their folder: log the whole one
            body = dict(body, p=(root + "/" + str(body.get("p") or "")).rstrip("/"))
        guess = ep in ("login", "admin/unlock", "settings/password") and code in (401, 403, 429) and resp.get("wrong")
        if not ok and not guess and (code < 500 or code == 503 or get):
            return                                       # refused or not possible, and the page said why: nothing happened
        if ep == "upload/finish" and resp.get("again"):
            return
        if ep in ("net/fix", "net/rule") and ok and not isinstance(resp.get("job"), dict):
            return                                       # only the plan was shown (or a result dismissed): nothing changed yet
        if get:
            if not self._note:                           # a piece of a file (a resumed download): logged when it began
                return
            body = {"name": self._q("name")} if ep == "ssh/backup/get" else dict(self._note) if ep in ("ssh/key/get", "ssh/key/public") else {"p": (root + "/" if root else "") + self._q("p")}
        if ep in ("upload/cancel", "term/close") and not self._note:
            return
        sess, note = self._sess or {}, self._note or {}
        cat, title, facts = act_facts(ep, body, resp, note)
        merge = stop = None
        window, count, weak, x = 0, True, False, {}
        what = self._act or act_describe(ep, body, resp, note)
        ip = self._ip()
        if ok and ep == "admin/unlock":
            what = ("Unlocked a system drive for one change" if body.get("system")
                    else "Unlocked admin mode for one change" if body.get("once") else "Unlocked admin mode for 10 minutes")
            facts = [["Unlocked for", "One change to a system drive" if body.get("system") else "One change" if body.get("once") else "10 minutes"]]
        if ok and ep == "login":
            facts = [["Stays signed in", _span(sess_cfg()[2] * 86400) if body.get("remember") else "Until the browser closes, or " + _span(sess_cfg()[1] * 3600)]]
        if ep in ("login", "admin/unlock", "settings/password"):
            stop = "guess|%s|%s" % (ep, ip)
        if guess:
            merge, window = stop, 3600
            what = {"login": "Wrong password at sign-in", "admin/unlock": "Wrong admin password", "settings/password": "Wrong current password"}[ep]
            title = "Wrong Password" if ep != "admin/unlock" else "Wrong Admin Password"
            cat = "signin"
            facts = [["Tried to", {"login": "Sign in", "admin/unlock": "Unlock admin mode", "settings/password": "Change the sign-in password"}[ep]]]
            if ep == "login" and body.get("user"):
                facts.append(["Name used", str(body["user"])[:40]])
            if code == 429:
                what += " (locked out for a while)"
        elif not ok:
            facts.append(["What went wrong", str(resp.get("error") or "Error %d" % code)[:300]])
        if get:
            merge, window, count = "%s|%s|%s" % (ep, ip, hashlib.sha256(str(body.get("p") or body.get("name")).encode("utf-8", "replace")).hexdigest()[:16]), 120, False
            if ep == "download" and self._cut:
                weak, title, what = True, "Download Stopped", "Stopped downloading " + _act_path(body["p"])
            took = time.time() - self._t0
            if ep == "download" and took >= 2:
                facts.append(["Took", _took(took)])
        csrf = sess.get("csrf") or resp.get("csrf") or ""
        unlock = self._act_admin if ep not in ("admin/unlock", "login", "logout") else None
        upd = None
        if ok and ep in ("versions/self", "versions/isoimager"):
            v = str(body.get("version") or "")
            if re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\Z", v):
                upd = {"what": ep.split("/")[1], "version": v}    # its changelog can be opened
        if cat not in ("signin", "settings"):
            x["sys"] = "root" if self._root or note.get("root") else user_name(os.getuid())
        if ep in ACT_JOBS and ok:
            x["job"] = True                              # it was started then: Notifications shows how it ended
        act_add(what, ip, self.headers.get("User-Agent", ""), act_who(csrf), ok, bool(unlock), unlock, upd, self._act_kind(),
                merge, window, stop, count, weak, cat=cat, title=title, facts=facts, user=self._who_name(sess.get("user") or (str(body.get("user") or "") if ep == "login" else "")) if (sess or ok) and ep != "signup" else "", **x)

    def _who_name(self, name):
        """The signed-in user's name for the log: only once there are more than the main account."""
        return name or ("Main account" if users() else "")

    def _owner_note(self, st, **more):
        self._note = dict({"dir": stat.S_ISDIR(st.st_mode), "owner": "%s:%s" % (user_name(st.st_uid), group_name(st.st_gid)),
                           "mode": "%o" % stat.S_IMODE(st.st_mode), "size": st.st_size}, **more)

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
        if sub == "share/":                              # its files are next to it, so the address has no slash at the end
            self.send_response(301)
            self.send_header("Location", CFG["prefix"] + "/share")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        name = {"": "index.html", "index.html": "index.html", "share": "share.html", "share.js": "share.js", "share.css": "share.css", "app.js": "app.js", "app.css": "app.css",
                "vendor/xterm.js": "vendor/xterm.js", "vendor/xterm.css": "vendor/xterm.css",
                "vendor/addon-fit.js": "vendor/addon-fit.js", "vendor/addon-webgl.js": "vendor/addon-webgl.js"}.get(sub)
        if not name:
            return self._text(404, "Not found")
        with open(os.path.join(STATIC, name), "rb") as fh:
            b = fh.read()
        csp, cache = CSP, "no-store"
        if name == "share.html":
            for x in (b'href="share.css', b'src="share.js'):
                b = b.replace(x, x + b"?v=" + VERSION.encode())
        elif name == "index.html":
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
        REQ.low, REQ.jail, REQ.who = False, None, ""
        write = m in ("POST", "PUT")
        if write and not self._same_origin():
            raise Fail(403, "Cross-site request blocked.")
        if ADMIN:
            return self._admin_api(ep)
        tok = self._token()
        sess = get_session(tok, touch=ep not in ("sysinfo", "procs", "services", "term", "term/read", "net", "net/job", "storage", "storage/power", "requests")
                           and not (ep == "versions/check" and self._q("auto")) and not (ep == "versions/checknow" and not write))   # polling doesn't keep you signed in
        # admin mode as the request came in, for the activity log: a one-change unlock has ended by the time it's logged
        self._act_admin = (("system" if sess.get("elev_sys") else "once" if sess.get("elev_once") else "timed")
                           if sess and elev_left(sess) else None)

        if ep == "state" and m in ("GET", "HEAD"):
            d = {"auth": bool(sess), "version": VERSION, "passwordSet": bool(auth_rec()), "names": any("folder" not in u for u in users().values()), "portal": signup_on() or any("folder" in u for u in users().values()), "days": sess_cfg()[2], "signup": signup_on(), "pwMin": PW_MIN,
                 "maxUpload": CFG["max_upload_mb"] << 20, "https": self._https(), "ca": bool(ca_cert()), "finishing": self_update_finishing()}
            g = guest(sess)
            if g:                                        # a guest's page needs to know this much and no more
                d.update(csrf=sess["csrf"], user=sess["user"], guest={"name": g["parts"][-1] if g["parts"] else "", "write": g["write"]})
                return self._json(200, d)
            if sess:
                d.update(csrf=sess["csrf"], user=sess.get("user") or "", mayAdmin=may(sess, "admin"), mayTerm=may(sess, "terminal"), home=rel_str(_clean_rel(CFG["home"])), whole=WHOLE,
                         admin=elev_left(sess), adminOnce=bool(sess.get("elev_once")), adminSys=bool(sess.get("elev_sys")) and elev_left(sess) > 0, adminAvailable=may(sess, "admin") and os.path.exists(CFG["admin_socket"]))
            return self._json(200, d)

        if ep == "login" and m == "POST":
            d = self._body_json()
            ip = self._ip()
            user = str(d.get("user") or "").strip().lower()[:64]
            user = "" if user in ("pi-manager", "main") else user        # the main account has no name of its own
            self._act_body = {"user": user, "remember": bool(d.get("remember"))}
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
                    raise Fail(429, "Too many wrong passwords. Try again in %d s." % (int(wait) + 1), retry=int(wait) + 1, wrong=True)
                rec = account(user)
                asked = None if rec else next((r for r in reversed(req_load()) if r["name"] == user), None)
                # a name that doesn't exist takes as long to check as one that does, and gets the same answer
                good = password_ok(d.get("password"), rec or asked or {"salt": "00" * 16, "hash": "-", "iter": auth_rec().get("iter")})
                if good and asked:                                      # (only said to someone who knows its password)
                    raise Fail(403, "Your request hasn't been approved yet. You can sign in once it is.", pending=True)
                if good and rec:
                    with lock:
                        fails.pop(ip, None)
                    end_session(tok)                                    # never reuse an old token
                    t, s = new_session(bool(d.get("remember")), user)
                    age = int(s["exp"] - time.time()) if s["remember"] else None
                    return self._json(200, {"ok": True, "csrf": s["csrf"]}, {"Set-Cookie": self._cookie(t, age)})
                note_fail(ip)
                log("failed login from", ip)
                time.sleep(0.5 + secrets.randbelow(500) / 1000.0)
                wait = locked_for(ip)
            finally:
                login_gate.release()
            if wait > 0:
                raise Fail(429, "Wrong password. Sign-in is locked for %d s." % (int(wait) + 1), retry=int(wait) + 1, wrong=True)
            raise Fail(401, "Wrong name or password." if users() else "Wrong password.", wrong=True)

        if ep == "signup" and m == "POST":
            return self._signup()

        if not sess:
            raise Fail(401, "Please sign in.", login=True)
        if write and not hmac.compare_digest(self.headers.get("X-PFM-CSRF", ""), sess["csrf"]):
            raise Fail(403, "Invalid security token. Reload the page.")
        self._sess = sess
        REQ.low = not may(sess, "admin")
        g = guest(sess)
        if g:
            return self._guest(ep, m, sess, tok, g)
        if sess.get("elev") and not may(sess, "admin"):      # the right to unlock admin mode was taken away meanwhile
            self._admin_lock(sess)

        if ep == "activity" and m in ("GET", "HEAD"):
            try:
                limit = int(self._q("limit") or 25)
                page = max(1, int(self._q("page") or 1))
            except ValueError:
                raise Fail(400, "Bad request.")
            if limit not in (25, 50, 100):
                limit = 25
            cat = str(self._q("cat") or "")
            if cat and cat not in dict(ACT_CATS):
                raise Fail(400, "Bad request.")
            # a user who may not unlock admin mode sees what they did themselves, not what everyone did
            only = None if may(sess, "admin") else sess.get("user")
            items, total, size = act_read((page - 1) * limit, limit, cat, str(self._q("q") or "").strip()[:100], only)
            return self._json(200, {"items": items, "total": total, "size": size, "page": page, "limit": limit,
                                    "pages": max(1, -(-total // limit)), "max": ACT_MAX, "me": act_who(sess["csrf"]), "cats": ACT_CATS, "own": only is not None})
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
                    self._act_admin, None, self._act_kind(), cat="settings", title="Activity Log Cleared", user=self._who_name(sess.get("user")))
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
        if ep in ("versions/job", "versions/checknow", "storage/power") and os.path.exists(CFG["admin_socket"]):
            return self._to_admin(sess, elev=False)      # updates run in the root helper
        if ep == "settings" and m in ("GET", "HEAD"):
            return self._settings(sess)
        if ep == "requests" and m in ("GET", "HEAD"):
            return self._json(200, {"requests": [{"id": r["id"], "name": r["name"]} for r in req_load()] if may(sess, "admin") else [],
                                    "cleaned": cleaned() if may(sess, "admin") else None,
                                    "finishing": self_update_finishing()})
        if ep == "settings/users/folder" and m == "POST":
            return self._share_folder(self._body_json(), sess)
        if ep == "settings/users/decline" and m == "POST":
            d = self._body_json()
            self._act_body = {"name": str(d.get("name") or "")[:40]}
            if not may(sess, "admin"):
                raise Fail(403, "Only someone who may unlock admin mode can answer a request.", noAdmin=True)
            if not req_drop(str(d.get("id") or "")):
                raise Fail(404, "That request isn't there any more.")
            return self._json(200, {"ok": True})
        if ep == "settings/users/approve" and m == "POST" and elev_left(sess):
            self._to_admin(sess)
            if self._code == 200:
                req_drop(str((self._act_body or {}).get("id") or ""))
            return None
        if ep == "settings/password" and m == "POST":
            return self._own_password(sess)
        if ep in ("ssh", "ssh/key/public") and m in ("GET", "HEAD") or ep == "ssh/preview" and m == "POST":
            if not may(sess, "admin"):
                raise Fail(403, "Only someone who may unlock admin mode can see the SSH settings.", noAdmin=True)
            if not os.path.exists(CFG["admin_socket"]):
                raise Fail(503, "The root helper (pi-manager-admin) isn't running, so the SSH settings can't be read.")
            return self._to_admin(sess, elev=False)      # reading them needs root; nothing secret is in the answer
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
            if re.match(re.escape(CFG["prefix"]) + r"/api/(disk|storage)/", path):
                c.sock.settimeout(None)              # resizing or emptying a big, slow drive can take hours
        except OSError:
            c.close()
            raise Fail(503, "Admin mode isn't available right now (the pi-manager-admin service isn't running).")
        return c

    def _admin_unlock(self, sess):
        d = self._body_json()
        once = d.get("once") is True
        system = d.get("system") is True
        if not may(sess, "admin"):
            raise Fail(403, "Your account may not unlock admin mode. Someone with the main account can allow it under Settings, Users.", noAdmin=True)
        asked = d.get("ask") is True and not system
        body = json.dumps({"password": d.get("password"), "once": once or system or asked, "system": system, "ask": asked}).encode()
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
                       **{k: v for k, v in res.items() if k in ("retry", "wrong")})
        with lock:
            if (system or asked) and elev_left(sess) and not sess.get("elev_once") and not sess.get("elev_sys"):
                sess["elev_keep"] = [sess["elev"], sess["elev_exp"]]    # admin mode was on: it carries on after the one change
            elif not system and not asked:
                sess.pop("elev_keep", None)
            sess["elev"], sess["elev_exp"] = res["token"], float(res["exp"])
            sess["elev_once"] = once or system or asked
            sess["elev_sys"], sess["elev_ask"] = system, asked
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

    def _guest(self, ep, m, sess, tok, g):
        """Every request of someone who signed in as a guest: only what's on the lists, only inside their folder, always as
        the service's own user (never through the root helper, apart from checking and writing their own password)."""
        REQ.jail, REQ.who = g["parts"] or [], sess["user"]
        self._guest_root = rel_str(g["parts"] or [])
        ok = GUEST_GET if m in ("GET", "HEAD") else GUEST_POST | GUEST_WRITE if m in ("POST", "PUT") else ()
        if ep not in ok or (m == "PUT") != (ep == "upload/chunk"):
            raise Fail(403, "That isn't part of the sharing page.")
        if ep in GUEST_WRITE and not g["write"]:
            raise Fail(403, "You can look at and download the files here, not add or delete any.")
        if ep == "logout":
            self._drain()
            end_session(tok)
            return self._json(200, {"ok": True}, {"Set-Cookie": self._cookie("", 0)})
        if ep == "settings/password":
            return self._own_password(sess)
        if g["parts"] is None:
            raise Fail(403, "The folder shared with you isn't available. Ask the person who gave you access.")
        if ep == "list":
            return self._guest_list()
        self._dispatch(ep)
        if self._trk:
            flog_apply(self._trk)

    def _guest_list(self):
        """The folder as a guest sees it: files and folders with size and date. No hidden files, links, owners or paths."""
        fd = open_dir(clean_rel(self._q("p")))
        try:
            gc_parts(fd)
            out = []
            for de in os.scandir(fd):
                try:
                    st = de.stat(follow_symlinks=False)
                except OSError:
                    continue
                d = stat.S_ISDIR(st.st_mode)
                if (d or stat.S_ISREG(st.st_mode)) and not de.name.startswith("."):
                    out.append({"name": de.name, "size": 0 if d else st.st_size, "mtime": int(st.st_mtime), "dir": d})
            free = max(0, free_space(fd) - GUEST_SPARE)
        finally:
            os.close(fd)
        return self._json(200, {"entries": out, "free": free})

    def _spare(self):
        return SPARE if getattr(REQ, "jail", None) is None else GUEST_SPARE

    def _signup(self):
        d = self._body_json()
        self._act_body = {}
        ip, name = self._ip(), str(d.get("user") or "").strip().lower()
        if not signup_on():
            raise Fail(403, "Asking for access is turned off on this Pi.")
        if not self._https():
            raise Fail(403, "Ask for access over https:// only.")
        if not USER_RE.match(name):
            raise Fail(400, "A name starts with a letter and holds only letters, digits, dots, dashes and underscores (at most 32).")
        if name in USER_TAKEN:
            raise Fail(400, '"%s" can\'t be used as a name here. Choose another.' % name)
        pw_check(d.get("password"))
        wait = locked_for(ip)
        if wait > 0:
            raise Fail(429, "Too many tries from this device. Try again in %d s." % (int(wait) + 1), retry=int(wait) + 1)
        now = time.time()
        with req_lock:
            req_tries[:] = [x for x in req_tries if now - x[0] < 3600]
            rs = req_load()
            if (sum(1 for x in req_tries if x[1] == ip) >= REQ_TRIES or len(req_tries) >= REQ_TRIES_ALL or len(rs) >= REQ_MAX
                    or sum(1 for r in rs if r["ip"] == ip) >= REQ_MAX_IP):
                raise Fail(429, "There are too many requests waiting already. Ask the Pi's owner to look at them, or try again later.")
            req_tries.append([now, ip])
        if not login_gate.acquire(timeout=10):
            raise Fail(429, "Busy. Try again in a few seconds.", retry=5)
        try:
            h = new_hash(d["password"])
        finally:
            login_gate.release()
        kind, dev = self._act_kind(), _act_device(self.headers.get("User-Agent", ""))
        with req_lock:
            req_save((req_load() + [dict(id=secrets.token_hex(8), name=name, t=int(now), ip=ip[:64], dev=("%s, %s" % (kind, dev))[:80], **h)])[:REQ_MAX])
        self._act_body = {"name": name}
        log("account requested from", ip)
        return self._json(200, {"ok": True})

    def _share_folder(self, d, sess):
        """Before a folder is given to a guest: may it be, is it there, and can the service's user read and write it (guests
        get no more than that user has)? {make: true} makes it, as that user."""
        self._act_body = {}
        if not may(sess, "admin"):
            raise Fail(403, "Only someone who may unlock admin mode can do that.", noAdmin=True)
        parts = clean_rel(d.get("p"))
        share_ok(parts)
        me = user_name(os.getuid())
        if d.get("make") is True:
            for i in range(1, len(parts) + 1):
                fd = open_dir(parts[:i - 1])
                try:
                    os.mkdir(parts[i - 1], 0o775, dir_fd=fd)
                except FileExistsError:
                    pass
                except OSError as e:
                    raise Fail(403, "/%s couldn't be made as %s: %s. Make it in Files with admin mode unlocked, and give it to %s."
                               % (rel_str(parts[:i]), me, os_msg(e), me))
                finally:
                    os.close(fd)
        try:
            fd = open_dir(parts)
        except Fail as e:
            if e.code == 404:
                return self._json(200, {"path": rel_str(parts), "missing": True})
            raise
        try:
            if not os.access(".", os.R_OK | os.X_OK, dir_fd=fd):
                raise Fail(403, "%s, the user Pi-Manager runs as, can't open that folder." % me)
            return self._json(200, {"path": rel_str(parts), "missing": False, "write": os.access(".", os.W_OK | os.X_OK, dir_fd=fd), "me": me})
        finally:
            os.close(fd)

    def _settings(self, sess):
        idle, hours, days = sess_cfg()
        d = {"me": {"name": sess.get("user") or "", "admin": may(sess, "admin"), "terminal": may(sess, "terminal")},
             "session": {"idle": idle, "hours": hours, "days": days}, "sshKeep": ssh_keep(), "pwMin": PW_MIN, "helper": os.path.exists(CFG["admin_socket"]), "updates": check_info(),
             "linux": user_name(os.getuid()), "remembered": bool(sess.get("remember"))}
        if may(sess, "admin"):
            now = time.time()
            with lock:
                on = {}
                for s in sessions.values():
                    u = account(s.get("user") or "")     # (one left from an earlier password, or an earlier user of that name, is dead)
                    if u and s.get("ver") == u["salt"] and s.get("exp", 0) > now and (s.get("remember") or not idle or now - s.get("last", 0) <= idle):
                        on[s.get("user") or ""] = on.get(s.get("user") or "", 0) + 1
            d["users"] = [{"name": k, "admin": "folder" not in v and v.get("admin") is True, "terminal": "folder" not in v and v.get("terminal") is True,
                           "guest": {"folder": str(v["folder"]), "write": v.get("write") is True, "ok": bool(guest({"user": k})["parts"])} if "folder" in v else None, "created": v.get("created"),
                           "changed": v.get("changed"), "devices": on.get(k, 0)} for k, v in sorted(users().items())]
            d["requests"] = [{"id": r["id"], "name": r["name"], "t": r["t"], "ip": r["ip"], "dev": r["dev"], "taken": r["name"] in users()} for r in req_load()]
            d["signup"] = _conf_json(SETTINGS_FILE).get("signup") is not False
        return self._json(200, d)

    def _own_password(self, sess):
        """Anyone signed in can change their own password, with the current one: the root helper checks it and writes the
        new hash. Every other device signed in to the account is signed out; this one stays."""
        d = self._body_json()
        self._act_body = {}
        pw_check(d.get("new"))
        if d.get("new") == d.get("current"):
            raise Fail(400, "The new password is the same as the current one.")
        body = json.dumps({"current": d.get("current"), "new": d.get("new")}).encode()
        with lock:
            sess["elev_grace"] = time.time() + 60
        try:
            c = self._admin_conn(self.path, "POST", len(body), {"X-PFM-User": sess.get("user") or "-"})
            try:
                c.send(body)
                r = c.getresponse()
                res = json.loads(r.read() or b"{}")
            except (OSError, ValueError, http.client.HTTPException):
                raise Fail(503, "The password couldn't be changed: the root helper (pi-manager-admin) didn't answer.")
            finally:
                c.close()
            if r.status == 200:
                rec = account(sess.get("user") or "")
                if rec:
                    with lock:
                        sess["ver"] = rec["salt"]
                    save_sessions()
        finally:
            with lock:
                sess.pop("elev_grace", None)
        if r.status != 200:
            raise Fail(r.status, res.get("error", "The password couldn't be changed."), **{k: v for k, v in res.items() if k in ("retry", "wrong")})
        log("sign-in password changed from", self._ip())
        return self._json(200, {"ok": True})

    def _to_admin(self, sess, elev=True):
        n = self._clen()
        self._root = bool(elev)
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
            if r.status < 300 and r.getheader("X-PFM-Note"):
                try:
                    self._note = json.loads(r.getheader("X-PFM-Note"))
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
                    raise Fail(429, "Too many wrong admin passwords. Try again in %d s." % (int(wait) + 1), retry=int(wait) + 1, wrong=True)
                if password_ok(d.get("password"), rec):
                    with lock:
                        admin_fails.pop(ip, None)
                    t = secrets.token_urlsafe(32)
                    once = d.get("once") is True     # asked for by a pop-up: one change, then the page locks it again
                    system = d.get("system") is True  # the extra unlock for the system drives: always for one change
                    asked = d.get("ask") is True and not system      # for one of ASK_ALWAYS
                    if system or asked:               # (one backup or one Apply), used up by it (see _admin_api)
                        once = True
                    exp = time.time() + (ONCE_SECONDS if once else ADMIN_MINUTES * 60)
                    with lock:
                        elev_tokens[_th(t)] = exp
                        for k in [k for k in sys_tokens if k not in elev_tokens]:
                            sys_tokens.discard(k)
                        if system:
                            sys_tokens.add(_th(t))
                        if asked:
                            ask_tokens[_th(t)] = ""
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
                raise Fail(429, "Wrong admin password. Admin unlock is locked for %d s." % (int(wait) + 1), retry=int(wait) + 1, wrong=True)
            raise Fail(403, "Wrong admin password.", wrong=True)
        if ep == "term/spawn" and m == "POST":
            return self._term_spawn_root()          # (checks admin mode for root shells itself)
        if ep == "settings/password" and m == "POST":
            return self._set_password()             # (checks the current password itself)
        if ep in ("storage", "disk/layout", "image/status", "image/cancel", "image/dismiss", "ventoy/info", "ventoy/disk", "versions/job", "versions/checknow", "storage/power", "net/state", "net/job", "ssh", "ssh/key/public", "ssh/preview") and not elev_ok(self.headers.get("X-PFM-Elev", "")):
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
        if ep not in ASK_ALWAYS or (m not in ("GET", "HEAD")) != (ep != "ssh/key/get"):
            return self._dispatch(ep)
        return ask_once(t, ep + ("?" + self._q("id") if ep == "ssh/key/get" else ""), lambda: self._dispatch(ep))

    def _set_password(self):
        """Root side of _own_password. The name comes from the signed-in service, the only one this socket answers."""
        d = self._body_json()
        name = self.headers.get("X-PFM-User", "")
        name = "" if name == "-" else name
        ip = "pw|" + self._ip()
        pw_check(d.get("new"))
        if not login_gate.acquire(timeout=10):
            raise Fail(429, "Busy. Try again in a few seconds.", retry=5)
        try:
            wait = locked_for(ip)
            if wait > 0:
                raise Fail(429, "Too many wrong passwords. Try again in %d s." % (int(wait) + 1), retry=int(wait) + 1, wrong=True)
            rec = account(name)
            if not rec:
                raise Fail(404, "That account doesn't exist any more.")
            if not password_ok(d.get("current"), rec):
                note_fail(ip)
                log("wrong current password (changing it) from", self._ip())
                time.sleep(0.5 + secrets.randbelow(500) / 1000.0)
                raise Fail(403, "The current password is wrong.", wrong=True)
            with lock:
                fails.pop(ip, None)
            new = new_hash(d["new"])
            if name:
                u = dict(_conf_json(USERS_FILE))
                u[name] = dict(u[name], changed=int(time.time()), **new)
                conf_write(USERS_FILE, u)
            else:
                conf_write(CFG["auth_file"], new)
        finally:
            login_gate.release()
        log("admin: sign-in password changed from", self._ip())
        return self._json(200, {"ok": True})

    # -- settings (root side, with admin mode)
    def _need_root(self, what):
        if not ADMIN:
            raise Fail(403, "Unlock admin to %s." % what, admin=True)

    def api_user_add(self, d):
        self._need_root("add a user")
        name = str(d.get("name") or "").strip().lower()
        if not USER_RE.match(name):
            raise Fail(400, "A name starts with a letter and holds only letters, digits, dots, dashes and underscores (at most 32).")
        if name in USER_TAKEN:
            raise Fail(400, '"%s" can\'t be used as a name here. Choose another.' % name)
        pw_check(d.get("password"))
        more = self._guest_rec(d) if d.get("folder") is not None else {"admin": d.get("admin") is True, "terminal": d.get("terminal") is True}
        with login_gate:
            u = dict(_conf_json(USERS_FILE))
            if name in u:
                raise Fail(409, "There already is a user called %s." % name)
            if len(u) >= USERS_MAX:
                raise Fail(400, "There can be %d users at most." % USERS_MAX)
            u[name] = dict(new_hash(d["password"]), created=int(time.time()), **more)
            conf_write(USERS_FILE, u)
        return self._json(200, {"ok": True})

    def _guest_rec(self, d):
        """What makes an account a guest's: the one folder, and whether they may change what's in it."""
        parts = _clean_rel(d.get("folder"))
        share_ok(parts)
        os.close(open_dir(parts))                        # it's there, and not reached through a link
        return {"folder": rel_str(parts), "write": d.get("write") is True, "admin": False, "terminal": False}

    def api_user_approve(self, d):
        """Someone asked for access on the sharing page: a guest account with the password they chose, for one folder."""
        self._need_root("approve an account")
        r = next((r for r in req_load() if r["id"] == str(d.get("id") or "") and r["name"] == str(d.get("name") or "")), None)
        if not r:
            raise Fail(404, "That request isn't there any more.")
        name, more = r["name"], self._guest_rec(d)
        if name in USER_TAKEN:
            raise Fail(400, '"%s" can\'t be used as a name here.' % name)
        with login_gate:
            u = dict(_conf_json(USERS_FILE))
            if name in u:
                raise Fail(409, "There already is a user called %s. Decline this request, and ask them to choose another name." % name)
            if len(u) >= USERS_MAX:
                raise Fail(400, "There can be %d users at most." % USERS_MAX)
            u[name] = {"algo": "pbkdf2_sha256", "iter": r["iter"], "salt": r["salt"], "hash": r["hash"], "created": int(time.time())}
            u[name].update(more)
            conf_write(USERS_FILE, u)
        return self._json(200, {"ok": True})

    def _user_change(self, d, fn):
        name = str(d.get("name") or "")
        with login_gate:
            u = dict(_conf_json(USERS_FILE))
            if name not in u:
                raise Fail(404, "There is no user called %s any more." % name[:40])
            fn(u, name)
            conf_write(USERS_FILE, u)
        return self._json(200, {"ok": True})

    def api_user_delete(self, d):
        self._need_root("remove a user")
        return self._user_change(d, lambda u, n: u.pop(n))

    def api_user_password(self, d):
        self._need_root("give a user a new password")
        pw_check(d.get("password"))
        return self._user_change(d, lambda u, n: u.update({n: dict(u[n], changed=int(time.time()), **new_hash(d["password"]))}))

    def api_user_rights(self, d):
        self._need_root("change what a user may do")

        def change(u, n):                                # a guest stays a guest: only their folder and what they may do in it
            u[n] = dict(u[n], **(self._guest_rec(d) if "folder" in u[n] else {"admin": d.get("admin") is True, "terminal": d.get("terminal") is True}))
        return self._user_change(d, change)

    def api_settings_session(self, d):
        self._need_root("change this setting")
        new = dict(_conf_json(SETTINGS_FILE))
        if "ssh_keep" in d:
            v = d["ssh_keep"]
            if not isinstance(v, int) or isinstance(v, bool) or not SSH_KEEP_MIN <= v <= SSH_KEEP_MAX:
                raise Fail(400, "The time for a new private key can be from 1 minute to 24 hours.")
            new["ssh_keep"] = v
        for k, lo, hi, w in (("idle", 60, 7 * 86400, "idle time"), ("hours", 1, 720, "number of hours"), ("days", 1, 365, "number of days")):
            if k not in d:
                continue
            v = d[k]
            if not isinstance(v, int) or isinstance(v, bool) or not (lo <= v <= hi or (k == "idle" and v == 0)):
                raise Fail(400, "That %s isn't possible." % w)
            new[k] = v
        if isinstance(d.get("signup"), bool):
            new["signup"] = d["signup"]
        if "updates" in d:
            u = d["updates"]
            if not isinstance(u, dict) or _sched(u) != u:
                raise Fail(400, "That time for looking for updates isn't possible.")
            new["updates"] = dict(u, since=int(time.time()))
        conf_write(SETTINGS_FILE, new)
        return self._json(200, {"ok": True})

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
                  "ventoy/info": self.api_ventoy_info, "ventoy/disk": self.api_ventoy_disk, "sdimg/info": self.api_sdimg_info, "sdimg/layout": self.api_sdimg_layout, "isoimager/info": self.api_isoimg_info,
                  "versions/check": self.api_versions_check, "versions/job": self.api_versions_job, "versions/checknow": self.api_versions_checknow, "versions/changes": self.api_versions_changes,
                  "net/state": self.api_net_state, "net/job": self.api_net_job, "storage/power": self.api_disk_power, "ssh": self.api_ssh, "ssh/backup/get": self.api_ssh_backup_get,
                  "ssh/key/get": self.api_ssh_key_get, "ssh/key/public": self.api_ssh_key_public}.get(ep)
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
                  "versions/update": self.api_versions_update, "versions/install": self.api_versions_install, "versions/checknow": self.api_versions_checknow, "versions/isoimager": self.api_versions_isoimager,
                  "versions/ventoy": self.api_versions_ventoy, "versions/self": self.api_versions_self, "net/fix": self.api_net_fix, "net/rule": self.api_net_rule,
                  "settings/users/add": self.api_user_add, "settings/users/approve": self.api_user_approve, "settings/users/delete": self.api_user_delete, "settings/users/password": self.api_user_password,
                  "ssh/apply": self.api_ssh_apply, "ssh/preview": self.api_ssh_preview, "ssh/reset": self.api_ssh_reset, "ssh/key/add": self.api_ssh_key_add, "ssh/key/delete": self.api_ssh_key_delete,
                  "ssh/key/make": self.api_ssh_key_make, "ssh/key/done": self.api_ssh_key_done, "ssh/key/forget": self.api_ssh_key_forget,
                  "ssh/backup/make": self.api_ssh_backup_make, "ssh/backup/restore": self.api_ssh_backup_restore, "ssh/backup/delete": self.api_ssh_backup_delete,
                  "settings/users/rights": self.api_user_rights, "settings/session": self.api_settings_session,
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
        if not may(sess, "terminal"):
            self._drain()
            raise Fail(404, "Your account may not use the Terminal. Someone with the main account can allow it under Settings, Users.", off=True)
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
            ip, ua = self._ip(), self.headers.get("User-Agent", "")
            scope = ip_scope(ip)
            ctx = {"ip": ip, "net": scope, "host": act_host(ip) if ip and scope == "local" else "", "dev": _act_device(ua),
                   "kind": self._act_kind(), "who": act_who(sess["csrf"]), "user": self._who_name(sess.get("user"))}
            mark = secrets.token_hex(8)
            bash = os.path.basename(_login_shell(pwd.getpwuid(0 if root else os.getuid()))) == "bash"
            told = " Commands are listed in Activity." if bash else ""
            if root:
                if not elev_left(sess):
                    raise Fail(403, "A root terminal needs admin mode. Unlock admin first.", admin=True)
                fd, hold, how = self._term_spawn_via_admin(sess, cols, rows, cwd, mark=mark)
                t = Term(fd, sk, True, hold=hold, how=how, mark=mark, ctx=ctx)
                if told:
                    t.add(("\x1b[2mRoot terminal on %s.%s\x1b[0m\r\n" % (socket.gethostname(), told)).encode())
                term_start(t)
                log("root terminal opened from", self._ip())
            else:
                pw = pwd.getpwuid(os.getuid())
                t = None
                if os.path.exists(CFG["admin_socket"]):
                    # started by the admin helper as its own systemd unit, outside this service's
                    # restrictions, so sudo works like it does over SSH
                    try:
                        fd, hold, how = self._term_spawn_via_admin(sess, cols, rows, cwd, user=True, mark=mark)
                        t = Term(fd, sk, False, hold=hold, how=how, mark=mark, ctx=ctx)
                    except Fail as f:
                        log("terminal: the admin helper couldn't start it (%s); starting it here instead" % f.msg)
                if t is None:
                    try:
                        fd, proc = _spawn_here(os.getuid(), cwd, cols, rows, mark)
                    except OSError as e:
                        raise Fail(500, "Couldn't start a shell: " + os_msg(e) + ".")
                    t = Term(fd, sk, False, proc=proc, how="here", mark=mark, ctx=ctx)
                hint = "\x1b[2mTerminal on %s as %s.%s" % (socket.gethostname(), pw.pw_name, told)
                if t.how == "here" and _nnp():
                    hint += " sudo can't work in this one (the admin helper isn't running); a root terminal needs admin unlock."
                t.add((hint + "\x1b[0m\r\n").encode())
                term_start(t)
            t.cols, t.rows = cols, rows
            self._note = {"root": root, "dir": t.cwd, "shell": "" if bash else os.path.basename(_login_shell(pwd.getpwuid(0 if root else os.getuid())))}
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
            self._act = "Closed terminal %d" % t.n
            self._note = {"root": t.root, "n": t.n, "open": time.time() - t.started}
            if not t.alive:
                self._note = None                            # it had ended by itself, and that is in the log already
            term_close(t)
            with lock:
                terms.pop(t.id, None)
            return self._json(200, {"ok": True})
        raise Fail(404, "Unknown request.")

    def _term_spawn_via_admin(self, sess, cols, rows, cwd, user=False, mark=""):
        body = json.dumps({"cols": cols, "rows": rows, "cwd": cwd, "user": user, "mark": mark}).encode()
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
        mark = d.get("mark") if MARK_RE.match(str(d.get("mark") or "")) else ""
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
                env = _shell_env(pw, mark)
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
            m, proc = _spawn_here(uid, cwd, cols, rows, mark)   # no systemd: runs inside this helper's restrictions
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

    # -- SSH
    def api_ssh(self):
        return self._json(200, ssh_state())

    def api_ssh_apply(self, d):
        self._need_root("change the SSH settings")
        ask = d.get("set")
        if not tool("sshd"):
            raise Fail(404, "The SSH server (openssh-server) isn't installed on the Pi.")
        new = ssh_merge(ask)
        if ask.get("PasswordAuthentication") == "no" and d.get("untried") is not True:
            eff, used = _ssh_effective(), ssh_used()
            keys = [(p.pw_name, k["fp"]) for p in _ssh_accounts() if "key" in ssh_ways(eff).get(p.pw_name, []) for k in _ssh_keys(p)]
            if eff.get("passwordauthentication") == "yes" and keys and not any(k in used for k in keys):
                raise Fail(409, "No key has been used to sign in over SSH yet, as far as the Pi's log goes back. Sign in with your key once first: "
                                "if it doesn't work, you couldn't get in over SSH any more.", untried=True)
        backup, msg = ssh_change(ssh_apply(new), "before-change", d.get("sure") is True)
        log("admin: SSH settings changed from", self._ip())
        return self._json(200, {"ok": True, "message": msg, "backup": backup})

    def api_ssh_preview(self, d):               # (changes nothing)
        if not ADMIN:
            raise Fail(503, "The root helper (pi-manager-admin) isn't running, so this can't be worked out.")
        if not tool("sshd"):
            raise Fail(404, "The SSH server (openssh-server) isn't installed on the Pi.")
        new = ssh_merge(d.get("set"))
        return self._json(200, {"file": SSH_DROP, "old": _read(SSH_DROP), "new": ssh_text(new),
                                "main": SSH_MAIN, "mainAdd": ssh_main_add(_read(SSH_MAIN)).strip() if new else ""})

    def api_ssh_reset(self, d):
        self._need_root("change the SSH settings")
        backup, msg = ssh_change(ssh_apply({}), "before-change", d.get("sure") is True)
        return self._json(200, {"ok": True, "message": msg, "backup": backup})

    def api_ssh_key_add(self, d):
        self._need_root("add an SSH key")
        with ssh_lock:
            text = d.get("key")
            if d.get("saved"):                           # one of the saved ones instead of a pasted one
                k = ssh_public(str(d["saved"]))
                if not k:
                    raise Fail(404, "That key isn't on the Pi any more.")
                text = k["pub"]
            k = ssh_key_add(str(d.get("user") or ""), text)
        self._note = {"fp": k["fp"], "comment": k["comment"]}
        return self._json(200, {"ok": True, "fp": k["fp"], "comment": k["comment"]})

    def api_ssh_key_delete(self, d):
        self._need_root("remove an SSH key")
        with ssh_lock:
            c = ssh_key_delete(str(d.get("user") or ""), str(d.get("fp") or ""), d.get("sure") is True)
        return self._json(200, {"ok": True, "fp": str(d.get("fp"))[:80], "comment": c})

    def api_ssh_key_forget(self, d):
        self._need_root("change the saved SSH keys")
        with ssh_lock:
            k = ssh_forget(str(d.get("fp") or ""))
        return self._json(200, {"ok": True, "fp": k["fp"], "comment": k["comment"]})

    def api_ssh_key_make(self, d):
        self._need_root("make an SSH key")
        with ssh_lock:
            f = ssh_key_make(str(d.get("user") or ""), str(d.get("kind") or ""), d.get("label"), d.get("phrase"))
        self._note = {"fp": f["fp"], "comment": f["comment"]}
        log("admin: SSH key made from", self._ip())
        return self._json(200, {"ok": True, "id": f["id"], "fp": f["fp"], "comment": f["comment"]})

    def api_ssh_key_get(self):
        self._need_root("download a private SSH key")
        ssh_fresh()
        f = _ssh_fresh.get(self._q("id"))
        if not f:
            raise Fail(404, "That private key isn't on the Pi any more. Remove its public half from the list and make a new one.")
        self._note = {"user": f["user"], "fp": f["fp"], "comment": f["comment"]}
        self._headers(200, "application/octet-stream", len(f["key"]), {"Content-Disposition": 'attachment; filename="%s-private"' % f["file"]})
        if self.command != "HEAD":
            self.wfile.write(f["key"])
            f["got"] = True

    def api_ssh_key_public(self):                # (no secret: it only says which private key fits, so it needs no unlocked admin mode)
        ssh_fresh()
        if not ADMIN:                          # (the service can't read other accounts' keys)
            raise Fail(503, "The root helper (pi-manager-admin) isn't running, so the key can't be read.")
        k = ssh_public(self._q("fp"))
        if not k:
            raise Fail(404, "That key isn't on the Pi any more.")
        self._note = {"fp": k["fp"], "comment": k["comment"]}
        b = (k["pub"] + "\n").encode()
        self._headers(200, "application/octet-stream", len(b), {"Content-Disposition": 'attachment; filename="%s-public"' % ssh_file(k["comment"])})
        if self.command != "HEAD":
            self.wfile.write(b)

    def api_ssh_key_done(self, d):
        self._need_root("delete a private SSH key")
        with ssh_lock:
            f = _ssh_fresh.get(str(d.get("id") or ""))
            if not f:
                raise Fail(404, "That private key isn't on the Pi any more.")
            if d.get("drop") is True:                    # not wanted after all: the public half goes too
                try:
                    ask_once(self.headers.get("X-PFM-Elev", ""), "ssh/key/delete", lambda: ssh_key_delete(f["user"], f["fp"], d.get("sure") is True))
                except Fail as e:
                    if e.code != 404:
                        raise
                try:
                    ssh_forget(f["fp"])
                except Fail:
                    pass
            _ssh_fresh.pop(d["id"], None)
        return self._json(200, {"ok": True, "user": f["user"], "fp": f["fp"], "comment": f["comment"]})

    def _ssh_name(self, n):
        n = str(n or "")
        if not SSH_BK_RE.match(n):
            raise Fail(400, "That isn't a backup of the SSH settings.")
        return n

    def api_ssh_backup_make(self, d):
        self._need_root("back up the SSH settings")
        with ssh_lock:
            return self._json(200, {"ok": True, "name": ssh_backup()})

    def api_ssh_backup_restore(self, d):
        self._need_root("restore the SSH settings")
        backup, msg = ssh_restore(self._ssh_name(d.get("name")), d.get("sure") is True)
        return self._json(200, {"ok": True, "message": msg, "backup": backup, "name": d["name"]})

    def api_ssh_backup_delete(self, d):
        self._need_root("delete a backup of the SSH settings")
        n = self._ssh_name(d.get("name"))
        try:
            os.unlink(os.path.join(SSH_BACKUPS, n))
        except FileNotFoundError:
            raise Fail(404, "That backup isn't there any more.")
        return self._json(200, {"ok": True, "name": n})

    def api_ssh_backup_get(self):
        self._need_root("download a backup of the SSH settings")
        n = self._ssh_name(self._q("name"))
        try:
            with open(os.path.join(SSH_BACKUPS, n), "rb") as fh:
                b = fh.read(8 << 20)
        except FileNotFoundError:
            raise Fail(404, "That backup isn't there any more.")
        self._note = {"size": len(b)}
        self._headers(200, "application/octet-stream", len(b), {"Content-Disposition": 'attachment; filename="%s"' % n})
        if self.command != "HEAD":
            self.wfile.write(b)

    # -- storage
    def api_disk_power(self):
        return self._json(200, {"disks": disk_power() if ADMIN else {}})

    def api_storage(self):
        return self._json(200, {"disks": disks(), "tools": fs_tools(), "fsNames": FS_NAMES, "labelMax": LABEL_MAX,
                                "flags": FLAGS, "root": ADMIN, "busy": dict(disk_busy), "applied": dict(applied), "bootCopy": boot_from_copy(),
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
        _claim(disk["name"], "a partition is being mounted")     # (never while something else works on the drive)
        try:
            return self._mount(disk, d)
        finally:
            _release(disk["name"])

    def _mount(self, disk, d):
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
        _claim(disk["name"], "a partition is being unmounted")
        try:
            _unmount_all({"name": disk["name"], "mounts": [], "parts": [p]})
        finally:
            _release(disk["name"])
        log("admin: unmounted", p["path"], "from", self._ip())
        return self._json(200, {"ok": True})

    def api_storage_eject(self, d):
        disk = disk_for_change(d, destructive=False)
        near = [n for n in _same_device(disk["name"]) if n in disk_busy]
        if near:
            raise Fail(409, "%s is in the same device (a card reader or dock), and it's busy: %s. Switching %s off would cut that off, so "
                            "wait for it to finish." % (near[0], disk_busy[near[0]], disk["name"]))
        disk = _take(disk, "being removed", quiet=False, use="removed")
        try:
            run_root(["sync"], ok=None, timeout=None)
            _not_in_use(disk, "removed")
            _still(disk["name"])
            powered = False
            others = [n for n in _same_device(disk["name"]) if _users_of({"name": n})]
            if disk["kind"] in ("usb", "sata", "disk") and not others:
                if tool("udisksctl"):
                    powered = run_root(["udisksctl", "power-off", "-b", disk["path"], "--no-user-interaction"], ok=None)[0] == 0
                if not powered and os.path.exists("/sys/block/%s/device/delete" % disk["name"]):
                    powered = run_root(["sh", "-c", 'echo 1 > "/sys/block/$1/device/delete"', "sh", disk["name"]], ok=None)[0] == 0
        finally:
            _release(disk["name"])
        log("admin: safely removed", disk["path"], "from", self._ip())
        return self._json(200, {"ok": True, "poweredOff": powered, "others": others})

    # -- partition manager
    def api_disk_layout(self):
        disk = disk_for_change({"dev": self._q("dev"), "fp": self._q("fp")}, destructive=False, sys=True, read=True)
        return self._json(200, dict(parted_info(disk["path"]), flagNames=FLAGS))

    def _change(self, d, what, fn):
        disk = _take(disk_for_change(d), what)
        try:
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
        disk = _take(disk_for_change(d, destructive=False), "changing a flag", quiet=False, unmount=False)
        try:
            pm_op(disk, dict(d, op="flag"))
        finally:
            _release(disk["name"])
        log("admin: flag", d.get("flag"), "on" if d.get("on") else "off", "for", disk["path"], d.get("partn"), "from", self._ip())
        return self._json(200, {"ok": True})

    def api_disk_apply(self, d):
        """The Partition Manager's queue, like GParted: every change in order, after one confirmation. Stops at the first
        one that fails and says how many were done. The numbers are the page's: a new partition's is the one it guessed."""
        ops = d.get("ops")
        if not isinstance(ops, list) or not 1 <= len(ops) <= 40 or any(not isinstance(o, dict) or o.get("op") not in PM_OPS for o in ops):
            raise Fail(400, "Bad request.")
        rid = str(d.get("id") or "") if re.match(r"^[0-9a-f]{8,32}\Z", str(d.get("id") or "")) else None
        disk = _take(disk_for_change(d), "applying %d change%s" % (len(ops), "" if len(ops) == 1 else "s"))
        # Which partition each number on the page means, by where it starts: on an MBR drive, deleting partition 5 makes
        # 6 into 5, so a number alone would point at the wrong one after that.
        done, where, results = 0, {p["partn"]: p["start"] for p in disk["parts"]}, []
        try:
            for o in ops:
                o = dict(o)
                try:
                    cur = find_disk(disk["name"])
                    if not cur:
                        raise Fail(404, "the drive went away.")
                    _still(disk["name"])                 # (never on with the next change on another drive)
                    if cur["protect"]:
                        raise Fail(403, "%s can't be changed any more: %s." % (cur["name"], cur["protect"]))
                    _unmount_all(cur)                    # something may have mounted a new partition meanwhile
                    if "partn" in o:
                        try:
                            n = int(o["partn"])
                        except (TypeError, ValueError):
                            raise Fail(400, "Bad request.")
                        o["partn"] = next((p["partn"] for p in cur["parts"] if p["start"] == where.get(n)), None)
                        if o["partn"] is None:
                            raise Fail(404, "That partition isn't there any more.", refresh=True)
                    r = pm_op(cur, o) or {}
                except Fail as f:
                    f.extra.update(done=done, step=done + 1)
                    f.msg = "Change %d of %d (%s) failed: %s" % (done + 1, len(ops), PM_OPS[o["op"]], f.msg)
                    raise
                if o["op"] == "table":
                    where = {}
                elif o["op"] == "delete":
                    where.pop(n, None)
                elif o["op"] == "create" and "want" in o:
                    try:
                        where[int(o["want"])] = r.get("start")
                    except (TypeError, ValueError):
                        pass
                results.append(r)
                done += 1
                log("admin: partition queue", "%d/%d" % (done, len(ops)), PM_OPS[o["op"]], disk["path"], "from", self._ip())
            _applied(rid, status=200, done=done)
        except Fail as f:
            _applied(rid, status=f.code, error=f.msg, done=done)
            raise
        except BaseException:
            _applied(rid, status=500, error="It stopped before it was finished.", done=done)
            raise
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
        if j.get("nostop") and j["state"] == "running" and j.get("op") in ("shrink", "expand"):
            raise Fail(409, "The image is being changed right now, and stopping half-way would damage it. Try again when this step is done.")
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
            if _on_disk(iso, disk):
                raise Fail(400, "The ISO is on %s itself, which would be erased. Copy it to another drive first." % disk["name"], noAdmin=True)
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
                if _on_disk(iso, disk2):
                    raise Fail(400, "The ISO is on %s itself. Choose the drive it was written to." % disk2["name"], noAdmin=True)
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
        if op == "backup":
            _claim(disk["name"], "ISOImager is using it")          # a CD or DVD drive: only read
        elif disk or disk2:                              # (it keeps desktops from mounting the stick itself)
            _take(disk or disk2, "ISOImager is using it", quiet=False, use="used")
        argv = [op] + opts + ["--"] + pos
        jid = secrets.token_hex(8)
        j = dict({"id": jid, "kind": "isoimager", "op": op, "dev": disk and disk["name"], "dev2": disk2 and disk2["name"], "src": src,
                  "dest": dest, "state": "running", "phase": "Starting…", "done": 0, "total": 0, "written": 0, "speed": 0, "steps": 0,
                  "warnings": [], "error": None, "verify": False, "sha256": None, "cancel": False, "log": "", "pct": None,
                  "unit": "pfm-isoimager-" + jid, "started": time.time(), "ended": None, "argv": argv}, **extra)
        with lock:
            image_prune(time.time())
            images[jid] = j
        _watch_drive(j)
        log("admin: isoimager", op, src, "from", self._ip())
        threading.Thread(target=isoimg_run, args=(j,), daemon=True).start()
        return self._json(200, image_job_public(j))

    # -- SD Imager
    def api_sdimg_info(self):
        return self._json(200, sdimg_info())

    def api_sdimg_layout(self):
        """The partitions in an image, with what's used and free in each. Only reads the file, with your own rights to it."""
        _img, parts = _sdimg_file(self._q("p"), (".img",), "an image")
        with Entry(parts) as en:
            fd = os.open(en.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=en.dfd)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise Fail(400, "That isn't a regular file.")
                t, vfs, fst = img_layout(fd), os.fstatvfs(en.dfd), folder_fstype(en.dfd)
                last = t["parts"][-1]
                grows = last["can"] == "both" and ext_grows(fd, last["start"])
            finally:
                os.close(fd)
        keep = ("n", "start", "size", "fs", "label", "name", "id", "uuid", "used", "free", "min", "can", "why", "dirty")
        return self._json(200, {"p": rel_str(parts), "name": parts[-1], "size": t["size"], "table": t["table"], "fp": t["fp"], "why": t["why"], "grows": grows,
                                "parts": [{k: p[k] for k in keep} for p in t["parts"]],
                                "room": {"free": vfs.f_bavail * vfs.f_frsize, "sparse": fst in SD_SPARSE_FS, "fat32": fst in ("vfat", "msdos")}})

    def _img_sizes(self, d):
        z = d.get("sizes") or {}
        try:
            z = {int(k): int(v) for k, v in z.items()}
        except (AttributeError, TypeError, ValueError):
            raise Fail(400, "Bad request.")
        if len(z) > 128 or any(not 0 < k < 1025 or not 0 < v < 1 << 50 for k, v in z.items()):
            raise Fail(400, "Bad request.")
        return z

    def api_sdimg_start(self, d):
        if not ADMIN:
            raise Fail(403, "SD Imager needs admin mode. Unlock admin first.")
        op = str(d.get("op") or "")
        if op not in SDIMG_OPS:
            raise Fail(400, "Unknown job.")
        miss = sdimg_info()["missing"]
        if miss:
            raise Fail(501, "SD Imager needs %s, which %s installed on the Pi. Install it from the dashboard (Versions)." % (
                " and ".join(miss), "isn't" if len(miss) == 1 else "aren't"), noAdmin=True)
        spec, disk, disk2, src, dest = {"op": op, "autoexpand": bool(d.get("autoexpand"))}, None, None, "", None
        if op == "backup":
            disk = _sdimg_disk(d, write=False)
            folder = clean_rel(d.get("p"))
            name = clean_name(str(d.get("name") or ""))
            if not name.lower().endswith(".img"):
                raise Fail(400, "The backup's name should end in .img.")
            fd = open_dir(folder)
            st = os.fstat(fd)
            os.close(fd)
            if _on_disk(os.path.join(ROOT, *folder), disk):
                raise Fail(400, "That folder is on the card itself, and a card can't be backed up onto itself. Choose a folder on another drive.", noAdmin=True)
            comp = str(d.get("compress") or "")
            if comp and comp not in SD_COMP:
                raise Fail(400, "Compression should be none, gz, xz or zstd.")
            if comp and not tool(SD_COMP[comp][0]):
                raise Fail(501, "%s isn't installed on the Pi. Choose another way to compress." % SD_COMP[comp][0], noAdmin=True)
            spec.update(out=folder + [name], extra=_sdimg_extra(d), compress=comp, compare=bool(d.get("compare", True)),
                        overwrite=bool(d.get("overwrite")), uid=st.st_uid, gid=st.st_gid)
            src, dest = disk["name"], "/" + "/".join(folder + [name]) + (SD_COMP[comp][1] if comp else "")
            if not d.get("overwrite") and os.path.lexists(os.path.join(ROOT, *dest.strip("/").split("/"))):
                raise Fail(409, "%s is already there. Choose another name, or tick Replace." % dest.split("/")[-1], noAdmin=True)
        elif op == "restore":
            _img, parts = _sdimg_file(d.get("img"), SDIMG_IMG_EXT, "an image")
            disk = _sdimg_disk(d, write=True)
            if _on_disk(_img, disk):
                raise Fail(400, "The image is on %s itself, which would be erased. Copy it to another drive first." % disk["name"], noAdmin=True)
            spec.update(img=parts, expand=bool(d.get("expand", True)), verify=bool(d.get("verify", True)))
            src, dest = "/" + "/".join(parts), disk["name"]
        elif op in ("shrink", "expand", "edit"):
            img, parts = _sdimg_file(d.get("img"), (".img",), "an image")
            with lock:
                if any(img in (j.get("img"), j.get("out")) and j["state"] == "running" for j in images.values()):
                    raise Fail(409, "Another job is using that image.")
            st = os.stat(img if op == "edit" else os.path.dirname(img), follow_symlinks=False)
            spec.update(img=parts, uid=st.st_uid, gid=st.st_gid)
            fp = str(d.get("fp") or "")
            if fp and not re.match(r"^[0-9a-f]{32}\Z", fp) or op == "edit" and not fp:
                raise Fail(400, "Bad request.")
            spec["fp"] = fp
            if op == "shrink":
                spec["extra"] = _sdimg_extra(d)
                if d.get("size") is not None:
                    if type(d["size"]) is not int or not MIB <= d["size"] < 1 << 50:
                        raise Fail(400, "Bad request.")
                    spec["to"] = d["size"]
            src = "/" + "/".join(parts)
            if op == "edit":
                spec.update(sizes=self._img_sizes(d), replace=bool(d.get("replace")))
                if not spec["sizes"] and not spec["autoexpand"]:
                    raise Fail(400, "Nothing would change.")
                name = parts[-1] if spec["replace"] else clean_name(str(d.get("name") or ""))
                if not name.lower().endswith(".img"):
                    raise Fail(400, "The new image's name should end in .img.")
                spec["out"] = parts[:-1] + [name]
                dest = "/" + "/".join(spec["out"])
                if not spec["replace"] and os.path.lexists(os.path.join(ROOT, *spec["out"])):
                    raise Fail(409, "%s is already there. Choose another name%s." % (name, ", or Replace" if name == parts[-1] else ""), noAdmin=True)
        else:
            _img, parts = _sdimg_file(d.get("img"), SDIMG_IMG_EXT, "an image")
            spec["img"] = parts
            if d.get("dev"):
                disk2 = _sdimg_disk(d, write=False)
                if _on_disk(_img, disk2):
                    raise Fail(400, "The image is on %s itself. Choose the card it was written to or made from." % disk2["name"], noAdmin=True)
                spec["dev"] = disk2["name"]
            src = "/" + "/".join(parts)
        _not_updating()
        made = os.path.join(ROOT, *spec["out"]) if spec.get("out") else None
        if made:
            with lock:
                if any(j.get("out") == made and j["state"] == "running" for j in images.values()):
                    raise Fail(409, "Another job is saving an image with that name.")
        dk = disk or disk2
        if dk:                                           # read or written as a whole, so nothing may change on it meanwhile
            _take(dk, "SD Imager is using it", use="used")
            spec.update(dev=dk["name"], fp=dk["fp"], seq=disk_seq(dk["name"]))
        jid = secrets.token_hex(8)
        j = {"id": jid, "kind": "sdimg", "op": op, "dev": disk and disk["name"], "dev2": disk2 and disk2["name"], "src": src, "dest": dest,
             "state": "running", "phase": "Starting\u2026", "done": 0, "total": 0, "written": 0, "speed": 0, "steps": 0, "warnings": [],
             "error": None, "verify": False, "sha256": None, "cancel": False, "log": "", "pct": None, "unit": "pfm-sdimager-" + jid,
             "started": time.time(), "ended": None, "spec": spec, "img": os.path.join(ROOT, *spec["img"]) if spec.get("img") else None, "out": made}
        with lock:
            image_prune(time.time())
            images[jid] = j
        _watch_drive(j)
        log("admin: SD Imager", op, src, "from", self._ip())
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
        fresh = self._q("fresh") == "1"                  # (only when the root helper isn't there to do the checking)
        latest, err = ventoy_latest(fresh)
        sup, why = ventoy_support()
        pv, purl, perr = pm_latest(fresh)
        su = self_update_status()
        if su and su.get("state") == "done" and _vtuple(str(su.get("version") or "0.0.0")) <= _vtuple(VERSION):   # it worked: nothing to say
            su = None
        return self._json(200, {"fileManager": VERSION, "check": check_info(), "self": {"latest": pv, "url": purl, "error": perr, "checked": _pm_latest.get("ok"), "repo": UPDATE_REPO,
                                                                 "newer": bool(pv and _vtuple(pv) > _vtuple(VERSION)),
                                                                 "last": su and {k: su.get(k) for k in ("version", "state", "rc", "started", "ended", "log")}},
                                "packages": pk, "listsTime": apt_checked(),
                                "isoimager": isoimg_info(True, fresh),
                                "sizes": install_sizes(pk, bool(sup and not vt)),
                                "ventoy": {"installed": vt and vt["version"], "latest": latest, "error": err, "checked": _vt_latest.get("ok"), "supported": sup,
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
                                      "step", "item", "pct", "done", "total", "items", "itemsDone", "fails")}

    def api_versions_checknow(self, d=None):
        """Check for updates on the Versions card, or Check now in Settings (POST), and how far that is (GET). It needs no admin password: all it can do
        is ask GitHub for version numbers and have apt read its lists again, and not while anything else is running."""
        if not ADMIN:
            raise Fail(503, "The admin helper isn't running.")
        started = d is not None and upd_check_start("button")
        j = chk.get("job")
        return self._json(200, {"started": started, "run": chk["run"], "stage": chk["stage"], "phase": (j or {}).get("phase") or chk["phase"]})

    def api_versions_update(self, d):
        """Update packages; with Update all (since 2.27.7) also Ventoy, ISOImager and Pi-Manager, each given as the
        version the page showed. One job does them: first what comes from GitHub, one at a time, then the apt packages
        together, and Pi-Manager always last: its setup restarts the site, so everything else is finished first. A part
        that fails doesn't stop the others, but Pi-Manager isn't updated after something that failed."""
        pk = d.get("pkgs") or []
        names = set(_pkg_names())
        if not isinstance(pk, list) or any(not isinstance(x, str) or x not in names for x in pk):
            raise Fail(400, "Choose packages from the list.")
        pk = sorted(set(pk))
        want = {}
        for key in ("ventoy", "isoimager", "self"):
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
        if "isoimager" in want:
            inst = tool_installed("isoimager")
            if not inst or _vtuple(want["isoimager"]) <= _vtuple(inst):
                raise Fail(400, "ISOImager %s is already installed." % (inst or "\u2014"), noAdmin=True, refresh=True)
        if "self" in want and _vtuple(want["self"]) <= _vtuple(VERSION):
            raise Fail(400, "Pi-Manager %s is already the one in use." % VERSION, noAdmin=True, refresh=True)
        if "self" in want:
            _drives_idle()
        gh = [k for k in ("ventoy", "isoimager") if k in want]
        order = gh + (["apt"] if pk else []) + (["self"] if "self" in want else [])

        def run(j):
            fns = {"ventoy": ("Ventoy", ventoy_update_run), "isoimager": ("ISOImager", isoimg_github_run),
                   "apt": ("The packages", lambda j: apt_upgrade_run(j, pk))}
            if _upd_each(j, [(k,) + fns[k] for k in order if k != "self"]) and "self" in want:
                self_update_run(j)                       # last: its setup restarts Pi-Manager
            elif "self" in want:
                j["fails"].append({"item": "self", "name": "Pi-Manager", "error": "not updated, because something before it failed"})
        return self._upd_start("all", run, pkgs=pk + [{"self": "pi-manager"}.get(k, k) for k in order if k != "apt"], items=order,
                               version=want.get("self"), vtVersion=want.get("ventoy"), isoVersion=want.get("isoimager"))

    def api_versions_install(self, d):
        """Install what's missing. What comes from GitHub (ISOImager) is downloaded first, on its own, and the apt
        packages are installed together after it: a download that fails is reported and never stops the packages."""
        pk = d.get("pkgs") or []
        names = set(_pkg_names())
        if not isinstance(pk, list) or any(not isinstance(x, str) or x not in names for x in pk):
            raise Fail(400, "Choose packages from the list.")
        have = {p["pkg"] for p in (packages_state() or []) if p["installed"]}
        pk = sorted(set(pk) - have)
        iso = bool(d.get("isoimager")) and not os.access(ISOIMG_BIN, os.X_OK)
        if not pk and not iso:
            raise Fail(400, "Those are already installed.", noAdmin=True)

        def get_iso(j):                                  # the newest on its main branch
            i = isoimg_info(True, True)
            v = i.get("latest")
            if not v or i.get("latestErr"):
                raise gh_missing("ISOImager", ISOIMG_REPO, _iso_latest)
            j["isoVersion"] = v
            isoimg_github_run(j)
        steps = ([("isoimager", "ISOImager", get_iso)] if iso else []) + ([("apt", "The packages", lambda j: apt_install_run(j, pk))] if pk else [])
        return self._upd_start("install", lambda j: _upd_each(j, steps), pkgs=(["isoimager"] if iso else []) + pk, items=[x[0] for x in steps])

    def api_versions_isoimager(self, d):
        """Install or update ISOImager from its own GitHub repo: the version the page showed, or the newest."""
        v = str(d.get("version") or "")
        if not v:
            i = isoimg_info(True, True)
            v = i.get("latest") or ""
            if not v or i.get("latestErr"):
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
        _drives_idle()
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
        _take(disk, "Ventoy is being set up")
        jid = secrets.token_hex(8)
        j = {"id": jid, "kind": "ventoy", "dev": disk["name"], "path": disk["path"], "src": "Ventoy " + inst["version"],
             "mode": mode, "version": inst["version"], "gpt": gpt, "secure": bool(d.get("secure", True)), "label": label,
             "reserve": reserve, "state": "running", "phase": "starting", "done": 0, "total": 0, "written": 0, "speed": 0,
             "error": None, "verify": False, "sha256": None, "cancel": False, "log": "", "before": None,
             "started": time.time(), "ended": None, "vdir": inst["dir"], "unit": "pfm-ventoy-" + jid}
        with lock:
            image_prune(time.time())
            images[jid] = j
        _watch_drive(j)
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
        for n in items:
            guard_private(parts + [n], True)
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
                need_take(fd, n, "compress")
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
        for n in items:
            guard_private(parts + [n], True)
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
                        if (cp or st.st_dev != ddev) and not stat.S_ISLNK(st.st_mode) and not may_take(sfd, n, st):
                            raise Fail(403, NOT_YOURS)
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
                                if not stat.S_ISLNK(st.st_mode) and not may_take(sfd, n, st):
                                    raise Fail(403, NOT_YOURS)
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
                full = sum(1 for z in zips.values() if not z.get("finished")) >= ZIP_MAX_RUNNING
            if full:                                         # (what was on the same drive has been moved already)
                failed += [{"name": n, "error": "%d jobs are already running, wait for one to finish" % ZIP_MAX_RUNNING, "code": 429} for n in later]
                later = []
        if later:
            with lock:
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
            try:
                need_take(fd, name, "extract")
            except FileNotFoundError:
                raise Fail(404, '"%s" does not exist any more.' % name)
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
            raise Fail(404, "The Pi lost track of this job, most likely because Pi-Manager or the Pi restarted. "
                            "Check the folder before you try again: what it was working on may be unfinished.")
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
        guard_private(parts, bool(d.get("recursive")))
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
            self._owner_note(st)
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
        self._note = {"name": _read("/proc/%d/comm" % pid)[:40]}
        signal_process(pid, sig)
        log("sent", "SIGKILL" if sig == signal.SIGKILL else "SIGTERM", "to process", pid, "from", self._ip())
        return self._json(200, {"ok": True})


    # -- read-only
    def api_sysinfo(self):
        try:
            io_from = float(self._q("io")[:20] or 0)
        except ValueError:
            io_from = 0.0
        return self._json(200, sysinfo(io_from))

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
                elif e["type"] != "other" and not may_take(fd, n, st):
                    e["lock"] = True                       # the page asks for admin mode before a download or a copy
                out.append(e)
            free = free_space(fd)
        finally:
            os.close(fd)
        out.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
        return self._json(200, {"path": rel_str(parts), "entries": out, "free": free, "hidden": hidden})

    def _open_file(self, parts, flags):
        with Entry(parts) as en:
            try:
                # (without O_NONBLOCK, opening a named pipe would wait forever for something at its other end)
                fd = os.open(en.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0), dir_fd=en.dfd)
            except OSError as e:
                if e.errno == errno.ENXIO:
                    raise Fail(400, "Not a regular file.")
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
        os.set_blocking(fd, True)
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
        with Entry(parts) as en:
            if en.lstat() is not None:
                need_take(en.dfd, en.name, "download")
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
            extra["Content-Disposition"] = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name, safe="", errors="replace"))
            extra["Accept-Ranges"] = "bytes"
            length = max(0, end - start + 1)
            if self.command == "GET" and start == 0 and end >= size - 1:     # a whole download (not a resume or a peek)
                st = os.fstat(fd)
                self._track(e="dl", p=rel_str(parts), dev=st.st_dev, ino=st.st_ino, mt=int(st.st_mtime), bt=birth_time(fd, ""))
                self._note = {"size": size}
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
        for n in items:
            guard_private(parts + [n], True)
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
                need_take(fd, n, "download")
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
            if tk and not in_jail(tk["parts"]):
                tk = None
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
                self._headers(200, "application/zip", None, {"Content-Disposition": "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name, safe="", errors="replace")),
                                                             "X-PFM-Stream": "1"})
                if self.command == "HEAD":
                    return
                out, skipped = _ZipOut(self.wfile), []
                try:
                    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                        zipdl_write(zf, src, tk["items"], skipped)
                        if REQ.jail is not None:
                            skipped = [x for x in skipped if not (x.startswith(".") or "/." in x)]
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
        locked = WHOLE and parts[0] in NO_WRITE           # (not even admin mode changes these, see guard_write)
        self._note = {"size": len(data)}
        return self._json(200, {"path": rel_str(parts), "content": text, "hash": hashlib.sha256(data).hexdigest(),
                                "eol": "crlf" if b"\r\n" in data else "lf", "writable": writable and not locked,
                                "protected": "/" + parts[0] if locked else None})

    # -- writes
    def api_save(self, d):
        parts = clean_rel(d.get("p"))
        guard_write(parts)
        content = d.get("content")
        if not isinstance(content, str):
            raise Fail(400, "Bad request.")
        try:
            new = content.encode("utf-8")
        except UnicodeEncodeError:
            raise Fail(400, "The text holds a character that can't be saved as UTF-8.")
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
            new = keep_line_ends(cur, content)
            if not hmac.compare_digest(hashlib.sha256(cur).hexdigest(), str(d.get("hash", ""))):
                if cur == new:           # a save whose answer got lost, sent again: it's there already
                    return self._json(200, {"ok": True, "hash": hashlib.sha256(new).hexdigest()})
                raise Fail(409, "The file was changed by something else since you opened it. Your edit was NOT saved; copy it out, then reload.")
            if len(new) > len(cur) and free_space(fd) < len(new) + (1 << 20):
                raise Fail(507, "Not saved: the disk is full. The file on the Pi is as it was.")
            try:
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                write_all(fd, new)           # same inode: owner, group and permissions stay as they were
                os.fsync(fd)
            except OSError as e:             # put back what was there: it fitted a moment ago
                try:
                    os.ftruncate(fd, 0)
                    os.lseek(fd, 0, os.SEEK_SET)
                    write_all(fd, cur)
                    os.fsync(fd)
                except OSError as x:
                    log("save: couldn't put the old text back:", repr(x))
                    raise Fail(500, "Not saved (%s), and the file on the Pi may now be cut short. Keep this page open, copy your text "
                                    "somewhere safe, free up space and save again." % os_msg(e))
                raise Fail(507 if e.errno in (errno.ENOSPC, errno.EDQUOT) else 500, "Not saved (%s). The file on the Pi is as it was." % os_msg(e))
        finally:
            os.close(fd)
        self._note = {"size": len(new), "was": len(cur)}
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
                set_mode(sub, CFG["new_dir_mode"])
                self._owner_note(os.fstat(sub))
            finally:
                os.close(sub)
        finally:
            os.close(fd)
        return self._json(200, {"ok": True})

    def api_mkfile(self, d):
        parts = clean_rel(d.get("p"))
        name = clean_name(d.get("name"))
        text = d.get("text", "")
        try:
            text = text.encode("utf-8")
        except (AttributeError, UnicodeEncodeError):
            raise Fail(400, "Bad request.")
        if len(text) > EDIT_NEW_MAX:
            raise Fail(413, "That's too much text for a new file (at most %s). Upload it as a file." % _hsize(EDIT_NEW_MAX))
        guard_write(parts + [name])
        fd = open_dir(parts)
        try:
            if text and free_space(fd) < len(text) + self._spare():
                raise Fail(507, "Not enough free space.")
            try:
                f = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o664, dir_fd=fd)
            except FileExistsError:
                raise Fail(409, '"%s" already exists.' % name)
            try:
                set_mode(f, CFG["new_file_mode"])
                write_all(f, text)
            except OSError as e:
                os.unlink(name, dir_fd=fd)
                raise Fail(507 if e.errno in (errno.ENOSPC, errno.EDQUOT) else 500, "The file couldn't be written: %s." % os_msg(e))
            finally:
                os.close(f)
            inherit_owner(fd, name)
            self._owner_note(os.stat(name, dir_fd=fd, follow_symlinks=False))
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
            self._owner_note(st)
            if getattr(REQ, "jail", None) is not None and not stat.S_ISREG(st.st_mode):
                raise Fail(403, "Only files can be deleted here.")
            if not stat.S_ISDIR(st.st_mode):
                os.unlink(en.name, dir_fd=en.dfd)
            elif d.get("recursive"):
                guard_mounted(en.dfd, en.name, rel_str(parts))
                count = [0]
                try:
                    rm_tree(en.dfd, en.name, count)
                except OSError as e:
                    raise Fail(403, "Deleted %d item(s), but some could not be removed (%s)." % (count[0], os_msg(e)))
                self._note["n"] = max(0, count[0] - 1)
            else:
                try:
                    os.rmdir(en.name, dir_fd=en.dfd)
                except OSError as e:
                    if e.errno == errno.ENOTEMPTY:
                        raise Fail(409, "The folder is not empty.")
                    if e.errno == errno.EBUSY:
                        guard_mounted(en.dfd, en.name, rel_str(parts))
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
                there = dst.lstat()
                if there is not None and parts[:-1] == dest[:-1] and src.name.lower() == dst.name.lower() and dst.name not in os.listdir(dst.dfd):
                    # a drive that doesn't tell capitals apart (FAT, exFAT) finds the file itself under its new name, and
                    # Linux then does nothing at all: it takes a name in between
                    tmp = ".pfm-case-" + secrets.token_hex(8)
                    os.rename(src.name, tmp, src_dir_fd=src.dfd, dst_dir_fd=src.dfd)
                    try:
                        os.rename(tmp, dst.name, src_dir_fd=src.dfd, dst_dir_fd=dst.dfd)
                    except OSError:
                        os.rename(tmp, src.name, src_dir_fd=src.dfd, dst_dir_fd=src.dfd)
                        raise
                elif there is not None:
                    raise Fail(409, 'Something already exists at "%s".' % rel_str(dest))
                else:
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
            self._owner_note(st)
        return self._json(200, {"ok": True, "mode": m})

    # -- uploads
    def api_up_start(self, d):
        parts = clean_rel(d.get("p"))
        name = clean_name(d.get("name"))
        if not isinstance(d.get("size"), int) or isinstance(d.get("size"), bool):
            raise Fail(400, "Bad file size.")
        try:
            size = int(d.get("size", -1))
        except (TypeError, ValueError):
            size = -1
        overwrite = bool(d.get("overwrite")) and getattr(REQ, "jail", None) is None      # a guest never replaces a file
        keep = d.get("keep") is not False             # replacing a file keeps its owner, group and permissions
        lm = d.get("lm") if isinstance(d.get("lm"), int) else None        # the file's own date: tells it from another one of the same size
        guard_write(parts + [name])
        if size < 0:
            raise Fail(400, "Bad file size.")
        limit = CFG["max_upload_mb"] << 20
        if limit and size > limit:
            raise Fail(413, '"%s" is larger than the %d MB limit.' % (name, CFG["max_upload_mb"]))
        fd = open_dir(parts)
        try:
            old = check_target(fd, name, overwrite)
            with lock:
                for k, u in list(uploads.items()):       # resume the same file into the same folder
                    if u["dir"] == parts and u["name"] == name and u["size"] == size and u.get("lm") == lm and u.get("who", "") == getattr(REQ, "who", ""):
                        try:
                            have = part_size(fd, part_name(name, k))
                        except Fail:
                            uploads.pop(k, None)
                            continue
                        u.update(ts=time.time(), overwrite=overwrite, keep=keep)
                        return self._json(200, {"id": k, "received": have, "chunk": CHUNK, "resumed": True})
            if free_space(fd) < size + self._spare():
                raise Fail(507, 'Not enough free space for "%s" (%s is always kept free).' % (name, _hsize(self._spare())))
            if old is not None and keep and not can_give(old) and free_space(fd) + old.st_size < 2 * size + self._spare():
                raise Fail(507, 'Not enough free space to replace "%s": it belongs to %s, and keeping that takes room for a second copy. '
                                'Free up %s, or unlock admin mode.' % (name, user_name(old.st_uid), _hsize(2 * size + self._spare() - free_space(fd) - old.st_size)))
            uid = secrets.token_hex(8)
            f = os.open(part_name(name, uid), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            os.close(f)
            inherit_owner(fd, part_name(name, uid))
            with lock:
                uploads[uid] = {"dir": parts, "name": name, "size": size, "overwrite": overwrite, "keep": keep, "lm": lm, "ts": time.time(), "who": getattr(REQ, "who", "")}
        finally:
            os.close(fd)
        return self._json(200, {"id": uid, "received": 0, "chunk": CHUNK, "resumed": False})

    def _job(self, uid):
        uid = str(uid or "")
        with lock:
            u = uploads.get(uid) if re.match(r"^[0-9a-f]{16}\Z", uid) else None
        if not u:
            raise Fail(404, "That upload is not known (it may have expired). Start it again.")
        if not in_jail(u["dir"]) or (getattr(REQ, "jail", None) is not None and u.get("who") != REQ.who):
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
                if free_space(fd) < n + self._spare():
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
                # start writing it to the disk now. Left alone, Linux collects hundreds of MB and then writes them all at
                # once, and until that is done everything else that needs the disk waits, like a new terminal.
                try:
                    if (have + n) // SYNC_EVERY != have // SYNC_EVERY:
                        os.fdatasync(f)
                    os.posix_fadvise(f, 0, have + n, os.POSIX_FADV_DONTNEED)
                except OSError:
                    pass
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
            replaced = st is not None
            if st is not None and not u.get("keep", True):
                # "Keep permissions when replacing" is off: the new file takes the old one's place with the
                # permissions and owner of a fresh upload
                f = os.open(pname, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    set_mode(f, CFG["new_file_mode"])
                    os.fsync(f)
                finally:
                    os.close(f)
                os.rename(pname, u["name"], src_dir_fd=fd, dst_dir_fd=fd)
            elif st is not None and free_space(fd) + st.st_size < u["size"] + self._spare():
                # Not enough room for a second copy. The old file must never be emptied for one that then doesn't fit, so
                # the new one takes its place with the old one's owner, group and permissions.
                if not can_give(st):
                    raise Fail(507, 'Not enough free space to replace "%s". The file that was there is unchanged.' % u["name"], received=have)
                f = os.open(pname, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    os.fsync(f)
                finally:
                    os.close(f)
                _meta_from(fd, pname, st)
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
                    set_mode(f, CFG["new_file_mode"])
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
                self._note = {"p": rel_str(u["dir"] + [u["name"]]), "size": u["size"], "replaced": replaced}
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
        self._act = "Cancelled uploading " + _act_path("/".join(u["dir"]), u["name"])
        self._note = {"p": rel_str(u["dir"] + [u["name"]]), "size": u["size"]}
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
    """End this session's admin unlock (call with lock held). An extra unlock (for a system drive or ASK_ALWAYS) ending gives back the
    admin mode that was on before it, if that hasn't run out meanwhile."""
    keep = sess.pop("elev_keep", None) if sess.get("elev_sys") or sess.get("elev_ask") else None
    for k in ("elev", "elev_exp", "elev_once", "elev_sys", "elev_ask"):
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
    if len(sys.argv) == 3 and sys.argv[1] == "--sdimg-job":
        sys.exit(sdimg_job_main(json.loads(sys.argv[2])))
    if len(sys.argv) == 3 and sys.argv[1] == "--ask-github":
        sys.exit(ask_github_main(sys.argv[2].split(",")))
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
        threading.Thread(target=self_update_tidy, name="update-tidy", daemon=True).start()
        log("version", VERSION, "admin helper ready on", path, "(nothing is unlocked)")
        threading.Thread(target=boot_guard, name="boot-guard", daemon=True).start()
        threading.Thread(target=hush_tidy, name="hush-tidy", daemon=True).start()
        threading.Thread(target=upd_check_loop, name="update-schedule", daemon=True).start()
        srv.serve_forever()
    load_sessions()
    if not os.path.exists(FLOG_FILE):
        with flog_lock:
            _flog()
            _flog_save()                       # the history starts today
    threading.Thread(target=term_reaper, name="term-reaper", daemon=True).start()
    threading.Thread(target=io_loop, name="storage-activity", daemon=True).start()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(CFG["port"])
    srv = Server(("127.0.0.1", port), H)
    log("version", VERSION, "serving", ROOT, "on 127.0.0.1:%d under %s/" % (port, CFG["prefix"]))
    srv.serve_forever()
