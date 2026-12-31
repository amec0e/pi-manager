#!/usr/bin/env bash
# =============================================================================
#  Pi-Manager - installer (Python + lighttpd, no PHP)
#
#  Usage (on the Pi, from the unzipped folder):
#     sudo bash setup.sh               install, or upgrade keeping your settings
#     sudo bash setup.sh --keep-settings   upgrade with no questions (keeps settings and passwords)
#     sudo bash setup.sh --https       change only how it's reached: its port and its certificate
#     sudo bash setup.sh --help        show all options
#     sudo bash setup.sh --password    change the login password (same as: sudo pi-manager-passwd)
#     sudo bash setup.sh --admin-password   change the admin password (same as: sudo pi-manager-passwd --admin)
#
#  What it does (it asks before anything big):
#    1. checks lighttpd + python3 (3.7+) are there
#    2. runs the service as YOUR Pi user (not root, not www-data), so it can do what you can do
#    3. shows the whole filesystem opening in your home folder (or just one folder, if you prefer)
#       and, if you want it, an "admin unlock": a separate root helper that needs the admin password typed again
#       and stays unlocked for 10 minutes at a time
#    4. installs the service to /var/www/html/pi-manager and a systemd unit (pi-manager.service),
#       listening on 127.0.0.1 only
#    5. asks for the password HERE on the Pi and stores only a salted PBKDF2-SHA256 hash in
#       /var/www/html/pi-manager/conf/auth.json
#    6. writes /etc/lighttpd/conf-enabled/50-pi-manager.conf (a real file, no symlink and nothing in
#       conf-available). Two modes:
#         shared   - https://<pi>/pi-manager/ on the HTTPS you already have (detected
#                    from lighttpd's parsed config); http:// is redirected to https://
#         own port - e.g. https://<pi>:8443/pi-manager/ (any free port), with its own certificate:
#                    self-signed, or signed by a small certificate authority just for this Pi
#                    whose certificate you can download and install on your devices
#       Only URLs under /pi-manager are affected, so your other sites are untouched.
#       Upgrading from a version that used the old "filemanager" names moves everything over
#       (settings and passwords kept), and the old /filemanager/ address forwards to /pi-manager/.
#    7. tests the lighttpd config, restarts lighttpd and checks the login page answers.
#       If anything fails up to here, what setup changed is put back (packages it installed stay).
#
#  Remove it again:   sudo pi-manager-uninstall   (it lists what goes and says what stays)
#  Non-interactive:   PFM_PASSWORD='...' sudo -E bash setup.sh  (no terminal + no password = one is generated)
# =============================================================================
set -Eeuo pipefail
umask 022

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="$(cat "$HERE/VERSION" 2>/dev/null || echo 2.1.0)"

URL_DIR="pi-manager"
OLD_URL_DIR="filemanager"                    # the address before 2.21 (forwarded to the new one)
# Everything lives in the web folder, next to your other sites, so your site backups include it.
# lighttpd never serves these files: /pi-manager is handed to the service, and a separate small
# conf (49-pi-manager-protect.conf) blocks the code, settings and keys even if that is off.
WEB_ROOT="/var/www/html"
APP_DIR="$WEB_ROOT/pi-manager"
PREV_APP_DIR="$WEB_ROOT/filemanager"         # where 2.2 to 2.20 lived (moved here on upgrade)
OPT_DIR="$APP_DIR"
ETC_DIR="$APP_DIR/conf"
TLS_DIR="$APP_DIR/tls"
# Own-port mode can use a small certificate authority (CA) just for this Pi instead of a self-signed certificate.
# Its key is root-only and never served. Only its certificate (the public part) is offered for download: the
# service reads it from CA_CRT. In shared mode CA_CRT can instead be a copy of the public certificate of YOUR
# own CA (the one that signed your HTTPS certificate), only ever read from where it is, never changed.
CA_KEY="$APP_DIR/conf/tls-ca.key"
CA_CRT="$APP_DIR/conf/tls-ca.crt"
CA_NAMES="$APP_DIR/conf/tls-ca.names"        # the names and networks the CA may vouch for (its name constraints)
OLD_OPT_DIR="/opt/pi-filemanager"            # where v2.0 / v2.1 lived
OLD_ETC_DIR="/etc/pi-filemanager"
AUTH_FILE="$ETC_DIR/auth.json"
STATE_DIR="/var/lib/pi-manager"
PREV_STATE_DIR="/var/lib/pi-filemanager"
LIGHTTPD_DIR="/etc/lighttpd"
LIGHTTPD_CONF="$LIGHTTPD_DIR/lighttpd.conf"
# Only ever real files in conf-enabled: no symlinks, nothing in conf-available.
GUARD_FILE="$LIGHTTPD_DIR/conf-enabled/49-pi-manager-protect.conf"
CONF_FILE="$LIGHTTPD_DIR/conf-enabled/50-pi-manager.conf"
# what older versions (or a rename by hand) left in lighttpd's folders; removed on upgrade (copies kept)
LEGACY_LIGHTTPD="conf-enabled/50-pi-filemanager.conf conf-enabled/49-pi-filemanager-protect.conf
conf-available/50-pi-filemanager.conf conf-available/49-pi-filemanager-protect.conf
conf-available/50-pi-manager.conf conf-available/49-pi-manager-protect.conf"
OLD_UNITS="pi-filemanager pi-filemanager-admin"     # the service names before 2.21
UNIT="/etc/systemd/system/pi-manager.service"
BIN_DIR="/usr/local/sbin"
ADMIN_FILE="$ETC_DIR/admin.json"
ADMIN_UNIT="/etc/systemd/system/pi-manager-admin.service"
ADMIN_SOCK="/run/pi-manager-admin/admin.sock"
PBKDF2_ITER=600000
BACKUP_DIR="/var/backups/pi-manager/$(date +%Y%m%d-%H%M%S)"

# ----------------------------------------------------------------------------- helpers
c_b=$'\e[1m'; c_g=$'\e[32m'; c_y=$'\e[33m'; c_r=$'\e[31m'; c_0=$'\e[0m'
[ -t 1 ] || { c_b=; c_g=; c_y=; c_r=; c_0=; }
say()  { printf '%s\n' "${c_b}==>${c_0} $*"; }
ok()   { printf '%s\n' "${c_g}  ok${c_0} $*"; }
CLEANED=(); CLEAN_NOTES=()      # what this run removed from older versions, for the page (written at the end of step 9)
gone() { ok "removed $*"; CLEANED+=("$*"); TIDIED=1; }
warn() { printf '%s\n' "${c_y}  warning:${c_0} $*" >&2; }
die()  { printf '%s\n' "${c_r}  error:${c_0} $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

HTTPS_ONLY=0     # --https: keep every setting except where it lives, its port and its certificate
UNATTENDED=0     # --keep-settings: no questions; every yes/no gets its default unless the call gives a safer answer
ask() {   # ask "question" default -> echoes answer
    local q="$1" def="${2:-}" ans
    if [ "$UNATTENDED" = 1 ]; then printf '%s: %s  (--keep-settings)\n' "$q" "$def" >&2; printf '%s' "$def"; return 0; fi
    if [ -n "$def" ]; then printf '%s\n    [%s]  (press Enter to accept, or type a new value): ' "$q" "$def" >&2; else printf '%s: ' "$q" >&2; fi
    IFS= read -r ans || ans=""
    printf '%s' "${ans:-$def}"
}
yesno() { # yesno "question" Y|N [answer with --keep-settings, default = Y|N] -> return 0 for yes
    local q="$1" def="${2:-Y}" ans hint="[Y/n] (Enter = yes)"
    if [ "$UNATTENDED" = 1 ]; then
        ans="${3:-$def}"
        case "$ans" in [Yy]*) printf '%s yes  (--keep-settings)\n' "$q" >&2; return 0 ;; *) printf '%s no  (--keep-settings)\n' "$q" >&2; return 1 ;; esac
    fi
    [ "$def" = "N" ] && hint="[y/N] (Enter = no)"
    while true; do
        printf '%s %s: ' "$q" "$hint" >&2
        IFS= read -r ans || ans=""
        ans="${ans:-$def}"
        case "$ans" in [Yy]|[Yy][Ee][Ss]) return 0 ;; [Nn]|[Nn][Oo]) return 1 ;; esac
    done
}
# Run in Pi-Manager's own Terminal? It closes when Pi-Manager stops or restarts, and this script would be cut off halfway with
# it. Not when it runs inside tmux or screen, or with nohup: those keep going. (sudo clears this script's own environment, so
# the programs it was started from are looked at.)
own_terminal() {
    local p="$PPID" n=0 found=1 hup
    hup="$(awk '/^SigIgn:/ {print $2}' /proc/$$/status 2>/dev/null || true)"
    case "$hup" in *[13579bdf]) return 1 ;; esac                # a closing terminal is ignored
    while [ "${p:-0}" -gt 1 ] && [ "$n" -lt 40 ]; do
        n=$((n + 1))
        case "$(cat "/proc/$p/comm" 2>/dev/null || true)" in tmux*|screen*|SCREEN*|zellij*|dtach*|abduco*) return 1 ;; esac
        case "$(tr '\0' ' ' 2>/dev/null <"/proc/$p/cmdline" || true)" in *filemanager-server.py*) break ;; esac
        if tr '\0' '\n' 2>/dev/null <"/proc/$p/environ" | grep -x 'PFM_TERMINAL=1' >/dev/null; then found=0; fi
        p="$(awk '/^PPid:/ {print $2}' "/proc/$p/status" 2>/dev/null || true)"
    done
    return "$found"
}
has_systemd() { have systemctl && [ -d /run/systemd/system ]; }

restart_lighttpd() {
    if has_systemd; then
        systemctl restart lighttpd || return 1
        sleep 2
        systemctl is-active --quiet lighttpd
    else
        service lighttpd stop >/dev/null 2>&1 || true
        for _ in 1 2 3 4 5; do pgrep -x lighttpd >/dev/null || break; sleep 1; done
        service lighttpd start >/dev/null 2>&1 || return 1
        sleep 2
        pgrep -x lighttpd >/dev/null
    fi
}
lighttpd_test() { lighttpd -tt -f "$LIGHTTPD_CONF" 2>&1; }
# With pipefail, a reader that quits early (grep -q, head, awk's exit) kills the writer with SIGPIPE and
# turns a match into a failure (141). So every pipe in this script is read to its end.
module_loaded() { lighttpd -p -f "$LIGHTTPD_CONF" 2>/dev/null | grep "\"$1\"" >/dev/null; }

# The service. Without systemd (unusual on a Pi) it is started directly, for testing.
svc_start() {
    if has_systemd; then
        systemctl daemon-reload
        if [ "${ADMIN:-0}" = 1 ]; then
            systemctl enable pi-manager-admin >/dev/null 2>&1 || true
            systemctl restart pi-manager-admin || return 1
        fi
        systemctl enable pi-manager >/dev/null 2>&1 || true
        systemctl restart pi-manager
        sleep 2
        systemctl is-active --quiet pi-manager
    else
        svc_stop
        if [ "${ADMIN:-0}" = 1 ]; then
            setsid env -C / PYTHONDONTWRITEBYTECODE=1 PFM_CONFIG="$ETC_DIR/config.json" /usr/bin/python3 "$OPT_DIR/filemanager-server.py" --admin \
                >>/var/log/pi-manager.log 2>&1 < /dev/null &
            echo $! > /run/pi-manager-admin.pid
        fi
        setsid runuser -u "$SVC_USER" -- env -C / PYTHONDONTWRITEBYTECODE=1 PFM_CONFIG="$ETC_DIR/config.json" /usr/bin/python3 "$OPT_DIR/filemanager-server.py" \
            >>/var/log/pi-manager.log 2>&1 < /dev/null &
        echo $! > /run/pi-manager.pid
        sleep 2
        kill -0 "$(cat /run/pi-manager.pid)" 2>/dev/null
    fi
}
svc_stop() {
    if has_systemd; then
        systemctl stop pi-manager >/dev/null 2>&1 || true
        systemctl stop pi-manager-admin >/dev/null 2>&1 || true
    else
        for f_ in /run/pi-manager.pid /run/pi-manager-admin.pid /run/pi-filemanager.pid /run/pi-filemanager-admin.pid; do
            [ -f "$f_" ] && { kill "$(cat "$f_")" 2>/dev/null || true; rm -f "$f_"; }
        done
        sleep 1
    fi
}

valid_cidr() {
    local c="$1" ip bits o
    [[ "$c" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/([0-9]|[12][0-9]|3[0-2])$ ]] || return 1
    ip="${c%/*}"
    IFS=. read -r -a o <<<"$ip"
    for bits in "${o[@]}"; do [ "$bits" -le 255 ] || return 1; done
}

# Salted PBKDF2-SHA256; the password goes to python on stdin, never on a command line.
set_password() {   # set_password [admin]
    local kind="${1:-login}" p1 p2 gen="" target owner label
    if [ "$kind" = admin ]; then
        p1="${PFM_ADMIN_PASSWORD:-}"; target="$ADMIN_FILE"; owner="root:root"; label="ADMIN password (unlocks root for 10 minutes; can be the same as the login one)"
    else
        p1="${PFM_PASSWORD:-}"; target="$AUTH_FILE"; owner="root:$SVC_GROUP"; label="Password for Pi-Manager (10+ characters, not shown)"
    fi
    if [ -z "$p1" ] && [ -t 0 ]; then
        while :; do
            printf '  %s: ' "$label" >&2
            IFS= read -rs p1 || die "No password given."; echo >&2
            [ "${#p1}" -ge 10 ] || { warn "Too short. Use at least 10 characters."; continue; }
            printf '  Type it again: ' >&2
            IFS= read -rs p2 || die "No password given."; echo >&2
            [ "$p1" = "$p2" ] || { warn "They didn't match. Try again."; continue; }
            break
        done
    elif [ -z "$p1" ]; then
        p1="$(python3 -c 'import secrets,string; a=string.ascii_lowercase+string.digits; print("-".join("".join(secrets.choice(a) for _ in range(5)) for _ in range(4)))')"
        gen=1
    fi
    [ "${#p1}" -ge 10 ] || die "The password must be at least 10 characters."
    if [ "$kind" = admin ] && same_as_login "$p1"; then
        say "Note: the admin password is the same as the login one. It still has to be typed again to unlock root."
    fi
    install -d -o root -g "$SVC_GROUP" -m 0750 "$ETC_DIR"
    local tmp; tmp="$(mktemp "$ETC_DIR/.auth.XXXXXX")"
    printf '%s' "$p1" | PFM_ITER="$PBKDF2_ITER" python3 -c '
import sys, os, json, hashlib, secrets
pw = sys.stdin.buffer.read(); salt = secrets.token_bytes(16); it = int(os.environ["PFM_ITER"])
json.dump({"algo": "pbkdf2_sha256", "iter": it, "salt": salt.hex(), "hash": hashlib.pbkdf2_hmac("sha256", pw, salt, it).hex()}, sys.stdout)' > "$tmp"
    chown "$owner" "$tmp"; if [ "$kind" = admin ]; then chmod 0600 "$tmp"; else chmod 0640 "$tmp"; fi
    mv -f "$tmp" "$target"
    if [ -n "$gen" ]; then
        ok "$( [ "$kind" = admin ] && echo "Admin password" || echo "Password" ) generated (there was no keyboard to type one):"
        echo; echo "        $p1"; echo
        warn "Write it down: only a hash is stored. Change it with: sudo pi-manager-passwd$( [ "$kind" = admin ] && echo " --admin")"
    elif [ "$kind" = admin ]; then
        ok "admin password saved (readable by root only; Pi-Manager itself can't read it)"
    else
        ok "password saved (only a salted hash is stored; every signed-in device is signed out)"
    fi
    unset p1 p2
}

same_as_login() {   # does this candidate admin password match the login password?
    [ -f "$AUTH_FILE" ] || return 1
    printf '%s' "$1" | PFM_AUTH="$AUTH_FILE" python3 -c '
import sys, os, json, hashlib, hmac
a = json.load(open(os.environ["PFM_AUTH"])); pw = sys.stdin.buffer.read()
dk = hashlib.pbkdf2_hmac("sha256", pw, bytes.fromhex(a["salt"]), int(a["iter"])).hex()
sys.exit(0 if hmac.compare_digest(dk, a["hash"]) else 1)'
}

usage() {
    cat <<USAGE
Pi-Manager $VERSION setup

Run it from the unzipped pi-manager folder, with sudo:

  sudo bash setup.sh                    Install, or upgrade. Asks its questions as it goes.
  sudo bash setup.sh --keep-settings    Upgrade with no questions: keeps your settings and both
                                        passwords, and answers the rest the safe way (see below).
  sudo bash setup.sh --https            Change only how Pi-Manager is reached: on your existing HTTPS or its
                                        own port, which port, and its certificate. Everything else and both
                                        passwords are kept. Your other sites and their certificates are never changed.
  sudo bash setup.sh --password         Change the login password (same as: sudo pi-manager-passwd)
  sudo bash setup.sh --admin-password   Change the admin password (same as: sudo pi-manager-passwd --admin)
  sudo bash setup.sh --help             Show this help.

  -k is short for --keep-settings, and -h for --help.

--keep-settings needs an existing install (2.x) with its settings and passwords in place; otherwise it
stops before changing anything and asks you to run setup without it. While it runs:
  * missing packages it needs, and the optional disk tools, 7-Zip and Ventoy, are installed,
    the same as pressing Enter at those questions
  * it never removes the old 'pifiles' account, never turns PHP off in lighttpd and never changes sudo.
    What older versions of Pi-Manager left behind and nothing uses any more is removed, as in any upgrade
In Pi-Manager's own Terminal tab setup only runs inside tmux: the tab closes when Pi-Manager
restarts, but tmux and setup keep going. Reopen the Terminal and run "tmux attach" to see the end.

Remove Pi-Manager: sudo pi-manager-uninstall
USAGE
}
case "${1:-}" in
    -h|--help|help) usage; exit 0 ;;
    -k|--keep-settings|--keep) UNATTENDED=1; shift
        [ "$#" -eq 0 ] || { usage >&2; die "--keep-settings doesn't go with other options ($*)."; } ;;
    --https) HTTPS_ONLY=1; shift
        [ "$#" -eq 0 ] || { usage >&2; die "--https doesn't go with other options ($*)."; } ;;
    ""|--password|--admin-password) ;;
    *) usage >&2; die "Unknown option: $1" ;;
esac
case "${1:-}" in --password|--admin-password)
    [ "$(id -u)" -eq 0 ] || die "Please run with sudo."
    if [ ! -f "$ETC_DIR/install.env" ] && [ -f "$OLD_ETC_DIR/install.env" ]; then
        ETC_DIR="$OLD_ETC_DIR"; AUTH_FILE="$ETC_DIR/auth.json"; ADMIN_FILE="$ETC_DIR/admin.json"
    fi
    [ -f "$ETC_DIR/install.env" ] || die "Pi-Manager is not installed yet. Run: sudo bash setup.sh"
    # shellcheck disable=SC1091
    . "$ETC_DIR/install.env"
    SVC_GROUP="${PFM_SVC_GROUP:-pifiles}"
    if [ "$1" = --admin-password ] || [ "${2:-}" = --admin ]; then
        [ "${PFM_ADMIN:-0}" = 1 ] || die "Admin unlock is turned off. Re-run setup (answer No to keeping settings) to turn it on."
        say "Change the Pi-Manager ADMIN password"
        set_password admin
    else
        say "Change the Pi-Manager password"
        set_password
    fi
    exit 0 ;;
esac

# ----------------------------------------------------------------------------- rollback
ROLLBACK=0; ENABLED_CONF_NOW=0; PREV_CONF_BACKUP=""; ENABLED_PROXY_NOW=0; ENABLED_GUARD_NOW=0; APP_TOUCHED=0
LEGACY_REMOVED=0; OLD_UNITS_REMOVED=0; VT_MOVED=0
rollback() {
    warn "Rolling back the changes made by this run..."
    if [ -n "$PREV_CONF_BACKUP" ] && [ -f "$PREV_CONF_BACKUP" ]; then
        cp -p "$PREV_CONF_BACKUP" "$CONF_FILE"
    elif [ "$ENABLED_CONF_NOW" = 1 ]; then
        rm -f "$CONF_FILE"
    fi
    if [ "$ENABLED_PROXY_NOW" = 1 ]; then lighty-disable-mod proxy >/dev/null 2>&1 || true; fi
    if [ "$ENABLED_GUARD_NOW" = 1 ]; then rm -f "$GUARD_FILE"; fi
    if [ "$LEGACY_REMOVED" = 1 ] && [ -d "$BACKUP_DIR/lighttpd" ]; then    # the old confs and links, as they were
        (cd "$BACKUP_DIR/lighttpd" && find . -mindepth 2 \( -type f -o -type l \) -print0 | while IFS= read -r -d '' f_; do
            rm -f "${LIGHTTPD_DIR:?}/${f_:?}"; cp -P -p "$f_" "${LIGHTTPD_DIR:?}/${f_:?}"; done) || true
    fi
    if [ "$VT_MOVED" = 1 ] && [ -d "$VENTOY_HOME" ] && [ ! -e "$OLD_VENTOY_HOME" ]; then
        mkdir -p "$(dirname "$OLD_VENTOY_HOME")"; mv "$VENTOY_HOME" "$OLD_VENTOY_HOME" || true
    fi
    if [ "$APP_TOUCHED" = 1 ]; then
        rm -rf -- "$APP_DIR"
        if [ -d "$BACKUP_DIR/app" ]; then cp -a "$BACKUP_DIR/app" "$APP_DIR"
        elif [ -d "$BACKUP_DIR/old-php-app" ]; then cp -a "$BACKUP_DIR/old-php-app" "$APP_DIR"; fi
    fi
    if [ -d "$BACKUP_DIR/units" ]; then
        if [ "$OLD_UNITS_REMOVED" = 1 ]; then        # back to the old service names: the new ones go
            svc_stop; has_systemd && systemctl disable pi-manager pi-manager-admin >/dev/null 2>&1 || true
        fi
        rm -f "$UNIT" "$ADMIN_UNIT"; cp -p "$BACKUP_DIR/units/"* /etc/systemd/system/ 2>/dev/null || true
        if has_systemd; then
            systemctl daemon-reload
            for u_ in pi-manager-admin pi-manager pi-filemanager-admin pi-filemanager; do
                if [ -f "/etc/systemd/system/$u_.service" ]; then systemctl enable "$u_" >/dev/null 2>&1; systemctl restart "$u_" >/dev/null 2>&1; fi
            done
        fi
    elif [ "$UPGRADE" != 1 ]; then
        svc_stop
        if has_systemd; then systemctl disable pi-manager pi-manager-admin >/dev/null 2>&1 || true; fi
    fi
    if [ "$UPGRADE" = 1 ] && [ "$APP_TOUCHED" = 1 ] && ! has_systemd; then
        svc_start || true                        # the version that was put back, not the new one still in memory
    fi
    if lighttpd_test >/dev/null; then
        restart_lighttpd && ok "lighttpd restored and running." || warn "lighttpd did not come back up; check: sudo systemctl status lighttpd"
    else
        warn "lighttpd config still fails its test; check: sudo lighttpd -tt -f $LIGHTTPD_CONF"
    fi
}
FINISHED=0; UPGRADE=0
on_exit() {
    local rc=$?
    [ "$FINISHED" = 1 ] && return 0
    trap - EXIT INT
    if [ "$ROLLBACK" = 1 ]; then rollback; fi
    printf '%s\n' "${c_r}Setup did not finish (exit $rc). Your other sites' configuration was not changed.${c_0}" >&2
    exit "$rc"
}
trap on_exit EXIT
trap 'echo; die "Cancelled."' INT

# ----------------------------------------------------------------------------- 0. pre-flight
[ "$(id -u)" -eq 0 ] || die "Please run with sudo:  sudo bash $0"
if own_terminal; then
    die "This is Pi-Manager's own Terminal. It closes when setup restarts Pi-Manager, which would cut setup off halfway.
  Nothing was changed. To update, use the Versions page. Or run setup inside tmux, which keeps going:
      tmux new -s update      (no tmux yet? sudo apt install tmux)
  and then this same command again. Over SSH it works without tmux."
fi
[ -f "$HERE/filemanager-server.py" ] && [ -f "$HERE/static/app.js" ] || die "Run setup.sh from the unzipped pi-manager folder."
have lighttpd || die "lighttpd is not installed. This package adds to an existing lighttpd setup."
have lighty-enable-mod || die "lighty-enable-mod not found (expected on Debian / Raspberry Pi OS)."
[ -f "$LIGHTTPD_CONF" ] || die "$LIGHTTPD_CONF not found."
PY_NEW=""
if ! have python3; then
    yesno "python3 is not installed. Install it with apt now?" Y || die "python3 is needed."
    apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3
    PY_NEW=" python3"
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 7) else 1)' || die "python3 is too old (3.7+ needed)."

OWNER_USER="${SUDO_USER:-}"
[ "$OWNER_USER" = "root" ] && OWNER_USER=""
[ -n "$OWNER_USER" ] || OWNER_USER="$(getent passwd 1000 | cut -d: -f1 || true)"

echo
echo "${c_b}Pi-Manager $VERSION - setup${c_0}"
if [ "$UNATTENDED" = 1 ]; then echo "Your existing sites are not touched. Running with --keep-settings: no questions will be asked."
else echo "Your existing sites are not touched. Press Ctrl+C at any prompt to cancel."; fi
echo

say "Checking current lighttpd configuration"
if ! out="$(lighttpd_test)"; then
    # Often it's Pi-Manager's own conf from before, pointing at a folder or certificate that moved (a rename
    # by hand, say). Set our confs aside (copies in the backup) and test again: if that passes, they are
    # simply written fresh below. Anything else that fails is yours to fix first.
    SET_ASIDE=""
    for f_ in $LEGACY_LIGHTTPD conf-enabled/$(basename "$CONF_FILE") conf-enabled/$(basename "$GUARD_FILE"); do
        if [ -e "$LIGHTTPD_DIR/$f_" ] || [ -L "$LIGHTTPD_DIR/$f_" ]; then
            mkdir -p "$BACKUP_DIR/lighttpd/$(dirname "$f_")"
            cp -P -p "$LIGHTTPD_DIR/$f_" "$BACKUP_DIR/lighttpd/$f_"; rm -f "${LIGHTTPD_DIR:?}/${f_:?}"; SET_ASIDE="$SET_ASIDE $f_"
        fi
    done
    if [ -n "$SET_ASIDE" ] && lighttpd_test >/dev/null; then
        LEGACY_REMOVED=1
        warn "lighttpd's config only failed because of Pi-Manager's own old conf (it points at files that moved). It's set aside and written fresh below (copies in $BACKUP_DIR/lighttpd)."
    else
        for f_ in $SET_ASIDE; do cp -P -p "$BACKUP_DIR/lighttpd/$f_" "$LIGHTTPD_DIR/$f_"; done
        printf '%s\n' "$out" >&2
        die "Your lighttpd config already fails its self-test. Fix that first so this setup can't be blamed for it."
    fi
fi
ok "lighttpd config is valid ($(lighttpd -v 2>/dev/null | sed -n 1p))"
MAIN_PORT="$(lighttpd -p -f "$LIGHTTPD_CONF" 2>/dev/null | awk -F'= *' '!f && /^[[:space:]]*server\.port/ {gsub(/[^0-9]/,"",$2); p=$2; f=1} END {print p}')"
MAIN_PORT="${MAIN_PORT:-80}"
main_port_code() {   # HTTP status of a path on the main port, 000 if nothing answers
    local c=""
    have curl && c="$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:$MAIN_PORT$1" 2>/dev/null || true)"
    printf '%s' "${c:-000}"
}
MAIN_BEFORE="$(main_port_code /)"

# Find the HTTPS port(s) lighttpd already serves (e.g. another site's SSL config), from the
# parsed config, so no certificate paths are guessed. Our own port-mode socket is ignored.
detect_https_ports() {
    lighttpd -p -f "$LIGHTTPD_CONF" 2>/dev/null | awk -v mainport="$MAIN_PORT" '
        /\$SERVER\["socket"\] == "/ && /\{[[:space:]]*$/ {
            if (match($0, /== "[^"]*"/)) { sock = substr($0, RSTART + 4, RLENGTH - 5) }
            depth = 1; ssl = 0; ours = 0; next
        }
        depth > 0 && /ssl\.engine[[:space:]]*=[[:space:]]*"enable"/ { ssl = 1 }
        depth > 0 && /\/etc\/pi-filemanager\/|\/var\/www\/html\/(pi-manager|filemanager)\/tls\// { ours = 1 }
        depth > 0 && /^[[:space:]]*\} # end of \$SERVER\["socket"\]/ {
            if (ssl && !ours) { n = split(sock, a, ":"); print a[n] }
            depth = 0; next
        }
        depth == 0 && /^[[:space:]]*ssl\.engine[[:space:]]*=[[:space:]]*"enable"/ { print mainport }
    ' | grep -E '^[0-9]+$' | sort -un || true
}
HTTPS_PORTS="$(detect_https_ports | paste -sd' ' -)"
HTTPS_PORT=""
for p_ in $HTTPS_PORTS; do [ "$p_" = 443 ] && HTTPS_PORT=443; done
[ -z "$HTTPS_PORT" ] && HTTPS_PORT="${HTTPS_PORTS%% *}"
if [ -n "$HTTPS_PORT" ]; then ok "found your existing HTTPS on port(s): $HTTPS_PORTS"; else ok "no existing HTTPS found in your lighttpd config"; fi

MIGRATE=0; RENAME=0; OLD_URL=0; SRC_ETC="$ETC_DIR"
if [ ! -f "$ETC_DIR/install.env" ] && [ -f "$PREV_APP_DIR/conf/install.env" ]; then
    RENAME=1; SRC_ETC="$PREV_APP_DIR/conf"         # 2.2 to 2.20: the "filemanager" names
elif [ ! -f "$ETC_DIR/install.env" ] && [ -f "$OLD_ETC_DIR/install.env" ]; then
    MIGRATE=1; SRC_ETC="$OLD_ETC_DIR"
fi
OLD_DATA_DIR=""; OLD_FASTCGI=0; OLD_PKGS=""
if [ -f "$SRC_ETC/install.env" ]; then
    # shellcheck disable=SC1091
    . "$SRC_ETC/install.env"
    OLD_DATA_DIR="${PFM_DATA_DIR:-}"; OLD_FASTCGI="${PFM_ENABLED_FASTCGI:-0}"
    OLD_PKGS="${PFM_INSTALLED_PKGS:-}"
    OLD_URL="${PFM_OLD_URL:-1}"          # (installs from before 2.21 don't say: they used the old address)
    if [ "${PFM_ENGINE:-}" = python ]; then
        UPGRADE=1
        say "An existing installation was found (installed $INSTALLED_AT). It will be upgraded."
    fi
fi

port_free() { # port -> 0 if nothing listens on it and lighttpd's config doesn't use it
    local p="$1" f hex
    # -R: the files in conf-enabled are symlinks, which -r skips. Our own conf doesn't count (an upgrade keeps its port).
    while IFS= read -r f; do
        grep -qsE "Pi-Manager|Pi File Manager" "$f" || return 1   # (older versions wrote the old name)
    done < <(grep -RlsE "^[^#]*(server\.port[[:space:]]*=[[:space:]]*$p\b|:$p\")" "$LIGHTTPD_CONF" "$LIGHTTPD_DIR"/conf-enabled/)
    # lighttpd's parsed config also covers files it includes from anywhere else. Our own conf only ever names
    # the port it has now, which port_ok accepts before asking here.
    if lighttpd -p -f "$LIGHTTPD_CONF" 2>/dev/null | grep -E "^[^#]*(server\.port[[:space:]]*=[[:space:]]*$p([^0-9]|\$)|:$p\")" >/dev/null; then
        return 1
    fi
    if have ss; then
        [ -n "$(ss -Hltn "sport = :$p" 2>/dev/null)" ] && return 1
    elif [ -r /proc/net/tcp ]; then                       # no ss: the kernel's own list of listening sockets
        hex="$(printf ':%04X' "$p")"
        awk -v h="$hex" '$4 == "0A" && substr($2, length($2) - 4) == h { f = 1 } END { exit !f }' /proc/net/tcp /proc/net/tcp6 2>/dev/null && return 1
    fi
    return 0
}
port_users() { # port -> the programs listening on it, e.g. "nginx,python3" (empty if it can't tell)
    have ss || return 0
    ss -Hltnp "sport = :$1" 2>/dev/null | grep -o '(("[^"]*"' | cut -d'"' -f2 | sort -u | paste -sd, - || true
}
# Ports from 1024 up that browsers refuse to open (they belong to other protocols)
BROWSER_BLOCKED=" 1719 1720 1723 2049 3659 4045 4190 5060 5061 6000 6566 6665 6666 6667 6668 6669 6679 6697 10080 "
port_ok() { # port -> 0 if Pi-Manager can have it as its own port; otherwise says why (on stderr)
    local p="$1" who
    [[ "$p" =~ ^[1-9][0-9]{3,4}$ ]] && [ "$p" -ge 1024 ] && [ "$p" -le 65535 ] || { warn "Use a number between 1024 and 65535."; return 1; }
    case "$BROWSER_BLOCKED" in *" $p "*) warn "Browsers refuse to open port $p (it's kept for another kind of service). Pick another."; return 1 ;; esac
    if [ "$UPGRADE" = 1 ] && [ "$p" = "${PFM_SVC_PORT:-}" ]; then
        warn "Port $p is where Pi-Manager's service listens inside the Pi. Pick another."; return 1
    fi
    if [ "$UPGRADE" = 1 ] && [ "${PFM_MODE:-}" = port ] && [ "$p" = "${PFM_PORT:-}" ]; then return 0; fi   # its own port now
    port_free "$p" && return 0
    who="$(port_users "$p")"
    warn "Port $p is already in use${who:+ (by $who)}. Pick another: nothing that uses it now is moved or stopped."
    return 1
}

# ---- certificates (own-port mode's certificate authority, and finding yours in shared mode)
HOST_SHORT="$(hostname -s 2>/dev/null || hostname)"
HOST_FQDN="$(hostname -f 2>/dev/null || echo "$HOST_SHORT")"
pi_ipv4s() { hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+(\.[0-9]+){3}$' || true; }
# The names a certificate for this Pi covers, one per line (DNS:<name> or IP:<address>): localhost, its host
# names and its IPv4 addresses. Odd host names (anything but letters, digits, dots and dashes) are left out.
tls_wanted() { tls_wanted_all | awk '!seen[$0]++'; }     # (the full host name is often the short one)
tls_wanted_all() {
    local h
    for h in localhost "$HOST_SHORT" "$HOST_SHORT.local" "$HOST_FQDN"; do
        h="$(printf '%s' "$h" | tr '[:upper:]' '[:lower:]')"
        [[ "$h" =~ ^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$ ]] && echo "DNS:$h"
    done
    echo "IP:127.0.0.1"
    pi_ipv4s | sed 's/^/IP:/'
}
# What the CA may vouch for (its name constraints, kept in CA_NAMES): the names above, 127.0.0.0/8, the networks
# allowed to connect, and any address of the Pi outside them. Nothing else, so even its key couldn't be used
# to pass off any other site.
ca_scope() {
    { tls_wanted | grep '^DNS:'; echo "IP:127.0.0.0/8"; for n in $ALLOWED_NETS; do echo "IP:$n"; done; tls_wanted | grep '^IP:'; } |
    python3 -c '
import sys, ipaddress
nets, out = [], []
for line in sys.stdin.read().split():
    kind, _, v = line.partition(":")
    if kind == "DNS":
        if line not in out: out.append(line)
        continue
    try: n = ipaddress.ip_network(v, strict=False)
    except ValueError: continue
    if n.version == 4 and not any(n.subnet_of(m) for m in nets):
        nets.append(n); out.append("IP:%s" % n)
print("\n".join(out))'
}
# The wanted names the CA in CA_NAMES may vouch for ($1 = covered) or may not ($1 = uncovered)
ca_filter() {
    tls_wanted | PFM_SCOPE="$(cat "$CA_NAMES" 2>/dev/null || true)" PFM_WANT="$1" python3 -c '
import os, sys, ipaddress
dns, nets = set(), []
for line in os.environ["PFM_SCOPE"].split():
    kind, _, v = line.partition(":")
    if kind == "DNS": dns.add(v)
    elif kind == "IP":
        try: nets.append(ipaddress.ip_network(v, strict=False))
        except ValueError: pass
for line in sys.stdin.read().split():
    kind, _, v = line.partition(":")
    ok = (any(v == d or v.endswith("." + d) for d in dns) if kind == "DNS"
          else any(ipaddress.ip_address(v) in n for n in nets))
    if ok == (os.environ["PFM_WANT"] == "covered"): print(line)'
}
ca_usable() { # 0 if our CA's key, certificate and scope are all there and it's good for 90 more days
    [ -s "$CA_KEY" ] && [ -s "$CA_CRT" ] && [ -s "$CA_NAMES" ] || return 1
    openssl x509 -in "$CA_CRT" -noout -checkend 7776000 >/dev/null 2>&1 || return 1
    [ "$(openssl x509 -in "$CA_CRT" -noout -pubkey 2>/dev/null)" = "$(openssl pkey -in "$CA_KEY" -pubout 2>/dev/null)" ]
}
make_ca() { # a new CA for this Pi: EC P-256, 10 years, may only sign server certificates for ca_scope's names
    local t i=0 line
    t="$(mktemp -d)"
    ca_scope > "$t/names"
    [ -s "$t/names" ] || { rm -rf "$t"; die "Could not work out this Pi's names and networks for its certificate authority."; }
    {
        printf '%s\n' "[req]" "distinguished_name = dn" "x509_extensions = v3" "prompt = no" \
            "[dn]" "CN = Pi-Manager CA for $HOST_SHORT" "O = Pi-Manager (this Pi only)" \
            "[v3]" "basicConstraints = critical, CA:TRUE, pathlen:0" "keyUsage = critical, keyCertSign, cRLSign" \
            "subjectKeyIdentifier = hash" "nameConstraints = critical, @nc" "[nc]"
        while IFS= read -r line; do
            i=$((i + 1))
            case "$line" in
                DNS:*) echo "permitted;DNS.$i = ${line#DNS:}" ;;
                IP:*)  echo "permitted;IP.$i = $(python3 -c 'import sys, ipaddress; n = ipaddress.ip_network(sys.argv[1]); print("%s/%s" % (n.network_address, n.netmask))' "${line#IP:}")" ;;
            esac
        done < "$t/names"
    } > "$t/ca.cnf"
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$t/ca.key" 2>/dev/null &&
    openssl req -x509 -new -config "$t/ca.cnf" -key "$t/ca.key" -sha256 -days 3650 \
        -set_serial "0x$(openssl rand -hex 16)" -out "$t/ca.crt" 2>"$t/err" \
        || { cat "$t/err" >&2; rm -rf "$t"; die "openssl could not create the certificate authority."; }
    # the key: root only. The certificate: readable by the service, which offers it for download.
    install -o root -g root -m 0600 "$t/ca.key" "$CA_KEY.new"
    install -o root -g root -m 0600 "$t/names" "$CA_NAMES.new"
    install -o root -g "$SVC_GROUP" -m 0644 "$t/ca.crt" "$CA_CRT.new"
    rm -rf "$t"
    mv -f "$CA_KEY.new" "$CA_KEY"; mv -f "$CA_NAMES.new" "$CA_NAMES"; mv -f "$CA_CRT.new" "$CA_CRT"
}
leaf_ok() { # 0 if TLS_DIR's certificate is our CA's, matches its key, is good for 60 more days and covers $1's names
    local c="$TLS_DIR/cert.pem" k="$TLS_DIR/key.pem" have n
    [ -s "$c" ] && [ -s "$k" ] || return 1
    openssl verify -CAfile "$CA_CRT" -purpose sslserver "$c" >/dev/null 2>&1 || return 1
    openssl x509 -in "$c" -noout -checkend 5184000 >/dev/null 2>&1 || return 1
    [ "$(openssl x509 -in "$c" -noout -pubkey 2>/dev/null)" = "$(openssl pkey -in "$k" -pubout 2>/dev/null)" ] || return 1
    have="$(openssl x509 -in "$c" -noout -ext subjectAltName 2>/dev/null | sed 1d | tr ',' '\n' | sed 's/^[[:space:]]*//; s/^IP Address:/IP:/' || true)"
    for n in $1; do printf '%s\n' "$have" | grep -xF "$n" >/dev/null || return 1; done
}
make_leaf() { # $1 = names -> TLS_DIR/cert.pem + key.pem, signed by our CA (825 days: the most Apple devices accept)
    local t
    t="$(mktemp -d)"
    printf '%s\n' "basicConstraints = critical, CA:FALSE" "keyUsage = critical, digitalSignature" \
        "extendedKeyUsage = serverAuth" "subjectAltName = $(printf '%s' "$1" | tr ' ' ',')" \
        "subjectKeyIdentifier = hash" "authorityKeyIdentifier = keyid" > "$t/ext"
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$t/key.pem" 2>/dev/null &&
    openssl req -new -key "$t/key.pem" -subj "/CN=$HOST_SHORT Pi-Manager" -out "$t/req.csr" 2>/dev/null &&
    openssl x509 -req -in "$t/req.csr" -CA "$CA_CRT" -CAkey "$CA_KEY" -set_serial "0x$(openssl rand -hex 16)" \
        -days 825 -sha256 -extfile "$t/ext" -out "$t/cert.pem" 2>"$t/err" &&
    openssl verify -CAfile "$CA_CRT" -purpose sslserver "$t/cert.pem" >/dev/null 2>>"$t/err" \
        || { cat "$t/err" >&2; rm -rf "$t"; die "openssl could not create the HTTPS certificate."; }
    # lighttpd re-reads these as www-data on a graceful reload, so www-data must be able to read them
    install -d -o root -g www-data -m 0750 "$TLS_DIR"
    install -o root -g www-data -m 0640 "$t/key.pem" "$TLS_DIR/key.pem.new"
    install -o root -g www-data -m 0644 "$t/cert.pem" "$TLS_DIR/cert.pem.new"
    rm -rf "$t"
    mv -f "$TLS_DIR/key.pem.new" "$TLS_DIR/key.pem"; mv -f "$TLS_DIR/cert.pem.new" "$TLS_DIR/cert.pem"
}
drop_ca() { rm -f "$CA_KEY" "$CA_NAMES" "$CA_CRT"; }   # (copies stay in this run's root-only backup)
fp() { openssl x509 -in "$1" -noout -fingerprint -sha256 2>/dev/null | cut -d= -f2; }

# Shared mode: the certificate lighttpd uses on that port, and ssl.ca-file, from its parsed config (so files it
# includes from anywhere count). Lines: "pem <path>" and "ca <path>", the port's own first, then the global ones.
https_files() {
    lighttpd -p -f "$LIGHTTPD_CONF" 2>/dev/null | awk -v port="$1" -v mainport="$MAIN_PORT" '
        /\$SERVER\["socket"\] == "/ && /\{[[:space:]]*$/ {
            s = ""; if (match($0, /== "[^"]*"/)) s = substr($0, RSTART + 4, RLENGTH - 5)
            n = split(s, a, ":"); here = (a[n] == port); depth = 1; next
        }
        depth > 0 && /^[[:space:]]*\} # end of \$SERVER\["socket"\]/ { depth = 0; next }
        /^[[:space:]]*ssl\.(pemfile|ca-file)[[:space:]]*=[[:space:]]*"/ {
            k = ($0 ~ /ssl\.pemfile/) ? "pem" : "ca"
            if (!match($0, /"[^"]*"/)) next
            v = k " " substr($0, RSTART + 1, RLENGTH - 2)
            if (depth > 0 && here) own[++no] = v
            else if (depth == 0) glob[++ng] = v
        }
        END { for (i = 1; i <= no; i++) print own[i]; for (i = 1; i <= ng; i++) print glob[i] }
    ' || true
}
# -> the path of YOUR certificate authority's certificate, when it signed the HTTPS certificate on port $1 and
# sits in ssl.ca-file or next to that certificate. Only a self-signed root with CA:TRUE that the certificate
# checks out against counts (so never a public CA's intermediate). Files holding a private key are skipped.
# Everything is only read.
find_their_ca() {
    have openssl || return 0
    local t pem="" k v c dir subj iss n=0
    while IFS=' ' read -r k v; do [ "$k" = pem ] && [ -z "$pem" ] && pem="$v"; done < <(https_files "$1")
    [ -n "$pem" ] && [ -r "$pem" ] || return 0
    t="$(mktemp -d)"
    if ! openssl x509 -in "$pem" -out "$t/leaf.pem" 2>/dev/null; then rm -rf "$t"; return 0; fi
    iss="$(openssl x509 -in "$t/leaf.pem" -noout -issuer -nameopt RFC2253 2>/dev/null | sed 's/^issuer= *//')"
    subj="$(openssl x509 -in "$t/leaf.pem" -noout -subject -nameopt RFC2253 2>/dev/null | sed 's/^subject= *//')"
    if [ -z "$iss" ] || [ "$iss" = "$subj" ]; then rm -rf "$t"; return 0; fi     # self-signed: there is no CA
    dir="$(dirname "$pem")"
    {
        while IFS=' ' read -r k v; do [ "$k" = ca ] && printf '%s\0' "$v"; done < <(https_files "$1")
        find "$dir" -maxdepth 1 -type f \( -name '*.crt' -o -name '*.pem' -o -name '*.cer' \) -size -64k -print0 2>/dev/null || true
    } > "$t/cands"
    while IFS= read -r -d '' c; do
        n=$((n + 1)); [ "$n" -le 64 ] || break
        [ -r "$c" ] && [ ! "$c" -ef "$pem" ] || continue
        grep -q 'PRIVATE KEY' "$c" 2>/dev/null && continue
        [ "$(openssl x509 -in "$c" -noout -subject -nameopt RFC2253 2>/dev/null | sed 's/^subject= *//')" = "$iss" ] || continue
        [ "$(openssl x509 -in "$c" -noout -issuer -nameopt RFC2253 2>/dev/null | sed 's/^issuer= *//')" = "$iss" ] || continue
        openssl x509 -in "$c" -noout -text 2>/dev/null | grep -A1 'Basic Constraints' | grep 'CA:TRUE' >/dev/null || continue
        openssl verify -CAfile "$c" "$t/leaf.pem" >/dev/null 2>&1 || continue
        printf '%s\n' "$c"; break
    done < "$t/cands"
    rm -rf "$t"
}

# ----------------------------------------------------------------------------- 1. questions
# Where it lives, its port and its certificate. Asked on a first install, on a re-run that doesn't keep the
# settings, and with --https. Your other sites, and their ports and certificates, are never changed.
ask_where() {
    local c_ def_mode def_port n_ from_
    echo
    say "Where should Pi-Manager live?"
    if [ -n "$HTTPS_PORT" ]; then
        HTTPS_SUFFIX=""; [ "$HTTPS_PORT" != 443 ] && HTTPS_SUFFIX=":$HTTPS_PORT"
        echo "    1) https://<pi-ip>$HTTPS_SUFFIX/$URL_DIR/ - next to your other sites, using the HTTPS"
        echo "       you already have (same certificate). http:// is always redirected to https://."
        echo "    2) Its own port with its own certificate (e.g. https://<pi-ip>:8443/$URL_DIR/)."
        echo "       A separate browser origin, so a bug in one of your other pages can't reach it."
        def_mode=1; [ "${PFM_MODE:-}" = port ] && def_mode=2
        while true; do
            c_="$(ask "  Choose 1 or 2" "$def_mode")"
            case "$c_" in 1) MODE=shared; break ;; 2) MODE=port; break ;; esac
        done
    else
        echo "    No HTTPS was found in your lighttpd config, so it gets its own port and certificate."
        echo "    (Your other sites are left exactly as they are: nothing of theirs is switched to HTTPS.)"
        MODE=port
    fi
    USE_HTTPS=1          # always HTTPS: the password and your files never cross the WLAN in plain text
    if [ "$MODE" = shared ]; then PORT="$HTTPS_PORT"; return 0; fi
    # suggest the port it has now, else 8443, else the first free one after 8443
    def_port=8443; [ "${PFM_MODE:-}" = port ] && [ -n "${PFM_PORT:-}" ] && def_port="$PFM_PORT"
    from_="$def_port"; n_=0
    while ! port_ok "$def_port" 2>/dev/null; do
        n_=$((n_ + 1)); [ "$n_" -le 200 ] || { def_port=""; break; }
        def_port=$((from_ + n_))
    done
    echo
    echo "    Pi-Manager's port: any free port from 1024 up. It's checked first, and a port something else"
    echo "    already uses (another site, or any other program) is refused, so nothing of yours is moved."
    [ -n "$def_port" ] && [ "$def_port" != "$from_" ] && echo "    (Port $from_ is in use, so $def_port is suggested.)"
    while true; do
        PORT="$(ask "  Port" "$def_port")"
        port_ok "$PORT" && break
        [ "$UNATTENDED" = 1 ] && die "No free port to use."
    done
}
# Own-port mode: a self-signed certificate, or one from a small certificate authority (CA) just for this Pi
ask_cert() {
    local c_ def_ unc_
    echo
    say "Certificate for https://<pi-ip>:$PORT/$URL_DIR/"
    echo "    1) Self-signed. Each browser warns that the connection isn't private until you accept it,"
    echo "       on every device (and again if the browser forgets)."
    echo "    2) Signed by a small certificate authority (CA) just for this Pi. Install its certificate once on each"
    echo "       phone or PC (the sign-in page has a download link and the steps) and the warning goes away."
    echo "       Its private key stays on the Pi, readable by root only, and the CA can only vouch for this Pi's"
    echo "       names ($HOST_SHORT, $HOST_SHORT.local) and your local networks ($ALLOWED_NETS), never for any other site."
    echo "    Either way only Pi-Manager's own certificate is made; your other certificates are never touched."
    def_=2                                                           # a first install
    if [ "${PFM_TLS:-}" = ca ]; then def_=2
    elif [ "$UPGRADE" = 1 ] && [ "${PFM_MODE:-}" = port ]; then def_=1   # it has a self-signed one now: keep that
    fi
    while true; do
        c_="$(ask "  Choose 1 or 2" "$def_")"
        case "$c_" in 1) TLS_KIND=self; break ;; 2) TLS_KIND=ca; break ;; esac
    done
    ASKED_CERT=1; NEW_CA=0
    if [ "$TLS_KIND" = ca ] && [ "${PFM_TLS:-}" = ca ] && [ -s "$CA_KEY" ] && [ -s "$CA_CRT" ] && [ -s "$CA_NAMES" ]; then
        unc_="$(ca_filter uncovered | sed 's/^[A-Z]*://' | paste -sd' ' - || true)"
        echo "    This Pi already has its certificate authority (SHA-256 $(fp "$CA_CRT"))."
        [ -n "$unc_" ] && echo "    It doesn't cover: $unc_ (the Pi's names or addresses changed). A new one would."
        if yesno "  Keep it? (devices that installed it keep working; No = a new one, to install again on each device)" "$( [ -n "$unc_" ] && echo N || echo Y )"; then
            NEW_CA=0
        else
            NEW_CA=1
        fi
    elif [ "$TLS_KIND" = ca ]; then
        NEW_CA=1
    fi
}
# Shared mode: offer YOUR CA's certificate for download, when one signed your HTTPS certificate
ask_their_ca() {
    local their_
    their_="$(find_their_ca "$HTTPS_PORT")"
    TLS_KIND=shared
    [ -n "$their_" ] || return 0
    echo
    say "Your HTTPS certificate is signed by your own certificate authority: $their_"
    echo "    Pi-Manager can offer that authority's certificate (only the public certificate, never a key) for download"
    echo "    on its sign-in page, with the steps to install it on a phone or PC so the browser trusts the Pi."
    echo "    It's only read (and copied again on each setup run). Nothing of yours is changed."
    if yesno "  Offer it for download?" Y; then TLS_KIND=shared-ca; THEIR_CA="$their_"; fi
}
THEIR_CA=""; NEW_CA=0; TLS_KIND=""; TLS_PREF=""; ASKED_CERT=0
KEEP_CONFIG=0
[ "$MIGRATE" = 1 ] && say "It will be moved from $OLD_OPT_DIR and $OLD_ETC_DIR to $APP_DIR (so your site backups include it)."
if [ "$MIGRATE" = 1 ] || [ "$RENAME" = 1 ] || [ -d "$PREV_APP_DIR" ]; then OLD_URL=1; fi
[ "$RENAME" = 1 ] && say "It gets its new name: $PREV_APP_DIR moves to $APP_DIR, the services become pi-manager and pi-manager-admin, and the address becomes /$URL_DIR/ (the old /$OLD_URL_DIR/ address forwards there). Your settings and passwords are kept."
if [ "$UPGRADE" = 1 ] && [ -f "$SRC_ETC/config.json" ] && [ -n "${PFM_RUN_USER:-}" ]; then
    if [ "$UNATTENDED" = 1 ]; then
        [ -f "$SRC_ETC/auth.json" ] || die "--keep-settings: the login password file is missing ($SRC_ETC/auth.json). Nothing was changed. Run setup without --keep-settings."
        [ "${PFM_ADMIN:-0}" != 1 ] || [ -f "$SRC_ETC/admin.json" ] || die "--keep-settings: the admin password file is missing ($SRC_ETC/admin.json). Nothing was changed. Run setup without --keep-settings."
    fi
    if [ "$HTTPS_ONLY" = 1 ]; then KEEP_CONFIG=1; say "--https: your other settings and both passwords are kept."
    elif yesno "Keep your existing settings and password?" Y; then KEEP_CONFIG=1; fi
elif [ "$UNATTENDED" = 1 ]; then
    die "--keep-settings: there are no settings to keep (no 2.x install with its settings was found). Nothing was changed. Run setup without --keep-settings."
elif [ "$HTTPS_ONLY" = 1 ]; then
    die "--https changes an existing install, and none with its settings was found. Nothing was changed. Run setup without --https."
fi

if [ "$KEEP_CONFIG" = 1 ]; then
    RUN_USER="$PFM_RUN_USER"; WHOLE="$PFM_WHOLE"; HOME_REL="$PFM_HOME_REL"; ADMIN="$PFM_ADMIN"
    DATA_DIR="$PFM_DATA_DIR"; PORT="$PFM_PORT"; USE_HTTPS=1; ALLOWED_NETS="$PFM_ALLOWED_NETS"
    [ "${PFM_HTTPS:-1}" = 1 ] || say "Plain-http mode is no longer offered: port $PORT will now use HTTPS (self-signed)."
    MAX_UPLOAD="$PFM_MAX_UPLOAD"; MODE="$PFM_MODE"; SVC_PORT="$PFM_SVC_PORT"
    if [ "$HTTPS_ONLY" = 1 ]; then
        ask_where
        if [ "$MODE" = port ]; then ask_cert; else ask_their_ca; fi
    else
        # an upgrade: the same port and the same kind of certificate (installs from before 2.24 have no
        # PFM_TLS: they keep their self-signed certificate, or your HTTPS's, as they were)
        if [ "$MODE" = shared ]; then
            [ -n "$HTTPS_PORT" ] || die "Your HTTPS setup is no longer found in lighttpd; re-run and choose new settings."
            PORT="$HTTPS_PORT"
            TLS_KIND=shared
            if [ "${PFM_TLS:-}" = shared-ca ]; then
                THEIR_CA="$(find_their_ca "$HTTPS_PORT")"
                if [ -n "$THEIR_CA" ]; then TLS_KIND=shared-ca
                else
                    TLS_PREF=shared-ca      # offered again once it's back, at the next setup run
                    warn "Your own certificate authority's certificate wasn't found next to your HTTPS certificate, so the sign-in page doesn't offer it for now. The next setup run looks again."
                fi
            fi
        else
            TLS_KIND=self; [ "${PFM_TLS:-}" = ca ] && TLS_KIND=ca
        fi
    fi
else
    echo
    say "Which Pi user should Pi-Manager run as? (it can do what this user can do, and more only with admin unlock)"
    while true; do
        RUN_USER="$(ask "  User" "${PFM_RUN_USER:-$OWNER_USER}")"
        RUN_UID="$(id -u "$RUN_USER" 2>/dev/null || echo x)"
        [[ "$RUN_UID" =~ ^[0-9]+$ ]] || { warn "There is no user called \"$RUN_USER\"."; continue; }
        [ "$RUN_UID" -ge 1000 ] || { warn "Pick your normal login user (not root or a system user)."; continue; }
        break
    done
    USER_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"

    echo
    say "What should it show?"
    echo "    1) The whole filesystem, opening in your home folder ($USER_HOME)."
    echo "       You can only change what $RUN_USER may change (plus admin unlock, below)."
    echo "    2) Only one folder: Files shows nothing outside it. (The Terminal can still read what $RUN_USER may read.)"
    DEF_SHOW=1; [ "${PFM_WHOLE:-1}" = 0 ] && DEF_SHOW=2
    while true; do
        c_="$(ask "  Choose 1 or 2" "$DEF_SHOW")"
        case "$c_" in 1) WHOLE=1; break ;; 2) WHOLE=0; break ;; esac
    done
    if [ "$WHOLE" = 1 ]; then
        DATA_DIR="/"; HOME_REL="${USER_HOME#/}"
    else
        DEF_DIR="$USER_HOME"; [ "${PFM_WHOLE:-1}" = 0 ] && DEF_DIR="${PFM_DATA_DIR:-$USER_HOME}"
        while true; do
            DATA_DIR="$(ask "  Folder" "$DEF_DIR")"
            DATA_DIR="${DATA_DIR%/}"
            case "$DATA_DIR" in /*) ;; *) warn "Use an absolute path (starting with /)."; continue ;; esac
            case "$DATA_DIR/" in
                /|/etc/*|/bin/*|/sbin/*|/usr/*|/boot/*|/proc/*|/sys/*|/dev/*|/run/*|/var/lib/*|/root/*|/lib/*)
                    warn "Refusing a system folder. Choose 1 for the whole filesystem instead."; continue ;;
            esac
            break
        done
        HOME_REL=""
    fi

    echo
    say "Admin unlock: lets you change root-owned files from the browser."
    echo "    You type a password again to unlock it (it can be your login password), and it locks after 10 minutes."
    echo "    The root part runs as a separate small service. It only answers $RUN_USER and root, and does nothing without the password."
    if yesno "  Turn on admin unlock?" "$( [ "${PFM_ADMIN:-1}" = 0 ] && echo N || echo Y )"; then ADMIN=1; else ADMIN=0; fi

    ask_where
    echo
    say "Which networks may connect? (any other address gets 403 Forbidden)"
    DETECTED="$(ip -o -4 route show proto kernel scope link 2>/dev/null \
        | awk '$3 !~ /^(docker|br-|veth|virbr|lxc|tailscale|zt)/ {print $1}' \
        | grep -E '^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)' | sort -u | paste -sd' ' - || true)"
    [ -n "$DETECTED" ] || DETECTED="192.168.0.0/16"
    echo "    Detected local network(s): $DETECTED   (127.0.0.1 is always allowed)"
    echo "    A tunnel or proxy that runs on this Pi (Cloudflare Tunnel, ngrok...) counts as 127.0.0.1, so its visitors"
    echo "    would get as far as the sign-in page. Don't point one at Pi-Manager."
    while true; do
        ALLOWED_NETS="$(ask "  Allowed networks, space separated" "${PFM_ALLOWED_NETS:-$DETECTED}")"
        bad=0
        for n in $ALLOWED_NETS; do valid_cidr "$n" || { warn "\"$n\" is not an IPv4 network like 192.168.1.0/24"; bad=1; }; done
        [ -n "$ALLOWED_NETS" ] && [ "$bad" = 0 ] && break
    done
    if [ "$MODE" = port ]; then ask_cert; else ask_their_ca; fi

    echo
    echo "    Upload size limit. 0 = no limit: an upload is only refused if the disk"
    echo "    would end up with less than 256 MB free."
    while true; do
        MAX_UPLOAD="$(ask "  Largest single file allowed, in MB (0 = no limit)" "0")"
        [[ "$MAX_UPLOAD" =~ ^[0-9]+$ ]] && break
        warn "Type a number of MB, or 0 for no limit."
    done

    SVC_PORT="${PFM_SVC_PORT:-8091}"
    if [ "$UPGRADE" != 1 ]; then
        while ! port_free "$SVC_PORT" || [ "$SVC_PORT" = "$PORT" ]; do SVC_PORT=$((SVC_PORT + 1)); done
    fi
fi

# ----------------------------------------------------------------------------- 2. packages + lighttpd modules
say "Checking packages"
NEED_PKGS=()
if [ "$MODE" = port ] && [ "$USE_HTTPS" = 1 ]; then
    have openssl || NEED_PKGS+=(openssl)
    if ! dpkg -s lighttpd-mod-openssl >/dev/null 2>&1 && apt-cache show lighttpd-mod-openssl >/dev/null 2>&1; then
        NEED_PKGS+=(lighttpd-mod-openssl)
    fi
fi
INSTALLED_PKGS="${PFM_INSTALLED_PKGS:-}$PY_NEW"
note_installed() {   # packages that weren't there before and are now: the uninstaller lists them
    local p_
    for p_ in "$@"; do
        if dpkg -s "$p_" 2>/dev/null | grep '^Status: install ok installed' >/dev/null; then
            case " $INSTALLED_PKGS " in *" $p_ "*) ;; *) INSTALLED_PKGS="$INSTALLED_PKGS $p_" ;; esac
        fi
    done
}
if [ "${#NEED_PKGS[@]}" -gt 0 ]; then
    echo "    Needed: ${NEED_PKGS[*]}"
    yesno "  Install them with apt now?" Y || die "Cannot continue without: ${NEED_PKGS[*]}"
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${NEED_PKGS[@]}"
    INSTALLED_PKGS="$INSTALLED_PKGS ${NEED_PKGS[*]}"
fi
ok "python $(python3 -c 'import platform; print(platform.python_version())'), no PHP needed"

# disk tools for the Storage / Partition Manager / Ventoy / SD Imager pages (optional: those tabs say what's missing)
DISK_PKGS=()
for pair in parted:parted mkfs.vfat:dosfstools mkfs.exfat:exfatprogs mkfs.ntfs:ntfs-3g partprobe:parted; do
    cmd="${pair%%:*}"; pkg="${pair#*:}"
    PATH="$PATH:/usr/sbin:/sbin" command -v "$cmd" >/dev/null 2>&1 && continue
    case " ${DISK_PKGS[*]} " in *" $pkg "*) ;; *) apt-cache show "$pkg" >/dev/null 2>&1 && DISK_PKGS+=("$pkg") ;; esac
done
if [ "${#DISK_PKGS[@]}" -gt 0 ]; then
    echo "    The Partition Manager, Ventoy and SD Imager use these standard disk tools, which aren't installed: ${DISK_PKGS[*]}"
    if yesno "  Install them with apt now? (No = what needs them won't work until you add them from the Versions card)" Y; then
        apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${DISK_PKGS[@]}" || warn "Couldn't install all of: ${DISK_PKGS[*]}"
        note_installed "${DISK_PKGS[@]}"
    fi
else
    ok "disk tools are installed (parted, mkfs for ext4 / FAT32 / exFAT / NTFS)"
fi

# 7-Zip, for making and extracting .7z files in the Files tab and archives with a password (optional: plain .zip and .tar.gz need nothing extra)
if have 7zz || have 7z || have 7za; then
    ok "7-Zip is installed (for .7z files and archives with a password)"
else
    P7=""
    for p_ in 7zip p7zip-full; do apt-cache show "$p_" >/dev/null 2>&1 && { P7="$p_"; break; }; done
    if [ -n "$P7" ]; then
        echo "    7-Zip isn't installed. Without it, .zip and .tar.gz still work, but not .7z files or archives with a password."
        if yesno "  Install it ($P7) with apt now?" Y; then
            apt-get update -qq
            DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$P7" || warn "Couldn't install $P7"
            note_installed "$P7"
        fi
    fi
fi

# Ventoy, for the Ventoy page (Drives → Ventoy) (optional, needs admin unlock). The pinned release is
# downloaded once, checked against its official SHA-256 and unpacked into a folder only root can change,
# because it runs as root. It can also be added later from the Ventoy page.
VENTOY_VER="1.1.19"
VENTOY_SHA="7eaa775fc5ecaef75ee81b5f0e98c976560db8e1d4032190ea8d70144da1e4a9"
VENTOY_URLS="https://github.com/ventoy/Ventoy/releases/download/v$VENTOY_VER/ventoy-$VENTOY_VER-linux.tar.gz https://sourceforge.net/projects/ventoy/files/v$VENTOY_VER/ventoy-$VENTOY_VER-linux.tar.gz/download"
VENTOY_HOME="${PFM_VENTOY_HOME:-/usr/local/lib/pi-manager/ventoy}"
OLD_VENTOY_HOME="/usr/local/lib/pi-filemanager/ventoy"
if [ -d "$OLD_VENTOY_HOME" ] && [ ! -e "$VENTOY_HOME" ] && [ -z "${PFM_VENTOY_HOME:-}" ]; then   # (its folder before 2.21)
    mkdir -p "$(dirname "$VENTOY_HOME")" && chmod 755 "$(dirname "$VENTOY_HOME")" && mv "$OLD_VENTOY_HOME" "$VENTOY_HOME" && VT_MOVED=1
    rmdir "$(dirname "$OLD_VENTOY_HOME")" 2>/dev/null || true
fi
install_ventoy() {
    local tmp url got="" top="ventoy-$VENTOY_VER"
    have curl || { warn "curl isn't installed (sudo apt install curl)"; return 1; }
    tmp="$(mktemp -d)" || return 1
    for url in $VENTOY_URLS; do
        curl -fsSL --retry 2 --connect-timeout 20 --max-time 1800 -o "$tmp/v.tgz" "$url" && { got=1; break; }
    done
    if [ -z "$got" ]; then rm -rf -- "$tmp"; warn "Couldn't download Ventoy (is the Pi online?)"; return 1; fi
    if [ "$(sha256sum "$tmp/v.tgz" | cut -d' ' -f1)" != "$VENTOY_SHA" ]; then
        rm -rf -- "$tmp"; warn "The Ventoy download doesn't match its official SHA-256 checksum, so it wasn't used"; return 1
    fi
    # every path must sit inside ventoy-<version>/, with no .. and nothing absolute
    if tar -tzf "$tmp/v.tgz" | sed 's|^\./||' | grep -v -E "^$top(/|$)" >/dev/null \
       || tar -tzf "$tmp/v.tgz" | grep -E '(^/|(^|/)\.\.(/|$))' >/dev/null; then
        rm -rf -- "$tmp"; warn "The Ventoy download holds unexpected paths, so it wasn't used"; return 1
    fi
    mkdir -p "$tmp/x" && tar -xzf "$tmp/v.tgz" --no-same-owner --no-same-permissions -C "$tmp/x" \
        && [ -f "$tmp/x/$top/Ventoy2Disk.sh" ] && [ "$(cat "$tmp/x/$top/ventoy/version" 2>/dev/null)" = "$VENTOY_VER" ] \
        || { rm -rf -- "$tmp"; warn "Couldn't unpack Ventoy"; return 1; }
    chown -R root:root "$tmp/x/$top" && chmod -R go-w "$tmp/x/$top"
    mkdir -p "$VENTOY_HOME" && chown root:root "$VENTOY_HOME" "$(dirname "$VENTOY_HOME")" && chmod 755 "$VENTOY_HOME" "$(dirname "$VENTOY_HOME")"
    rm -rf -- "${VENTOY_HOME:?}/$top" && mv "$tmp/x/$top" "$VENTOY_HOME/$top"
    rm -rf -- "$tmp"
}
if [ "$ADMIN" = 1 ]; then
    # a newer Ventoy may already be here (Dashboard → Versions → Update); keep it rather than fetch the older pinned one
    # (if, not &&: with no Ventoy yet the loop's last test fails, and under pipefail that used to stop setup here)
    VT_HAVE="$(for f in "$VENTOY_HOME"/ventoy-*/Ventoy2Disk.sh; do if [ -f "$f" ]; then basename "$(dirname "$f")"; fi; done 2>/dev/null | sed 's/^ventoy-//' | sort -V | tail -n 1)"
    if [ -n "$VT_HAVE" ] && [ "$(printf '%s\n%s\n' "$VT_HAVE" "$VENTOY_VER" | sort -V | tail -n 1)" = "$VT_HAVE" ]; then
        ok "Ventoy $VT_HAVE is ready (Drives → Ventoy)"
    else
        VT_OK=0; VT_WHY=""
        case "$(uname -m)" in
            aarch64|arm64) if [ -e /lib/ld-linux-aarch64.so.1 ]; then VT_OK=1; else VT_WHY="this Pi runs a 32-bit system on a 64-bit kernel, and Ventoy's tools need the 64-bit Raspberry Pi OS"; fi ;;
            x86_64|amd64|i386|i686) VT_OK=1 ;;
            *) VT_WHY="Ventoy has no version for $(uname -m) (it needs the 64-bit Raspberry Pi OS)" ;;
        esac
        if [ "$VT_OK" = 1 ]; then
            echo "    Ventoy isn't on the Pi. It's for making USB sticks that can start many ISO files (Drives → Ventoy)."
            if yesno "  Download Ventoy $VENTOY_VER now (about 20 MB, checked against its official SHA-256)?" Y; then
                if install_ventoy; then ok "Ventoy $VENTOY_VER is ready"; else warn "Ventoy wasn't added. You can add it later from the Ventoy page."; fi
            fi
        else
            echo "    Skipping Ventoy: $VT_WHY."
        fi
    fi
fi

ENABLED_PROXY="${PFM_ENABLED_PROXY:-0}"
if module_loaded mod_proxy; then
    ok "lighttpd mod_proxy is already loaded"
else
    lighty-enable-mod proxy >/dev/null || true
    [ -e "$LIGHTTPD_DIR/conf-enabled/10-proxy.conf" ] || die "Could not enable lighttpd's proxy module (10-proxy.conf)."
    ENABLED_PROXY=1; ENABLED_PROXY_NOW=1; ROLLBACK=1
    ok "enabled lighttpd's standard proxy module (10-proxy.conf)"
fi

# ----------------------------------------------------------------------------- 3. user + folder
say "Checking the user and folder"
SVC_USER="$RUN_USER"
SVC_GROUP="$(id -gn "$RUN_USER")"
SVC_UID="$(id -u "$RUN_USER")"
ok "the service will run as $SVC_USER (group $SVC_GROUP), never as root"
CREATED_DATA_DIR="${PFM_CREATED_DATA_DIR:-0}"
if [ ! -d "$DATA_DIR" ]; then
    mkdir -p -- "$DATA_DIR"
    chown "$SVC_USER:$SVC_GROUP" "$DATA_DIR"
    chmod 0755 "$DATA_DIR"
    CREATED_DATA_DIR=1
    ok "created $DATA_DIR (owner $SVC_USER)"
fi
runuser -u "$SVC_USER" -- test -x "$DATA_DIR" 2>/dev/null || die "User $SVC_USER can't open $DATA_DIR."
if [ "$WHOLE" = 1 ]; then runuser -u "$SVC_USER" -- test -x "/$HOME_REL" 2>/dev/null || warn "$SVC_USER can't open /$HOME_REL."; fi

# ----------------------------------------------------------------------------- 4. service files
say "Installing to $APP_DIR"
mkdir -p "$BACKUP_DIR"
if [ -e "$APP_DIR" ]; then
    if [ -f "$APP_DIR/filemanager-server.py" ]; then
        cp -a "$APP_DIR" "$BACKUP_DIR/app"
    elif [ -f "$APP_DIR/.pi-filemanager" ]; then          # the old PHP version (v1.x)
        cp -a "$APP_DIR" "$BACKUP_DIR/old-php-app"
    else
        die "$APP_DIR already exists and isn't Pi-Manager. Move it somewhere else first."
    fi
fi
mkdir -p "$BACKUP_DIR/units"
cp -p "$UNIT" "$ADMIN_UNIT" "$BACKUP_DIR/units/" 2>/dev/null || true
for u_ in $OLD_UNITS; do [ -f "/etc/systemd/system/$u_.service" ] && cp -p "/etc/systemd/system/$u_.service" "$BACKUP_DIR/units/"; done
if [ -d "$PREV_APP_DIR" ]; then cp -a "$PREV_APP_DIR" "$BACKUP_DIR/prev-app"; fi
[ -d "$OLD_OPT_DIR" ] && cp -a "$OLD_OPT_DIR" "$BACKUP_DIR/opt"
[ -d "$OLD_ETC_DIR" ] && cp -a "$OLD_ETC_DIR" "$BACKUP_DIR/etc"
ROLLBACK=1; APP_TOUCHED=1
if [ -d "$BACKUP_DIR/old-php-app" ]; then
    rm -rf -- "$APP_DIR"
    ok "removed the old PHP version from $APP_DIR (copy in $BACKUP_DIR)"
fi
install -d -o root -g root -m 0755 "$OPT_DIR" "$OPT_DIR/static" "$OPT_DIR/static/vendor"
if [ ! "$HERE" -ef "$APP_DIR" ]; then             # (re-running the installed copy: files are already in place)
    install -o root -g root -m 0644 "$HERE/filemanager-server.py" "$OPT_DIR/filemanager-server.py"
    install -o root -g root -m 0644 "$HERE/static/index.html" "$HERE/static/app.js" "$HERE/static/app.css" \
        "$HERE/static/share.html" "$HERE/static/share.js" "$HERE/static/share.css" "$OPT_DIR/static/"
    install -o root -g root -m 0644 "$HERE/static/vendor/xterm.js" "$HERE/static/vendor/xterm.css" \
        "$HERE/static/vendor/addon-fit.js" "$HERE/static/vendor/addon-webgl.js" "$HERE/static/vendor/LICENSE-xterm.txt" "$OPT_DIR/static/vendor/"
fi
echo "$VERSION" > "$OPT_DIR/VERSION"
if [ -d "$PREV_STATE_DIR" ] && [ ! -d "$STATE_DIR" ]; then
    cp -a "$PREV_STATE_DIR" "$STATE_DIR"            # sessions and file history: nobody has to sign in again
fi
install -d -o "$SVC_USER" -g "$SVC_GROUP" -m 0700 "$STATE_DIR"
chown -R "$SVC_USER:$SVC_GROUP" "$STATE_DIR"
install -d -o root -g "$SVC_GROUP" -m 0750 "$ETC_DIR"
chgrp "$SVC_GROUP" "$ETC_DIR"; chmod 0750 "$ETC_DIR"
if [ "$MIGRATE" = 1 ]; then                       # bring the settings and passwords over from /etc
    for f_ in config.json auth.json admin.json; do
        [ -f "$OLD_ETC_DIR/$f_" ] && [ ! -f "$ETC_DIR/$f_" ] && cp -p "$OLD_ETC_DIR/$f_" "$ETC_DIR/$f_"
    done
    if [ -d "$OLD_ETC_DIR/tls" ] && [ ! -d "$TLS_DIR" ]; then cp -a "$OLD_ETC_DIR/tls" "$TLS_DIR"; fi
    ok "moved your settings and passwords from $OLD_ETC_DIR"
fi
if [ "$RENAME" = 1 ]; then                        # bring the settings, passwords and certificate over from the old folder
    for f_ in config.json auth.json admin.json; do
        [ -f "$PREV_APP_DIR/conf/$f_" ] && [ ! -f "$ETC_DIR/$f_" ] && cp -p "$PREV_APP_DIR/conf/$f_" "$ETC_DIR/$f_"
    done
    if [ -d "$PREV_APP_DIR/tls" ] && [ ! -d "$TLS_DIR" ]; then cp -a "$PREV_APP_DIR/tls" "$TLS_DIR"; fi
    ok "copied your settings and passwords from $PREV_APP_DIR"
fi
if [ -f "$ETC_DIR/config.json" ]; then           # point an older config at the new places
    PFM_C="$ETC_DIR/config.json" PFM_A="$AUTH_FILE" PFM_AD="$ADMIN_FILE" PFM_S="$STATE_DIR" PFM_K="$ADMIN_SOCK" PFM_P="/$URL_DIR" python3 -c '
import json, os
e = os.environ
p = e["PFM_C"]; c = json.load(open(p))
c["auth_file"] = e["PFM_A"]; c["admin_file"] = e["PFM_AD"]
if c.get("state_dir") in (None, "/var/lib/pi-filemanager"): c["state_dir"] = e["PFM_S"]
if c.get("admin_socket") in (None, "/run/pi-filemanager-admin/admin.sock"): c["admin_socket"] = e["PFM_K"]
if c.get("prefix") in (None, "/filemanager"): c["prefix"] = e["PFM_P"]
if "pi-filemanager" in str(c.get("_note", "")): c["_note"] = c["_note"].replace("pi-filemanager", "pi-manager")
open(p, "w").write(json.dumps(c, indent=2) + "\n")'
fi
ok "code and settings are owned by root, so the service cannot modify itself"

if [ "$KEEP_CONFIG" != 1 ] || [ ! -f "$ETC_DIR/config.json" ]; then
    PFM_C_ROOT="$DATA_DIR" PFM_C_HOSTS="localhost $HOST_SHORT $HOST_SHORT.local $HOST_FQDN" \
    PFM_C_PORT="$SVC_PORT" PFM_C_MAX="$MAX_UPLOAD" PFM_C_STATE="$STATE_DIR" PFM_C_AUTH="$AUTH_FILE" \
    PFM_C_HOME="$HOME_REL" PFM_C_UID="$SVC_UID" PFM_C_ADMINF="$ADMIN_FILE" PFM_C_SOCK="$ADMIN_SOCK" \
    python3 -c '
import json, os
hosts = []
for h in os.environ["PFM_C_HOSTS"].lower().split():
    if h not in hosts: hosts.append(h)
cfg = {
    "root": os.environ["PFM_C_ROOT"], "prefix": "/pi-manager", "port": int(os.environ["PFM_C_PORT"]),
    "state_dir": os.environ["PFM_C_STATE"], "auth_file": os.environ["PFM_C_AUTH"], "home": os.environ["PFM_C_HOME"],
    "svc_uid": int(os.environ["PFM_C_UID"]), "admin_file": os.environ["PFM_C_ADMINF"], "admin_socket": os.environ["PFM_C_SOCK"],
    "allowed_hosts": hosts, "max_upload_mb": int(os.environ["PFM_C_MAX"]),
    "new_file_mode": 0o644, "new_dir_mode": 0o755, "idle_timeout": 1800, "session_hours": 12,
    "remember_days": 30, "max_edit_bytes": 2097152, "terminal": True, "protected_drives": [],
    "_note": "Modes are decimal here (420 = 0644, 493 = 0755). Restart after editing: sudo systemctl restart pi-manager pi-manager-admin",
}
print(json.dumps(cfg, indent=2))' > "$ETC_DIR/config.json.new"
    chown root:"$SVC_GROUP" "$ETC_DIR/config.json.new"; chmod 0640 "$ETC_DIR/config.json.new"
    mv -f "$ETC_DIR/config.json.new" "$ETC_DIR/config.json"
    ok "settings written to $ETC_DIR/config.json"
fi

if [ "$KEEP_CONFIG" != 1 ] || [ ! -f "$AUTH_FILE" ]; then
    echo
    say "Login password"
    set_password
fi
chgrp "$SVC_GROUP" "$AUTH_FILE" "$ETC_DIR/config.json"     # stay readable if the service user changed

if [ "$ADMIN" = 1 ] && { [ "$KEEP_CONFIG" != 1 ] || [ ! -f "$ADMIN_FILE" ]; }; then
    echo
    say "Admin password"
    set_password admin
elif [ "$ADMIN" != 1 ] && [ -f "$ADMIN_FILE" ]; then
    rm -f "$ADMIN_FILE"
fi
if [ "$ADMIN" != 1 ]; then
    if has_systemd; then systemctl disable --now pi-manager-admin >/dev/null 2>&1 || true; fi
    rm -f "$ADMIN_UNIT"; rm -rf /run/pi-manager-admin
fi

# Owners and permissions, set again on every run, so a chown or chmod by hand (or a copy) can't leave the
# code, which partly runs as root, or the password hashes writable or readable by anyone else:
# code root-owned and read-only; settings readable by the service's group only; the admin hash and
# install record root-only; the HTTPS key readable by lighttpd (www-data) only.
find "$OPT_DIR" \( -path "$ETC_DIR" -o -path "$TLS_DIR" \) -prune -o -exec chown -h root:root {} +
find "$OPT_DIR" \( -path "$ETC_DIR" -o -path "$TLS_DIR" \) -prune -o -type d -exec chmod 0755 {} +
find "$OPT_DIR" \( -path "$ETC_DIR" -o -path "$TLS_DIR" \) -prune -o -type f -exec chmod 0644 {} +
[ -f "$OPT_DIR/setup.sh" ] && chmod 0755 "$OPT_DIR/setup.sh"
chown root:"$SVC_GROUP" "$ETC_DIR"; chmod 0750 "$ETC_DIR"
for f_ in "$ETC_DIR"/*; do
    [ -f "$f_" ] || continue
    case "$(basename "$f_")" in
        config.json|auth.json|users.json|settings.json|cleaned.json|update-check.json) chown root:"$SVC_GROUP" "$f_"; chmod 0640 "$f_" ;;
        tls-ca.crt)            chown root:"$SVC_GROUP" "$f_"; chmod 0644 "$f_" ;;     # a public certificate (offered for download)
        install.env)           chown root:root "$f_"; chmod 0640 "$f_" ;;
        *)                     chown root:root "$f_"; chmod 0600 "$f_" ;;     # admin.json, tls-ca.key, and anything else
    esac
done
if [ -d "$TLS_DIR" ]; then
    chown -R root:www-data "$TLS_DIR"; chmod 0750 "$TLS_DIR"
    [ -f "$TLS_DIR/cert.pem" ] && chmod 0644 "$TLS_DIR/cert.pem"
    [ -f "$TLS_DIR/key.pem" ] && chmod 0640 "$TLS_DIR/key.pem"
fi
ok "owners and permissions in $APP_DIR are set (code root-only, settings for $SVC_GROUP, the HTTPS key for lighttpd)"

# systemd units. The main one runs as your user (in single-folder mode the rest of the system is
# read-only to it). The admin helper runs as root but has no network at all.
if [ "$WHOLE" = 1 ]; then
    SANDBOX="ProtectHome=false
PrivateTmp=false"
else
    PH=true; case "$DATA_DIR/" in /home/*|/root/*) PH=false ;; esac
    SANDBOX="ProtectSystem=strict
ProtectHome=$PH
ReadWritePaths=$DATA_DIR $STATE_DIR
PrivateTmp=true"
fi
# the services had other names before 2.21: stop and remove those first (copies are in the backup)
for u_ in $OLD_UNITS; do
    if [ -f "/etc/systemd/system/$u_.service" ]; then
        has_systemd && { systemctl disable --now "$u_" >/dev/null 2>&1 || true; }
        rm -f "/etc/systemd/system/$u_.service"; OLD_UNITS_REMOVED=1
    fi
done
if [ "$OLD_UNITS_REMOVED" = 1 ] || [ -f /run/pi-filemanager.pid ]; then
    svc_stop; has_systemd && systemctl daemon-reload
    ok "stopped the old pi-filemanager services (now pi-manager and pi-manager-admin)"
fi
if has_systemd; then
    cat > "$UNIT" <<EOF
[Unit]
Description=Pi-Manager (password-protected dashboard and file manager behind lighttpd at /$URL_DIR/)
After=network.target

[Service]
ExecStart=/usr/bin/python3 $OPT_DIR/filemanager-server.py
Environment=PFM_CONFIG=$ETC_DIR/config.json
User=$SVC_USER
Group=$SVC_GROUP
UMask=0022
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=on-failure
RestartSec=2
# A restart or update stops only this server. Terminal tabs still close (their shells are hung up),
# but anything detached from them on purpose (tmux, screen, nohup) keeps running.
KillMode=process
NoNewPrivileges=true
$SANDBOX
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictSUIDSGID=false
LockPersonality=true
CapabilityBoundingSet=
Nice=5

[Install]
WantedBy=multi-user.target
EOF
    if [ "$ADMIN" = 1 ]; then
        cat > "$ADMIN_UNIT" <<EOF
[Unit]
Description=Pi-Manager admin helper (root; does nothing until unlocked with the admin password)
After=local-fs.target

[Service]
ExecStart=/usr/bin/python3 $OPT_DIR/filemanager-server.py --admin
Environment=PFM_CONFIG=$ETC_DIR/config.json
User=root
UMask=0022
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=on-failure
RestartSec=2
# A restart or update stops only this server. Terminal tabs still close (their shells are hung up),
# but anything detached from them on purpose (tmux, screen, nohup) keeps running.
KillMode=process
RuntimeDirectory=pi-manager-admin
RuntimeDirectoryMode=0755
PrivateNetwork=true
RestrictAddressFamilies=AF_UNIX
NoNewPrivileges=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
LockPersonality=true
CapabilityBoundingSet=CAP_CHOWN CAP_DAC_OVERRIDE CAP_DAC_READ_SEARCH CAP_FOWNER CAP_FSETID CAP_KILL CAP_SETUID CAP_SETGID

[Install]
WantedBy=multi-user.target
EOF
    else
        systemctl disable --now pi-manager-admin >/dev/null 2>&1 || true
        rm -f "$ADMIN_UNIT"
    fi
fi
say "Starting the service"
svc_start || die "The service didn't start. See: sudo journalctl -u pi-manager -u pi-manager-admin -n 30"
ok "pi-manager is running on 127.0.0.1:$SVC_PORT as $SVC_USER"
if [ "$ADMIN" = 1 ]; then
    for _ in 1 2 3 4 5; do [ -S "$ADMIN_SOCK" ] && break; sleep 1; done
    [ -S "$ADMIN_SOCK" ] || die "The admin helper didn't start. See: sudo journalctl -u pi-manager-admin -n 30"
    ok "admin helper is ready (locked until someone enters the admin password)"
fi


# ----------------------------------------------------------------------------- 5. TLS
# Only Pi-Manager's own files: tls/ (own-port mode) and conf/tls-ca.* . Your certificates are never written.
[ -n "$TLS_KIND" ] || { if [ "$MODE" = port ]; then TLS_KIND=self; else TLS_KIND=shared; fi; }
case "$TLS_KIND" in
    self)
        if [ -e "$CA_KEY" ]; then
            ok "this Pi's certificate authority is removed (a copy is in $BACKUP_DIR, root-only)"
        fi
        drop_ca
        # a certificate a CA signed (from when it used one): a self-signed one is made instead (just below)
        if [ -s "$TLS_DIR/cert.pem" ] && [ "$(openssl x509 -in "$TLS_DIR/cert.pem" -noout -issuer -nameopt RFC2253 2>/dev/null | sed 's/^issuer= *//')" != \
             "$(openssl x509 -in "$TLS_DIR/cert.pem" -noout -subject -nameopt RFC2253 2>/dev/null | sed 's/^subject= *//')" ]; then
            rm -f "$TLS_DIR/cert.pem" "$TLS_DIR/key.pem"
        fi ;;
    ca)
        if [ "$NEW_CA" != 1 ] && ! ca_usable; then
            NEW_CA=1
            if [ -s "$CA_CRT" ]; then warn "This Pi's certificate authority is missing a file or about to expire, so a new one is made. Install the new certificate on your devices (the sign-in page has the link)."; fi
        fi
        if [ "$NEW_CA" = 1 ]; then
            say "Creating this Pi's certificate authority (valid 10 years)"
            make_ca
            ok "certificate authority: $CA_CRT (its key: $CA_KEY, root only)"
            echo "    It may only vouch for: $(sed 's/^[A-Z]*://' "$CA_NAMES" | paste -sd' ' -)"
        fi
        WANT_="$(ca_filter covered | paste -sd' ' - || true)"
        UNC_="$(ca_filter uncovered | sed 's/^[A-Z]*://' | paste -sd' ' - || true)"
        [ -n "$UNC_" ] && warn "This Pi's certificate authority doesn't cover $UNC_ (its names or addresses changed), so the certificate leaves them out. To include them: sudo bash setup.sh --https, and choose a new certificate authority."
        if ! leaf_ok "$WANT_"; then
            say "Creating Pi-Manager's HTTPS certificate, signed by this Pi's certificate authority (valid 825 days)"
            make_leaf "$WANT_"
            ok "certificate: $TLS_DIR/cert.pem (for $(printf '%s' "$WANT_" | sed 's/[A-Z]*://g'))"
        else
            ok "Pi-Manager's HTTPS certificate is current (signed by this Pi's certificate authority)"
        fi ;;
    shared-ca)
        t_="$(mktemp -d)"
        # only the certificate is written out, whatever else that file holds
        openssl x509 -in "$THEIR_CA" -out "$t_/ca.crt" 2>/dev/null || { rm -rf "$t_"; die "Could not read $THEIR_CA."; }
        install -o root -g "$SVC_GROUP" -m 0644 "$t_/ca.crt" "$CA_CRT.new"; rm -rf "$t_"
        rm -f "$CA_KEY" "$CA_NAMES"; mv -f "$CA_CRT.new" "$CA_CRT"
        ok "the sign-in page offers your certificate authority's certificate (copied from $THEIR_CA, which isn't changed)" ;;
    shared)
        if [ -e "$CA_KEY" ]; then
            ok "Pi-Manager's own certificate authority is removed: your HTTPS's certificate is used (a copy is in $BACKUP_DIR, root-only)"
        fi
        drop_ca ;;
esac
if [ "$TLS_KIND" = self ] && [ -s "$TLS_DIR/cert.pem" ] && [ -s "$TLS_DIR/key.pem" ]; then
    SELF_REDO=""
    if ! openssl x509 -in "$TLS_DIR/cert.pem" -noout -checkend 5184000 >/dev/null 2>&1; then
        SELF_REDO="it has less than 60 days left"
    elif [ "$ASKED_CERT" = 1 ] && openssl x509 -in "$TLS_DIR/cert.pem" -noout -text 2>/dev/null | grep -A1 'Basic Constraints' | grep 'CA:TRUE' >/dev/null; then
        # made by Pi-Manager before 2.24.0: openssl marks a self-signed certificate as a CA by default, and
        # Firefox refuses a CA certificate as a site's own (SEC_ERROR_CA_CERT_USED_AS_END_ENTITY)
        SELF_REDO="it was made as a CA certificate, which Firefox won't accept as a site's certificate"
    fi
    if [ -n "$SELF_REDO" ]; then
        say "Replacing Pi-Manager's self-signed certificate: $SELF_REDO"
        rm -f "$TLS_DIR/cert.pem" "$TLS_DIR/key.pem"
    fi
fi
if [ "$TLS_KIND" = self ] && { [ ! -s "$TLS_DIR/cert.pem" ] || [ ! -s "$TLS_DIR/key.pem" ]; }; then
    say "Creating a self-signed certificate (valid 825 days, the most Apple devices accept)"
    install -d -o root -g www-data -m 0750 "$TLS_DIR"
    t_="$(mktemp -d)"
    # a server certificate (CA:FALSE), not a CA: Firefox only lets you accept the warning for one of those
    printf '%s\n' "[req]" "distinguished_name = dn" "x509_extensions = v3" "prompt = no" \
        "[dn]" "CN = $HOST_SHORT Pi-Manager" \
        "[v3]" "basicConstraints = critical, CA:FALSE" "keyUsage = critical, digitalSignature" \
        "extendedKeyUsage = serverAuth" "subjectKeyIdentifier = hash" \
        "subjectAltName = $(tls_wanted | paste -sd, -)" > "$t_/self.cnf"
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$t_/key.pem" 2>/dev/null &&
    openssl req -x509 -new -config "$t_/self.cnf" -key "$t_/key.pem" -sha256 -days 825 \
        -set_serial "0x$(openssl rand -hex 16)" -out "$t_/cert.pem" 2>/dev/null \
        || { rm -rf "$t_"; die "openssl could not create the certificate."; }
    # lighttpd re-reads these as www-data on a graceful reload, so www-data must be able to read them
    install -o root -g www-data -m 0640 "$t_/key.pem" "$TLS_DIR/key.pem"
    install -o root -g www-data -m 0644 "$t_/cert.pem" "$TLS_DIR/cert.pem"
    rm -rf "$t_"
    chgrp www-data "$TLS_DIR"
    ok "certificate: $TLS_DIR/cert.pem"
    echo "    SHA-256 fingerprint: $(openssl x509 -in "$TLS_DIR/cert.pem" -noout -fingerprint -sha256 | cut -d= -f2)"
fi

# ----------------------------------------------------------------------------- 6. lighttpd conf
# What older versions, or a rename by hand, left in lighttpd's folders: links in conf-enabled and files
# in conf-available. They go now (copies in the backup, put back if anything below fails), so only
# the two real files this setup writes into conf-enabled are left.
for f_ in $LEGACY_LIGHTTPD; do
    if [ -e "$LIGHTTPD_DIR/$f_" ] || [ -L "$LIGHTTPD_DIR/$f_" ]; then
        mkdir -p "$BACKUP_DIR/lighttpd/$(dirname "$f_")"
        cp -P -p "$LIGHTTPD_DIR/$f_" "$BACKUP_DIR/lighttpd/$f_"
        rm -f "${LIGHTTPD_DIR:?}/${f_:?}"; LEGACY_REMOVED=1; ROLLBACK=1
    fi
done
for f_ in "$CONF_FILE" "$GUARD_FILE"; do              # a link with the new name (from a rename by hand)
    if [ -L "$f_" ]; then
        mkdir -p "$BACKUP_DIR/lighttpd/conf-enabled"
        cp -P -p "$f_" "$BACKUP_DIR/lighttpd/conf-enabled/"; rm -f "$f_"; LEGACY_REMOVED=1; ROLLBACK=1
    fi
done
[ "$LEGACY_REMOVED" = 1 ] && ok "removed the old lighttpd links and confs (copies in $BACKUP_DIR/lighttpd)"

say "Writing $CONF_FILE"
[ -e "$CONF_FILE" ] || ENABLED_CONF_NOW=1
[ -e "$GUARD_FILE" ] || ENABLED_GUARD_NOW=1
if [ -f "$CONF_FILE" ]; then
    cp -p "$CONF_FILE" "$BACKUP_DIR/$(basename "$CONF_FILE")"
    PREV_CONF_BACKUP="$BACKUP_DIR/$(basename "$CONF_FILE")"
fi

NETS_OPEN=""; NETS_CLOSE=""; indent="    "
for n in $ALLOWED_NETS 127.0.0.0/8; do
    NETS_OPEN="${NETS_OPEN}${indent}\$HTTP[\"remoteip\"] != \"$n\" {
"
    NETS_CLOSE="${indent}}
${NETS_CLOSE}"
    indent="$indent    "
done
NETS_BLOCK="${NETS_OPEN}${indent}url.access-deny = ( \"\" )
${NETS_CLOSE}"

SCHEME=http; [ "$USE_HTTPS" = 1 ] && SCHEME=https
PORT_SUFFIX=":$PORT"; [ "$SCHEME" = https ] && [ "$PORT" = 443 ] && PORT_SUFFIX=""
PROXY_LINE="proxy.server = ( \"\" => ( ( \"host\" => \"127.0.0.1\", \"port\" => $SVC_PORT ) ) )"

# sends http://<host>/pi-manager... to https://<same host><port>/pi-manager...  (%1 = host without port)
redirect_block() { # $1 = indent, $2 = the path asked for (default: /pi-manager)
    cat <<EOR
$1\$HTTP["host"] =~ "^(\\[[^]]+\\]|[^:]+)" {
$1    url.redirect      = ( "^/${2:-$URL_DIR}(.*)\$" => "https://%1$PORT_SUFFIX/$URL_DIR\$1" )
$1    url.redirect-code = 301
$1}
$1else {
$1    url.access-deny = ( "" )
$1}
EOR
}

{
cat <<EOF
# =============================================================================
# Pi-Manager - lighttpd configuration          (generated by setup.sh $VERSION)
#
# This file lives only here in conf-enabled (no symlink, nothing in conf-available). To switch it
# off, move it out of conf-enabled; setup.sh puts it back. After any change:
#           sudo lighttpd -tt -f /etc/lighttpd/lighttpd.conf && sudo systemctl restart lighttpd
#
# Only URLs under /$URL_DIR are affected; your other sites are untouched.
# * /$URL_DIR is handed to the pi-manager service on 127.0.0.1:$SVC_PORT (mod_proxy).
# * Only these client networks may connect: $ALLOWED_NETS 127.0.0.0/8 (others: 403)
# * Uploads and downloads are streamed, not buffered on the SD card.
EOF
if [ "$MODE" = shared ]; then
cat <<EOF
# * Mode: shared. Served on your existing HTTPS (port $PORT, your own certificate).
#   Any plain-http request for /$URL_DIR is redirected to https://.
# =============================================================================

\$HTTP["url"] =~ "^/$URL_DIR(/|\$)" {
    server.stream-request-body  = 2
    server.stream-response-body = 2

    # LAN only: anything not from these networks is refused
$NETS_BLOCK
    # Always HTTPS, even if http:// was typed
    \$HTTP["scheme"] == "http" {
$(redirect_block "        ")
    }
    else {
        $PROXY_LINE
    }
}
EOF
if [ "$OLD_URL" = 1 ]; then
cat <<EOF

# The address before 2.21: /$OLD_URL_DIR/ forwards to /$URL_DIR/ (old bookmarks keep working)
\$HTTP["url"] =~ "^/$OLD_URL_DIR(/|\$)" {
    url.redirect = ( "^/$OLD_URL_DIR(.*)\$" => "/$URL_DIR\$1" )
}
EOF
fi
else
    SSL_MODULE_LINE=""; SSL_BLOCK=""
    if [ "$USE_HTTPS" = 1 ]; then
        if ! module_loaded mod_openssl || grep -qs '"mod_openssl"' "$LIGHTTPD_DIR/conf-enabled/50-pi-manager.conf"; then
            SSL_MODULE_LINE='server.modules += ( "mod_openssl" )'
        fi
        SSL_BLOCK="    ssl.engine  = \"enable\"
    ssl.pemfile = \"$TLS_DIR/cert.pem\"
    ssl.privkey = \"$TLS_DIR/key.pem\"
"
        OTHER_PORTS="$(redirect_block "        ")"; OTHER_NOTE="redirected to https://<pi>:$PORT/$URL_DIR/"
        OLD_PORTS="$(redirect_block "        " "$OLD_URL_DIR")"
    else
        OTHER_PORTS="        url.access-deny = ( \"\" )"; OTHER_NOTE="blocked (403)"; OLD_PORTS="$OTHER_PORTS"
    fi
    OLD_IN_PORT=""
    if [ "$OLD_URL" = 1 ]; then         # the address before 2.21 forwards to the new one
        OLD_IN_PORT="    else \$HTTP[\"url\"] =~ \"^/$OLD_URL_DIR(/|\$)\" {
        url.redirect = ( \"^/$OLD_URL_DIR(.*)\$\" => \"/$URL_DIR\$1\" )
    }"
    fi
cat <<EOF
# * Mode: own port. Pi-Manager answers only on port $PORT ($SCHEME), a separate
#   browser origin from your other sites. On every other port /$URL_DIR is $OTHER_NOTE.
# =============================================================================

$SSL_MODULE_LINE

\$SERVER["socket"] == "0.0.0.0:$PORT" {
$SSL_BLOCK
    server.stream-request-body  = 2
    server.stream-response-body = 2

    # LAN only: anything not from these networks is refused
$NETS_BLOCK
    # Visiting $SCHEME://pi:$PORT/ goes straight to Pi-Manager
    url.redirect = ( "^/\$" => "/$URL_DIR/" )

    \$HTTP["url"] =~ "^/$URL_DIR(/|\$)" {
        $PROXY_LINE
    }
$OLD_IN_PORT
    else {
        url.access-deny = ( "" )
    }
}

# Every other port (your normal sites)
\$SERVER["socket"] != "0.0.0.0:$PORT" {
    \$HTTP["url"] =~ "^/$URL_DIR(/|\$)" {
$NETS_BLOCK
$OTHER_PORTS
    }
EOF
if [ "$OLD_URL" = 1 ]; then
cat <<EOF
    else \$HTTP["url"] =~ "^/$OLD_URL_DIR(/|\$)" {
$NETS_BLOCK
$OLD_PORTS
    }
EOF
fi
echo "}"
fi
} > "$CONF_FILE.new"
mv -f "$CONF_FILE.new" "$CONF_FILE"
chmod 0644 "$CONF_FILE"

ok "written (a plain file in conf-enabled, no symlink)"

# A separate small conf that keeps the code, settings and keys in $APP_DIR from ever being served,
# even if 50-pi-manager.conf is switched off. (The folder's permissions already keep lighttpd out
# of conf/; this is the second lock.)
cat > "$GUARD_FILE" <<EOF
# Pi-Manager keeps its code, settings and password hashes in $APP_DIR, so that your
# site backups include them. They are never meant to be fetched over the web: this blocks them
# for every site and port, even if 50-pi-manager.conf is switched off.  (added by setup.sh $VERSION)
\$HTTP["url"] =~ "^/($URL_DIR|$OLD_URL_DIR)/(conf|tls|static)(/|\$)|^/($URL_DIR|$OLD_URL_DIR)/[^/]*\\.(py|sh|json|pem|key|env|md|txt)\$|^/($URL_DIR|$OLD_URL_DIR)/VERSION\$" {
    url.access-deny = ( "" )
}
EOF
chmod 0644 "$GUARD_FILE"
ok "the files in $APP_DIR are blocked from being served ($GUARD_FILE)"

# Keeps the terminal and the page quick while a big download runs. Over HTTPS the browser sends
# everything to the Pi on one connection, and Linux lets several MB of a download queue up ahead of
# anything else on it, so a terminal reply waits behind the queued download (seconds on Wi-Fi).
# A 16 KB queue is what web servers like Cloudflare use for this; downloads stay full speed.
# Left alone if you've already set it lower yourself.
SYSCTL_FILE=/etc/sysctl.d/60-pi-manager-net.conf
[ -f /etc/sysctl.d/60-pi-filemanager-net.conf ] && mv -f /etc/sysctl.d/60-pi-filemanager-net.conf "$SYSCTL_FILE"   # (its name before 2.21)
cur_lowat="$(cat /proc/sys/net/ipv4/tcp_notsent_lowat 2>/dev/null || echo)"
if [ -n "$cur_lowat" ] && { [ -f "$SYSCTL_FILE" ] || [ "$cur_lowat" -gt 16384 ] 2>/dev/null; }; then
    cat > "$SYSCTL_FILE" <<EOF
# Pi-Manager (setup.sh $VERSION): keep downloads from holding up the terminal and the page.
# Linux queues at most 16 KB of not-yet-sent data per connection (the default is unlimited), so
# replies to other requests on the same HTTPS connection don't wait behind a download.
net.ipv4.tcp_notsent_lowat = 16384
EOF
    chmod 0644 "$SYSCTL_FILE"
    if sysctl -q -w net.ipv4.tcp_notsent_lowat=16384 >/dev/null 2>&1; then
        ok "downloads won't hold up the terminal ($SYSCTL_FILE)"
    else
        warn "could not apply $SYSCTL_FILE now; it applies at the next reboot"
    fi
fi

say "Testing the lighttpd configuration"
if ! out="$(lighttpd_test)"; then
    printf '%s\n' "$out" >&2
    die "lighttpd rejected the new configuration."
fi
ok "configuration test passed"

say "Restarting lighttpd (your other sites blink for about a second)"
restart_lighttpd || die "lighttpd did not start with the new configuration."
ok "lighttpd is running"

# ----------------------------------------------------------------------------- 7. self-test
say "Checking that the login page answers"
URL_LOCAL="$SCHEME://127.0.0.1$PORT_SUFFIX/$URL_DIR/"
fetch() { # URL -> body (empty on failure); self-signed certificates accepted (local check only)
    python3 - "$1" <<'EOF' 2>/dev/null || true
import sys, ssl, urllib.request
c = ssl.create_default_context(); c.check_hostname = False; c.verify_mode = ssl.CERT_NONE
o = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=c))
try: print(o.open(sys.argv[1], timeout=10).read().decode("utf-8", "replace"))
except Exception as e: pass
EOF
}
BODY=""
for _ in 1 2 3 4 5; do BODY="$(fetch "$URL_LOCAL")"; [ -n "$BODY" ] && break; sleep 1; done
STATE_JSON="$(fetch "${URL_LOCAL}api/state")"
if [ -z "$BODY" ]; then
    die "Nothing answered at $URL_LOCAL (see /var/log/lighttpd/error.log and: sudo journalctl -u pi-manager)."
elif printf '%s' "$BODY" | grep 'id="loginForm"' >/dev/null && printf '%s' "$STATE_JSON" | grep '"version"' >/dev/null; then
    ok "login page and service OK at $URL_LOCAL"
    if [ "$TLS_KIND" = ca ]; then
        python3 - "$PORT" "$CA_CRT" <<'EOF' 2>/dev/null || die "lighttpd's HTTPS on port $PORT didn't check out against this Pi's certificate authority."
import socket, ssl, sys
c = ssl.create_default_context(cafile=sys.argv[2])
with socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=10) as s:
    with c.wrap_socket(s, server_hostname="127.0.0.1"):
        pass
EOF
        ok "the HTTPS certificate checks out against this Pi's certificate authority"
    fi
else
    die "Something answered at $URL_LOCAL but it was not Pi-Manager."
fi
if [ "$MAIN_BEFORE" != "000" ]; then
    [ "$(main_port_code /)" != "000" ] || die "Your main site on port $MAIN_PORT stopped answering after the change."
    ok "your main site on port $MAIN_PORT still answers"
    if [ "$MAIN_PORT" != "$PORT" ]; then
        CODE="$(main_port_code "/$URL_DIR/")"
        if [ "$USE_HTTPS" = 1 ] && [ "$CODE" = 301 ]; then ok "http://<pi>/$URL_DIR/ redirects to https"
        elif [ "$USE_HTTPS" != 1 ] && [ "$CODE" = 403 ]; then ok "/$URL_DIR/ is blocked on port $MAIN_PORT (403)"
        else warn "/$URL_DIR/ on port $MAIN_PORT answered $CODE (expected $( [ "$USE_HTTPS" = 1 ] && echo 301 || echo 403))."
        fi
    fi
fi
ROLLBACK=0

# ----------------------------------------------------------------------------- 8. helpers + record
install -o root -g root -m 0755 "$HERE/uninstall.sh" "$BIN_DIR/pi-manager-uninstall"
rm -f "$BIN_DIR/pi-filemanager-uninstall" "$BIN_DIR/pi-filemanager-passwd"      # the command names before 2.21
if [ ! "$HERE" -ef "$APP_DIR" ]; then
    install -o root -g root -m 0755 "$HERE/setup.sh" "$OPT_DIR/setup.sh"
    install -o root -g root -m 0644 "$HERE/uninstall.sh" "$OPT_DIR/uninstall.sh"
    install -o root -g root -m 0644 "$HERE/VERSION" "$OPT_DIR/VERSION"
fi
# the old /opt + /etc install has been moved into $APP_DIR (copies stay in $BACKUP_DIR)
if [ "$MIGRATE" = 1 ] || [ -d "$OLD_OPT_DIR" ] || [ -d "$OLD_ETC_DIR" ]; then
    rm -rf -- "$OLD_OPT_DIR" "$OLD_ETC_DIR"
    gone "the old $OLD_OPT_DIR and $OLD_ETC_DIR (copies in $BACKUP_DIR)"
fi
# the "filemanager" names before 2.21: everything now runs from the new places (copies in $BACKUP_DIR)
if [ -f "$PREV_APP_DIR/filemanager-server.py" ] || [ -f "$PREV_APP_DIR/conf/install.env" ]; then
    rm -rf -- "$PREV_APP_DIR"; gone "the old $PREV_APP_DIR (copy in $BACKUP_DIR/prev-app)"
fi
if [ -d "$PREV_STATE_DIR" ] && [ -d "$STATE_DIR" ]; then rm -rf -- "$PREV_STATE_DIR"; fi
rm -rf -- /run/pi-filemanager-admin
if [ -d /var/backups/pi-filemanager ]; then                   # older setup backups join the new folder
    for b_ in /var/backups/pi-filemanager/*; do [ -e "$b_" ] && mv -n "$b_" /var/backups/pi-manager/ 2>/dev/null; done
    rm -rf -- /var/backups/pi-filemanager
fi

# ----------------------------------------------------------------------------- 9. tidy up what older versions left outside the web folder
# 1.x (PHP) and 2.0 put things in other places. Everything here is only ever ours.
say "Checking for leftovers from older versions"
TIDIED=0
if [ -d "$STATE_DIR/sessions" ]; then                    # 1.x PHP session files
    rm -rf -- "${STATE_DIR:?}/sessions"; gone "old PHP sessions ($STATE_DIR/sessions)"
fi
# SD Imager is part of Pi-Manager since 2.28.0: it works with parted itself. The separate sdimager program that older
# versions installed isn't used any more, so it goes, but only if it's still the unchanged copy they put there.
SDI_=/usr/local/sbin/sdimager
if [ -f "$SDI_" ]; then
    SDI_OURS=0
    for f_ in "$OPT_DIR/tools/sdimager" "$BACKUP_DIR/prev-app/tools/sdimager"; do          # (up to 2.22 it came in the zip)
        if [ -f "$f_" ] && cmp -s "$f_" "$SDI_"; then SDI_OURS=1; fi
    done
    if [ -f "$ETC_DIR/sdimager.sha256" ] && [ "$(sha256sum "$SDI_" | cut -d' ' -f1)" = "$(head -c 64 "$ETC_DIR/sdimager.sha256")" ]; then SDI_OURS=1; fi
    if [ "$SDI_OURS" = 1 ]; then
        rm -f "$SDI_"; gone "the separate sdimager program ($SDI_): SD Imager is built in now"
    else
        echo "    Kept $SDI_: Pi-Manager didn't install it, or it was changed since. Pi-Manager doesn't use it any more."
        echo "    To remove it yourself:  sudo rm $SDI_"
        CLEAN_NOTES+=("$SDI_ is still there: Pi-Manager didn't install it, or it was changed since. Pi-Manager doesn't use it any more. To remove it: sudo rm $SDI_")
    fi
    TIDIED=1
fi
for f_ in "$ETC_DIR/sdimager.sha256" "$OPT_DIR/tools/sdimager"; do                      # its checksum, and its copy in the app folder
    if [ -f "$f_" ]; then rm -f "$f_"; gone "$f_ (belonged to the separate sdimager)"; fi
done
rmdir "$OPT_DIR/tools" 2>/dev/null || true
if ! pgrep -f '^([^ ]*/)?((ba)?sh )?([^ ]*/)?sdimager( |$)' >/dev/null 2>&1; then           # what an sdimager that was cut short left behind
    for f_ in /run/udev/rules.d/99-sdimager-*.rules; do
        if [ -f "$f_" ]; then rm -f "$f_"; gone "$f_ (left by an SD Imager run that was cut short)"; fi
    done
    for d_ in /tmp/sdimager.??????; do
        if [ -d "$d_" ] && [ ! -L "$d_" ] && [ "$(stat -c %u "$d_")" = 0 ] && ! grep -F " $d_" /proc/self/mountinfo >/dev/null; then
            rm -rf --one-file-system -- "$d_"; gone "$d_ (left by an SD Imager run that was cut short)"
        fi
    done
fi
# settings nothing reads any more
if grep -E '"sdimager_(bin|repo)"' "$ETC_DIR/config.json" >/dev/null 2>&1; then
    if PFM_C="$ETC_DIR/config.json" python3 -c '
import json, os
p = os.environ["PFM_C"]; c = json.load(open(p))
for k in ("sdimager_bin", "sdimager_repo"): c.pop(k, None)
open(p, "w").write(json.dumps(c, indent=2) + "\n")'; then gone "the old SD Imager settings from $ETC_DIR/config.json"; fi
fi
# half-finished downloads in the folder for updates. The new version may be running from there right now: that one stays.
UPD_DIR=/var/cache/pi-manager-update
for f_ in "$UPD_DIR"/x-* "$UPD_DIR"/.part* "$UPD_DIR"/release.json; do
    [ -e "$f_" ] || continue
    case "$HERE/" in "$f_"/*) continue ;; esac
    rm -rf -- "$f_"; gone "an old download ($f_)"
done
for f_ in "$OPT_DIR/__pycache__" /var/log/pi-filemanager.log; do
    if [ -e "$f_" ]; then rm -rf -- "$f_"; gone "$f_"; fi
done
# 'pifiles': a system user (2.0) and/or group (1.x) that nothing uses any more
OLD_ACCT=""
if [ "$SVC_USER" != pifiles ] && id -u pifiles >/dev/null 2>&1; then OLD_ACCT="user"; fi
if [ "$SVC_GROUP" != pifiles ] && getent group pifiles >/dev/null 2>&1; then OLD_ACCT="${OLD_ACCT:+$OLD_ACCT and }group"; fi
if [ -n "$OLD_ACCT" ]; then
    echo "    Left over from an earlier version: the 'pifiles' $OLD_ACCT (nothing uses it now)."
    echo "    Files it owns in your old folder will be handed to $SVC_USER:$SVC_GROUP first."
    if yesno "  Remove the 'pifiles' $OLD_ACCT now?" Y N; then
        if pgrep -u pifiles >/dev/null 2>&1; then
            warn "something is still running as pifiles; leaving the account alone."
        else
            for d_ in "$OLD_DATA_DIR" /srv/pi-files "$DATA_DIR"; do
                case "$d_" in ""|/|/etc|/etc/*|/usr|/usr/*|/boot|/boot/*|/proc*|/sys*|/dev*|/run*) continue ;; esac
                [ -d "$d_" ] || continue
                id -u pifiles >/dev/null 2>&1 && find "$d_" -xdev -user pifiles -exec chown -h "$SVC_USER" {} + 2>/dev/null || true
                getent group pifiles >/dev/null 2>&1 && find "$d_" -xdev -group pifiles -exec chgrp -h "$SVC_GROUP" {} + 2>/dev/null || true
            done
            id -u pifiles >/dev/null 2>&1 && { userdel pifiles 2>/dev/null || true; }
            getent group pifiles >/dev/null 2>&1 && { groupdel pifiles 2>/dev/null || true; }
            if id -u pifiles >/dev/null 2>&1 || getent group pifiles >/dev/null 2>&1; then
                warn "could not remove pifiles; remove it later with: sudo userdel pifiles; sudo groupdel pifiles"
            else
                PFM_CREATED_USER=0; gone "the old 'pifiles' $OLD_ACCT"
            fi
        fi
    fi
fi
# PHP in lighttpd: 1.x turned it on. Offer to turn it off when no other site has .php files.
OTHER_PHP=0
[ -n "$(find "$WEB_ROOT" -xdev -path "$APP_DIR" -prune -o -name '*.php' -print -quit 2>/dev/null)" ] && OTHER_PHP=1
if [ -e "$LIGHTTPD_DIR/conf-enabled/15-fastcgi-php.conf" ] && { [ "$OLD_FASTCGI" = 1 ] || [ "$OTHER_PHP" = 0 ]; }; then
    PHP_DEF=Y
    if [ "$OTHER_PHP" = 1 ]; then
        PHP_DEF=N
        echo "    The old PHP version turned on PHP in lighttpd. Some .php files are in $WEB_ROOT, so another site may use it."
    else
        echo "    PHP is turned on in lighttpd but no site in $WEB_ROOT uses it (an old version of Pi-Manager may have turned it on)."
    fi
    if yesno "  Turn PHP off in lighttpd?" "$PHP_DEF" N; then
        lighty-disable-mod fastcgi-php >/dev/null 2>&1 || true
        lighty-disable-mod fastcgi >/dev/null 2>&1 || true
        if lighttpd_test >/dev/null && restart_lighttpd; then
            ok "PHP is off in lighttpd (turn it back on with: sudo lighty-enable-mod fastcgi fastcgi-php)"; TIDIED=1
        else
            lighty-enable-mod fastcgi fastcgi-php >/dev/null 2>&1 || true
            restart_lighttpd >/dev/null 2>&1 || true
            warn "lighttpd didn't like that, so PHP was turned back on."
        fi
    fi
fi
PHP_PKGS=""
for k_ in php-cgi php-cli; do
    case " $OLD_PKGS " in *" $k_ "*) PHP_PKGS="$PHP_PKGS $k_" ;; esac
done
if [ -z "$PHP_PKGS" ] && [ "$OTHER_PHP" = 0 ]; then
    for k_ in php-cgi php-cli; do dpkg -s "$k_" >/dev/null 2>&1 && PHP_PKGS="$PHP_PKGS $k_"; done
fi
# -- Removing packages. Nothing else in Pi-Manager removes a package or suggests it: every removal and every hint goes
#    through pkg_ok, which says no when Pi-Manager uses the package itself or apt would take or change anything else.
#    (tests/test_packages.py checks that it stays that way.)
pkg_extra() {          # what apt would remove, install or change besides these packages; fails when apt can't say
    local out_ p_
    out_="$(LC_ALL=C apt-get -s -q remove "$@" 2>/dev/null)" || return 1
    out_="$(awk '$1 == "Remv" || $1 == "Purg" || $1 == "Inst" {print $2}' <<<"$out_")"
    for p_ in "$@"; do out_="$(grep -vxF "$p_" <<<"$out_" || true)"; done
    echo $out_
}
pkg_ok() {
    local x_ p_
    [ -n "${PM_PKGS:-}" ] || return 1                       # without the list of what Pi-Manager uses, never
    for p_ in "$@"; do if grep -xF "$p_" <<<"$PM_PKGS" >/dev/null; then return 1; fi; done
    x_="$(pkg_extra "$@")" || return 1
    [ -z "$x_" ]
}
pkg_remove() { pkg_ok "$@" && DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 apt-get -o DPkg::Lock::Timeout=30 remove -y -q "$@" </dev/null >/dev/null 2>&1; }
pkg_hint() { pkg_ok "$@" && echo "sudo apt remove $*"; }
# what Pi-Manager uses: the list behind the Versions card
PM_PKGS="$(python3 -I - "$OPT_DIR/filemanager-server.py" <<'PY' || true
import ast, sys
for n in ast.parse(open(sys.argv[1], encoding="utf-8").read()).body:
    if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "COMPONENTS":
        print("\n".join(c[0] for c in ast.literal_eval(n.value)))
PY
)"
# gdisk was only for the separate sdimager. It goes only if apt's own history shows that the Versions card added it, it isn't
# part of the system as it came, and nothing else installed uses it. In every other case it stays and nothing is said:
# the Versions card shows it where it's needed.
gdisk_by_us() {        # apt's newest entry that added or removed gdisk is the Versions card's own install command
    python3 -I - <<'PY'
import glob, gzip, re, sys
OURS = re.compile(r"^Commandline: (\S*/)?apt-get (-o APT::Status-Fd=1 )?install -y -q --no-install-recommends "
                  r"-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold (\S+ )*gdisk( \S+)*$", re.M)
def age(f):
    m = re.search(r"\.log\.(\d+)", f)
    return int(m.group(1)) if m else 0
for f in sorted(glob.glob("/var/log/apt/history.log*"), key=age):              # newest first
    try:
        with (gzip.open if f.endswith(".gz") else open)(f, "rt", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except (OSError, EOFError):
        sys.exit(1)                                                             # can't be sure then
    for e in reversed(re.split(r"\n\s*\n", text)):
        m = re.search(r"^(Install|Remove|Purge): (?:.*\), )?gdisk(?::\w+)? \(([^)]*)\)", e, re.M)
        if m:
            sys.exit(0 if m.group(1) == "Install" and "automatic" not in m.group(2) and OURS.search(e) else 1)
sys.exit(1)
PY
}
gdisk_default() {      # it came with the system (every Raspberry Pi OS image has it, some Debian and Ubuntu ones too)
    [ -f /etc/rpi-issue ] && return 0
    [ -f /var/log/installer/initial-status.gz ] && zcat /var/log/installer/initial-status.gz 2>/dev/null | grep -x 'Package: gdisk' >/dev/null
}
if [ "$UPGRADE" = 1 ] && dpkg -s gdisk 2>/dev/null | grep '^Status: install ok installed' >/dev/null; then
    # shellcheck disable=SC2016
    USES_="$(dpkg-query -W -f '${db:Status-Status}|${Package}|${Pre-Depends}, ${Depends}, ${Recommends}\n' 2>/dev/null |
             grep -E '^installed\|[^|]*\|.*(^|[ ,|])gdisk([ ,:(|]|$)' | cut -d'|' -f2 | sort -u | awk 'NR <= 5' | paste -sd' ' -)" || USES_=""
    if [ -z "$USES_" ] && [ ! -e /usr/local/sbin/sdimager ] && ! gdisk_default && gdisk_by_us && pkg_remove gdisk; then
        gone "the package gdisk (Pi-Manager installed it for the old SD Imager)"
    fi
fi
# whoever followed 2.28.0's suggestion may have lost udisks2 with it
if ! dpkg -s gdisk 2>/dev/null | grep '^Status: install ok installed' >/dev/null &&
   ! dpkg -s udisks2 2>/dev/null | grep '^Status: install ok installed' >/dev/null &&
   grep 'apt remove gdisk' "$ETC_DIR/cleaned.json" >/dev/null 2>&1; then
    N_="The package udisks2 isn't installed. Pi-Manager uses it to switch drives off safely: install it from the Versions card."
    echo "    $N_"; CLEAN_NOTES+=("$N_")
fi
# Packages Pi-Manager uses that only came along with something else would go with the next "apt autoremove" once that
# something is removed. Marked as manually installed, they stay.
MARK_=""
AUTO_="$(apt-mark showauto 2>/dev/null)" || AUTO_=""
for p_ in $PM_PKGS; do
    if grep -xF "$p_" <<<"$AUTO_" >/dev/null; then MARK_="$MARK_ $p_"; fi
done
if [ -n "$MARK_" ]; then
    # shellcheck disable=SC2086
    if apt-mark manual $MARK_ >/dev/null 2>&1; then
        ok "marked the packages Pi-Manager uses as manually installed, so \"apt autoremove\" leaves them:$MARK_"
        PFM_MARKED="$(printf '%s\n' ${PFM_MARKED:-} $MARK_ | sort -u | paste -sd' ' -)"
    else
        warn "Couldn't mark these packages as manually installed:$MARK_"
    fi
fi
# shellcheck disable=SC2086
if [ -n "$PHP_PKGS" ] && H_="$(pkg_hint $PHP_PKGS)"; then
    echo "    PHP packages are installed (the old PHP version may have added them):$PHP_PKGS"
    echo "    If none of your sites use PHP:  $H_"
fi
# keep only the 5 newest setup backups (they hold old password hashes, so root-only)
if [ -d /var/backups/pi-manager ]; then
    chmod 0700 /var/backups/pi-manager
    # shellcheck disable=SC2012
    ls -1d /var/backups/pi-manager/[0-9]*-[0-9]* 2>/dev/null | sort -r | tail -n +6 | while IFS= read -r b_; do rm -rf -- "$b_"; done || true
fi
[ "$TIDIED" = 1 ] || ok "nothing left over"
# the page shows this once (Notifications) and in Activity, so it's also seen after an update from the Versions card
PFM_F="$ETC_DIR/cleaned.json" PFM_V="$VERSION" python3 - "${#CLEANED[@]}" ${CLEANED[@]+"${CLEANED[@]}"} ${CLEAN_NOTES[@]+"${CLEAN_NOTES[@]}"} <<'PY' || warn "couldn't write the list of what was removed for the page"
import json, os, sys, time
f, n = os.environ["PFM_F"], int(sys.argv[1])
removed, notes = sys.argv[2:2 + n], sys.argv[2 + n:]
try:
    old = json.load(open(f))
except (OSError, ValueError):
    old = {}
was = old.get("notes") or []
old["notes"] = [x for x in was if "gdisk" not in str(x)]         # 2.28.0 and 2.28.1 had notes about it that nobody needs now
if removed or [x for x in notes if x not in old.get("notes", [])]:
    with open(f + ".new", "w") as fh:
        json.dump({"version": os.environ["PFM_V"], "t": int(time.time()), "removed": removed, "notes": notes}, fh)
    os.replace(f + ".new", f)
elif old["notes"] != was:
    if old["notes"] or old.get("removed"):
        with open(f + ".new", "w") as fh:
            json.dump(old, fh)                                    # same time: it isn't shown again
        os.replace(f + ".new", f)
    else:
        os.remove(f)
PY
if [ -f "$ETC_DIR/cleaned.json" ]; then chown root:"$SVC_GROUP" "$ETC_DIR/cleaned.json"; chmod 0640 "$ETC_DIR/cleaned.json"; fi
printf '%s\n' '#!/bin/sh' '# Change the Pi-Manager password (signs every device out).' \
    '# Add --admin to change the admin password instead.' \
    "exec bash $OPT_DIR/setup.sh --password \"\$@\"" > "$BIN_DIR/pi-manager-passwd"
chmod 0755 "$BIN_DIR/pi-manager-passwd"
# setup.sh --password needs filemanager-server.py next to it only for installs; keep a copy so the check passes
q() { printf '%q' "$1"; }
cat > "$ETC_DIR/install.env" <<EOF
# Written by setup.sh - used for upgrades and by pi-manager-uninstall
PFM_ENGINE=python
INSTALLED_AT=$(q "${INSTALLED_AT:-$(date -Is)}")
PFM_VERSION=$(q "$VERSION")
PFM_MODE=$(q "$MODE")
PFM_PORT=$(q "$PORT")
PFM_SVC_PORT=$(q "$SVC_PORT")
PFM_HTTPS=$(q "$USE_HTTPS")
PFM_TLS=$(q "${TLS_PREF:-$TLS_KIND}")
PFM_DATA_DIR=$(q "$DATA_DIR")
PFM_RUN_USER=$(q "$RUN_USER")
PFM_SVC_GROUP=$(q "$SVC_GROUP")
PFM_WHOLE=$(q "$WHOLE")
PFM_HOME_REL=$(q "$HOME_REL")
PFM_ADMIN=$(q "$ADMIN")
PFM_ALLOWED_NETS=$(q "$ALLOWED_NETS")
PFM_MAX_UPLOAD=$(q "$MAX_UPLOAD")
PFM_CONF_FILE=$(q "$CONF_FILE")
PFM_ENABLED_PROXY=$(q "$ENABLED_PROXY")
PFM_CREATED_USER=$(q "${PFM_CREATED_USER:-0}")
PFM_CREATED_DATA_DIR=$(q "$CREATED_DATA_DIR")
PFM_INSTALLED_PKGS=$(q "$(echo $INSTALLED_PKGS | tr ' ' '\n' | { grep -v php || true; } | tr '\n' ' ')")
PFM_MARKED=$(q "${PFM_MARKED:-}")
PFM_BACKUP_DIR=$(q "$BACKUP_DIR")
PFM_OLD_URL=$(q "$OLD_URL")
EOF
chmod 0640 "$ETC_DIR/install.env"; chown root:root "$ETC_DIR/install.env"

# ----------------------------------------------------------------------------- 10. sudo in the Terminal tab
# The Terminal tab runs as $SVC_USER and sudo works in it, like over SSH. Raspberry Pi OS lets its first user run sudo
# WITHOUT a password, which would let anyone signed in to Pi-Manager become root without the admin password.
# Say so, and offer (never by default) to make sudo ask for the user's password, with a drop-in that sorts last.
SUDO_DROPIN=/etc/sudoers.d/zz-pi-manager-sudo-password
if [ -f /etc/sudoers.d/zz-pi-filemanager-sudo-password ] && [ ! -e "$SUDO_DROPIN" ]; then   # (its name before 2.21)
    mv /etc/sudoers.d/zz-pi-filemanager-sudo-password "$SUDO_DROPIN"
    sed -i 's/zz-pi-filemanager-sudo-password/zz-pi-manager-sudo-password/' "$SUDO_DROPIN" 2>/dev/null || true
fi
if [ "$SVC_USER" != root ] && have sudo && [ -d /etc/sudoers.d ]; then
    if [ -f "$SUDO_DROPIN" ]; then
        ok "sudo asks $SVC_USER for a password (set by an earlier setup; to undo: sudo rm $SUDO_DROPIN)"
    elif sudo -l -U "$SVC_USER" 2>/dev/null | grep -E 'NOPASSWD: *ALL' >/dev/null; then
        echo
        say "sudo check"
        warn "$SVC_USER can run sudo WITHOUT a password (Raspberry Pi OS sets it up this way)."
        echo "    The Terminal tab runs as $SVC_USER and sudo works in it, so anyone signed in to Pi-Manager could run"
        echo "    any command as root with sudo, without the admin password."
        echo "    You can make sudo ask for $SVC_USER's own password instead. SSH, the desktop and this page keep working;"
        echo "    sudo just asks for the password first (then not again for 15 minutes)."
        PW_STATE="$(passwd -S "$SVC_USER" 2>/dev/null | awk '{print $2}')"
        if [ "$PW_STATE" != P ]; then
            warn "$SVC_USER has no password set, so sudo couldn't ask for one. Leaving sudo as it is."
            echo "    To do this later: set a password (sudo passwd $SVC_USER), then re-run this setup."
        elif yesno "  Make sudo ask for $SVC_USER's password? Only say yes if you know that password." N N; then
            {
                echo "# Added by Pi-Manager setup: sudo asks for $SVC_USER's password. This file sorts last in"
                echo "# /etc/sudoers.d, so it wins over a NOPASSWD rule such as 010_pi-nopasswd. To undo: sudo rm $SUDO_DROPIN"
                echo "$SVC_USER ALL=(ALL:ALL) PASSWD: ALL"
            } > "$SUDO_DROPIN.new"
            chmod 0440 "$SUDO_DROPIN.new"; chown root:root "$SUDO_DROPIN.new"
            if visudo -cqf "$SUDO_DROPIN.new" && mv -f "$SUDO_DROPIN.new" "$SUDO_DROPIN" && visudo -cq; then
                ok "sudo now asks $SVC_USER for a password (to undo: sudo rm $SUDO_DROPIN)"
            else
                rm -f "$SUDO_DROPIN.new" "$SUDO_DROPIN"
                warn "That didn't check out with visudo, so nothing was changed."
            fi
        else
            ok "sudo left as it is (password-free). You can re-run setup to change this later."
        fi
    fi
fi

# ----------------------------------------------------------------------------- done
FINISHED=1
echo
echo "${c_g}${c_b}Done.${c_0} Open one of these from a device on a network you allowed:"
for ip in $(hostname -I 2>/dev/null || true); do
    [[ "$ip" =~ ^[0-9.]+$ ]] && echo "    $SCHEME://$ip$PORT_SUFFIX/$URL_DIR/"
done
echo "    $SCHEME://$HOST_SHORT.local$PORT_SUFFIX/$URL_DIR/   (if your device resolves .local names)"
case "$TLS_KIND" in
    self) echo "    Your browser will warn about the self-signed certificate the first time; that is expected." ;;
    ca|shared-ca)
        echo
        echo "    To stop the browser's certificate warning, install this Pi's certificate on each phone or PC:"
        echo "    the sign-in page has a link to it and the steps (or open .../$URL_DIR/certificate)."
        echo "    Its SHA-256 fingerprint, to compare with what the page shows:"
        echo "      $(fp "$CA_CRT")" ;;
esac
echo
if [ "$WHOLE" = 1 ]; then echo "    Shows:             the whole filesystem, opening in /$HOME_REL (as $SVC_USER)"
else echo "    Shows:             $DATA_DIR (as $SVC_USER)"; fi
echo "    Change password:   sudo pi-manager-passwd"
[ "$ADMIN" = 1 ] && echo "    Admin password:    sudo pi-manager-passwd --admin"
echo "    Service status:    sudo systemctl status pi-manager"
echo "    Remove Pi-Manager: sudo pi-manager-uninstall   (says what goes and what stays)"
