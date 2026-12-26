# Pi-Manager v2.24.1

A password-protected web dashboard and file manager for a headless Raspberry Pi that already runs lighttpd.

* **Dashboard**: CPU use (overall and per core) with a live graph, temperature, core voltage,
  under-voltage and throttling warnings, memory and swap, every disk, network speed and addresses,
  uptime, the OS and whether it's 64-bit or 32-bit, and any failed services.
* **Files**: browse the whole filesystem, opening in your home folder. Upload (in resumable pieces,
  or by dragging files onto the list), download, edit, create, rename/move, change permissions and owner, and delete.
* **Compress, extract and back up**: make a **.zip**, **.tar.gz** or **.7z** of a folder or of several ticked
  items, with a choice of compression level. **Extract** unpacks .zip, .7z, .tar, .tar.gz, .tar.bz2 and .tar.xz
  into a new folder, safely. **Back up** makes a dated archive of the folder you're in. Free space is checked first.
* **Processes**: a task manager listing every process with its CPU, memory, user and command line.
  Sort, filter, see details, and end or force-kill a process. It only asks the Pi for data while the tab is open.
* **Terminal**: a real command line on the Pi in the browser, as your user, and `sudo` works like over SSH.
  With admin unlocked you can also open a root terminal. Terminals survive a page reload and close by themselves when idle.
* **Storage**: every attached drive (SD card, USB sticks and disks, NVMe) with its partitions, how full they
  are and where they're mounted. Mount, unmount, browse and safely remove. The drive the Pi starts from is
  shown but can never be unmounted or changed.
* **Partition Manager**: create partition tables (GPT or MBR), create, delete and format partitions
  (ext4, FAT32, exFAT, NTFS), set flags such as `boot`, and grow or shrink ext4 and NTFS partitions. Like GParted,
  changes wait in a list and run together when you press **Apply** (since 2.20.8). On the drives the Pi runs from,
  Apply asks for the admin password for just those changes; the partitions the running system uses always stay locked.
* **Ventoy** (its own page since 2.22.9, Drives → Ventoy): make a USB stick that can start many ISO files (Linux and
  Windows installers, rescue tools), which you then just copy onto it. Image Writer, which used to hold Ventoy and also
  wrote single `.img`/`.iso` files, is gone: a Raspberry Pi image goes on a card or USB drive with SD Imager's **Restore**.
* **SD Imager** (new in 2.20.0, Drives → SD Imager): back up a Pi card in a USB reader to a small image of just
  the used space, restore an image to a card (and grow it to fill the card), shrink a full-size `.img`, and verify
  images. It uses `sdimager`, from its own repository ([amec0e/SDImager](https://github.com/amec0e/SDImager)), which
  Pi-Manager downloads, checks and installs for you from the dashboard's Versions card or the SD Imager page.
* **Services** (its own tab, under Processes): every systemd service with its state (running, failed, stopped, ran and finished) and whether it starts
  at boot. One **Filter** button picks which of those you see. See its status and recent log lines; restart, stop or start it after unlocking admin.
* **Notifications** (the top-bar button; it was called Activity before 2.22.0): every message (what worked, what
  didn't) and every upload and long job (compress, extract, copy, move, Ventoy and SD Imager) with its
  progress and **Cancel**. Nothing pops up on the page any more. Items stay until you **Dismiss** them, one at a time
  or all at once with **Clear all**. See *Notifications* below.
* **Activity log** (**Activity** in the menu, under Dashboard; new in 2.22.0): a log kept on the Pi of every change made from Pi-Manager,
  every sign-in and every wrong password: who (which device), what and when. Pages of 25, 50 or 100, with the log's
  size. Only admin mode can clear it. See *Activity log* below.
* **Side menu**: the tabs sit in a menu down the left, grouped as Monitor, Work and Drives. Pages with several parts (Network, SD Imager) have tabs at the top instead of more menu items. It starts folded to icons; the arrow
  at the top unfolds it to show the names (your choice is remembered). On a phone it's a drawer behind the ☰ button.
* **Tidy menus**: each file, folder and process has a ⋯ button that opens its actions (in the middle
  of the screen on a phone), so new features don't crowd the list. File and folder actions come in groups with
  icons: open or download, then **Extract / Compress / Back up**, then rename and permissions, then delete.
  New folder, New file and Back up live under **More**; **Show hidden files**, **Replace existing files** and **Keep permissions when replacing** under **Options**.
* **Admin unlock**: change root-owned files for 10 minutes at a time, after typing the admin password again.
  Anything else that needs root just asks for the password for that one change and locks again straight after.
* **Light and dark mode**: the sun/moon button left of **Unlock admin** switches between them. Until you
  use it the page follows your device's setting; after that the choice is remembered in that browser.
* **One look for choices**: drop-down lists (Sort, the drive in Partition Manager, owner and group in
  Permissions, file system and table type in drive windows) are buttons that open the same menu as More,
  Options and Filter, instead of the browser's own list. That's every drop-down in the app, the Firewall tab included. On a phone these menus open in the middle of the screen (since 2.20.0), never as a sheet from the
  bottom. Short one-line messages (like "Saved" or "Done: …") always appear at the bottom right, on a phone too (since 2.20.4).
* **Descriptions behind an (i)** (since 2.20.5): instead of notes under things, explanations sit behind a small
  circled **i** next to the heading, option or tick box they belong to (Network, Storage, Partition Manager, SD Imager,
  Ventoy, Compress, Processes, the Who can reach card and the firewall fixes). Tap it to read the text
  in a small card that opens right under the icon you pressed, on a phone too (above it only when there's no room
  below; since 2.20.6). Tap anywhere else or press Esc to close it.
  2.20.6 also rewrote the (i) texts in plainer words (for example, Verify now says it reads the data back and compares
  it, so you know the copy is true), and added (i) to **Free space to leave in the image** and **Replace a backup with
  the same name**. Warnings (like ZipCrypto being weak) and live status still show in the page.
* **Phone friendly**: in admin mode the red bar stays one line on a phone, so it never covers the top bar. The top bar has two rows. The first has the Pi's icon, name and model with
  **Unlock admin** and **Sign out**; the second has the ☰ menu on the left and Notifications and light/dark on the right,
  so nothing gets squashed and there's room for more later. The sign-in box sits in the middle of the screen, and text boxes don't make iPhone/iPad
  Safari zoom in when you tap them. **Sign out** asks first (and says if open terminals will close).

It needs no PHP. It's a small Python 3 service (standard library only, nothing to `pip install`)
that lighttpd passes `/pi-manager` to, so it sits next to anything else your lighttpd already serves.

## Screenshots

From a test Pi (example names and addresses), in dark mode. There's a light mode too.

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

## Install (3 commands)

Copy `pi-manager.zip` to the Pi (for example with `scp pi-manager.zip pi@raspberrypi.local:`). Then, on the Pi:

```bash
unzip pi-manager.zip
cd pi-manager
sudo bash setup.sh
```

Every question shows its default in `[brackets]`. Press Enter to accept it.

| Question | Default | Notes |
|---|---|---|
| Run as which user | you (the user who ran `sudo`) | Pi-Manager can do exactly what this user can do. It never runs as root. |
| What to show | **1** = the whole filesystem, opening in your home folder | **2** = only one folder (default: your home folder). |
| Turn on admin unlock | Yes | See *Admin unlock* below. |
| Where it lives | **1** = `https://<pi-ip>/pi-manager/` on your existing HTTPS | Offered only if setup finds HTTPS already set up in lighttpd. **2** = its own port. |
| Port (option 2 only) | `8443` (or the port it has now) | Any free port from 1024 up. A port that something else already uses (another site, a program, a port lighttpd's config names) is refused, and so are ports browsers won't open. If 8443 is taken, the next free one is suggested. Always HTTPS. |
| Allowed networks | your detected LAN, e.g. `192.168.1.0/24` | Everyone else gets 403. `127.0.0.1` is always allowed. |
| Certificate (option 2 only) | **2** = this Pi's own certificate authority | **1** = self-signed (the browser warns on each device). See *HTTPS certificate* below. An existing install keeps what it has. |
| Offer your CA's certificate (option 1 only) | Yes | Only asked when your HTTPS certificate is signed by your own certificate authority. See *HTTPS certificate* below. |
| Largest single file | 0 = no limit | An upload is only refused if the disk would end up with less than 256 MB free. |
| Password | (typed on the Pi) | 10+ characters, typed twice, not shown. |
| Admin password | (typed on the Pi) | Can be the same as the login password, or a different one. |
| Install 7-Zip | Yes | Only asked if it isn't installed. Needed only for .7z files. |
| Download Ventoy 1.1.19 | Yes | Only asked with admin unlock on, on a 64-bit Pi OS, if it isn't there yet. About 20 MB, checked against its official SHA-256. You can also add it later from the Ventoy page. |

When it finishes, it prints the address, for example `https://192.168.1.50/pi-manager/`.
If you type `http://…/pi-manager`, lighttpd always redirects you to `https://`.

Upgrading from an older version (PHP, v2.0 or a v2.1 that lived in `/opt` and `/etc`)? Just run the
new `setup.sh`. It moves your settings and passwords into `/var/www/html/pi-manager/`, removes the
old copies, and tidies up what older versions left elsewhere (see "Leftovers from older versions").
A copy of anything it replaces goes to `/var/backups/pi-manager/` (the 5 newest are kept).

**Updating from 2.x to 2.21.1:** run the new `setup.sh` and answer Yes to keeping your settings, or run
`sudo bash setup.sh --keep-settings` to skip all the questions. That is enough. The only new question is
whether to download Ventoy (and, coming from before 2.10.0, whether to install 7-Zip).
From 2.21.0 on, newer versions can also be installed from the dashboard: see "Updating from the Versions card".

### The move to the pi-manager names (2.21.0)

Up to 2.20 everything was called "filemanager". 2.21.0 moves it all to "pi-manager", by itself, the first
time its setup runs (or when the Versions card updates to it). Your settings, both passwords, the certificate
and your sign-ins are kept:

| Before | Now |
|---|---|
| `https://<pi>:<port>/filemanager/` | `https://<pi>:<port>/pi-manager/` (the old address forwards here, so bookmarks keep working) |
| `/var/www/html/filemanager/` | `/var/www/html/pi-manager/` |
| `pi-filemanager.service`, `pi-filemanager-admin.service` | `pi-manager.service`, `pi-manager-admin.service` |
| `/etc/lighttpd/conf-available/50-pi-filemanager.conf` + a symlink in `conf-enabled` | `/etc/lighttpd/conf-enabled/50-pi-manager.conf`, a plain file (no symlink, nothing in `conf-available`) |
| `.../49-pi-filemanager-protect.conf` | `/etc/lighttpd/conf-enabled/49-pi-manager-protect.conf`, also a plain file |
| `sudo pi-filemanager-passwd`, `sudo pi-filemanager-uninstall` | `sudo pi-manager-passwd`, `sudo pi-manager-uninstall` |
| `/var/lib/pi-filemanager/`, `/var/backups/pi-filemanager/`, `/usr/local/lib/pi-filemanager/` | the same with `pi-manager` |

* Don't rename these by hand. The services, the lighttpd conf and the settings point at each other, so a
  partial rename stops Pi-Manager (or lighttpd) from starting. If that already happened, just run the new
  setup: when lighttpd's config only fails because of Pi-Manager's own old conf (pointing at a folder or
  certificate that moved), setup sets it aside and writes a fresh one. The folder can be under either name.
* The old confs and links are removed, with copies in `/var/backups/pi-manager/<date>/lighttpd/`. If anything
  fails, setup puts the old ones back.
* Every run of setup also sets the owners and permissions in `/var/www/html/pi-manager/` again (see the table
  under "What setup changes on the Pi"), so a `chown` or `chmod` by hand can't leave the code or the password hashes
  open to another user.

### Updating from the Versions card

New versions are published on the main branch of [amec0e/pi-manager](https://github.com/amec0e/pi-manager)
(no GitHub releases needed). Its `VERSION` file says which version is there, and every new version bumps it.
When it holds a newer version than yours, the Pi-Manager line on **Dashboard → Versions** says **(X available)**
with an **Update** button. Updating needs the admin password (for that one change).

1. It asks once: the site restarts during the update, so the page stops answering for a minute or so, and
   open terminal tabs close (anything in tmux keeps running).
2. The Pi asks GitHub's API for main's list of files with their git checksums (one question; since 2.22.5 it
   no longer asks for the commit first, so an update uses one of the API's 60 questions an hour instead of two),
   and downloads main as a zip from codeload. It's unpacked into `/var/cache/pi-manager-update/` (root only),
   refusing anything outside its folder, links and special files, and every file is checked against that list:
   each file's git checksum must match, with no file more or less. If main moved on in between (a version was
   published that moment), nothing matches and it asks you to check again; if main moved on since your check,
   it stops and asks you to check again too.
3. It runs the new `setup.sh --keep-settings`, on its own (a separate systemd unit), so it carries on while
   Pi-Manager restarts. Nothing is asked, and every setting is kept.
4. The page waits for the new version to answer, then says **Pi-Manager X is installed** (your settings were
   kept). Press **OK** to sign out: the page reloads to the new version's sign-in page, and you sign in again.
   **A new version signs everyone out** (since 2.22.2), so every device signs in again on a freshly loaded page
   instead of running the old page's code against the new service. Each version's `app.js` and `app.css` are loaded from their own
   address (`app.js?v=2.22.3`), and a phone that shows a page it kept in memory checks the version when you come
   back to it, so nobody is left on the old version's page. Other devices that still
   have Pi-Manager open reload to the sign-in page by themselves the next time they talk to the Pi. Running setup
   again on the same version keeps you signed in.

If setup stops, the version you had keeps running with its settings, the Versions card says the update failed
(with setup's exit code), and setup's output is in `/var/cache/pi-manager-update/update.log`.

### HTTPS certificate

Pi-Manager is only ever offered over HTTPS. Setup never switches your other sites to HTTPS, and never
changes your own certificates.

**Own port (option 2).** Pi-Manager gets its own certificate, one of two kinds:

* **This Pi's own certificate authority (CA)**, the default on a new install. Setup makes a small CA just for
  this Pi and uses it to sign Pi-Manager's certificate. Install the CA's certificate once on each phone or PC
  and the browser stops warning that the connection isn't private.
  * The sign-in page has a link, *Install this Pi's certificate*, to a page (`/pi-manager/certificate`) with the
    download and the steps for iPhone and iPad, Android, Windows, Mac and Linux.
  * That page shows the certificate's SHA-256 fingerprint. Setup prints the same fingerprint on the Pi when it
    finishes, so you can check you got the right one before you install it.
  * The CA's key is `conf/tls-ca.key`, readable by root only. It is never served: only the certificate is.
  * The CA can only vouch for this Pi's own names (its host name, `<name>.local`, `localhost`), `127.0.0.0/8`,
    the networks allowed to connect and the Pi's own addresses (X.509 name constraints). Even someone who
    got its key couldn't use it to pass off any other site.
  * Pi-Manager's certificate is valid for 825 days, the most Apple devices accept. Every setup run, an in-app
    update included, makes a new one when it has less than 60 days left or the Pi got a new address. Devices
    that installed the CA keep trusting it.
* **Self-signed** (1). The browser warns on each device until you accept it. It's a server certificate
  (not a CA one, which Firefox refuses), valid for 825 days, and setup makes a new one when it has less than
  60 days left. Installs from before 2.24.0 keep the one they have; choosing self-signed again with
  `sudo bash setup.sh --https` replaces it, which fixes Firefox refusing it.

**On your existing HTTPS (option 1).** Pi-Manager uses your certificate as it is. If that certificate is signed
by your own certificate authority (setup looks in `ssl.ca-file` and next to the certificate in lighttpd's config),
setup offers to put that CA's certificate on the same download page. Only the certificate is copied, to
`conf/tls-ca.crt`; your files are only read. A certificate from a public CA (Let's Encrypt and so on) needs nothing.

### Changing the port or the certificate later (`--https`)

```bash
sudo bash setup.sh --https
```

This asks only where Pi-Manager lives, its port and its certificate. Your other settings and both passwords
are kept. If you keep this Pi's CA, devices that installed it keep working; say No to make a new one (to
install again on each device), for example after the Pi moved to another network.

### Updating with no questions (`--keep-settings`)

`sudo bash setup.sh --help` lists every option. `--keep-settings` (or `-k`) upgrades without asking anything:

* It keeps your settings and both passwords. If there's nothing to keep (no 2.x install, or a password file is
  missing), it stops before changing anything and tells you to run setup without it.
* Questions about installing things get their usual default (Yes): packages it needs, the optional disk tools,
  7-Zip and Ventoy, each only if missing.
* It keeps the port and the kind of certificate. It doesn't make a new certificate authority unless the old
  one's files are gone.
* It never removes anything or changes sudo: the old `pifiles` account and PHP in lighttpd are left as they
  are, and sudo isn't touched. Run setup without the flag when you want those questions.

**Updating from Pi-Manager's own Terminal tab.** Upload the new zip to your home folder, then in the
Terminal:

```bash
tmux new -s update
cd ~ && rm -rf pi-manager && unzip -q pi-manager.zip && sudo bash pi-manager/setup.sh --keep-settings
```

The tab closes when setup restarts Pi-Manager, but tmux and setup carry on, so you don't need to detach
or add a `sleep` first (detaching with Ctrl+B then D is fine too). If sudo asks for your password, type it
before you leave. Reload the page after a few seconds, open the Terminal again and run `tmux attach -t update`
to see how it finished.

## Passwords

* Both passwords are typed on the Pi only. Each goes to Python on stdin, never as a command-line
  argument, so it doesn't show up in `ps` or your shell history.
* Only salted **PBKDF2-SHA256** hashes (600,000 rounds) are stored:
  * `/var/www/html/pi-manager/conf/auth.json` holds the login hash. It's readable by the service.
  * `/var/www/html/pi-manager/conf/admin.json` holds the admin hash. It's readable by root only, so the file
    manager itself can't read it or get around it.
* To change them:
  * `sudo pi-manager-passwd` changes the login password and signs out every device.
  * `sudo pi-manager-passwd --admin` changes the admin password.
* With no keyboard attached (for example when run from a script), setup generates a password and prints it once.

## Admin unlock

Root access through a web page is as powerful as SSH with `sudo`, so it's built to be hard to misuse:

* **A separate root helper** (`pi-manager-admin.service`) does the root work. It has no network
  access at all and listens only on a private socket that just Pi-Manager's user can open.
  It does nothing until it's given the admin password.
* **Typed again for root.** Your login gets you in as your user. Root needs the admin password typed
  again (it can be the same as your login password; a different one is a little safer, since a
  stolen login then isn't enough for root). The helper checks it itself and hands out an unlock
  that lasts **10 minutes** when you press **Unlock admin**. A red bar shows the
  countdown and has a **Lock now** button. Signing out also locks it.
* **One change at a time otherwise** (since 2.20.2). If you haven't pressed **Unlock admin** and something
  needs root (a firewall rule, a partition change, an install, SD Imager, restarting a service, saving
  another user's permissions, …), a pop-up asks for the admin password for just that change. There's no
  red bar: as soon as the change has been sent and its last dialog is closed, admin mode locks again by
  itself (cancelling also locks it). Since 2.22.5, a change that starts a long job (writing an image, setting up
  Ventoy or downloading it, an SD Imager job, a Partition Manager Apply, an install or update from the Versions card)
  ends the unlock on the Pi itself the moment the job has started, without waiting for the page. The jobs carry on
  and keep showing their progress. The next change asks again. As a backstop the root helper ends such an unlock
  after 5 minutes even if the page is closed.
* **A wrong password is shown in the password box** ("Wrong admin password. Try again."), which stays
  open so you can type it again.
* **Brute force**: 3 wrong admin passwords lock admin unlock for 60 s, doubling with each further
  miss. 10 misses in 10 minutes lock it for everyone for 5 minutes.
* **Guard rails, even as root**:
  * `/proc`, `/sys` and `/dev` are never opened.
  * `/boot` and `/run` can't be changed.
  * Top-level folders (`/etc`, `/usr`, …) and your home folder can't be deleted, moved or renamed.
  * Two-level system folders like `/usr/lib` can't be deleted in one go.
  * Setuid is never set.
* **New files and folders made in admin mode belong to the folder's owner.** One created in your
  home folder is yours, not root's.
* Every admin unlock and every change made as root is logged (`sudo journalctl -u pi-manager-admin`).
* When something fails with "permission denied", the error offers an **Unlock admin** button.

You can turn admin unlock off by re-running setup and answering No.

## Dashboard notes

* The dashboard refreshes every 2 seconds while it's open, and pauses while the tab is hidden.
  This polling doesn't keep you signed in: the 30-minute idle sign-out still applies.
* Voltage and throttling come from `vcgencmd` (part of Raspberry Pi OS). Your user must be in the
  `video` group, which the default Pi user already is. On a Pi 5 it also shows the 5 V input.
* The power checks show under-voltage, throttling, capped clock and the soft temperature limit,
  both *now* and *since boot*. A diamond means "happened since boot", and a square means "happening now".
* Temperature: Normal below 60 °C, Warm from 60, Hot from 75, and Throttling from 80 (where the Pi slows itself down).

## Versions and updates (Dashboard → Versions)

The **Versions** card lists Pi-Manager itself and everything it uses: Ventoy, SD Imager and every package below,
with its version (lighttpd, 7-Zip and Python as they report it, the rest as apt's version without its packaging
suffix). Each says **(Up to date)** in green, or **(X available)** with an **Update** button. The labels come from
the same check as below (apt's package lists on the Pi, Ventoy's GitHub releases and Pi-Manager's VERSION file, looked up at
most once an hour when the page opens); a line that couldn't be checked has no label. **Check for updates** and
**Check again** always ask afresh (since 2.22.1): for Pi-Manager they read `VERSION` through GitHub's API, which
shows a push straight away, where the plain file can lag up to 5 minutes behind.

* **Pi-Manager itself** (since 2.20.8) is checked against the `VERSION` file on the main branch of
  [amec0e/pi-manager](https://github.com/amec0e/pi-manager) (since 2.21.1; before, its releases). When it's newer, its line says
  **(X available)** with an **Update** button (since 2.21.0; see "Updating from the Versions card"), and the full
  list adds **Changes** (see below). The check only reads that one public file.
* **SD Imager** (since 2.22.5) is checked against the `VERSION` file on the main branch of its own repository,
  [amec0e/SDImager](https://github.com/amec0e/SDImager). Since 2.23.0 it no longer comes in Pi-Manager's zip: it's
  only installed from there, so the first install needs the Pi to be online. When it isn't installed, or GitHub
  has a newer one, its line says **(X available)** / **X is out** with **Update** (or **Install**) and **Changes**.
  Installing or updating needs the admin password: the Pi asks GitHub for main's list of files (with their git checksums),
  downloads main as a zip, checks its `linux/sdimager` script and its top-level `VERSION` file against that list, and
  installs it only if the VERSION file, the script's own `VERSION=` line and the version you chose all agree. (Since
  2.22.6 the script is taken from the repository's `linux/` folder; there's no copy at the top any more.) If GitHub can't be
  reached, or the repository or its VERSION file isn't there, the line says so and nothing is installed. A copy you
  already have keeps working: an update only ever installs a newer version.
* **Changes** (since 2.22.5) shows what's new in the page: the `CHANGELOG.md` on the repository's main branch
  (Pi-Manager's, or SD Imager's), the versions newer than yours or, if you're up to date, the newest few. It's read
  as a plain file through the Pi, so it doesn't count against GitHub's limit of 60 API questions an hour (before,
  it opened the list of commits on GitHub). If a repository has no CHANGELOG.md yet, or one that lists no versions, it
  says so. If a newer version is out but the changelog doesn't list it yet, it says that too (since 2.22.7).
* **When a check fails**: a missing or unreadable `VERSION` file, GitHub not answering, or GitHub's limit of 60 API
  questions an hour never offers an update. The line says what went wrong (in the full list, or **Info**) and
  Pi-Manager carries on as it is. **Check again** asks the API first and, if it refuses, reads the plain file instead.
  An update that has started also stops, with nothing changed, if anything it downloads doesn't match GitHub's checksums.

* **Info** shows what each item is for, with apt's full version numbers, from the last check (nothing is looked up
  again). Press **Hide info** to go back.
* **Check for updates** checks again and shows the same list with the latest versions. It goes back to the
  short view after 15 seconds (not while an update is running or a dialog is open):

| Item | Where "latest" comes from | Update button |
|---|---|---|
| lighttpd, its TLS module, Python, OpenSSL, 7-Zip, curl, parted, fdisk, util-linux, e2fsprogs, dosfstools, exfatprogs, ntfs-3g, udisks2, ufw, miniupnpc, gdisk, zstd | **apt**, your OS's own signed package servers | only when apt has a newer version |
| SD Imager (`sdimager`) | the `VERSION` file on the main branch of [amec0e/SDImager](https://github.com/amec0e/SDImager) | when it isn't installed, or GitHub has a newer one: `linux/sdimager` is checked against GitHub's git checksums first |
| Ventoy | Ventoy's **official GitHub releases** (the same place setup downloads it from) | only when a newer release is out |
| Pi-Manager | the `VERSION` file on the main branch of [amec0e/pi-manager](https://github.com/amec0e/pi-manager); only that public file is read, nothing about your Pi is sent | when main has a newer version: downloads that commit, checks every file against GitHub's git checksums and runs setup with your settings kept |

* An **Update** button appears only on a line that has an update; everything else says **Up to date**. With
  more than one update there's also **Update all**. Updating needs admin unlock.
* Package updates run `apt-get install --only-upgrade` for just that package, keeping your settings files in
  `/etc`. Apt is the safer source: packages are signed, built for your OS, and get security fixes.
  Updating **lighttpd** restarts it, so the page blinks for a moment. Updating **Python** takes effect when the
  file manager restarts (`sudo systemctl restart pi-manager pi-manager-admin`).
* **Refresh package lists** runs `apt-get update` so the check sees the newest versions. The card says how long
  ago that last happened. If apt is busy with something else, the page says so; try again in a minute.
* **Ventoy updates** download the new `ventoy-<version>-linux.tar.gz` from GitHub (SourceForge if GitHub
  fails). It's only used if its SHA-256 matches **both** the checksum list Ventoy publishes on GitHub and the copy
  on SourceForge; if the two lists disagree, or one is missing, nothing is installed. Then it's unpacked into the
  root-only Ventoy folder, checked, and the older version is removed. Sticks you already made keep working:
  use **Ventoy → Update** (under Drives) to bring a stick up to date. Re-running setup keeps a newer
  Ventoy rather than downloading the older one it was shipped with.
* Zip and tar files need no package: Pi-Manager handles those itself. Only `.7z` needs 7-Zip.
* "Not installed (optional)" means Pi-Manager works without it (udisks2 only adds safe removal of drives).
* **Add-ons** (2.20.0): everything Pi-Manager can install for you is listed too, with **Not installed**
  when it isn't there: **ufw** (Network → Firewall), **miniupnpc** (the Router (UPnP) check),
  **SD Imager**, **gdisk** (GPT cards in SD Imager) and **zstd** (zstd-compressed SD Imager backups). Each has an
  **Install** button, and when more than one is missing **Install all** installs them in one go (admin unlock
  needed; apt for the packages, and SD Imager is downloaded from its GitHub repository, checked and installed to `/usr/local/sbin/sdimager`). Installing
  ufw doesn't turn the firewall on. Ventoy's button (**Set up…**) takes you to the Ventoy page, where it's downloaded
  and checked.

## Everyday commands

```bash
sudo pi-manager-passwd             # change the login password (signs everyone out)
sudo pi-manager-passwd --admin     # change the admin password
sudo systemctl status pi-manager pi-manager-admin
sudo journalctl -u pi-manager -u pi-manager-admin   # logs: sign-ins, admin actions
sudo pi-manager-uninstall          # remove everything (your files are never touched)
sudo bash setup.sh                     # run from a newer zip to upgrade (keeps your settings)
sudo bash setup.sh --keep-settings     # the same, with no questions
sudo bash setup.sh --https             # change only the port and the certificate
sudo bash setup.sh --help              # all setup options
```

## What setup changes on the Pi

Everything that belongs to Pi-Manager lives in **`/var/www/html/pi-manager/`**, so the scripts
that back up your sites pick it up (code, settings, both password hashes and the certificate):

| Path | What | Owner / mode |
|---|---|---|
| `/var/www/html/pi-manager/` | the service, its page, `setup.sh`, `uninstall.sh` | root, read-only to the service |
| `/var/www/html/pi-manager/conf/config.json` | settings | root:yourgroup 0640 |
| `/var/www/html/pi-manager/conf/auth.json` | login password hash | root:yourgroup 0640 |
| `/var/www/html/pi-manager/conf/admin.json` | admin password hash | root:root 0600 |
| `/var/www/html/pi-manager/conf/install.env` | your setup answers (used for upgrades) | root 0640 |
| `/var/www/html/pi-manager/tls/` | Pi-Manager's HTTPS certificate + key (own-port mode only) | root:www-data 0640 |
| `/var/www/html/pi-manager/conf/tls-ca.key`, `tls-ca.names` | this Pi's certificate authority: its key and the names it may vouch for (only if you chose it) | root:root 0600 |
| `/var/www/html/pi-manager/conf/tls-ca.crt` | the CA certificate offered for download (only the public certificate) | root:yourgroup 0644 |

Setup sets these owners and modes again on every run, an in-app update included.

**None of these files can be downloaded.** lighttpd sends every request for `/pi-manager/` to the
service, which only ever hands out the login page, its script and its stylesheet (and, when setup offers
one, the public CA certificate and its install page). On top of that,
`49-pi-manager-protect.conf` tells lighttpd to refuse `conf/`, `tls/`, `static/` and the `.py`,
`.sh`, `.json`, `.pem` and `.env` files outright, and the `conf/` folder isn't readable by the web
server either. Even with both confs switched off, nothing in `conf/` is served (tested).

A few things have to live outside it, because that's where Linux expects them:

| Path | What |
|---|---|
| `/etc/systemd/system/pi-manager.service` | Pi-Manager, as your user, on `127.0.0.1:8091`. A restart stops only the server (`KillMode=process`), so tmux sessions started in its terminals keep running |
| `/etc/systemd/system/pi-manager-admin.service` | the root helper (only if admin unlock is on) |
| `/etc/lighttpd/conf-enabled/50-pi-manager.conf` | the lighttpd conf: a plain file in conf-enabled (no symlink, nothing in conf-available) |
| `/etc/lighttpd/conf-enabled/49-pi-manager-protect.conf` | stops lighttpd serving the files above |
| `/var/cache/pi-manager-update/` | the last in-app update: its download, setup's output (`update.log`) and result |
| `/usr/local/sbin/pi-manager-passwd`, `pi-manager-uninstall` | the two helper commands |
| `/usr/local/lib/pi-manager/ventoy/` | Ventoy, only if you added it (root-only; removed by uninstall) |
| `/var/lib/pi-manager/` | sessions (token hashes only) and the upload/download history for ⋯ → Info. No need to back up. |
| `/var/backups/pi-manager/` | setup's own backups, root only, 5 newest kept |
| `/media/<you>/` | where Storage mounts drives (folders are removed again when unmounted) |
| `7zip` package | only if you said yes to installing 7-Zip (for .7z files) |
| `/etc/sudoers.d/zz-pi-manager-sudo-password` | only if you said yes to "make sudo ask for a password" |
| lighttpd `mod_proxy` | enabled (`10-proxy.conf`) only if nothing has loaded it already. Another site may already have. |

Your lighttpd confs are already covered by your backups. To rebuild on a new Pi from a backup of
`/var/www/html`, run `sudo bash /var/www/html/pi-manager/setup.sh` and keep your settings: it
recreates the services and helper commands.

### Leftovers from older versions

Setup removes these automatically (asking first where it matters). If you'd rather do it by hand:

| Left by | Path | Remove with |
|---|---|---|
| v2.0 / v2.1 | `/opt/pi-filemanager/` | `sudo rm -rf /opt/pi-filemanager` |
| PHP, v2.0, v2.1 | `/etc/pi-filemanager/` | `sudo rm -rf /etc/pi-filemanager` (after setup has moved it) |
| PHP | `/var/lib/pi-filemanager/sessions/` | `sudo rm -rf /var/lib/pi-filemanager/sessions` |
| PHP (group), v2.0 (user) | the `pifiles` user / group | `sudo userdel pifiles; sudo groupdel pifiles` |
| PHP | PHP turned on in lighttpd | `sudo lighty-disable-mod fastcgi-php fastcgi` (only if no site uses PHP) |
| PHP | packages `php-cgi`, `php-cli` | `sudo apt remove php-cgi php-cli` (only if no site uses PHP) |

**Your other sites aren't affected.** The conf only matches URLs under `/pi-manager` (and, in
own-port mode, adds a new port). Before restarting, setup runs `lighttpd -tt`. Afterwards it checks
that the login page, your main site and the http→https redirect all answer. If any step fails, it
puts back the previous lighttpd config, service and passwords, then restarts lighttpd. Your other
pages blink for about a second during the restart.

## File info (⋯ → Info)

Shows a file's kind, size, **modified** and **created** dates, owner and permissions, and for files also:

* **Uploaded**: when it was last uploaded through Pi-Manager.
* **Downloads** and **Last downloaded**: how many times it has been downloaded through Pi-Manager, and when.
  A download counts once it has finished. Resuming a download, or a browser peeking at the first bytes, doesn't count.

The upload and download history only exists from the day you install 2.12.0, and only for files that go
through Pi-Manager. Files copied by scp, Samba or a USB stick have none. The history follows a file
when you rename or move it (even with `mv` on the Pi), and is forgotten when you delete it. A new file that
happens to reuse the same name starts at zero. It's kept in `/var/lib/pi-manager/file-history.json`
(the 20,000 most recently active files).
"Created" needs a file system that records it (ext4 on the SD card does; some USB sticks don't).
For a folder, Info shows how many items are directly inside it.

## Sorting files

Press **Sort** above the list (next to Options) and pick **Name (A–Z)**, **Name (Z–A)**, **Newest first**, **Oldest
first**, **Largest first**, **Smallest first** or **Type** (by extension). The button shows the current order, such as
**Sort: Newest**. **Folders first** (on by default) keeps folders above files in every order; turn it off to mix them
in. Names sort the way people expect: case doesn't matter, and `file9` comes before `file10`. The choice is
remembered in that browser.

## Hidden files

* Files and folders whose names start with a dot (`.bashrc`, `.config`, …) are hidden by default.
  The footer says how many are hidden in that folder.
* **Options** → **Show hidden files** to see them. The choice is remembered in that browser.
* Hidden files are always included when you compress or back up a folder.

## Activity log (Activity in the menu, new in 2.22.0)

**Activity** has its own place in the menu, just under Dashboard (since 2.22.2; in 2.22.0 and 2.22.1 it was a tab on
the dashboard, and the old `#dash/activity` address still opens it).

The Pi keeps a log of everything changed from Pi-Manager, by anyone signed in, so you can see what was changed,
when, and from which device.

* **What's logged**: files and folders made, saved, uploaded, renamed, moved, copied, deleted, compressed or
  extracted; permissions and owner changes; processes signalled; services started, stopped or restarted; drives
  mounted, unmounted, ejected, partitioned, formatted or written (Ventoy, SD Imager); firewall and
  router changes; installs and updates (Pi-Manager's own too); terminals opened; every sign-in and sign-out, every
  **wrong password** (sign-in or admin) and every admin unlock. Changes made in admin mode carry an **admin** tag,
  and wrong passwords a red **failed** tag. Things that only look (listing folders, reading files, the dashboard)
  aren't logged.
* **Each entry** is one short row: the date and time, what was done (with the path or drive), and the device's
  name (or address). Tap it to open the details, each on its own line: **Host name** (from a reverse lookup on your
  network, usually your router's DNS; since 2.22.3), **IP address**, **Device type**, **Browser** (for example
  *Safari*), **Admin mode** and **Result**. The row shows **This device** when the change was made in the sign-in
  you're using now. **Device type** (since 2.24.1) is *iPhone*, *iPad*, *Android phone*, *Android tablet*,
  *Windows PC*, *Mac*, *Chromebook*, *Linux PC* or *Unknown*. It comes from the browser's user agent, the
  platform and mobile hints Chrome, Edge and other Chromium browsers send by themselves, and whether the page has a
  touch screen (Safari on an iPad says it's a Mac). A browser can claim to be anything, so it's a label, never a
  check. Where those don't settle it, it says so (*Android device* for Android's "desktop site" mode). Entries from
  before 2.24.1 only show what their browser text says, so a Mac there is *Mac or iPad*. **Admin mode** also says
  how it was on (since 2.24.1): *the admin password was accepted for this one change* (an unlock pop-up) or
  *unlocked for 10 minutes*; only that the password was accepted is kept, never the password. Entries from before
  2.24.1 only say *Yes* or *No*, and a change made with a one-change unlock showed *No* there. An update of
  Pi-Manager or SD Imager also has **Changelog for x.y.z**, which shows what that version changed (from the same
  changelog as **Changes** on the Versions card). Sign-ins show as **Successful sign-in** (since 2.22.4). The log never holds passwords or session tokens: a device is told apart by
  a short tag made from a hash.
* **Pages**: **Show 25 / 50 / 100 per page** (25 is the default, and your choice is remembered in that browser), with
  **Newer** / **Older** and first / last page buttons. The top shows how many entries there are and how much room
  the log takes on the Pi.
* **Where it's kept**: `/var/lib/pi-manager/activity.jsonl` (readable only by the service's user), so it stays
  after restarts, updates and reloads. About the newest 5000 entries are kept: when the file passes 1 MB the oldest go.
* **Clear log** asks first and then needs admin mode. It empties the log for everyone, and the log starts again
  with a line saying who cleared it. Uninstalling removes it with the rest of `/var/lib/pi-manager`.

## Notifications (the button in the top bar)

Every message Pi-Manager has for you goes here: since 2.22.0 nothing pops up in the bottom-right corner any more.
That's things like *Created folder "photos"*, *Deleted 3 items*, *Admin mode locked* or an error saying why something
didn't work. A message with a next step keeps its button (for example **Unlock admin**). Messages inside a dialog,
on the sign-in box and in the editor still show where they are. The button was called **Activity** before 2.22.0.

* A new message makes the button pulse once and shows the dot (red if it's a problem). Screen readers read it out.
* Each message shows a tick or a warning sign, the text and the time, with **Dismiss**. **Clear all** removes every
  message and finished job. Messages stay until you dismiss them or reload the page (the 100 newest are kept).



Uploads, compress, extract, copy, move, Ventoy, SD Imager, firewall, router and service changes,
and installs and updates also show their progress here, next to the light/dark switch. (Before 2.18.0 they were rows above the file list. Before 2.20.3 firewall changes had a box at
the top of the Network page, and installs a line in the Versions card.)

* It only opens when you press the button: starting or finishing something never pops it up (since 2.18.1), the
  button's count and dot change instead. Close it with ×, Esc, or by clicking anywhere else (on a phone it drops down
  from the top, full width, just under the button (since 2.19.1); tap outside it or ×). Jobs carry on either way.
* The button shows how many things are **running**. A small green dot means something finished while the panel was
  closed (red if one of them failed or was cancelled); it goes away when you open the panel.
* Each item shows what it is (Upload, Compress, Extract, Copy, Move, Ventoy, SD Imager), when it started, where
  it's going, a progress bar and a status line, with **Cancel** while it runs. Stopping an image write asks first.
  Ventoy can't be stopped part-way, so it has no Cancel.
* **Firewall, router and service changes** (Network) keep the look they had on the Network page: the change's
  title, a status chip (Running, Done, or the error) and the commands it ran with their output. **Installs and
  updates** (Dashboard → Versions, and Install on the SD Imager page) show what's being installed, a chip with the
  result, and **Show apt's output**. Neither can be stopped part-way, so they have no Cancel; a moving bar shows
  while they run.
* A finished item stays, with its result (and the list of anything left out), until you press its **Dismiss**,
  so you can leave the ones you want to come back to. **Clear all** dismisses every finished item at once;
  running ones stay.
* Jobs that run on the Pi (everything except uploads) come back after a reload, on any device, also when started
  in admin mode: running ones with their progress, and finished ones for **a day** (it was an hour before 2.18.0)
  unless dismissed. Dismissing one, or Clear all, removes it on every device. The Pi forgets jobs when it
  restarts Pi-Manager.
* Uploads run in your browser, so they're only listed on that page and don't come back after a reload
  (choose the same file again in the same folder and it carries on where it stopped).
* The Ventoy page still shows its own progress box too, with Ventoy's output and the next steps.

## Uploads

* Files go up in 8 MB pieces, and each file gets an item in **Notifications** with a progress bar, speed and time left.
  You can cancel any file, or drag files from your computer onto the list. While files go up you can use the other
  tabs (since 2.18.2; before, the page kept you in Files); only closing or reloading the page stops an upload.
* If the Wi-Fi drops, each piece is retried up to 6 times, waiting a little longer each time. So are the
  "start" and "finish" steps of each file (Safari sometimes drops one of those on a busy connection), and a
  "finish" whose answer got lost is recognised, so the file isn't reported as failed.
* **Options** → **Replace existing files** lets an upload replace a file with the same name. The Options button
  shows a number while it's on. It switches itself off again when the page reloads, to be safe.
  If an upload still fails, choose the same file again in the same folder within a day, and it
  carries on from where it stopped.
* **Options** → **Keep permissions when replacing** (on unless you turn it off, remembered in that browser): a
  file that replaces another, by an upload or a move, keeps the replaced file's owner, group and permissions.
  Turn it off and an upload that replaces a file gets the normal permissions of a new upload instead, and a
  moved file keeps its own. Keeping another user's owner (root, www-data, …) needs **Unlock admin**.
* Before an upload starts, and before each piece, the Pi checks free disk space. It always keeps 256 MB free.
* While a file is arriving, it's stored next to its destination as a hidden `.NAME.pfm-part-…` file
  (mode 0600, not shown in the list). When it's complete, it's moved into place.

* **Architecture** in the System card says what the Pi runs: `64-bit (arm64)` for the 64-bit Raspberry Pi OS,
  `32-bit (armhf)` for the 32-bit one, and for example `32-bit (armhf), on a 64-bit kernel (aarch64)` when a
  32-bit system runs on a 64-bit kernel (which some Pi OS versions do by default on a Pi 4).

## Move and Copy (⋯ → Move… / Copy…, or tick several and press Move or Copy)

Choose a folder in the window (Home, `/` and any mounted USB drive are one tap away; **+ New folder here**
makes one), then **Move here**.

* On the same drive it's instant, and owners, permissions and dates stay as they were.
* To another drive (a USB stick, an external disk) each item is copied with progress in **Notifications**, and the original is
  deleted only once its copy is complete. Cancel, a full disk or an error leaves the original where it was and
  no half-copied item behind. Permissions and dates are kept (owners too in admin mode, where the drive can hold them).
  Links are copied as links. If something inside a folder can't be copied (no permission, a device or pipe,
  another drive mounted inside), what could be copied is, and the original folder is kept as well. It says which.
* Something with the same name already there stops that item, unless you tick **Replace files that have the same
  name**. A file can replace a file; folders are never replaced or merged.
* **Copy** uses the same window and works the same way, except the originals always stay. Copies keep their
  permissions and dates (and owners in admin mode); links are copied as links. Choose the **same folder** to make a
  duplicate, named `notes (copy).txt`, then `notes (copy 2).txt`. Copies always run in **Notifications** with a progress bar you can cancel;
  a cancelled or failed copy leaves nothing half-made behind.
* **Rename…** still accepts a path, as before.

## Processes (task manager)

* Open the **Processes** tab. It refreshes every 3 seconds **only while that tab is open and the
  browser is in front**; on the Dashboard or Files tab, or with the phone locked, it asks the Pi for
  nothing. **Pause** freezes it. Several open browsers share one reading per second on the Pi.
* Scripts are named by what they run: `python3 filemanager-server`, `python3 backup`, `bash start`,
  `node server`, `java minecraft-server` (from `-jar`), `python3 http.server` (from `-m`), instead of a row of plain `python3`s.
* The **Sort** button (it says what it's sorted by, e.g. *Sort: CPU + RAM*) opens a menu like More and Filter:
  **Name (A–Z)** (the default, so rows stay put while the numbers update), **CPU**, **RAM**, **CPU + RAM**
  (heaviest overall first), **User** or **PID**, plus a **Reverse order** tick box. Clicking a column header
  sorts by it too, and clicking it again reverses the order. Your choice is remembered in that browser.
* Columns: name and command line, PID, user, CPU (100% = one whole core, so a 4-core Pi can show up to
  400% in total), memory (with a bar against total RAM), state and when it started. 
* **Only mine** shows just your user's processes. Kernel threads are hidden unless you tick **Show kernel threads**.
* The ⋯ menu has **Show details**, **End process** (SIGTERM, asks it to close normally) and **Force kill**
  (SIGKILL). Both ask first. Your own processes can be ended straight away; another user's (root, www-data,
  mosquitto, …) need **Unlock admin**.
* Some are always refused, because killing them would cut you off: PID 1 (systemd), kernel threads,
  lighttpd, and Pi-Manager itself. The message gives the `systemctl restart` command to use instead.
* Polling the process list doesn't keep you signed in, just like the dashboard.

## Network (what can reach the Pi from outside)

The **Network** pages show what the Pi offers and warns only about things that make it **public**. Being reachable
from your own network is what a Pi at home is for, so that's shown as fine. It updates every 5 seconds while open.
**Network** is one item in the side menu with four tabs at the top of its page: **Firewall** (the one it opens on,
since 2.20.4), **Connections**, **Open Ports** and **Rules**. The status (*Locked down*, *Nothing public*, or what to
look at) and the Router (UPnP) check are on the **Firewall** tab.

What's on them:

* **What to look at** (at the top of the Firewall tab since 2.20.4), only real public exposure: a public internet address on the Pi (no router NAT in front of
  it), connections coming in from the internet right now (fine if you forward that port on purpose), firewall rules
  that let anyone in, and a public IPv6 address. With none of those it says **Locked down** (firewall on, only your
  own networks let in) or **Nothing public**.
* **Router (UPnP)** (on the Firewall tab): programs can ask your router to open a port to the Pi from the internet without you knowing.
  **Check my router** lists those ports and can close the ones that point at the Pi (needs `upnpc` from miniupnpc;
  the page offers to install it). Since 2.22.8 the check runs by itself when you open Network with the Firewall tab
  showing (once per visit, and not again if it ran in the last 2 minutes); **Check again** asks the router afresh. Each port is one box: the internet port and protocol, then one line each for
  * **Destination**: the device it goes to, by its name from your router when it has one (for example
    `game-console.localdomain`), or *This Pi*;
  * **IP** and **Port** of that device;
  * **MAC**: the device's hardware address, from the Pi's own neighbour (ARP) table, so you can match it in your
    router's device list even when the IP changes. If the Pi hasn't talked to it lately it sends it one empty packet
    to look it up; a device the Pi can't see (another network, or switched off) shows *not known*;
  * **Router IP** (your internet address) and **Router port**, the side the internet connects to;
  * **Allowed from**: anywhere on the internet, or only the one address the program asked for;
  * then the program that asked for it and how long it stays open.
* **Open ports** (the Open Ports tab): every port the Pi listens on, the program and service behind it, and who can reach it:
  *Only this Pi*, *Your network*, *Your network (firewall)*, or *The internet*. The search box above the list
  (2.20.0) filters it as you type: a port (`8443`), a program (`lighttpd`), a service name (`ssh`) or a user; several
  words must all match, and Esc clears it.
* **Connections**: who is connected right now, incoming or outgoing, on your network or the internet. The device
  you're using is marked "(you)".
* **Interfaces**: addresses (marked network / public / link-local), Wi-Fi network and signal, router, and traffic.

The Pi can't test itself from the internet, so it looks for the usual ways a Pi ends up public instead. Port
forwards you set up by hand on your router can't be seen from the Pi.

**Firewall tab**

The page says it in one line (since 2.20.4): the basic setup keeps the Pi local only, blocking incoming (apart from
your own networks) and allowing outgoing, like any good firewall. *Your own networks* means every private network:
10.x, 172.16-31.x, 192.168.x, 100.64.x for Tailscale-style VPNs, and private IPv6, so your devices, other VLANs and
VPNs keep reaching the Pi as now. Ports in use from the internet when you turn it on are kept open; ports you forward
on your router on purpose but that aren't in use at that moment need their own rule (for example `sudo ufw allow 443/tcp`).

**Easy allow / deny.** Once ufw is installed, the Firewall tab has controls you can change any time. Its choices open
the same pop-up menus as the rest of the app (no browser drop-downs).

**Save (2.19.0).** Changes to *Who can reach what's running* and *Defaults* aren't run straight away. Change as many as
you like (each changed one gets a yellow outline), then press **Save** in the bar under them: one window shows every
`ufw` command, and nothing runs until you press **Run it** (admin unlock needed). **Discard changes** puts them back.
If you leave with changes not saved (another page, another Network tab, Sign out, reload or closing the page), it
asks first: **Save**, **Don't save** or **Stay here**. It only asks when something was actually changed. The 5-second
refresh keeps your changes on top of what the Pi reports. Adding or removing a single rule is a button of its own
and still asks right away.

The same goes for **Permissions and owner**: Cancel, Esc or tapping outside the window after changing something asks
whether to save, throw the changes away, or keep editing. The other choices in the app (sorting, filters, Options
such as Show hidden files, light/dark) only change what you see, not the Pi, so they still apply at once.

The Firewall tab has, in this order: **Defaults** at the top (since 2.20.0), then **Who can reach what's running**,
then the Save bar. The rule list and **Add a rule** are on the **Rules** tab next to it. Switching tabs with
changes not saved asks first, like leaving the page.

- **Who can reach what's running:** one button per open port. It opens a card (like Compress, since 2.20.4) with
  each choice and what it means: *Main setting* (whatever the firewall does for everything else), *Only this Pi*,
  *Private networks* (it lists the networks), *Anyone*, or *Only certain addresses* (for example just your PC, or
  `192.168.0.0/24`). Addresses go in a box under the choices, one per line, so a long list is always shown in full.
  The card says when your list is the same as *Private networks*, or part of it. On the page, a port with a list
  shows *Only N addresses or networks* with the whole list under the button. Switching removes the port's old rules
  first, so you can flip back and forth.
- **Defaults:** what happens to incoming and outgoing traffic no rule covers (allow, block, refuse). The page won't
  let you block incoming if that would cut off the device you're using.
- **Defaults** show what ufw will use even while the firewall is off (read from `/etc/default/ufw`).
- **Rules** (the Rules tab): every rule, each with **Remove**, and **Add a rule**. Since 2.20.7 nothing on this tab
  changes the firewall until you press **Save**: moving, removing and adding only change the list on the page, marked
  NEW, MOVED or REMOVE (with **Undo**), and a bar shows how many changes are waiting, with **Save** and **Discard
  changes**. Save shows every command in one window (removes first, then moves, then the new rules, each put exactly
  where it is in the list) and runs nothing until you press **Run it**. Leaving Network with changes waiting asks first.
  ufw uses the first rule that matches, so order matters: **press and hold a rule, then drag it** up or down to move
  it (mouse or finger; a quick tap or a scroll doesn't start a drag). New blocks go to the top of the list and new
  allows to the bottom, and you can drag them before saving. **Block … from reaching the Pi** on the Connections tab
  also puts the rule in this list for you to save.
  - **Service** (2.19.0): pick something running on the Pi (from Open Ports, for example `lighttpd — 8443/tcp`) or a
    common one (SSH, DNS, HTTP, HTTPS, NTP, Samba, MQTT, VNC, WireGuard). It fills in the port, protocol and note;
    **Custom** lets you type them.
  - **Direction**: incoming to the Pi, outgoing from the Pi, or **Both**, which adds the incoming and the outgoing
    rule together (Limit is incoming only).
  - allow / block / refuse / limit, TCP / UDP / both, a port or range, who (anyone, private networks, or an
    address / network) and a note. The command is shown live as you fill it in.
  - Note that ufw keeps one rule per match: adding *allow 8443/tcp* where *deny 8443/tcp* exists replaces the deny.
- **Connections:** the ⋮ menu on a connection can block that address from reaching the Pi, or stop the Pi reaching it.

Blocks and per-port settings are put at the **top** of the rule list (`ufw prepend`), because ufw uses the first rule
that matches: otherwise the broad "allow private networks" rules would win. With the firewall off, rules are saved but
only apply once it's on (the page says so).

**Fixes.** Each one is a button, with **Show the command** to see exactly what it runs before you press it (the
confirmation shows the commands again). They need admin unlock, run as root, and are logged
(`journalctl -u pi-manager-admin`). If anything changed between the page showing a command and you pressing
the button, nothing runs and the page shows the new command instead. Nothing changes unless you press one.
While a change or fix runs, and after it ends, its progress, result and the commands' output are in **Notifications**
(since 2.20.3; before that they were a box at the top of the Network page). A short message also says when it's done.

| Fix | What it runs |
|---|---|
| Install the firewall | `sudo apt-get install -y -q ufw` (it starts switched off) |
| Turn on the firewall: only private networks can reach the Pi | `sudo ufw allow from 10.0.0.0/8 …`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `fc00::/7`, `fe80::/10` (and `allow in on <vpn>` for WireGuard / Tailscale / ZeroTier interfaces, `allow <port>/tcp` for ports in use from the internet), then `sudo ufw default deny incoming`, `sudo ufw default allow outgoing`, `sudo ufw --force enable` |
| Remove a rule that lets anyone in | `sudo ufw delete allow 22/tcp` (the rule as it was added) |
| Turn the firewall off | `sudo ufw disable` (rules are kept) |
| Stop a service and don't start it at boot | `sudo systemctl disable --now <service>` (never offered for SSH, lighttpd, Pi-Manager or networking) |
| Install the router checker | `sudo apt-get install -y -q miniupnpc` |
| Close a port on the router | `sudo upnpc -d <port> <TCP/UDP>` (only for ports that point at this Pi) |

## Services (restart lighttpd, Samba, …)

* Open the **Services** tab (in the side menu under Processes; `#svcs` links straight to it). Only **running** ones are shown at first. The **Filter** button
  (next to Pause) has tick boxes for **Running**, **Stopped** (including installed ones that are switched off),
  **Failed**, **Ran and finished** (one-off jobs that did their work and exited) and **All services**, each with
  how many there are. Tick any mix: Stopped + Failed shows just what isn't running. The button says what's
  shown (*Showing only: Stopped + Failed*, or *Showing: All*), failed services are listed first, and your choice is remembered in that browser.
  The list refreshes every 6 seconds, only while it's on screen.
* The ⋯ menu has **Status and recent log** (the same as `systemctl status`), **Restart**, and **Stop** or **Start**.
* Restart, stop and start **need admin unlock**. If admin is locked, it asks for the admin password
  for that one change first (admin locks again right after), then asks you to confirm. Without admin, the status window may hide some log lines.
* Safety rules:
  * These can be restarted but never stopped, because stopping them would cut you off from the Pi or
    this page: lighttpd, ssh, Pi-Manager, D-Bus, journald, logind, udev, networking
    (NetworkManager, dhcpcd, wpa_supplicant, systemd-networkd), and the login prompt on tty1.
  * D-Bus and Pi-Manager's admin helper can't be restarted from here at all.
  * Restarting **lighttpd** or **pi-manager** happens a second and a half after you confirm,
    so the page gets its answer first. It is then unavailable for a few seconds.
* Every restart, stop and start is written to Pi-Manager's log (`journalctl -u pi-manager-admin`).

## Jobs keep running (compress, extract, move, copy)

These run on the Pi, not in your browser, and their progress is in **Notifications** (top bar) wherever you are in the
app. If you close or reload the page, or the phone drops the tab, the job carries on, and when you open the file
manager again it's back in Notifications: running jobs with their progress and **Cancel**, and jobs that finished in the
last day with their result. That works from any device, also for jobs started in admin mode. **Dismiss** (or
**Clear all**) removes an item for good, on every device. Image writes and Ventoy work the same way.

## Compress, backups and selecting several items

* **Compress**: ⋯ → **Compress…** on a row (or tick several items with **Select**, then **Compress**). A window
  asks for:

  | Choice | Options |
  |---|---|
  | **Format** | **.zip**: opens anywhere (Windows, Mac, phones). **.tar.gz**: the Linux standard, keeps owners and permissions exactly. **.7z**: usually the smallest (needs 7-Zip on the Pi, see below). |
  | **Compression** | **None** (quickest; good for photos and videos, not offered for .tar.gz), **Fast**, **Normal**, **Best** (smallest, slowest, most memory). |
  | **File name** | follows the format (`photos.zip` → `photos.tar.gz`). |
  | **Save in folder** | the same folder by default; type another one, for example a USB drive. |

  Your last format and level are remembered in that browser.
* **Select**: press **Select** and tick boxes appear on every row. A bar shows how many are ticked,
  with **Compress**, **Delete** and **Done**. The tick box in the bar selects or clears everything in the folder.
  On a phone the bar sits just above the Dashboard / Files tabs.
* **Back up**: makes `FOLDER-backup-YYYY-MM-DD-HHMM` (in the format you pick) of the folder you're in and saves
  it next to that folder. You can make backups of the same folder as often as you like; each one gets its own
  date and time.
* **Ticked several items?** ⋯ on any of the ticked rows offers **Compress N selected** and **Delete N selected**,
  the same as the buttons in the selection bar.
* They run on the Pi in the background with their progress in **Notifications**, and you can keep browsing or cancel.
  A finished item stays there until you press its **Dismiss** (or **Clear all**); uploads work the
  same way. Up to
  two archive jobs (making or extracting) run at once. Where the browser allows it, your phone's screen is kept
  awake while one is running.
* **Disk space**: compressing always leaves **1 GB free** on the disk you're saving to, so system updates
  (apt, logs) still have room. Before it starts, the Pi adds up the full size of what you picked (as if nothing
  compresses, so the archive can never take more) and only goes ahead if that **plus 1 GB** fits in the free
  space. Otherwise it says how much is needed, how much is free and how much to clear, and nothing is made.
  A very big folder that takes more than 3 seconds to count is counted by the job, which checks the same way
  before writing anything. While working, it checks again (every 64 MB, or every 5 seconds for .7z) and stops,
  removing the half-made archive, if something else fills the disk below 512 MB free. The 1 GB can be changed
  with `"compress_keep_free_mb"` in `conf/config.json` (never below 256).
* **Nothing half-made is left behind**: the archive is written to a hidden temporary file and only gets
  its real name when it's complete. A cancelled one, one that runs out of space, or one that fails
  is deleted. An existing file is never replaced.
* What goes in: files with their permissions and dates, empty folders, and symbolic links stored *as
  links*, so a link to `/etc` doesn't pull `/etc` into your backup. Pipes, sockets and devices are left
  out, and so is anything your user can't read. Its item in Notifications lists what was left out. Unlock admin
  first to include root-only files.
* In a .zip, photos, videos and files that are already compressed are stored as they are instead of being
  compressed again, which saves the Pi's CPU.
* **.7z needs 7-Zip on the Pi** (`sudo apt install 7zip`). Setup offers to install it. Without it, .7z is
  greyed out in the window, and .zip and .tar.gz work as normal. On a Pi with less than 2 GB of memory,
  7-Zip uses fewer threads so Best doesn't run out of memory.

### Passwords on archives

| Format | Password? | How |
|---|---|---|
| **.7z** | Yes | AES-256, and the file names are hidden too. Any characters can be used. |
| **.zip** | Yes | **AES-256** (strong; opens with 7-Zip, WinRAR, Keka or The Unarchiver, but not with the zip openers built into Windows and macOS) or **ZipCrypto** (opens in Windows and macOS without extra apps, but weak: free tools can break it). Only plain letters, digits, spaces and keyboard symbols, since zip has no agreed way to store other characters. |
| **.tar.gz** (and other tar files) | No | The format has no encryption. Choose .7z or .zip. |

* **Compress**: type a password in the Compress window (twice, or once with **Show**). Leave it empty for no
  password. For .zip, choose AES-256 or ZipCrypto.
* **Extract**: a password-protected .zip or .7z asks for its password, which is checked on the Pi before
  anything is made. A wrong one says so and asks again. When a .7z hides its file names, you see what's inside
  once it's unlocked.
* Both need **7-Zip** on the Pi (setup offers it), which does the encryption. The password goes to the Pi once,
  over HTTPS in the request body (never in the address, so no log keeps it), and is handed to 7-Zip on its input,
  never on its command line, where other programs could see it. The Pi doesn't keep it or log it, and the page
  doesn't remember it. **If it's forgotten, the files can't be recovered.**
* The job's item in Notifications says *(password-protected)* or *(unlocked with its password)*.

### Extracting (⋯ → Extract)

Press ⋯ on a **.zip, .7z, .tar, .tar.gz (.tgz), .tar.bz2 or .tar.xz** file, then **Extract**. You first see
what's in it (how many files and folders, and how big it is unpacked) and the name of the folder it will
go into, which you can change.

* **It always goes into a new folder**, next to the archive, so nothing that's already there is ever replaced.
  If the name is taken you get `name (2)`. When everything in the archive already sits in one folder (as most
  downloads do, like `hashcat-7.1.2.zip` → `hashcat-7.1.2/`), it isn't nested a second time.
* Runs in the background, with a progress bar and Cancel in **Notifications**. **A cancelled or failed extract removes what it made.**
* **Free space is checked first** against the unpacked size (plus the 256 MB always kept free), and again
  every 64 MB. A big .tar.gz is only read for 3 seconds to fill in the window (to see everything, the whole
  file has to be unpacked), so its progress is shown as a percentage of the file, and the 64 MB checks
  stop it safely if the disk fills up.
* **Archives from the internet can't do harm with tricks:**
  * names that would land outside the folder (`../../.bashrc`, `/etc/cron.d/job`, `C:\...`) are skipped
    and listed;
  * links are only made if they point inside the new folder, and they're made last, so a link can't
    redirect where another file goes. Hard links in a tar are only made to a file from the same archive;
  * device files and pipes are never made;
  * setuid bits and group/world write permission are dropped. Otherwise permissions and dates are kept.
    Owners stored in a tar aren't used: everything belongs to you (or, in admin mode, to the folder's owner);
  * an archive that unpacks to more than it claims is stopped, and so is a file that fails its checksum.
* For .7z, 7-Zip only reads the archive and hands over the contents; Pi-Manager itself writes every
  file, with all the checks above. In admin mode 7-Zip reads the archive as its owner, not as root.
* **Password-protected .zip and .7z files** ask for the password first (see *Passwords on archives* below).
* With admin unlocked you can extract into folders your user can't write to; the files then belong to the
  owner of the folder they're in (not to root, unless the folder is root's).

## Terminal

The **Terminal** tab gives you a real shell on the Pi (the same as SSH), with colours, Tab completion,
Ctrl+C, `nano`, `htop` and so on. A new terminal starts in your home folder (like SSH); Files → **More** →
**Open a terminal here** starts one in the folder you're in instead.

| | Normal terminal | Root terminal |
|---|---|---|
| Runs as | your user (`pi`) | `root` |
| Needs | being signed in | admin unlock (the admin password) |
| `sudo` | works, like over SSH (see below) | not needed |
| When admin mode ends | – | keeps running, but becomes **view-only** until you unlock admin again, so a long `apt upgrade` is never cut off |

* Up to 4 terminals per sign-in. Each has its own tab; **New terminal** and **Root terminal** open more.
* **They survive a page reload** or your phone going to sleep: the last 512 KB of output is kept and shown again.
* **They close by themselves** after 30 minutes with nothing typed or printed, or 10 minutes after you
  leave the page (unless something is still printing). **Signing out closes all of them.**
* On phones a row of extra keys appears: Esc, Tab, Ctrl (sticky: tap Ctrl, then a letter), Ctrl+C, arrows, `|`, `~`, `/`, `-`.
* **On a phone or iPad, drag with a finger to scroll** back through the output (flick to keep it gliding).
  A **↓** button appears while you're scrolled up; tap it to jump back to the newest output. In full-screen
  programs (`less`, `man`, `nano`, `htop`) a drag moves through the program instead, like a mouse wheel. A tap
  still brings up the keyboard.
* ⋯ has bigger/smaller text, clear, paste and close.
* **On a computer it draws with the graphics card (WebGL)**, which keeps typing and fast output smooth,
  in Firefox especially. Phones and tablets use the normal drawing. If the text ever looks wrong on your
  computer, turn it off for that browser: open the browser console (F12) on the page and run
  `localStorage.setItem('pfm.termGpu', 'off')`, then reload (`removeItem('pfm.termGpu')` turns it back on).
* **A download doesn't hold up the terminal.** Over HTTPS the browser sends everything to the Pi on one
  connection, and Linux normally lets several MB of a download queue up ahead of anything else on it, so a
  terminal opened mid-download could wait seconds for its prompt. Setup sets `net.ipv4.tcp_notsent_lowat = 16384`
  in `/etc/sysctl.d/60-pi-manager-net.conf` (the queue size web servers such as Cloudflare use), so the
  terminal's replies go out straight away and the download still runs at full speed. It leaves the setting
  alone if you've already set it lower, and uninstalling removes the file.

**sudo in the normal terminal.** `sudo apt update` and the like work as they do over SSH. Raspberry Pi
OS lets its first user run sudo **without a password**, which means anyone signed in to Pi-Manager could
become root with sudo without knowing the admin password. Setup checks for this and tells you plainly.
It offers to make sudo ask for your user's own password (SSH and the desktop keep working; sudo asks
first, then not again for 15 minutes). It only changes this if you answer yes, and only if your user
has a password. It adds `/etc/sudoers.d/zz-pi-manager-sudo-password`, checked with `visudo`. To undo it:
`sudo rm /etc/sudoers.d/zz-pi-manager-sudo-password`. Uninstalling Pi-Manager leaves that file in place
and tells you how to remove it, because removing it would quietly make sudo password-free again.

The normal terminal is started by the admin helper as its own systemd unit running as your user, outside
Pi-Manager's locked-down service (which has `NoNewPrivileges`, and that blocks sudo). If you turned
admin unlock off in setup there's no helper, so the terminal starts inside the service and sudo can't work.
The terminal says so when that happens.

How it is protected:

* Everything goes through the same sign-in, HTTPS, LAN-only rules and security token as the rest of the
  page. Terminal output can't be read from another website, and each terminal only answers the sign-in
  that opened it.
* The root terminal is started by the admin helper as its own systemd unit (`pfm-root-terminal-…`), so it's
  a normal root shell (network, apt and so on work). Typing into it is checked against admin mode on every keystroke.
* Nothing you type is logged. Opening a root terminal is logged (`journalctl -u pi-manager`).
* To turn the terminal off completely, set `"terminal": false` in `/var/www/html/pi-manager/conf/config.json`
  and run `sudo systemctl restart pi-manager`.
* Programs you start in a terminal end when it closes, like over SSH. **`tmux`, `screen` and `nohup` keep
  running**: start `tmux`, detach (Ctrl+B then D), close the terminal, and `tmux attach` in a new one later.
  Restarting or updating Pi-Manager doesn't end them either. A reboot does.

The terminal display uses [xterm.js](https://xtermjs.org) (MIT license), included in `static/vendor/`
so nothing loads from the internet.

## Drives: Storage, Partition Manager, SD Imager and Ventoy

### What's protected

These drives are shown but **locked**: every change is refused (mount, unmount, partition, format, resize,
flags, writing an image). This is checked by the root helper on every request, not just hidden in the page:

* the drive the Pi starts from: the one holding `/`, `/boot`, `/boot/firmware` or `/boot/efi`, or named
  by `root=` in `/proc/cmdline` (usually the SD card, `mmcblk0`, or a USB/NVMe boot drive);
* any drive with something mounted outside `/media`, `/mnt`, `/srv`, `/run/media` and `/home`
  (for example a USB disk your system mounts at `/var/lib/docker`), and any drive used as swap;
* anything in `"protected_drives"` in `conf/config.json`, for example `["sda"]`
  (restart with `sudo systemctl restart pi-manager-admin` after editing).

Drives inside LVM or RAID count through their parts, so a protected logical volume protects its disks.

**System drives: one unlock for one change** (since 2.20.8; one change at a time since 2.22.5). The first two kinds
(the drive the Pi starts from and drives the system uses) can be changed with an extra unlock, for one change only.
In Partition Manager you line up changes on them as on any drive; **Apply** shows its warning, then asks for the
admin password for those changes. On SD Imager's Back up tab the drive is offered (marked *copied live, asks for the
admin password*); **Back up** confirms, then asks for it for that one backup. The root helper ends the unlock as
soon as that Apply or backup starts (the job itself carries on to the end and keeps showing its progress), so the
next change asks again. If admin mode was already on for 10 minutes, it carries on afterwards. Unused, the unlock
ends after 5 minutes. (Before 2.22.5, **Unlock system drives…** opened them for 10 minutes.) The root helper only
accepts a change to a system drive with that unlock behind the request. Reading a system drive's layout and flags
needs no unlock. Even then:

* a partition the running system uses (mounted outside the user areas above, like `/` or `/boot/firmware`, or
  active swap) is marked **In use** and can't be deleted, formatted, resized or flagged; the others on the drive
  can, and only their own mounts in the user areas are unmounted;
* a drive with a partition in use can't get a new partition table, and system drives are never offered for
  Ventoy or an SD Imager restore (both erase the whole drive);
* SD Imager can back a system drive up **live** (see SD Imager below);
* drives in `"protected_drives"` stay locked with no way to unlock them here.

For example, a Pi 4 that starts from a USB drive (`sda1` at `/boot/firmware`) with its root on the SD card
(`mmcblk0p2` at `/`) can, once unlocked, delete or reformat a spare `sda2` or `mmcblk0p1`, while `sda1` and
`mmcblk0p2` stay locked.

### Changes are hard to do by accident

* **Admin unlock** is needed for every change, including mounting.
* **Partition Manager waits for Apply.** Each change (new table, new partition, format, resize, flags, delete)
  only goes into a **Pending changes** list, and the bar shows the drive as it will be. **Undo last** and **Clear
  all** take them back. **Apply…** shows the whole list with an *Are you sure?* warning (erasing is for good,
  back up first, don't unplug), and you **type the drive's name** before it runs them in order. It stops at the
  first one that fails and tells you how many were done. Leaving the page with changes waiting asks first.
* **Type the drive's name** (`sda`, `mmcblk1`, …) to confirm anything that erases or rewrites a drive.
  The OK button stays off until it matches.
* **Swapped drive check**: each request carries a fingerprint of the drive the page showed (name, size,
  model, serial, partition table id). If you unplugged one stick and plugged in another that got the same
  name, the change is refused and the page refreshes.
* One job per drive at a time (a second one is refused while a write or format is running).
* Mounted partitions on the drive (in the user areas above) are unmounted first; if a program still has
  files open there, you're told and nothing is changed.
* Every change is logged: `sudo journalctl -u pi-manager-admin`.

### Storage

Lists each drive with its partitions, file system, size, how full it is (when mounted) and where. Each drive's
card leads with its own free space (added up over its mounted partitions, with a bar), and each partition
says how much is free on it.
**Mount** puts a partition at `/media/<you>/<label>` (with `nosuid,nodev`; FAT, exFAT and NTFS are mounted
so your user owns the files), and **Browse** opens it in Files. **Safely remove** unmounts everything on the
drive and flushes it so you can unplug it.

### Partition Manager

Pick a drive, then click a partition or free space in the bar. Each action below adds to the **Pending changes**
list; nothing touches the drive until **Apply…** (see above). Mount and Unmount still happen straight away.

| Action | Notes |
|---|---|
| New partition table | GPT (most uses) or MBR (older devices, some bootable sticks). Erases the drive. |
| New partition | In free space: size, file system (ext4, FAT32, exFAT, NTFS or none) and a label. MBR allows 4 partitions. |
| Format | ext4, FAT32, exFAT or NTFS, with a label. The partition type is set to match. |
| Flags | `boot`, `esp`, `lba`, `hidden`, `msftdata`, … (the ones that table type has). |
| Resize | Grow into free space after it, or shrink. **ext4 and NTFS only** (FAT and exFAT can't be resized safely with the Pi's tools). The file system is checked first, then resized together with its partition; data is kept. |
| Delete | Removes the partition. |

It uses the tools Raspberry Pi OS already has: `parted`, `sfdisk`, `mkfs.*`, `e2fsck`/`resize2fs`, and
`ntfsresize`. Setup checks for `parted`, `fdisk`, `dosfstools`, `exfatprogs` and `ntfs-3g` and offers to
install any that are missing. GParted itself isn't needed.

### Ventoy (Drives → Ventoy)

[Ventoy](https://www.ventoy.net) turns a USB stick into a boot stick for **many** ISO files: you set it up once,
then copy `.iso` files onto it like normal files, and a PC started from the stick shows a menu of them
(Linux installers, Windows installers, rescue tools). That's different from SD Imager's **Restore**, which makes an
exact copy of one Pi image, like moving your Pi's system to a new SD card.

Since 2.22.9 Ventoy has its own item in the menu, under Drives. Before, it was the second mode of **Image Writer**,
which also wrote single `.img` and `.iso` files to a drive. Image Writer is gone: Pi images (`.img`, `.img.xz`,
`.img.gz`, `.img.zst`) go on a card or USB drive with SD Imager's **Restore**, which also checks them; ISO files go
on a Ventoy stick. An old link to `#imgw` opens the Ventoy page.

1. **Ventoy on this Pi**: the first time, press **Download Ventoy 1.1.19** (or say Yes in setup). The
   official release (about 20 MB, from GitHub, with SourceForge as a fallback) is checked against its published
   SHA-256 checksum, and only then unpacked into `/usr/local/lib/pi-manager/ventoy/`, a folder only root
   can change (Ventoy runs as root). A download that doesn't match is thrown away.
2. **Choose the USB stick**: any drive that isn't protected (never the boot drive). Sticks that already have
   Ventoy show a **Ventoy** badge, and with admin unlocked you see their version, partition style and Secure Boot setting.
3. **Set up**:
   * **Install** erases the whole stick and makes a big exFAT partition for your ISOs (named **Ventoy**, or
     what you type) plus Ventoy's small `VTOYEFI` boot partition. Choose **MBR** (works with nearly every PC;
     sticks up to 2 TB) or **GPT**, **Secure Boot support** (on by default), and optionally space to keep
     free at the end of the stick for a partition of your own.
   * **Update** (picked for you on a Ventoy stick) replaces only Ventoy's boot files with the new version.
     Your ISO files stay, and so do the partition style and Secure Boot setting.

   Both need admin unlock and the drive's name typed to confirm, like every other drive change. It takes
   about a minute and can't be stopped part-way. Afterwards the page checks the stick really has the new
   Ventoy, and **Ventoy's output** shows what it printed.
4. **Add ISOs**: in **Storage**, mount the stick's big partition, then open it in **Files** and upload (or
   move) `.iso` files there. Ventoy finds them in any folder.

Ventoy has Linux tools for 64-bit ARM and for PCs only. On a Pi it needs the **64-bit** Raspberry Pi OS
(the Dashboard's Architecture line says which you have); on a 32-bit system the page explains this instead.

### SD Imager (Drives → SD Imager, new in 2.20.0)

SD Imager runs `sdimager` on the Pi. It comes from its own repository, [amec0e/SDImager](https://github.com/amec0e/SDImager)
(since 2.23.0 it isn't in Pi-Manager's zip; you can also run it by itself, without Pi-Manager or lighttpd, for recovery). **SD Imager** is one item in the side
menu (like Partition Manager) with four tabs on its page: **Back up**, **Restore**, **Shrink** and **Verify**. The first time, the page (or the dashboard's Versions card) offers **Install SD
Imager**, which downloads the newest version from GitHub, checks it against GitHub's checksums and installs it to
`/usr/local/sbin/sdimager` (the Pi needs to be online for this). Every job needs admin unlock.

* **Cards in a USB reader (or other plugged-in drives).** The drive the Pi starts from, and every other
  protected drive (see *What's protected* above), is not offered and is refused by the root helper. **Refresh**
  (on the Back up tab, since 2.20.8) lists the drives again after you plug one in.
* **A live backup of the running system** (since 2.20.8): the drive the Pi runs from is offered on the Back up tab
  (never for a restore); **Back up** asks for the admin password for that one backup. sdimager then runs with `--allow-mounted`:
  nothing is unmounted or set read-only, files that change during the copy (logs, databases) may not match in the
  image, and the file compare skips partitions that were mounted read-write. Stop busy programs first if you can.
  It's refused if a partition on that drive is mounted somewhere other than `/`, `/boot`, `/boot/firmware`,
  `/boot/efi`, `/usr`, `/var`, `/home` or the user areas.
* **Back up**: choose the card, the folder and file name (`pi-backup-<date>.img` in your home folder to
  start with), how much free space to leave in the image (512 MB to 4 GB; 1 GB normally), and optionally
  compression (zstd, gzip or xz), **Verify after backing up** (on: compares every file in the image with the card, reading it twice), **Grow to fill the card on
  first boot**, and **Replace a backup with the same name**. Only the used blocks are copied, the card is set
  read-only in the kernel the whole time and its partitions are unmounted first, then the image is shrunk,
  checked and compared. Save it on an ext4 (or NTFS) drive: FAT and exFAT can't hold it. An `.img.info` file
  with its SHA-256 goes next to it.
* **Restore**: choose an `.img`, `.img.gz`, `.img.xz` or `.img.zst` and the card. **Grow the Pi's
  system to fill the card** and **Verify after writing** (reads the card back and checks it matches the image) are on by default. You type the card's name
  to confirm, like every other drive change.
* **Shrink**: makes a full-size `.img` (from dd, Win32DiskImager, ...) small, in place, like PiShrink.
* **Verify**: checks the checksum, filesystems and boot settings, and can compare the image byte for
  byte with a card (only a card it was just restored to without growing will match; a shrunk backup never
  matches the card it came from, which is why backups are compared file by file when they're made).

The job's steps, time and output show on the page and in **Notifications**, wherever you are. **Stop** works like
Ctrl-C: SD Imager deletes the unfinished image and makes the card writable again (a stopped restore leaves the
card half-written). sdimager is your own tool: the uninstaller only removes `/usr/local/sbin/sdimager` if it's
still the unchanged copy Pi-Manager installed (it keeps the copy's checksum in `conf/sdimager.sha256`).

## Permissions and owner (⋯ → Permissions and owner)

No numbers needed. The window shows three rows, each with tick boxes:

| Row | Means |
|---|---|
| **Owner** | the user the file belongs to |
| **Group** | members of the file's group (for example `www-data`, or `video`) |
| **Everyone else** | every other user on the Pi, including programs running as them |

For files the boxes are **Read**, **Change** and **Run** (run it as a program or script).
For folders they are **See inside** (list the names), **Change inside** (add, rename or delete things in it)
and **Open** (go into it at all: a folder needs Open for the other two to work).

* Under the boxes, a plain-English summary says what each row can do, and warns if everyone can change it.
* **Quick choices** set the boxes for you. Files: Only me, Others can read, My group can change, Program or script.
  Folders: Only me, Others can look inside, My group can change, Everyone can change.
* **Owner** and **Group** are drop-downs filled from the users and groups on the Pi. Your user, `root` and `www-data`
  (the user lighttpd runs websites as) are at the top; system accounts are listed below them.
  Choices marked **(needs admin)** ask for the admin password when you press Save.
* For folders: **Also give everything inside this folder to the same owner and group** changes the whole
  folder (it asks to confirm first). **New files made inside get this folder's group** keeps a shared folder's group
  on new files.
* **Advanced** shows the same thing as a number (`644`, `755`, …) if you ever need it. Typing a number updates the boxes.
* **Save** shows *Saving…* while it works. If the phone's connection to the Pi drops the request (iPhone/iPad
  Safari sometimes does after a pause), it's sent again by itself; if it still can't get through, or the Pi doesn't
  answer within 30 seconds, it says so and Save works again (it never just stays greyed out).

What needs admin: giving a file to another user, giving it a group you aren't in, or changing anything that
isn't yours. Without admin you can still change the permissions of your own files and set their group to one
of your own groups. "Everything inside" is refused on top-level folders such as `/usr` or `/home/pi` themselves,
links are changed as links (what they point to is never touched), and setuid is never offered.

Handy examples:

* A website folder lighttpd must write to (uploads, a cache): owner `www-data`, or group `www-data` with
  **My group can change**.
* A script you want to run: **Program or script**.
* A private notes file: **Only me**.

## Permissions model

* Without admin unlock, everything happens as your user, with your normal permissions.
* **Editing or replacing an existing file keeps its owner, group, mode and inode.** Renames and moves keep them too.
* New files are `0644` and new folders `0755` (change with `new_file_mode` / `new_dir_mode` in `config.json`).
* Permissions and group work on your own files; owner changes, and anything else, need admin mode. Setuid is never allowed.
* In single-folder mode, systemd also makes the rest of the system read-only to the service.

## Security measures

| Threat | Defence |
|---|---|
| Access from outside the LAN | lighttpd `remoteip` allow-list, plus your router's NAT. The service only listens on `127.0.0.1`, and the root helper has no network at all. |
| Plain HTTP | lighttpd only proxies `/pi-manager` over HTTPS. Plain `http://` gets a redirect. The service also refuses a sign-in that didn't arrive over HTTPS. |
| Brute force (login) | The 5th wrong password from a device locks sign-in for 30 s, doubling up to 15 min. 20 misses in 10 min from anywhere lock everyone for 30 s. Password checks run one at a time, so parallel guesses can't slip past. The client address is the **last** `X-Forwarded-For` entry (the one lighttpd adds), so a made-up header can't dodge the lock. |
| Root access | The admin password typed again, checked by a separate root process that the web-facing service can't read or skip. 10-minute unlocks, a stricter lockout, guard rails and logging (see *Admin unlock*). |
| Session theft | A random 256-bit token in an `HttpOnly`, `Secure`, `SameSite=Strict`, `__Host-` cookie. Only its SHA-256 is stored. 30 min idle and 12 h absolute timeouts (30 days with "remember me"). Admin unlocks live only in memory, never on disk, and are never sent to the browser. |
| CSRF | Every change needs the per-session `X-PFM-CSRF` header. `Origin` and `Sec-Fetch-Site` are checked too. |
| XSS | Names are inserted with `textContent` only. A strict Content-Security-Policy (`script-src 'self'`, no inline scripts) is sent. Downloads are always `attachment` + `octet-stream` + `nosniff`. |
| Clickjacking | `frame-ancestors 'none'` and `X-Frame-Options: DENY`. |
| Path tricks | `..` and control characters are rejected. Every path is opened one folder at a time with `O_NOFOLLOW`. Symlinks are shown but never followed, and recursive delete never descends into links. |
| DNS rebinding | Only IP-literal hosts and the Pi's own names are accepted. Add others to `allowed_hosts` in `config.json`. |
| Lost edits | Saving checks the file hasn't changed since you opened it. |

Trade-off: in shared mode (option 1) Pi-Manager shares a browser origin with your other sites
on that port. If one of them had an XSS bug, a script there could act as you while you're signed in.
Own-port mode (option 2) avoids that. It matters more now that admin unlock exists, so choose
option 2 if any site on the Pi runs code you didn't write.

## Troubleshooting

* **Setup says "no existing HTTPS found" but you have it**: send the output of
  `sudo lighttpd -p -f /etc/lighttpd/lighttpd.conf | grep -n -B3 -A3 ssl.engine`.
* **403 Forbidden on the whole page**: your device's IP isn't in the allowed networks. Re-run setup and
  answer No to keeping settings.
* **"permission denied" on a file**: your user can't change it. Use **Unlock admin**, or give it to your user with ⋯ → **Permissions and owner**.
* **"Admin mode isn't available"**: `sudo systemctl status pi-manager-admin`.
* **No voltage on the dashboard**: check `vcgencmd measure_volts` works for your user (`groups` should list `video`).
* **421 "does not answer to the host name"**: add that name to `allowed_hosts` in
  `/var/www/html/pi-manager/conf/config.json`, then `sudo systemctl restart pi-manager`.
* **503 Service Unavailable**: the service isn't running. See `sudo journalctl -u pi-manager -n 30`.

## Assumptions (not yet tried on a real Pi)

* Raspberry Pi OS / Debian with lighttpd from apt (its `conf-enabled` folder) and systemd.
  Tested with lighttpd 1.4.74 and Python 3.13. The code needs Python 3.7 or newer.
* The dashboard reads the standard Linux files in `/proc` and `/sys`. Voltage and throttling need `vcgencmd`.
* IPv4 LAN. Your existing HTTPS is served by lighttpd itself (`ssl.engine = "enable"`).
* The root terminal, and the normal terminal (so sudo works), use `systemd-run` with `TTYPath=` to start a
  shell on a terminal the admin helper created. This was tested here with a stand-in for systemd, not yet on a real Pi.
* Disk changes run through `systemd-run --wait --pipe` from the root helper (it has its own systemd
  restrictions, so the tools run outside them). They were tested on throwaway loop-device drives with real
  `parted`, `sfdisk`, `mkfs`, `resize2fs` and `ntfsresize`, never on the machine's own disks. Mounting FAT and
  exFAT couldn't be tested here (no kernel support in the test machine); ext4 and NTFS mounting were.
* Drive details come from `lsblk` and udev, as on Raspberry Pi OS, with `blkid` as a fallback.
* tmux surviving a closed terminal relies on systemd's `KillMode=process` for the terminal's unit and the
  services. The setting was checked here, but this test machine has no real systemd to try it on.
* Ventoy 1.1.19's own installer was run for real here (install with MBR and with GPT, Secure Boot on and off,
  space kept free, update with ISO files kept, reinstall) on throwaway loop drives, with its x86_64 tools. On the
  Pi it uses its aarch64 tools, which come from the same release but weren't run here. The download and
  checksum check were tested against the real GitHub release.
* .7z was tested with 7-Zip 23.01 (the `7zip` package). Older Debian's `p7zip-full` (16.02) should work too
  but wasn't tried.
