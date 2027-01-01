# Changelog

Each version of Pi-Manager, newest first. The Versions card on the dashboard reads this file (its **Changelog**
button) to show what's new before you update. Every new version adds its part at the top, under a
`## x.y.z` heading: first **Bug fixes**, then **Changes**, and under each one the parts of Pi-Manager in the order of the
menu, with everything about a part together.

## 2.30.0 (resize partitions by dragging, in images and on drives, with used, free and unallocated space)

**Bug fixes**

- **Versions**
  - Updating Pi-Manager while SD Imager or ISOImager was working on an image file cut that off half-way. 2.29.4 only
    prevented it when a drive was in use. The update is now refused until the job is finished.
- **Partition Manager**
  - On a phone, the chosen partition had two lines beside it.
- **SD Imager**
  - Stopping a job at just the wrong moment could leave its image attached to the Pi until the next restart.
  - On a phone, a job's running time could split over two lines.
- **General**
  - On the sign-in page, "Keep me signed in" sat right against the button.
  - After typing the admin password for one change to a drive or image, starting another within a few seconds was
    refused. It now asks for the password again.

**Changes**

- **Storage**
  - Space that's in no partition is now called "unallocated", as in GParted.
- **Partition Manager**
  - The **used**, **free** and **unallocated** space is shown with sizes, for the whole drive and for each partition, and
    changes along while you resize. Where the used space isn't known (NTFS that isn't mounted, for example), it says so.
  - To resize an ext4 or NTFS partition, drag its edge in the bar, use the slider, or type a size. This replaces the
    **Resize** button. The change waits in the list, as before.
  - **Undo last** keeps the partition you were working on chosen.
- **SD Imager**
  - New: **Edit image**. It shows the partitions in an image, with the used, free and unallocated space, and changes
    their sizes the same way. FAT32 (the boot partition) can be made bigger, ext4 bigger or smaller, and what comes after
    it moves along.
  - Quick choices: make the system as small as its files allow plus the free space you pick, a boot partition of 256 MB,
    512 MB or 1 GB, cut off unused space at the end, and grow to fill the card on first boot.
  - The changes go into a new image, which is checked and compared with the original before it gets its name. You can
    also let it replace the original, or make smaller changes in the image itself.
  - It takes the place of the **Shrink** and **Auto-expand** tabs. Everything they did is in it.

## 2.29.5 (check for updates in Settings, a notice on the drive tools that aren't fully tested)

**Changes**

- **Settings**
  - The **Updates** tab lists the updates the last check found, each with the version you have and the new one, and says
    when that check was. It's the same list as on the Versions card.
  - **Check now** looks for updates right there. It installs nothing: that's still **Update** on the Versions card, and
    a link takes you to it.
- **General**
  - Partition Manager, SD Imager, ISOImager and Ventoy now say at the top of their page that they're experimental, what
    hasn't been fully tested, and what to watch out for.

## 2.29.4 (safer drive tools, choose when Pi-Manager checks for updates, a tidier changelog)

**Bug fixes**

- **Versions**
  - Refreshing the package lists said it worked even when no package server had answered, because apt itself calls that
    a success. The card now says when nothing answered, and names a package source that couldn't be read.
  - How old the package lists are went by when the server had made them, not by when the Pi had read them. Packages
    could show "Last checked 9 days ago" right after a check.
  - **Install all** always failed for ISOImager with "Couldn't reach GitHub", because the part that installs has no
    network of its own. Installing it from its row or its page did work.
  - Updating Pi-Manager while a card, stick or partition was being written cut that off half-way. The update is now
    refused until that's finished.
- **Storage**
  - **Safely remove** said a drive could be unplugged while it was still in use, if it had a btrfs partition or was used
    by LVM, for example. What was written after that was lost. btrfs is unmounted now, and a drive that's still in use is
    refused, with what uses it.
  - Removing one card of a reader with several slots could switch off the whole reader, and cut off a backup of another
    card in it. It's now refused until that's finished.
  - A drive could be mounted, and changed, while SD Imager was backing it up.
- **Partition Manager**
  - A page that was out of date could change the wrong partition: after partition 5 was deleted on another page, 6 had
    become 5 and 7 had become 6, so formatting 6 erased the old 7. Such a change is now refused.
  - When the drive was swapped for one of the same model during a list of changes, the rest of the list ran on the new
    one. It now stops.
  - A partition that was still in use by something other than a mount (LVM, for example) could be deleted.
  - On a desktop that mounts drives by itself, a list could stop half-way with "is mounted".
  - A change that took over 10 minutes showed "Admin mode isn't available right now" while it was still running. The page
    now waits, also when the connection drops, and shows how it ended.
  - After making the last partition inside an extended one smaller, later changes in the same list could be refused.
- **SD Imager**
  - When the card was swapped while the image was being checked, **Restore** erased the new one and said it had worked.
    It now stops, and leaves the new one alone.
  - A backup saved to a folder on the card itself ended up on the Pi's own drive, out of sight. It's now refused, and so
    is restoring an image that's on the card it would erase.
  - On a desktop that mounts drives by itself, a restore could end with "Device or resource busy" when it grew the last
    partition.
  - Pulling the card out during a restore said "The drive it's saved to is full". It now says what happened.
- **ISOImager**
  - When the stick was swapped while the ISO was being checked, **Write** erased the new one. It now stops.
  - Stopping a write said that everything was cleaned up. It now says that the stick is incomplete.
- **Ventoy**
  - It now stops if the stick is swapped just before it's written.
- **General**
  - Versions 2.29.3 and older could erase the wrong drive or partition, so update before using the drive tools.

**Changes**

- **Versions**
  - Opening the page no longer refreshes the package lists or asks GitHub for new versions. It shows what the last check
    found. Until now it refreshed the lists when the page was opened, at most every half hour.
  - A line at the bottom of the card says when it last checked and when the next check is. After two days, "Up to date"
    says how long ago that was.
  - **Check for updates** now refreshes the package lists too, without the admin password, so the separate **Refresh
    package lists** button is gone.
  - What's new and **Changelog** show each part of Pi-Manager with its changes under it, set in so they're easier to
    scan.
- **ISOImager**
  - It can be installed from its page before the first check for updates.
- **Settings**
  - New **Updates** tab: choose when the Pi checks for updates: every day, every week on a day you choose, or every
    month on a day you choose (the last day in shorter months), at a time you choose. Or only when you press **Check for
    updates**.
  - It's every day at 03:00 until you change it, by the Pi's own clock. Changing it takes the admin password.
  - It only checks. Nothing is installed until you press **Update**, and the page says so.
  - A check that was missed because the Pi was off runs a few minutes after it starts. One that couldn't reach the
    internet is tried up to 3 more times, half an hour apart.
- **General**
  - This changelog puts everything about the same part together, with the parts in the order of the menu, in every
    version. What the older entries say is the same.

## 2.29.3 (all the code checked for bugs: partitions, updating, files and the editor)

**Bug fixes**

- **Versions**
  - After updating Pi-Manager from the Versions card, the window that says it's installed and asks you to sign out could
    be missing, and you landed on the sign-in page. This happened when the phone slept or the page was paused during the
    restart. The window now shows whichever way the page finds out, after **Update** and after **Update all**. It also
    waits until setup has really finished: pressing **OK** a little earlier could end on the browser's "can't connect"
    page. If the browser closed the page in the meantime, the sign-in page says that the new version is installed. The
    page of the version you have now runs this update, so you'll see the difference from the next one on.
  - When the new version's setup couldn't be started, the page kept waiting for it. It now says so.
  - On a phone, one long version number squeezed every name in the list into a narrow column.
- **Files**
  - **Editor**: text you hadn't saved was lost when you went to another page, or signed in again after your session
    ended.
  - **Editor**: saving a file with Windows line ends changed all of them. They're kept now, line by line.
  - A folder that held a file or folder with a name that isn't UTF-8 (from an old system or a damaged drive, say) stayed
    empty on the page. Such names now work everywhere in Files, on the guests' page and in zips, where such a byte shows
    as %E9.
  - A slow folder, or a copy or delete that ended later, took you back to Files when you were already on another page.
  - A name with a backslash in it was read as a path, so the wrong file or none was found.
  - On FAT and exFAT drives that everyone may write to, making a folder or file, uploading and compressing failed, and
    so did changing only the capitals of a name.
  - Folders that an archive holds files in but doesn't list itself came out so that only their owner could open them, a
    web server couldn't. They get the usual permissions now.
  - Zips made by some Windows programs lost their folders when extracted. An archive with only links in it couldn't be
    extracted into one folder.
  - One subfolder that couldn't be read stopped the whole copy, and a file dated after 2107 stopped a zip. The folder is
    now left out and named, and the file gets the last date a zip can hold.
  - When too many jobs were running, moving several items could show only an error although some had moved. It now says
    which ones moved and which didn't.
  - Files you dropped while an upload was running, and folders and empty files, were ignored without a word. Empty files
    upload now, and for the others there's a message.
  - "Choose the same file again to continue" no longer shows when the Pi has refused a file and trying again can't help.
  - A download that fails part-way now ends as a failed download. Before, the error message could end up inside the
    file.
- **Terminal**
  - Pasting more than 64 KB at once was refused, and the text was lost.
- **Partition Manager**
  - On an MBR drive with an extended partition, deleting one of the partitions inside it and changing another one in the
    same list could change the wrong one, because Linux renumbers them after a delete. Formatting could then erase a
    partition you didn't choose. Each change now goes by where the partition starts on the drive.
  - An extended partition shows as one, with its real size. New partitions can be made inside it, and it can't be
    deleted while it still holds others.
  - Taking a new partition out of the list again could also take out a change to an existing one with the same number.
- **Ventoy**
  - A finished job you had dismissed came back when you opened the page again.
- **SSH**
  - Up to 1,800 backups of the SSH settings were kept instead of 30. The newest 30 are kept now, and older ones go when
    the next one is made.
- **Sharing**
  - Downloading a zip while uploading asked whether to leave the page.
- **Sign-in and admin mode**
  - **Sign out** and **Lock now** for admin mode said it was done also when the Pi hadn't answered. They now say that
    you may still be signed in, or that admin mode may still be on.
  - The Storage page kept you signed in for as long as it was open. The automatic sign-out counts there too now, as on
    the other pages.
- **Setup**
  - Setup and the uninstaller, run in Pi-Manager's own Terminal, were cut off when Pi-Manager stopped, which could leave
    it half installed and not running. They now stop before changing anything and say how to run them: over SSH or
    inside tmux. For an update you can use the Versions page.
  - A port typed with a zero in front, like 08443, is refused.
- **General**
  - One lost request, for example when a phone sleeps, could stop the progress of SD Imager, ISOImager and Ventoy, a
    firewall change, the router check and Activity's refresh until you loaded the page again. They carry on by
    themselves now.

**Changes**

- **Versions**
  - What's new shows bold text and commands as such, without the signs around them.
- **Files**
  - **Editor**: leaving with unsaved text asks first, with **Save**, **Don't save** and **Stay here**.
- **General**
  - This changelog lists every version the same way: bug fixes first, then changes. What the older entries say is the
    same.

## 2.29.2 (one way to apply changes on every page, and a fix for removing firewall rules)

**Bug fixes**

- **Dashboard**
  - On a phone, the label on the dashboard's Temperature card stuck out past the edge of the card.
- **Network**
  - **Rules**: **Remove** did nothing unless you had already moved or added a rule. It works on its own again.
- **General**
  - The filter boxes on Processes, Services and Open Ports were plain grey. They now match the other boxes.

**Changes**

- **Partition Manager**
  - Partition Manager keeps **Undo last**, and still asks for the drive's name before anything runs.
- **SSH**
  - The question before SSH changes now uses the same words as the page, not the ones from the configuration file.
- **Settings**
  - The two cards under Settings, Session and Display are applied together, and leaving that page with changes that
    aren't applied asks first, as the other pages did already.
- **General**
  - The Firewall and Rules tabs, SSH hardening, Partition Manager and Settings (Session and Display) now all use the
    same floating bar with **Discard changes** and **Apply changes**. It's only there while something is changed, so it
    no longer covers part of the list when nothing is.
  - The bar lists every change with how it is now and how it will be, for example "Tries per connection: 6 → 4". You can
    hide the list, and that's remembered in this browser.

## 2.29.1 (what it says now matches what it does, and fixes for saving and replacing files)

**Bug fixes**

- **Versions**
  - **Up to date** only shows when that was really checked. With package lists that are missing or more than a week old,
    it says so instead.
- **Network**
  - "None from the internet", "Locked down" and "Only your network can reach the Pi" promised more than Pi-Manager can
    know. The firewall goes by address, so it can't stop visitors who come in through a tunnel or remote-access app, or
    through a router or proxy that hides where they're from. The pages now say what the firewall does ("Private networks
    only"), and what can't be seen from the Pi, such as ports you forwarded by hand on the router.
  - A port opened by a rule for one network interface, by one of ufw's application profiles (like "Lighttpd Full"), or
    by a rule for addresses that aren't private could still show as reachable from your network only. Each port now goes
    through the firewall's rules in order, the way the firewall does it.
  - Ports of Docker containers showed as limited by the firewall. Docker's own rules go round it, and they now say so.
  - "Nothing public" could show while the router was sending a port to the Pi with UPnP. That is now a warning, on the
    Dashboard too. A router check that failed no longer counts as "no ports open".
  - With IPv6 turned off in ufw, a warning said that IPv6 wasn't covered. It's the other way round: ufw then blocks all
    IPv6.
  - Rules no longer count while the firewall is off, and a public address is only a red warning when a port really is
    open to it.
- **Files**
  - Saving a text file when the drive was full could leave the file cut short. Free space is now checked first, and the
    old text is put back if writing still fails.
  - Replacing a file by upload with no room for both copies could leave neither whole. The new file now takes the old
    one's place in one step with its owner and permissions, or the upload is refused and the old file stays as it was.
  - An upload that was cut off could be continued with another file of the same name and size, mixing the two. The
    file's date is now compared too.
  - Deleting a folder that has a drive or network share mounted in it also deleted the files on that drive. It's now
    refused, before anything is deleted, with a message that names what's mounted and where. For a drive that Pi-Manager
    can unmount, the message has an **Unmount** button. You're asked again before the folder is deleted, with a warning
    if there are files in it that the drive was covering up.
  - Half-made folder copies left by a restart are cleared away after a day.
- **SD Imager**
  - **Verify** after a backup compares with what's really on the card and in the image, not with copies still in memory.
  - Shrinking an image removes its old checksum file first, so a stopped run can't leave one that doesn't match.
- **Setup**
  - The disk tools and 7-Zip that setup installs are now remembered, so the uninstaller lists them as well.
- **General**
  - Activity, Settings, SSH, Storage and setup also promised more than Pi-Manager can know in a few places: for example,
    the Activity log is a help to look back, not proof, since someone who may use the Terminal can change its file.
  - Every other page, question, result, error and explanation was checked against the code too, and so were setup and
    the uninstaller. Where they said more than is true, they now say what really happens: what a stopped or failed copy,
    move, backup or Apply leaves behind, what an update also installs, what guests can and can't do, and that deleting
    or formatting isn't a secure wipe.
  - A long explanation behind an **(i)** no longer runs off a small screen: it scrolls.

**Changes**

- **Network**
  - New: a note when a well-known tunnel or remote-access program is running (Cloudflare Tunnel, ngrok, Raspberry Pi
    Connect, Tailscale and others), because the firewall doesn't limit what comes in through it.
- **Setup**
  - The uninstaller says what stays (your files, firewall, SSH settings, packages) before it asks to continue.

## 2.29.0 (SSH keys made on the Pi, passwords for SSH on or off, clearer open ports)

**Bug fixes**

- **Dashboard**
  - Network: the Open ports line says who can reach them, with the firewall taken into account, for example "None from
    the internet: 22 from your network only, 3 on this Pi only". It used to count every port that listens for more than
    the Pi itself as "reached from outside this Pi", also when the firewall only lets your network in.
- **Files**
  - Files no longer takes you to another folder when the Pi is only busy or restarting.

**Changes**

- **Dashboard**
  - Storage Activity: the Pi measures it all the time now and keeps the last 3 minutes, so the graph is whole when you
    come back from another page, unlock your phone or load the page again. Nothing is written to a drive for it.
- **Files**
  - A refresh button next to the path loads the folder you're in again, without loading the whole page.
  - When the connection drops, the list stays, says that it couldn't be refreshed and has a Try again button. It tries
    once more by itself first, and again when the connection is back or you return to the page.
- **SSH**
  - **Keys** can make a key pair for you: choose the account and a name, download or copy the private key, put it in
    your SSH app, try it, and delete it from the Pi. New keys are ECDSA P-384 unless you choose Ed25519 or RSA, with a
    passphrase if you like. Both halves can be downloaded, with names that end in -private and -public.
  - The private key is only in the Pi's memory, never on its drive. The Pi deletes it after 30 minutes, with a countdown
    next to the key. **Settings**, under Session and Display, sets that time in minutes and seconds, from 1 minute to 24
    hours.
  - A passphrase can have any symbols and spaces. It's used exactly as you enter it, checked once by opening the new key
    with it, and never written to a log or Activity. One with a line break or an invisible character is refused with the
    reason, not changed.
  - Pasting a password that has a line break in it now says so on this page and in Settings. Browsers drop those
    silently.
  - What decides who gets in takes the admin password every time, also while admin mode is on: making, adding or
    removing a key, downloading or copying a private key, and changing or restoring the SSH settings. The Pi checks
    this, not only the page.
  - **View public key** shows the whole public key of every key an account has, to copy or download.
  - The public half of a key made on the Pi stays in **Saved keys** under its name. Under Add a key you can choose one
    of those, or one another account has, instead of pasting. Being on the list lets nobody in, and taking a key off it
    doesn't change who can sign in.
  - **Hardening** shows what will change before you save: each setting with its old and new value, and the exact lines
    with the file they go in.
  - Each key shows when it was last used to sign in, and from where. **Check if used** looks again, for any key: it
    reads the Pi's SSH log, so it doesn't need the private key.
  - A switch turns signing in with a password on or off in one step. Before it goes off, Pi-Manager checks that a key
    has been used to sign in, so you find out in time if it doesn't work.
  - **Status** shows whether connections use post-quantum encryption. Post-quantum keys (ML-DSA with Ed25519) are
    offered as soon as the OpenSSH on the Pi can make and accept them.
  - **Status** also says whether keys are on, whether an account has one, and whether one has been used to sign in yet.
  - A pasted key of a kind the Pi's SSH is too old for gets a message that says so.
- **Setup**
  - Setup and the page don't bring up the package gdisk any more. **Versions** shows it where it's needed. The checks
    before a package is removed are the same as before.

## 2.28.1 (please keep gdisk: 2.28.0 was wrong to suggest removing it)

**Bug fixes**

- **Notifications**
  - The note about what an update cleaned up shows as soon as setup is done, not up to a minute later.
- **Setup**
  - Please don't remove the package gdisk. 2.28.0 suggested it, but on many systems, Raspberry Pi OS among them,
    removing it takes udisks2 along, which Pi-Manager uses to switch drives off safely. The notice is corrected. If you
    already removed it, this puts everything back: `sudo apt install gdisk udisks2 exfatprogs`
  - Setup removes gdisk itself only when Pi-Manager installed it, it isn't part of the system as it came, and nothing
    else goes with it.
  - No package is removed or suggested for removing any more unless Pi-Manager doesn't use it and apt would take nothing
    else along. A test (`tests/test_packages.py`) fails if that check is ever left out.

**Changes**

- **Dashboard**
  - Storage Activity is directly under Processor.
- **Versions**
  - **Versions** lists every package Pi-Manager relies on, with what it's for. New there: the SSH server, mount,
    iproute2, iw and nftables, and gdisk and libblockdev-part wherever udisks2 can't do without them.
- **Setup**
  - The packages Pi-Manager uses are marked as manually installed, so `apt autoremove` leaves them alone.

## 2.28.0 (SD Imager built in, sharing with guests, SSH, Settings, a fuller Activity log)

**Bug fixes**

- **Dashboard**
  - The network card shows the real addresses (it always said "no IPv4 address").
- **Files**
  - Uploads no longer hold up the Terminal: files go up in smaller pieces, smaller still while the Terminal is open.
  - Opening or downloading a named pipe in Files waited forever. It says now that it isn't a regular file.

**Changes**

- **Dashboard**
  - The network card shows the same as Network > Connections > Interfaces, plus whether the firewall (ufw) is on, off or
    not installed, SSH, the router and open ports.
  - New **Storage Activity** card: a live graph of what each drive reads and writes, and whether it's active, idle or
    sleeping.
- **Versions**
  - The package lists are refreshed when the dashboard opens, at most every half hour, so updates like the one for
    ntfs-3g show up right after installing.
  - **Install all** and **Update all** do the downloads from GitHub first, one at a time, and then the apt packages
    together. A part that fails doesn't stop the others any more.
- **Activity**
  - Everything done on the site is in the log now: opening and editing files, uploads, downloads, drives, services, and
    every command typed in the Terminal with its time, folder and result. Commands typed inside another program, such as
    an SSH session to another machine, aren't recorded.
  - Each kind of entry has its own title and details. A new folder says "Directory Added", with its name, where it is,
    the system user it belongs to and when, instead of the device's name under every line.
  - The same wrong password from one device is one entry with a count. The log can be filtered by kind and searched.
  - Passwords and keys in commands show as dots where they can be recognised. A space in front of a command keeps all of
    it out of the log.
- **Files**
  - Files lists the newest first. On phones, each file and folder shows its owner and group with the permissions.
  - A file or folder you don't have permission to change can't be downloaded, zipped, compressed, extracted or copied
    either, until you unlock admin mode. The page asks for the admin password when you try. In a folder you do have,
    such files are left out and named. You can still open them to read.
  - An iPhone or iPad is asked for the original photo, so a PNG stays a PNG.
- **Partition Manager**
  - Partition Manager works out and changes partitions with parted only. It shows the free space of each Linux and FAT32
    partition large and in numbers, also when it isn't mounted.
- **SD Imager**
  - SD Imager is part of Pi-Manager now and no longer a separate download. It does the steps you'd do in GParted, with
    the same tools (parted for the partitions, resize2fs for the file system). A backup comes out at the size GParted
    gives: the smallest size its system can have plus exactly the free space you ask for, with nothing added on top.
  - The free space to leave can be none, one of a few sizes, or any amount you type.
  - New **Auto-expand** tab: adds "grow to fill the card on first boot" to an image and changes nothing else in it.
  - SD Imager is gone from the Versions card, and so is gdisk, which only it needed.
- **SSH**
  - New page: how SSH is set up and who can sign in, hardening with a recommended set, keys, and backups of the
    settings. Every change is checked by the SSH server first, backed up, and undone if nobody could sign in any more.
- **Settings**
  - New page: change your password, add people with their own name and password and choose what they may do, set the
    automatic sign-out (or turn it off), and choose whether a phone's screen stays on.
  - While you're signed in on a phone or tablet, its screen stays on.
- **Sharing**
  - A separate page for guests at `/pi-manager/share`, linked from the sign-in page. It shows only the folder you gave
    them and nothing else of Pi-Manager.
  - People can ask for access there with a name and password of their own. Nothing is made until you approve it under
    Settings > Users, where you also choose the folder. You can add guests yourself, or turn asking off.
  - Guests can look, download, and, if you allow it, upload files, create new ones and delete files. They can't edit,
    replace, rename or move anything, or change permissions. All of it is in Activity, with their name.
  - Their logins only work on that page. They aren't Linux users and can't be used for SSH, the Terminal or admin mode.
- **Setup**
  - Setup cleans up what older versions installed and this one doesn't use: the separate sdimager program (if it's the
    unchanged copy Pi-Manager installed) with its checksum, settings and temporary files, and old unfinished downloads.
    It says what it removed. Your files, backups, images and packages stay.

## 2.27.7 (Update all)

**Changes**

- **Versions**
  - When several updates are available, the Versions card has an **Update all** button (on the dashboard and in the full
    list). It updates everything in one go, one after another: packages, then Ventoy, SD Imager and ISOImager, and
    Pi-Manager itself always last, because its update restarts the site. If one of them fails, it stops there and the
    rest (Pi-Manager included) are left as they are. The pop-up lists what's updated and in which order. It replaces the
    old "Update all" for packages in the full list, which only covered packages.

## 2.27.6 (saving the password in the browser; SD Imager locks the system drive)

**Bug fixes**

- **Sign-in and admin mode**
  - Signing in lets the browser see straight away that it worked, so Safari offers to save the password right after you
    sign in, not when you open the next page. The sign-in page names its account more reliably for password managers.
  - The admin password is offered for saving under its own name ("pi-manager admin"), so a saved admin password no
    longer replaces the saved sign-in password (which made the browser ask again). Archive passwords aren't offered for
    saving.

**Changes**

- **SD Imager**
  - SD Imager no longer backs up the drive the Pi is running from (or any drive the system uses), the same lock as
    Partition Manager. A copy of a running system can come out inconsistent, because files such as logs and databases
    change while it's being read, and the image may then not start cleanly. To back up the Pi's own card, shut the Pi
    down and put the card in a USB reader on another Pi or computer.

## 2.27.5 (the drive the Pi runs from is locked; the copy warning in gold)

**Bug fixes**

- **Storage**
  - A copy of the Pi's card that has the Pi's boot files mounted from it right now is really locked now: the Pi-Manager
    service had let it be opened like a system drive.

**Changes**

- **Storage**
  - "A copy of the SD card … with the same partition IDs" is shown in the same gold as the matching IDs, with a warning
    sign, on the Storage page, in Partition Manager and in SD Imager's list.
- **Partition Manager**
  - The drive the Pi runs from, and drives the system uses, can no longer be changed at all: the extra unlock for
    changing their unused partitions is gone. Partition Manager still shows them, read-only (details, partitions, IDs,
    no buttons), and says why: changing the partitions of a running system can stop it from starting, and the Pi can't
    use a new layout while they're in use. Shut the Pi down and change its card from another computer. SD Imager can
    still back the card up live (that only reads it).

## 2.27.4 (download several files as one zip; details on their own lines; a partition list in Partition Manager)

**Bug fixes**

- **Files**
  - A download stopped part-way in admin mode no longer leaves an error trace in Pi-Manager's log.

**Changes**

- **Files**
  - Select files and folders and press **Download as zip** (next to Move and Copy, and in the ⋯ menu of a selected row)
    to get them in one .zip. A folder's ⋯ menu has **Download as a zip** too. The Pi makes the zip as it sends it, so it
    starts at once and nothing is stored on the Pi (the browser shows no total size for that reason). Folders go in with
    everything in them; files that are already compressed (photos, videos, archives) are stored as they are, the rest is
    compressed quickly. The same checks apply as for a single download: links are never followed, and in admin mode the
    root service reads the files. Links, special files and anything that can't be read are left out and listed in "Not
    included.txt" inside the zip. Two zips can be made at a time.
- **Partition Manager**
  - Partition Manager shows the drive's details as labelled lines (device, type, size, partition table, partitions,
    drive ID) instead of one long dotted line, and lists the partitions and free space under the bar, the way the
    Storage page does: name and device, file system and size, room used, where it's mounted. Picking a row picks it like
    the bar does (also with the keyboard), and the selected partition's details are one per line, IDs included.
  - On a phone, bar pieces too narrow for their words show just their colour; the list under the bar has the words.
- **General**
  - Details that were crammed onto one dotted line are on lines of their own everywhere else too: the drive pickers in
    SD Imager, ISOImager and Ventoy (device, type, partitions, then any note on its own line), the Storage page's drive
    details and partition rows, the Ventoy stick details, network interfaces and router forwards, the dashboard's
    network and disks, process details, the Versions list, the progress lines of SD Imager, ISOImager and Ventoy, and
    notification subtitles. A drive's or partition's IDs are one per line too.

## 2.27.3 (drive and partition IDs on the Storage page and in Partition Manager)

**Changes**

- **Storage**
  - The Storage page and Partition Manager show each drive's ID (its partition table's disk identifier) and, for each
    partition, its PARTUUID and its file system's UUID. An ID that another plugged-in drive also has is marked in amber
    with a warning sign, and pointing at it says which drive has it too (a copy of a card has the same IDs as the card,
    and the Pi can mix such drives up).

## 2.27.2 (a copy of the Pi's card can no longer take over its boot files)

**Bug fixes**

- **Storage**
  - A copy of the Pi's card (an SD card in a USB reader, say) has the same partition IDs as the card. If it's plugged in
    when the Pi starts, Raspberry Pi OS's fstab can mount the boot files (/boot/firmware) from the copy instead of the
    card, and kernel and firmware updates then go to the copy. Pi-Manager now checks every time it starts (so at every
    boot): when the boot files come from another drive than the one the Pi runs from, and that drive has the matching
    partition, it mounts them from there again, with the same options. It holds dpkg's locks meanwhile, so no update can
    be writing there, and leaves everything as it was if the folder is in use (it tries again for a few minutes) or the
    mount fails. If files on the copy's boot partition are newer than the card's, it says which and how to install them
    on the card. The copy's IDs are left as they are. `"boot_guard": false` in config.json turns this off.
  - That drive was shown as a "system drive". Only the drive holding / is the system drive now. The copy says plainly
    that the Pi runs from the SD card but has mounted its boot files from it, and Partition Manager names it "(boot
    files mounted from it)". A copy that isn't mounted gets a one-line note to unplug it before restarting the Pi, and
    SD Imager's drive list marks it as a copy.

**Changes**

- **Storage**
  - When the boot files do come from a copy, Notifications says so, with **Fix it**, and the copy's card on the Storage
    page has a button that does the same (admin). Nothing on that drive can be changed or written meanwhile (Partition
    Manager, SD Imager, ISOImager and Ventoy all refuse it).

## 2.27.1 (a copy of the Pi's card is no longer taken for the Pi's own drive, and network hiccups are retried)

**Bug fixes**

- **Versions**
  - A moment's network trouble on the Pi no longer ends an update or install straight away: checking GitHub for a new
    version, and every download, tries again a couple of times when a name can't be looked up or the connection fails. A
    download that's cut off goes on from where it stopped (or starts again if the server can't do that), keeps its
    percentage right, and is still checked against its checksums.
  - Network errors say what happened in plain words ("the Pi couldn't look up the server's address (its DNS didn't
    answer)", "the connection was cut off", "GitHub is turning away questions from this network for now") and that the
    Pi couldn't reach GitHub, instead of saying SD Imager or ISOImager couldn't be found. A failed check is asked again
    after 2 minutes instead of being kept for an hour.
- **Storage**
  - A drive holding a copy of the Pi's system (an SD card in a USB reader, say) could be shown everywhere as the drive
    the Pi starts from: "(system drive)" in Partition Manager, and locked or left out in SD Imager, ISOImager, Ventoy
    and Storage. A copy has the same partition IDs as the card, and the kernel's root= setting was matched by those IDs.
    Now what the running system has actually mounted decides (root= is only used when / isn't on a drive that can be
    seen), so only the real one is the system drive. A drive that's a copy of it gets a plain note instead: it has the
    same partition IDs as the drive the Pi starts from, so unplug it before the Pi restarts. A drive that only holds the
    mounted /boot/firmware now says the system uses it, not that the Pi starts from it.

**Changes**

- **SD Imager**
  - The SD Imager and ISOImager pages have a card at the top like Ventoy's: the version that's ready (and that it's the
    newest, or that a newer one is available, with **Update to x.y.z**), or that it isn't installed yet, with
    **Install**. When GitHub can't be reached, it says so there.
- **Notifications**
  - A message that comes again in Notifications shows once, moved to the top, with how many times it came.
  - SD Imager and ISOImager show the commands they run while they install or update in Notifications (**Show the
    output**), like apt: the request to GitHub, the download and its size, each checksum, and the install. Updating
    Pi-Manager and Ventoy shows them too, before setup's own output.

## 2.27.0 (updates show each step as it happens, and how much space add-ons take)

**Bug fixes**

- **Versions**
  - **Install all** failed when it included SD Imager or ISOImager together with apt packages, because their names were
    passed to apt as if they were packages.
  - The downloads for updating Pi-Manager, Ventoy, SD Imager and ISOImager may take up to 15 minutes on a slow
    connection (it was 2 minutes, which a big Ventoy download could run past).

**Changes**

- **Versions**
  - Every update and install from the Versions card (Pi-Manager, Ventoy, SD Imager, ISOImager and apt packages, one at a
    time or with **Install all**) shows the step it's on, live, both in Notifications and on that item's row in the
    Versions card: checking, downloading, checking the checksums, installing, restarting, done or failed. A download
    shows how much has arrived, with a percentage and a filling bar when the server says how big it is. apt's own
    progress is shown as it goes: downloading file n of m, then unpacking and setting up each package, with apt's
    percentage. **Install all** shows which item it's on, which are done and which are waiting their turn. The same
    steps show when SD Imager or ISOImager is installed from its own page, and on another device or after a reload.
  - Updating Pi-Manager itself follows the new setup's steps until it restarts Pi-Manager, then shows the restart while
    the page waits for the new version, and ends on the usual "installed" message and sign-out. A setup that stops
    before the restart now ends the update straight away with its exit code, instead of after a wait.
  - The Versions card shows roughly how much disk space each add-on that isn't installed would take: apt's own figure
    for packages, counting what each one needs, and the script's size on GitHub for SD Imager and ISOImager (Ventoy's
    size once set up is shown too). The bar under the list adds it all up (a package two add-ons share is counted once),
    shows the free space next to it, and warns when it wouldn't fit. A size that can't be worked out says so. The sizes
    are worked out on the Pi in the background and kept until packages change, and the install pop-up shows the size
    too. The bar now also shows when only one add-on is missing (**Install all** only appears when there are several).
- **ISOImager**
  - ISOImager is installed and updated from amec0e/ISOImager, its repository's own name.
  - ISOImager → **Create** has a picker instead of a single folder box: browse like the Files page and tick files and
    folders. A ticked folder takes everything in it (hidden files too); untick something inside it and the folder shows
    as partly picked. Each square shows whether it's empty, the whole item or only some of it, and the picker adds up
    how many files and how much space you've picked. The Pi checks every ticked path itself, with the same rules as the
    Files page (nothing outside the managed folder, no symbolic links, at most 1000 ticked items), and the ISO can't be
    saved inside what goes in it. One folder on its own works as before: its contents go at the top of the ISO, so an
    unpacked installer still boots, or tick **Put the folder itself in the ISO** to keep it as a folder. Several files
    and folders go at the top of the ISO under their own names; two ticked items with the same name (upper and lower
    case count as the same, as on Windows) are flagged before anything starts. Several items, or a folder kept as
    itself, need ISOImager 1.1.0 or later; with an older one the page says to update it from the Versions card.

## 2.26.1 (coloured service status and log, Changelog next to Update)

**Bug fixes**

- **Versions**
  - The "available" text for an update is easier to read in light mode.

**Changes**

- **Versions**
  - The dashboard's Versions card shows a **Changelog** button next to **Update** as soon as an update for Pi-Manager,
    SD Imager or ISOImager is known, without opening the full list first. It reads the changelog only when pressed. In
    the full list the button is called **Changelog** too (it was **Changes**).
- **Services**
  - Processes → Services → **Status and recent log** is coloured like a terminal: the state green when it's running, red
    when it failed and amber while it starts or stops, exit codes green or red, times and host names dimmed, and each
    log line red when it reads like an error or amber when it reads like a warning. It reads well in light and dark
    mode. The log is still shown only as text: any colour codes or control characters in it are dropped.

## 2.26.0 (ISOImager: write, check, make and back up ISO files)

**Bug fixes**

- **Notifications**
  - Notifications and Activity call SD Imager and ISOImager by their names (an **Install all** that included SD Imager
    didn't name it in Activity), and their installs, Ventoy's and Pi-Manager's own updates say **Show the output**
    rather than "Show apt's output", since that output isn't apt's.

**Changes**

- **Versions**
  - The Versions card has an **ISOImager** row with its version and a **Changes** button, and lists the packages
    ISOImager can use (wimtools, xorriso, mtools, isolinux, genisoimage, GnuPG, GNU ddrescue) as optional add-ons.
    Activity logs ISOImager jobs and installs, with a **Changelog for x.y.z** button for updates.
- **ISOImager**
  - New **ISOImager** page in the menu, with four tabs. It runs ISOImager (`isoimager`), installed from amec0e/isoimager
    the same way as SD Imager: from the page, the Versions card or **Install all**, checking `linux/isoimager` and
    `VERSION` against GitHub's checksums before it goes in `/usr/local/sbin/isoimager`.
  - **Write**: puts a Linux or Windows installer ISO on a USB stick, optionally checked against a published SHA-256 or
    checksum file first, and read back and compared afterwards. A Windows stick starts on UEFI PCs only (all Windows 11
    PCs and nearly all Windows 10 ones), not on old BIOS PCs, and starting real Windows Setup from one hasn't been
    tested yet.
  - **Verify**: checks an ISO against a checksum, a checksum file, or a signed checksum file with the publisher's key
    and fingerprint, can check the files inside it, and can compare it with a stick written earlier.
  - **Create**: makes an ISO from a folder, bootable when the folder has boot files. On a Raspberry Pi a GRUB-based ISO
    made here starts from a DVD or on UEFI, but gets no BIOS boot code for USB sticks.
  - **Back up**: copies a CD or DVD to an ISO, read twice and compared, with a rescue mode for scratched discs.
  - Drives get the same protection as SD Imager: the drive the Pi starts from and drives the system uses are never
    offered, erasing a stick asks you to type its name, and each job asks for the admin password once. Jobs show their
    steps and progress, can be stopped, and appear under Notifications. New ISOs and their `.sha256` files belong to the
    owner of the folder they're saved in.
- **Setup**
  - The uninstaller removes ISOImager only when it's the unchanged copy Pi-Manager installed (its checksum is kept in
    `conf/isoimager.sha256`).

## 2.25.0 (Activity flags anything from outside your local network)

**Changes**

- **Activity**
  - Every entry says where it came from: **Local network**, or **Outside your local network**. Pi-Manager only lets
    local networks in, so an outside address shouldn't appear; if one does, its row gets a red **from outside** tag, and
    if it worked (a sign-in, say) the whole entry turns red with a warning saying what to check. This is checked for
    each entry on its own, so it still works if the LAN-only rule were ever got round. Older entries are checked from
    their address too.
  - Outside addresses no longer get a reverse DNS lookup for their host name, since that would ask a name server their
    owner may run.

## 2.24.1 (the activity log shows when the admin password was accepted)

**Bug fixes**

- **Versions**
  - What's new (the **Changes** button on the Versions card, and the new **Changelog** buttons) joins each point back
    into one paragraph, so it wraps to the width of the box instead of breaking every line in two on a phone.
- **Activity**
  - A change made with a one-change admin unlock (the password pop-up, used for updates, partition changes, SD Imager
    and Ventoy) said **Admin mode: No**, because the unlock had already ended when the entry was written. It now says
    **Yes: the admin password was accepted for this one change**, and the **admin** tag shows. Changes made while admin
    mode was unlocked for 10 minutes say so too. Only that the password was accepted is kept, never the password.
    Entries logged before 2.24.1 are left as they are.

**Changes**

- **Activity**
  - An update of Pi-Manager or SD Imager has a **Changelog for x.y.z** button in its details that shows what that
    version changed. The same button is on finished and running Pi-Manager and SD Imager updates under Notifications.
  - The **Device** line ("This device" or "Another device or browser") is replaced by **Device type**: iPhone, iPad,
    Android phone, Android tablet, Windows PC, Mac, Chromebook, Linux PC or Unknown. It uses the user agent, the
    platform and mobile hints Chromium browsers send, and whether the page has a touch screen, so an iPad whose Safari
    says it's a Mac shows as an iPad. It's only a label. **Browser** shows just the browser now. Older entries show what
    their browser text supports (a Mac there is "Mac or iPad"). The **This device** tag on the row stays, for changes
    made in your current sign-in.

## 2.24.0 (choose the port, and a certificate your devices can trust)

**Bug fixes**

- **Setup**
  - A re-run suggests the port Pi-Manager has now. Before, a re-run that didn't keep the settings could take a port that
    something else was using.
  - The self-signed option makes a proper server certificate now (not a CA certificate), valid 825 days, so Firefox lets
    you accept it. Before, openssl's default made it a CA certificate, which Firefox refuses as a site's own
    (SEC_ERROR_CA_CERT_USED_AS_END_ENTITY). An older one is replaced when you choose self-signed again (with `--https`,
    or a re-run that doesn't keep the settings), and any self-signed one when it has under 60 days left.

**Changes**

- **Setup**
  - Own-port mode can use a small certificate authority (CA) made just for this Pi instead of a self-signed certificate.
    Install its certificate once on a phone or PC and the browser stops warning. The sign-in page links to
    `/pi-manager/certificate`: the download, its SHA-256 fingerprint (setup prints the same one) and the steps for
    iPhone and iPad, Android, Windows, Mac and Linux. The CA's key is root-only and never served, and the CA can only
    vouch for this Pi's names, its addresses and the allowed networks. Pi-Manager's certificate lasts 825 days, and
    setup makes a new one when it's near its end or the Pi's address changed.
  - In shared mode, when your HTTPS certificate is signed by your own certificate authority, setup offers to put that
    CA's certificate on the same page. Only the public certificate is copied, and your files are only read.
  - Setup's port question checks the port properly: one that another program, another site or any file lighttpd's config
    includes already uses is refused and says what uses it, and so are ports browsers won't open. If 8443 is taken, the
    next free port is suggested.
  - New `sudo bash setup.sh --https`: change only where Pi-Manager lives, its port and its certificate. Everything else
    and both passwords are kept.
  - Updates keep the port and the certificate you have. Installs from before 2.24.0 keep their self-signed certificate.
    Setup never switches your other sites to HTTPS and never changes your certificates.

## 2.23.0 (SD Imager only from its GitHub repository)

**Changes**

- **SD Imager**
  - SD Imager no longer comes in Pi-Manager's zip. Installing it (Versions card, **Install all**, or the SD Imager page)
    downloads the newest version from amec0e/SDImager, checks `linux/sdimager` and `VERSION` against GitHub's checksums,
    and installs it to `/usr/local/sbin/sdimager`. The first install needs the Pi to be online; when GitHub can't be
    reached, the page says so and nothing is installed.
  - A copy you already have keeps working, and updates only ever install a newer version. Setup removes the old copy
    from the app folder (`tools/sdimager`).
- **Setup**
  - The uninstaller still only removes SD Imager when it's the unchanged copy Pi-Manager installed: Pi-Manager now keeps
    its checksum in `conf/sdimager.sha256` (setup records it for a copy installed from an older zip).

## 2.22.9 (Ventoy gets its own page, Image Writer is gone)

**Changes**

- **Storage**
  - A drive's menu offers **Restore a Pi image to it (SD Imager)** instead of "Write an image to it".
- **SD Imager**
  - **Image Writer** is removed. Raspberry Pi images (`.img`, `.img.xz`, `.img.gz`, `.img.zst`) go on a card or USB
    drive with SD Imager's **Restore**, which also reads the drive back and checks it. ISO files go on a Ventoy stick.
    The Pi no longer offers the `image/start` and `image/inspect` requests.
- **Ventoy**
  - **Ventoy** is its own item in the menu, under Drives (after SD Imager), instead of the second mode of Image Writer.
    Everything on it works as before: download or update Ventoy, install or update a stick, its progress and output.
  - An old link or bookmark to Image Writer (`#imgw`) opens the Ventoy page. The Versions card's Ventoy line and setup
    point to the Ventoy page.

## 2.22.8 (router check runs by itself)

**Bug fixes**

- **Network**
  - "Nothing public" no longer asks you to check your router once the check has answered (before, it kept asking when no
    router answered).

**Changes**

- **Network**
  - The Router (UPnP) check runs by itself when you open Network with the Firewall tab showing, when upnpc is installed.
    It runs once per visit (not on every refresh of the page), and not again if it ran in the last 2 minutes. **Check
    again** still asks the router afresh. While it runs, "Nothing public" says it's checking.
- **SD Imager**
  - SD Imager says on its page that it works with USB drives as well as SD cards (sticks, and SSDs or disks in a USB
    case). Only the wording changed.

## 2.22.7 (clearer Changes when a changelog is behind)

**Bug fixes**

- **Versions**
  - **Changes** now says so when a repository's CHANGELOG.md is there but lists no versions (empty, or no `## x.y.z`
    headings), instead of showing an empty list under "You have the newest".
  - When a newer version is out but its changelog doesn't list it yet, **Changes** says that, and shows the latest
    changes it does have, instead of "You have the newest".

## 2.22.6 (SD Imager from its linux folder)

**Changes**

- **SD Imager**
  - SD Imager updates from GitHub now take the script from `linux/sdimager` in amec0e/SDImager (the repository moved it
    there; there's no copy at the top any more). The `VERSION` file is still read from the top of the repository. Both
    are checked against GitHub's checksums as before, and the script's own version must still match the VERSION file and
    the version you chose.
  - The update's log names the tree of main it came from, and the confirm dialog says where the script comes from.

## 2.22.5 (one-time unlocks, SD Imager from GitHub, changelog)

**Bug fixes**

- **SD Imager**
  - SD Imager 1.1.2: a backup of a card with a GPT partition table writes the backup table at the end of the image
    (before, it stopped with "no MBR (dos) or GPT partition table found").
- **Sign-in and admin mode**
  - The admin password pop-up (for one change) now ends on the Pi itself as soon as the job it started is running
    (writing an image, Ventoy, SD Imager jobs, Apply, installs and updates on the Versions card), not only when the page
    locks it.

**Changes**

- **Versions**
  - **Changes** in the Versions card now shows this changelog in the page: the versions newer than yours, or the newest
    few. It's read as a plain file, so GitHub's limit of 60 API questions an hour doesn't apply.
  - Fewer GitHub API questions: an update asks the API once (for the list of files and their checksums) instead of
    twice, and downloads from codeload. The Ventoy check uses the releases page first.
- **SD Imager**
  - SD Imager is now checked against the `VERSION` file on the main branch of its own repository, amec0e/SDImager, as
    well as the copy that comes with Pi-Manager. A newer one is installed from GitHub, with its `sdimager` script and
    `VERSION` checked against GitHub's checksums. The VERSION file, the script's own version and the one you chose must
    all agree. The copy in Pi-Manager never replaces a newer one.
- **Sign-in and admin mode**
  - System drives are unlocked for one change at a time instead of 10 minutes. Changes to the drive the Pi runs from are
    lined up without a password; Apply asks for it, for those changes only. A live backup asks for it for that one
    backup. The unlock ends as soon as the Apply or backup starts, and the job carries on to the end. Admin mode that
    was already on for 10 minutes carries on afterwards. Reading a system drive's flags needs no unlock.

## 2.22.4 (clearer Activity, warnings in red)

**Bug fixes**

- **Activity**
  - Long names wrap instead of pushing the page sideways on phones.

**Changes**

- **Activity**
  - Each entry is one short row; tap it to open the details on their own lines (host name, IP address, browser, device,
    admin mode, result).
  - "Signed in" is now "Successful sign-in".
- **General**
  - Dialogs, drive confirmations, tips and the partition list show their warnings (what's lost, what stops, what can't
    be undone) in red. The wording is unchanged.

## 2.22.3 (update finish, host names)

**Bug fixes**

- **Versions**
  - The page's files load with the version in their address, and a page a phone kept in memory checks the version when
    you come back to it, so nobody stays on the old version's page.

**Changes**

- **Versions**
  - After an update, "Pi-Manager X is installed" shows on the page you were on, with just OK. OK signs you out and
    reloads to the new version's sign-in page.
- **Activity**
  - Activity shows each device's host name (from your network's reverse DNS) next to its address.

## 2.22.2 (Activity in the menu, sign out after updates)

**Changes**

- **Activity**
  - Activity has its own place in the menu, under Dashboard. The dashboard is one page again.
- **Sign-in and admin mode**
  - A new version signs everyone out, so every device signs in again on a freshly loaded page.

## 2.22.1 (Check again asks GitHub now)

**Bug fixes**

- **Versions**
  - **Check for updates** and **Check again** always ask GitHub at that moment instead of reusing an answer from up to
    an hour before.

## 2.22.0 (Notifications and the Activity log)

**Changes**

- **Activity**
  - A log kept on the Pi of every change made from Pi-Manager, every sign-in, wrong password and admin unlock. Pages of
    25, 50 or 100, with the log's size. Only admin mode can clear it.
- **Notifications**
  - Nothing pops up in the bottom-right corner any more: every message goes to the top-bar panel, now called
    **Notifications**.

## 2.21.1 (update check without releases)

**Changes**

- **Versions**
  - The update check reads the `VERSION` file on the main branch, so no GitHub releases are needed.
  - Updates check every file against GitHub's list of checksums for that version.

## 2.21.0 (the pi-manager names)

**Changes**

- **Versions**
  - Update Pi-Manager from the Versions card, with every setting kept.
- **General**
  - The project is now Pi-Manager: it lives at `/pi-manager/` and in `/var/www/html/pi-manager`. The old address
    forwards to the new one, and setup moves an older install over by itself.
