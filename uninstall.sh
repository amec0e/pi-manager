#!/usr/bin/env bash
# =============================================================================
#  Pi-Manager - uninstaller   (installed as: sudo pi-manager-uninstall)
#
#  Removes the services, the lighttpd confs, /var/www/html/pi-manager (the app, its settings and
#  password hashes) and the sessions in /var/lib/pi-manager. What versions before 2.21 left under
#  the old "filemanager" names goes too.
#  Your files are KEPT. Only a folder that setup itself made for them is offered for deletion (you're asked twice).
#  Packages, firewall rules and SSH settings stay too, unless you say otherwise when it asks.
# =============================================================================
set -Euo pipefail

APP_DIR="/var/www/html/pi-manager"
PREV_APP_DIR="/var/www/html/filemanager"        # before 2.21
ETC_DIR="$APP_DIR/conf"
OLD_ETC_DIR="/etc/pi-filemanager"
LIGHTTPD_DIR="/etc/lighttpd"
GUARD_FILE="$LIGHTTPD_DIR/conf-enabled/49-pi-manager-protect.conf"
CONF_FILE="$LIGHTTPD_DIR/conf-enabled/50-pi-manager.conf"
# links and files older versions (or a rename by hand) left in lighttpd's folders
LEGACY_LIGHTTPD="conf-enabled/50-pi-filemanager.conf conf-enabled/49-pi-filemanager-protect.conf
conf-available/50-pi-filemanager.conf conf-available/49-pi-filemanager-protect.conf
conf-available/50-pi-manager.conf conf-available/49-pi-manager-protect.conf"
STATE_DIR="/var/lib/pi-manager"
OLD_OPT_DIR="/opt/pi-filemanager"
UNITS="pi-manager pi-manager-admin pi-filemanager pi-filemanager-admin"
BIN_DIR="/usr/local/sbin"

say()  { printf '==> %s\n' "$*"; }
warn() { printf '  warning: %s\n' "$*" >&2; }
die()  { printf '  error: %s\n' "$*" >&2; exit 1; }
yesno() {
    local q="$1" def="${2:-N}" ans hint="[y/N]"
    [ "$def" = "Y" ] && hint="[Y/n]"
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
has_systemd() { command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; }
restart_lighttpd() {
    if has_systemd; then systemctl restart lighttpd && sleep 1 && systemctl is-active --quiet lighttpd
    else
        service lighttpd stop >/dev/null 2>&1 || true
        for _ in 1 2 3 4 5; do pgrep -x lighttpd >/dev/null || break; sleep 1; done
        service lighttpd start >/dev/null 2>&1 && sleep 1 && pgrep -x lighttpd >/dev/null
    fi
}

[ "$(id -u)" -eq 0 ] || die "Please run with sudo."
if own_terminal; then
    die "This is Pi-Manager's own Terminal. It closes when Pi-Manager stops, which would cut the uninstaller off halfway.
  Nothing was removed. Run it over SSH, or inside tmux, which keeps going:
      tmux new -s remove      (no tmux yet? sudo apt install tmux)
  and then this same command again."
fi

PFM_DATA_DIR=""; PFM_ENABLED_PROXY=0; PFM_CREATED_DATA_DIR=0; PFM_INSTALLED_PKGS=""; PFM_MARKED=""
# shellcheck disable=SC1091
if [ -f "$ETC_DIR/install.env" ]; then . "$ETC_DIR/install.env"
elif [ -f "$PREV_APP_DIR/conf/install.env" ]; then . "$PREV_APP_DIR/conf/install.env"; APP_DIR="$PREV_APP_DIR"
elif [ -f "$OLD_ETC_DIR/install.env" ]; then . "$OLD_ETC_DIR/install.env"; fi

echo "This removes Pi-Manager:"
echo "  - services           pi-manager.service, pi-manager-admin.service"
echo "  - the app folder     $APP_DIR (code, settings, password hashes)"
echo "  - lighttpd confs     $CONF_FILE and $GUARD_FILE"
echo "  - sessions and log   $STATE_DIR"
echo "  - setup backups      /var/backups/pi-manager"
echo "  - Ventoy (if added)  /usr/local/lib/pi-manager"
echo "  - ISOImager          /usr/local/sbin/isoimager (only if it is the unchanged copy Pi-Manager installed)"
echo "  - update downloads   /var/cache/pi-manager-update"
echo "  - helper commands    $BIN_DIR/pi-manager-{uninstall,passwd}"
echo "  - network tweak      /etc/sysctl.d/60-pi-manager-net.conf (if present)"
echo "  (and the same things under the old pi-filemanager names, if an older version left any)"
echo "What stays:"
echo "  - your files (if setup made a folder just for Pi-Manager, you're asked about that one)"
echo "  - SSH settings changed on the SSH page (you're asked about those), SSH keys, and backups of the SSH settings"
echo "  - the firewall (ufw) and its rules, as they are now"
echo "  - packages that setup or the Versions card installed (those from setup are listed at the end)"
if [ -f "$ETC_DIR/tls-ca.key" ] || [ -f "$PREV_APP_DIR/conf/tls-ca.key" ]; then
    echo "  - this Pi's certificate on the phones and PCs where you installed it: remove it there yourself"
fi
yesno "Continue?" N || { echo "Nothing changed."; exit 0; }

say "Removing the lighttpd conf"
SAVED="$(mktemp -d)"
[ -f "$CONF_FILE" ] && mv -f "$CONF_FILE" "$SAVED/"
for f in $LEGACY_LIGHTTPD; do
    case "$f" in *protect*) continue ;; esac            # the guards go last, with the app folder
    if [ -e "$LIGHTTPD_DIR/$f" ] || [ -L "$LIGHTTPD_DIR/$f" ]; then mkdir -p "$SAVED/$(dirname "$f")"; mv -f "$LIGHTTPD_DIR/$f" "$SAVED/$f"; fi
done

# lighttpd's proxy module: only turned off again if setup turned it on AND nothing else uses it
# (other sites on this lighttpd may use it too).
if [ "$PFM_ENABLED_PROXY" = 1 ]; then
    # -R, not -r: other confs in conf-enabled may be symlinks, and -r skips symlinks inside a folder
    if grep -RqsE '^[^#]*proxy\.server' "$LIGHTTPD_DIR/conf-enabled/" "$LIGHTTPD_DIR/lighttpd.conf"; then
        echo "  Keeping lighttpd's proxy module on: other sites use it."
    else
        lighty-disable-mod proxy >/dev/null 2>&1 || true
    fi
fi

say "Testing and restarting lighttpd"
if lighttpd -tt -f "$LIGHTTPD_DIR/lighttpd.conf"; then
    restart_lighttpd && echo "  lighttpd restarted." || warn "lighttpd did not restart cleanly: sudo systemctl status lighttpd"
else
    warn "lighttpd config test failed; putting the Pi-Manager conf back so the server keeps working."
    [ -f "$SAVED/$(basename "$CONF_FILE")" ] && mv -f "$SAVED/$(basename "$CONF_FILE")" "$CONF_FILE"
    (cd "$SAVED" && find . -mindepth 2 \( -type f -o -type l \) -print0 | while IFS= read -r -d '' f; do mv -f "$f" "${LIGHTTPD_DIR:?}/${f:?}"; done) || true
    die "Fix the lighttpd error above, then run this again."
fi
rm -rf -- "${SAVED:?}"

say "Stopping and removing the service"
if has_systemd; then
    for u in $UNITS; do systemctl disable --now "$u" >/dev/null 2>&1 || true; rm -f "/etc/systemd/system/$u.service"; done
    systemctl daemon-reload
else
    for u in $UNITS; do
        f="/run/$u.pid"; [ -f "$f" ] && { kill "$(cat "$f")" 2>/dev/null || true; rm -f "$f"; }
    done
fi
rm -rf -- /run/pi-manager-admin /run/pi-filemanager-admin
rm -rf -- "$STATE_DIR" /var/lib/pi-filemanager "$OLD_OPT_DIR" /var/backups/pi-manager /var/backups/pi-filemanager \
    /usr/local/lib/pi-manager /usr/local/lib/pi-filemanager /var/cache/pi-manager-update
rm -f "$BIN_DIR/pi-manager-passwd" "$BIN_DIR/pi-filemanager-passwd"
for f in /etc/sysctl.d/60-pi-manager-net.conf /etc/sysctl.d/60-pi-filemanager-net.conf; do
    if [ -f "$f" ]; then rm -f "$f"; sysctl -q -w net.ipv4.tcp_notsent_lowat=4294967295 >/dev/null 2>&1 || true; fi   # back to the Linux default
done

# Only a folder that setup itself created is ever offered for deletion (never /, never a home folder).
case "$PFM_DATA_DIR" in ""|/|/home|/home/*|/root|/root/*) PFM_CREATED_DATA_DIR=0 ;; esac
if [ "$PFM_CREATED_DATA_DIR" = 1 ] && [ -d "$PFM_DATA_DIR" ]; then
    echo "Your files are still in $PFM_DATA_DIR."
    if yesno "DELETE that folder and everything in it? This cannot be undone." N; then
        if yesno "Really delete $PFM_DATA_DIR?" N; then rm -rf -- "$PFM_DATA_DIR"; echo "  deleted."; fi
    fi
fi
if id pifiles >/dev/null 2>&1 || getent group pifiles >/dev/null 2>&1; then
    if yesno "Remove the 'pifiles' user and group? (files keep their numeric owner/group ids)" N; then
        userdel pifiles 2>/dev/null; groupdel pifiles 2>/dev/null; echo "  removed."
    fi
fi
# the app folder goes last; only now is its "never serve these files" guard switched off too
# ISOImager (since 2.26.0): only removed if it is the copy Pi-Manager installed, unchanged: its checksum is in conf/isoimager.sha256
if [ -f /usr/local/sbin/isoimager ] && [ -f "$APP_DIR/conf/isoimager.sha256" ] &&
   [ "$(sha256sum /usr/local/sbin/isoimager | cut -d' ' -f1)" = "$(head -c 64 "$APP_DIR/conf/isoimager.sha256")" ]; then
    rm -f /usr/local/sbin/isoimager
fi
for d in /var/www/html/pi-manager "$PREV_APP_DIR"; do
    if [ -f "$d/filemanager-server.py" ]; then rm -rf -- "$d"; fi
done
rm -rf -- "$OLD_ETC_DIR"
rm -f "$GUARD_FILE"
for f in $LEGACY_LIGHTTPD; do case "$f" in *protect*) rm -f "${LIGHTTPD_DIR:?}/$f" ;; esac; done
if lighttpd -tt -f "$LIGHTTPD_DIR/lighttpd.conf" >/dev/null 2>&1; then restart_lighttpd >/dev/null 2>&1 || true; fi
# SSH settings made on the SSH page (since 2.28.0) stay unless you say otherwise: taking them back quietly could open up
# or lock an SSH server that nobody is looking at. Backups of the SSH settings always stay.
SSH_DROP=/etc/ssh/sshd_config.d/00-pi-manager.conf
if [ -f "$SSH_DROP" ]; then
    echo "The SSH settings made with Pi-Manager are still in $SSH_DROP:"
    grep -v '^#' "$SSH_DROP" | sed 's/^/    /'
    if yesno "Take them back? (No = SSH stays as it is now)" N; then
        mv -f "$SSH_DROP" "$SSH_DROP.off"             # sshd only reads names that end in .conf
        sshd_="$(PATH="$PATH:/usr/sbin:/sbin" command -v sshd || true)"
        if [ -z "$sshd_" ] || "$sshd_" -t 2>/dev/null; then
            rm -f "$SSH_DROP.off"
            if grep -q '^# Added by Pi-Manager: its SSH settings$' /etc/ssh/sshd_config 2>/dev/null; then
                sed -i '/^# Added by Pi-Manager: its SSH settings$/,+1d' /etc/ssh/sshd_config
            fi
            if has_systemd; then systemctl reload ssh >/dev/null 2>&1 || systemctl reload sshd >/dev/null 2>&1 || true; fi
            echo "  Taken back."
        else
            mv -f "$SSH_DROP.off" "$SSH_DROP"
            warn "sshd doesn't accept its configuration without that file, so it was kept."
        fi
    fi
fi
if [ -d /var/backups/pi-manager-ssh ]; then
    echo "Backups of your SSH settings are still in /var/backups/pi-manager-ssh. To delete them: sudo rm -r /var/backups/pi-manager-ssh"
fi
pkg_extra() {          # what apt would remove, install or change besides these packages; fails when apt can't say
    local out_ p_
    out_="$(LC_ALL=C apt-get -s -q remove "$@" 2>/dev/null)" || return 1
    out_="$(awk '$1 == "Remv" || $1 == "Purg" || $1 == "Inst" {print $2}' <<<"$out_")"
    for p_ in "$@"; do out_="$(grep -vxF "$p_" <<<"$out_" || true)"; done
    echo $out_
}
if [ -n "$(echo $PFM_INSTALLED_PKGS)" ]; then
    echo "Setup installed these packages: $PFM_INSTALLED_PKGS"
    # shellcheck disable=SC2086
    if X_="$(pkg_extra $PFM_INSTALLED_PKGS)"; then
        [ -z "$X_" ] || echo "Other things on this system use them. apt would also remove: $X_"
        [ -n "$X_" ] || echo "Nothing else installed needs them. To remove them: sudo apt remove $(echo $PFM_INSTALLED_PKGS)"
    fi
fi
if [ -n "$(echo $PFM_MARKED)" ]; then
    echo "Setup marked these packages as manually installed, so \"apt autoremove\" leaves them. To undo that:"
    echo "    sudo apt-mark auto $PFM_MARKED"
fi
for f in /etc/sudoers.d/zz-pi-manager-sudo-password /etc/sudoers.d/zz-pi-filemanager-sudo-password; do
    if [ -f "$f" ]; then
        echo "Kept your choice that sudo asks for a password ($f)."
        echo "    To go back to password-free sudo: sudo rm $f"
    fi
done
rm -f "$BIN_DIR/pi-manager-uninstall" "$BIN_DIR/pi-filemanager-uninstall"
echo "Pi-Manager has been removed."
