# Pi-Manager v2.30.0

> ⚠ **Some parts are experimental.** Partition Manager, SD Imager, ISOImager and Ventoy can erase drives. They've been
> tested on virtual drives, but not fully on real cards, sticks and readers. Back up first, check you've picked the right
> drive, and don't swap or unplug it while a job is running. See
> [what hasn't been fully tested](#what-hasnt-been-fully-tested).
>
> Pi-Manager is provided as is, without any warranty. See the [LICENSE](LICENSE).

A password-protected web dashboard and file manager for a headless Raspberry Pi that already runs lighttpd.
It's meant for your own network: it only answers addresses in the networks you allow, and only over HTTPS.
Don't put it on the internet (see [What it can't do](#what-it-cant-do)).

It needs no PHP. It's a small Python 3 service (standard library only, nothing to `pip install`) that lighttpd
passes `/pi-manager` to, so it sits next to anything else your lighttpd already serves.

## Features

* **Dashboard**: CPU (per core, with a live graph), temperature, voltage and throttling warnings, memory, disks, a
  live graph of what each drive reads and writes, the network with its addresses, firewall and SSH, uptime, OS and
  failed services. The **Versions** card shows the updates for Pi-Manager and the packages it uses,
  each update's steps as they happen, and how much space the add-ons that aren't installed would take. With
  several updates, **Update all** does them in one go, with Pi-Manager's own update always last.
* **Files**: browse the whole filesystem (or one folder), newest first. Upload (resumable, drag and drop), download, edit,
  create, rename, move, copy, delete, and change permissions and owner in plain words. Replacing a file keeps its
  owner and permissions. Several files and folders (or one folder) download as one .zip, made as it's sent, so
  nothing extra is stored on the Pi.
* **Compress and extract**: .zip, .tar.gz and .7z, with optional passwords (AES-256; .7z and passwords need 7-Zip,
  which setup offers to install). Extracting always goes into a
  new folder and blocks archive tricks such as `../` paths and links that point outside. Free space is checked first.
* **Processes** and **Services**: a task manager (sort, filter, end or kill), and every systemd service with its
  status, log, and restart, stop or start.
* **Terminal**: a real shell in the browser, as your user, plus a root terminal with admin unlocked. Terminals
  survive a page reload.
* **Network**: what's listening, who's connected, what your router has opened with UPnP, and a firewall (ufw) you
  can set up and edit without typing commands. Every change shows the exact commands before it runs.
* **Storage** and **Partition Manager**: mount, unmount and safely remove drives. Create partition tables, create,
  format, resize and delete partitions. A bar shows the used, free and unallocated space, and you drag its edge to
  resize. Changes wait in a list until you press **Apply changes**, like GParted.
* **SD Imager**: back up a Pi card to a small image, restore it and verify images. **Edit image** changes the sizes of
  the partitions in an image, shrinks it, or has the Pi fill the card the first time it starts. It does the steps you'd do in GParted, with the same tools (parted and resize2fs), so an
  image comes out at the same size: the smallest its system can have, plus the free space you choose, or none.
* **ISOImager**: write Linux and Windows installer ISOs to USB sticks, check ISOs against checksums and signatures,
  make ISOs from files and folders and back up CDs and DVDs. Uses [ISOImager](https://github.com/amec0e/ISOImager),
  which Pi-Manager offers to download, check and install for you. A Windows stick starts on UEFI PCs only, and starting real Windows Setup from
  one hasn't been tested yet.
* **Ventoy**: make a USB stick that boots many ISO files.
* **SSH**: see how SSH is set up, harden it with one button or setting by setting, make a key pair for your phone or
  computer, add and remove keys, turn passwords on or off, and back up and restore its settings. Changes are checked
  by the SSH server and undone if nobody could sign in any more.
* **Activity log**: everything done on the site: file changes, uploads, downloads, sign-ins, wrong passwords, and the
  commands typed in its Terminal, with who, which device and when. Entries from
  an address that isn't private are marked.
* **Settings**: add people with their own name and password, choose who may unlock admin mode or use the Terminal, set
  the automatic sign-out and when to check for updates, and keep a phone's screen on while Pi-Manager is open.
* **Sharing**: a separate page for guests (`/pi-manager/share`) that shows only the folder you choose. People ask for
  access, you approve it, and they can download, upload, create and delete files there. Nothing else is open to them.
* **Notifications**: messages and the progress of every upload and long job, with **Cancel**. Jobs that run on the
  Pi keep going if you close the page, and show up again when you come back.
* Works on phones, with light and dark mode. Tap the small **(i)** next to a heading or option for an explanation.

## Screenshots

From a test setup with example names and addresses, in dark mode. There's a light mode too.

| | |
|---|---|
| ![Dashboard](screenshots/dashboard.png) **Dashboard** | ![Files](screenshots/files.png) **Files** |
| ![Storage](screenshots/storage.png) **Storage** | ![Partition Manager](screenshots/partition-manager.png) **Partition Manager** |
| ![SD Imager](screenshots/sd-imager.png) **SD Imager** | ![Network, Open Ports tab](screenshots/network.png) **Network** (Open Ports tab) |
| ![Processes](screenshots/processes.png) **Processes** | ![Services](screenshots/services.png) **Services** |
| ![Activity log](screenshots/activity.png) **Activity** | ![Sign-in page](screenshots/signin.png) **Sign in** |

On a phone the menu becomes a drawer behind the ☰ button:

<p>
  <img src="screenshots/phone-dashboard.png" alt="Dashboard on a phone" width="260">
  <img src="screenshots/phone-files.png" alt="Files on a phone" width="260">
  <img src="screenshots/phone-menu.png" alt="The menu on a phone" width="260">
</p>

## Requirements

* Raspberry Pi OS (or Debian) with systemd and lighttpd from apt.
* Python 3.7 or newer (it comes with Raspberry Pi OS). Tested with Python 3.13 and lighttpd 1.4.74.
* Ventoy needs the 64-bit Raspberry Pi OS. Installing ISOImager, Ventoy and updates needs the Pi to be online.

## Install

Copy `pi-manager.zip` to the Pi (for example `scp pi-manager.zip pi@raspberrypi.local:`), then on the Pi:

```bash
unzip pi-manager.zip
cd pi-manager
sudo bash setup.sh
```

Every question shows its default in `[brackets]`; press Enter to accept it. The main ones:

| Question | Default | Notes |
|---|---|---|
| Run as which user | you | Pi-Manager can do what this user can do. Only the separate admin unlock helper runs as root. |
| What to show | the whole filesystem | Or just one folder, for Files. The Terminal can still read what your user can. |
| Admin unlock | Yes | Lets you change root-owned things after typing the admin password. See *Security*. |
| Where it lives | your existing HTTPS, if lighttpd has it | Or its own port (8443 by default). Always HTTPS. |
| Allowed networks | your detected LAN, e.g. `192.168.1.0/24` | Everyone else gets 403. |
| Certificate (own port) | this Pi's own certificate authority | Or self-signed. See *HTTPS certificate*. |
| Passwords | typed on the Pi | A login password (10+ characters) and an admin password. They can be the same. |

When it finishes it prints the address, for example `https://192.168.1.50/pi-manager/`.

## Updating

* **When it checks**: every day at 03:00, unless you choose another time, every week, every month, or only when you
  check yourself (**Settings → Updates**). That tab also has **Check now** and lists the updates found. The time is the
  Pi's own. Opening the page doesn't check. It only checks: nothing is installed until you press **Update** on the
  Versions card.
* **From the dashboard**: **Dashboard → Versions** shows **Update** when a newer version is on the main branch of
  [amec0e/pi-manager](https://github.com/amec0e/pi-manager). It needs the admin password. Every downloaded file is
  checked against GitHub's checksums before setup runs (that catches a damaged download, it isn't a signature), and
  all your settings are kept. The site restarts, and every device signs in again afterwards. If it fails, the version
  you had keeps running and the log is in `/var/cache/pi-manager-update/update.log`.
* **From a zip**: run the new `setup.sh` and keep your settings, or `sudo bash setup.sh --keep-settings` to skip
  every question.
* **From Pi-Manager's own Terminal**: upload the zip to your home folder, then run setup inside tmux so it survives
  the restart (without tmux it stops before changing anything):

  ```bash
  tmux new -s update
  cd ~ && rm -rf pi-manager && unzip -q pi-manager.zip && sudo bash pi-manager/setup.sh --keep-settings
  ```

  Reload the page after a few seconds and run `tmux attach -t update` in a new terminal to see how it finished.

Coming from a version before 2.21.0 (when it was called "filemanager")? Just run the new setup. It renames
everything, moves your settings and passwords, and the old address forwards to the new one. Don't rename files by
hand. Anything setup replaces is copied to `/var/backups/pi-manager/` first.

## HTTPS certificate

* **This Pi's own certificate authority** (the default on its own port): install its certificate once on each
  device and the browser stops warning. The sign-in page links to a page with the download, the steps for each
  device, and its SHA-256 fingerprint (setup prints the same one, so you can check it). The CA can only vouch for this
  Pi's own names and your local network's addresses. Its key stays on the Pi, readable by root only (a backup of
  `/var/www/html` made as root has a copy, so keep that safe).
* **Self-signed**: the browser warns on each device until you accept it.
* **Your existing HTTPS**: your certificate is used as it is and never changed.

To change only the port or the certificate later: `sudo bash setup.sh --https`.

## Uninstall

```bash
sudo pi-manager-uninstall
```

In Pi-Manager's own Terminal, run it inside tmux, because that Terminal closes when Pi-Manager stops.

It removes the services, the lighttpd confs, `/var/www/html/pi-manager/` (code, settings and password hashes),
the sessions and activity log, setup's backups, Ventoy, and ISOImager if it's the unchanged copy Pi-Manager installed.

**Your files stay.** Only if setup made a folder just for Pi-Manager does it ask whether to delete that one. The firewall and
its rules, SSH keys and installed packages stay too. If you changed SSH settings on the SSH page, it asks whether to
take those back. It lists the packages setup installed, so you can remove them yourself. If you installed this Pi's certificate
on phones or PCs, remove it there yourself.

## Everyday commands

```bash
sudo pi-manager-passwd             # change the main login password (or on the page: Settings)
sudo pi-manager-passwd --admin     # change the admin password
sudo systemctl status pi-manager pi-manager-admin
sudo journalctl -u pi-manager -u pi-manager-admin   # logs: sign-ins, admin actions
sudo bash setup.sh --keep-settings # upgrade from a newer zip with no questions
sudo bash setup.sh --https         # change only the port and the certificate
sudo bash setup.sh --help          # all setup options
```

## Security

| Threat | Defence |
|---|---|
| Access from other networks | lighttpd refuses every address outside the networks you allowed (and `127.0.0.1`, the Pi itself). The service listens on `127.0.0.1` only. The root helper has no network of its own; the jobs it starts, such as updates, do. |
| Plain HTTP | Only served over HTTPS; `http://` is redirected. |
| Password guessing | Wrong passwords lock sign-in for longer each time, per device and for everyone. Passwords are stored only as salted PBKDF2-SHA256 hashes (600,000 rounds). |
| Stolen session | Random token in an `HttpOnly`, `Secure`, `SameSite=Strict` cookie; only its hash is stored. Signs out after 30 minutes idle and 12 hours in all (30 days with *Keep me signed in*); you can change these under Settings. |
| CSRF, XSS, clickjacking | A per-session token on every change, `Origin` checks, a strict Content-Security-Policy and `frame-ancestors 'none'`. |
| Path tricks | `..` is rejected, paths are opened one folder at a time, and symlinks are never followed. |

**Admin unlock.** Your login works as your user. Anything that needs root asks for the admin password, checked by a
separate root helper that the web service can't read or skip. You can unlock for 10 minutes (a red bar shows the
countdown) or just for one change. Some things stay off limits even as root: `/proc`, `/sys` and `/dev`, changes in
`/boot` and `/run`, deleting top-level system folders or your home folder, and setuid. Every root action is logged.

**Taking files.** Being able to read a file isn't enough to take it: downloading, zipping, compressing, extracting,
copying or moving it to another drive takes the same permission as changing it, or admin mode. Guests are the
exception: they can download everything in the folder shared with them. The Terminal goes by the normal Linux rules.

**More than one person.** People you add under **Settings → Users** are Pi-Manager accounts, not Linux accounts:
everyone's files and commands belong to the user Pi-Manager runs as. Without the right to admin mode someone sees
only their own activity and can't open Pi-Manager's own files. Someone who may use the Terminal can do anything that
Linux user can, so give that right only to people you trust with it.

**What the activity log keeps of commands.** Commands typed in the Terminal are kept with their time, folder and
result. Passwords and keys that can be recognised are replaced with dots, but that can't work for every program. Type
a space in front of a command to keep all of it out. The log is on the Pi only. Pi-Manager's user and root can
read and change it, and so can anyone who may use the Terminal: it's a help to look back, not proof.

**Guests.** Guests of the sharing page have logins that only exist inside Pi-Manager. The Pi refuses every request of
theirs that isn't listing, downloading, uploading, creating or deleting a file inside their own folder, whatever their
browser sends: `..`, links that lead out of the folder and hidden files don't work, and their files never go
through the root helper. System folders, the home folder itself and Pi-Manager's own files can't be shared. A request for
access holds only a name and a password hash until you approve it; at most 20 can wait, and they expire after 14 days.

**sudo without a password.** Raspberry Pi OS lets its first user run sudo without a password, so anyone signed in
could use the Terminal to become root. Setup warns about this and offers to make sudo ask for your password.

**Shared HTTPS vs its own port.** On your existing HTTPS, Pi-Manager shares a browser origin with your other sites,
so an XSS bug in one of them could act as you. Choose its own port if any site on the Pi runs code you didn't write.

### What it can't do

* **It goes by address.** The allowed networks and the firewall can't stop visitors whose address looks local: ones who
  come through a tunnel or remote-access app on the Pi (Cloudflare Tunnel, ngrok, Tailscale Funnel), or through a
  router or proxy that hides where they're from. Don't point any of those at Pi-Manager.
* **It can't look at the Pi from the internet.** The Network page checks for a public address, open ports, UPnP
  forwards and a few well-known tunnel apps. It can't see ports you forwarded by hand on the router, so "Nothing
  public found" means just that, not that nothing gets in.
* **Docker's published ports go round ufw**, so the firewall page doesn't limit them.
* **Anyone on an allowed network can reach the sign-in page.** From there, your password is what keeps them out.
* **Deleting isn't wiping.** Deleted files, and drives you format or partition again, can often be recovered with the right
  tools until something else is written over them. Don't count on it to make an old card safe to give away.
* **There's no recycle bin.** Pi-Manager can't bring back what you delete or replace in Files.

## Before you change drives

These can erase data for good. Back up first.

* **The drive the Pi starts from**, and drives the system uses, are locked: Partition Manager shows them read-only,
  and nothing else writes to them or backs them up. To change or back up the Pi's own card, shut the Pi down and put
  the card in a USB reader (on another Pi or computer).
  You can also lock any drive for good with `"protected_drives": ["sda"]` in `conf/config.json`
  (then `sudo systemctl restart pi-manager-admin`).
* **A copy of the Pi's card** (an SD card in a USB reader, say) has the same partition IDs as the card. If it's
  plugged in when the Pi starts, Raspberry Pi OS can mount its boot files (`/boot/firmware`) from the copy, and
  kernel updates then go there. Pi-Manager checks every time it starts and mounts them from the card again (the
  Storage page has a button for it too); `"boot_guard": false` in `conf/config.json` turns that off. A drive the
  boot files are mounted from can't be changed or written until then. Unplug copies before restarting the Pi.
* **Partition Manager**: a new partition table, delete and format erase data. Nothing happens until **Apply changes**, and
  you type the drive's name to confirm. Don't unplug the drive while it runs.
* **SD Imager → Restore**, **ISOImager → Write** and **Ventoy → Install** erase the whole card or stick. Stopping
  a restore leaves the card half-written, and stopping a write leaves the stick half-written.
* **SD Imager → Edit image** puts the changes in a new image and only reads the original, unless you choose to replace
  it or to change the image itself. Changing the image itself can't be undone, so keep a copy.
* **SD Imager backups** need the least room on an ext4 or NTFS drive. On exFAT there must be room for the whole card, and
  FAT32 can't hold files over 4 GB.
* **Archive passwords** are never stored. If you forget one, the files can't be recovered.
* **Swapped drives**: if a drive is unplugged or swapped while something is working on it, that stops, and doesn't carry
  on with the new one. A drive that was being written is incomplete then. Telling two sticks of the same model apart
  needs Linux 5.15 or newer (`uname -r` shows yours).
* **One thing at a time**: while a drive is being changed, written or backed up, nothing else in Pi-Manager can mount,
  change or remove it, and Pi-Manager can't be updated.

### What hasn't been fully tested

Pi-Manager has been tested in virtual machines and on virtual drives. These parts haven't been fully tested on the real thing:

* **Changing, writing and backing up drives** (Partition Manager, SD Imager, ISOImager and Ventoy) with real cards,
  sticks and card readers, the Pi's built-in SD slot, and drives over 2 TB.
* **Mounting FAT and exFAT drives** on a real Pi.
* **Starting a Pi from an edited image** (SD Imager → Edit image). The images were checked and their files compared with
  the original, but not started on a real Pi. Try one on a spare card first.
* **Ventoy's tools for the Pi** (ARM). Setting up and updating a stick was tested on a PC.
* **ISOImager**: copying a real CD or DVD, and starting real Windows Setup from a stick.
* **Network**: the notes about tunnels, remote-access apps and Docker were only tested with made-up data.

## Where things live

Everything that belongs to Pi-Manager is in **`/var/www/html/pi-manager/`** (code, settings, password hashes and
certificate), so backing up `/var/www/html` backs it up too. None of it can be downloaded through the web server.
Outside it:

| Path | What |
|---|---|
| `/etc/systemd/system/pi-manager.service`, `pi-manager-admin.service` | the service and the root helper |
| `/etc/lighttpd/conf-enabled/50-pi-manager.conf`, `49-pi-manager-protect.conf` | the lighttpd conf, and the one that stops lighttpd serving Pi-Manager's files |
| `/var/lib/pi-manager/` | sessions and the activity log |
| `/usr/local/sbin/pi-manager-passwd`, `pi-manager-uninstall` | the helper commands |
| `/etc/sysctl.d/60-pi-manager-net.conf` | a network setting that stops downloads from holding up the terminal |
| `/etc/sudoers.d/zz-pi-manager-sudo-password` | only if you let setup make sudo ask for a password |
| `/var/cache/pi-manager-update/` | the log and downloads of updates from the dashboard |
| `/usr/local/lib/pi-manager/ventoy/` | Ventoy, if you added it |
| `/usr/local/sbin/isoimager` | ISOImager, if you installed it |
| `/var/backups/pi-manager/` | setup's backups (the 5 newest) |
| `/etc/ssh/sshd_config.d/00-pi-manager.conf` | the SSH settings, if you changed any on the SSH page |
| `/var/backups/pi-manager-ssh/` | backups of the SSH settings (the 30 newest, root only) |

Setup checks lighttpd's config before restarting it, and puts the old config back if anything fails. Your other
sites aren't changed, and blink for about a second during the restart. To rebuild on a new Pi from a backup of
`/var/www/html`, run `sudo bash /var/www/html/pi-manager/setup.sh` and keep your settings.

## Troubleshooting

* **403 Forbidden**: your device's address isn't in the allowed networks. Run setup again and answer No to keeping
  your settings, so it asks for them.
* **503 Service Unavailable**: the service isn't running. See `sudo journalctl -u pi-manager -n 30`.
* **421 "doesn't answer to that host name"**: add that name to `allowed_hosts` in
  `/var/www/html/pi-manager/conf/config.json`, then `sudo systemctl restart pi-manager`.
* **"Admin mode isn't available"**: check `sudo systemctl status pi-manager-admin`.
* **"Permission denied" on a file**: press **Unlock admin**, or give the file to your user with ⋯ → **Permissions and owner**.
* **Setup says it found no HTTPS but you have it**: check the output of
  `sudo lighttpd -p -f /etc/lighttpd/lighttpd.conf | grep -n -B3 -A3 ssl.engine`.
* **No voltage on the dashboard**: your user needs to be in the `video` group (`groups` should list it).
* **An update from the dashboard failed**: see `/var/cache/pi-manager-update/update.log`.

## Licence and credits

Pi-Manager is released under the [MIT License](LICENSE).

* [xterm.js](https://xtermjs.org) and its fit and WebGL add-ons (MIT License) are included in `static/vendor/`
  for the terminal, so nothing loads from the internet. Its licence is in `static/vendor/LICENSE-xterm.txt`.
* [Ventoy](https://www.ventoy.net) (GPLv3) isn't included. It's downloaded from its official releases only if you
  ask for it, and checked against its published SHA-256.
* [ISOImager](https://github.com/amec0e/ISOImager) isn't included. It's downloaded from its own repository when you
  install it.
* 7-Zip, ufw, miniupnpc and the disk tools come from your OS's own apt packages.
