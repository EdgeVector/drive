# LastDrive

**A file drive on LastDB. Folders, files, versions and trash, on your devices.**

A [LastDB](https://lastdb.com) app. LastDB lets you build collaborative apps without running infrastructure.

[All apps](https://lastdb.com/apps) · [Install LastDB](https://lastdb.com/docs/install) · [Build an app](https://lastdb.com/developer)

LastDrive keeps personal and shared files in LastDB databases. This repository
is a Python command line first (`src/`). A desktop window comes later. LastDrive
declares its own schemas and does not change how existing LastDB databases sync.

## Run it locally

From this checkout (with [LastDB](https://github.com/EdgeVector/lastdb) installed):

```sh
lastdb dev check
lastdb dev up
lastdb dev exec owner -- lastdb app install --from-checkout /path/to/people --accept-install
lastdb dev exec owner -- lastdb app install --from-checkout . --accept-install
lastdb dev exec owner -- lastdb app run lastdrive lastdrive check
lastdb dev exec owner -- lastdb app run lastdrive lastdrive setting show
lastdb dev exec owner -- lastdb app run lastdrive lastdrive setting on
lastdb dev exec owner -- lastdb app run lastdrive lastdrive drive show
lastdb dev exec owner -- lastdb app run lastdrive lastdrive folder create --db lastdrive --name Notes
lastdb dev exec owner -- lastdb app run lastdrive lastdrive folder list --db lastdrive
lastdb dev exec owner -- lastdb app run lastdrive lastdrive share create --name SharedNotes
lastdb dev exec owner -- lastdb app run lastdrive lastdrive folder list --db lastdrive
lastdb dev exec owner -- lastdb app run lastdrive lastdrive folder list --db SharedNotes
lastdb dev exec owner -- lastdb app run lastdrive lastdrive --help
```

`lastdb dev check` validates the manifest on a temporary local node and
installs this checkout there. `lastdb dev up` starts a loopback relay and an
owner node. No cloud account is required. LastDrive depends on People, so
install People from a checkout before LastDrive. LastDrive stays off until
`lastdrive setting on`. Installing it creates no drive database. Turn it on
from an unbound app socket, with no `--db` on `lastdb app run`.
`lastdrive drive show` opens that same personal drive again after a restart.
`lastdrive folder list` rebuilds the current tree from the DriveAction
records. A move that would nest two folders inside each other is undone.
`lastdrive file add` snapshots a local file and stores a preview of at most
65536 bytes in inline_file. Files up to 33554403 bytes attach as today. Larger
files up to 268435456 bytes use LastDB's native 16 MiB chunking when this
device's node has `LASTDB_FILE_CHUNKS=1`; otherwise add is refused with a plain
line that names that setting. Over 268435456 bytes is refused with LastDB's
limit. LastDrive does no splitting of its own. LastDrive 0.0.24 can list and
download a chunked file from the same drive. When LastDB refuses a folder
because this device needs a newer LastDB, the command prints one line that
names the folder whose call was refused and says to update LastDB. `lastdrive file replace` adds
another FileVersion for the same file and records the expected base version.
Concurrent replaces from the same base keep the highest action id on the
original name and save every other edit as a conflict copy. `lastdrive version
list` lists published versions, and `lastdrive version get` opens one.
`lastdrive folder list` shows those thumbnails without downloading the full
files. `lastdrive file get` downloads the current version from the path LastDB
placed, checks size and SHA-256, and copies without loading the whole file.
When the node advertises transfer progress, `lastdrive transfers` lists active
uploads and downloads, `file add --wait` follows the background upload on
stderr, and `file get` or a pin download prints progress while a transfer row
is active.
`lastdrive file open` opens text, images, and PDFs after that same check: text
is printed, and an image or PDF is written to `--out`. Other types are
refused; use `file get`. A second device lists names before any file is
downloaded, and an opened file matches its hash. `lastdrive trash put`,
`restore`, `list`, and `purge` trash an item, restore it, list trash, and
delete a trashed item forever. A restore returns the item to a live parent, or
to the drive root when that parent is gone. `lastdrive share create --name
NAME` asks People to create one shared database per shared folder, writes the
first root folder there, and places a FolderLink folder of that name at the
personal drive root. `lastdrive share create --folder ID` copies a live personal
folder and its published versions into a new shared database, leaves the private
copy and trash in place, and writes the FolderLink only after every hash
matches. A conflict copy is copied even when its original file has moved out of
that folder. When the folder name is already at the personal root, the link is
named `NAME (shared)`. `folder list` on the personal drive shows the link, and
listing it follows into the shared database. `share accept` also places a
FolderLink in the member's My Drive. `lastdrive share remove FOLDER --person
NAME` stops renewing that person's grant (owner only). Access ends at the
current grant end; there is no revoke. `share remove` prints when access ends
and that renewal has stopped. `share members` shows each `access_until` date
and a pending end after remove. Files the member already downloaded stay on
their device. Their FolderLink stays in My Drive; listing or opening the
shared folder after the end fails with `access to FOLDER ended on DATE`.
`lastdrive share link FOLDER --out FILE` writes a Deliver consent file for
public read on a shared folder (owner only). The link is the live folder.
`share accept` is the same command for that file. Links last until ended, on
People's default grant length. `lastdrive share link-end FOLDER` stops
renewal and prints when access ends. `share members` shows the public read
entry when a link is present. These commands need People 5.7.1 or newer.
`lastdrive team create --name NAME` creates an Org team drive through People,
attaches LastDrive, and links it with FolderLink `kind=team`. `team open`
links an Org database only for its publisher; members join with `share grant`
/ `share accept`. Writers need write to attach files. Pairing copies shared
databases that already exist, so a second device paired after the shared
folder exists can list that folder. A create, add, or move into that link
folder is refused; write in the shared database with `--db NAME`. It grants
nobody. `lastdrive file move FILE_ID --db SOURCE --to-db DEST` copies a live file
into another drive database, checks every hash, then trashes the original, in
both directions between the personal drive and a shared folder. An interrupted
move leaves the original in place. Existing personal folders stay unchanged.
`lastdrive --help` lists the commands. The schemas are DriveAction, FileVersion
and FolderLink.

## M2: shared folders through People

Share a folder, give people a role, move a file, open a team drive, hand out a
read-only link, and end access. Run these after LastDrive is on. People must be
installed. Read-only links need People 5.7.1 or newer.

```sh
lastdb dev exec owner -- lastdb app run lastdrive lastdrive share create --name SharedNotes
lastdb dev exec owner -- lastdb app run lastdrive lastdrive share grant SharedNotes --person Writer --role write --out writer.consent
lastdb dev exec owner -- lastdb app run lastdrive lastdrive share members SharedNotes
lastdb dev exec owner -- lastdb app run lastdrive lastdrive share remove SharedNotes --person Writer
lastdb dev exec owner -- lastdb app run lastdrive lastdrive share link SharedNotes --out shared.consent
lastdb dev exec owner -- lastdb app run lastdrive lastdrive share link-end SharedNotes
lastdb dev exec owner -- lastdb app run lastdrive lastdrive team create --name Studio
lastdb dev exec owner -- lastdb app run lastdrive lastdrive team open --name Studio
lastdb dev exec owner -- lastdb app run lastdrive lastdrive team list
lastdb dev exec owner -- lastdb app run lastdrive lastdrive file move FILE_ID --db lastdrive --to-db SharedNotes
```

The member accepts a grant or a link with the same command, using the owner's
node key:

```sh
lastdb app run lastdrive lastdrive share accept writer.consent --from OWNER_NODE_KEY
```

`share create` makes one shared folder and shows it in My Drive. `share grant`
gives a saved contact read, submit, or write. Only write can attach files.
`share accept` joins that folder and places a FolderLink in the member's My
Drive. `share members` lists who has access, including the public read entry
when a link is present. `share remove` stops renewing one person's grant;
access ends at the current grant end, and files already downloaded stay on
their device. `share link` writes a read-only Deliver consent for anyone who
receives the file. `share link-end` stops renewing that public read and prints
when access ends. `team create` makes an Org team drive and links it in My
Drive. `team open` links an Org database this node already publishes.
`team list` shows those team links. `file move` copies one file into another
drive database, checks the hash, then removes the original from the source.
`pin` keeps a folder's files on this device for offline use, including files in
FolderLinks under that folder; `unpin` clears that promise and leaves exports as
a cache; `pinned` lists the folders. A later listing downloads files that
arrived after the pin and leaves an unchanged placed file unread.
`usage` shows the logical size of current files from LastDB, per folder and in
total, including each shared folder and team drive. Old versions and trash are
not counted. It also shows bytes LastDB reports on this device. A linked
database is counted once. A share this node can no longer read is listed as
unavailable and left out of the total.

## Layout

| Path | Purpose |
| --- | --- |
| `lastdb-app.json` | App manifest (`app_id` lastdrive, App API 6, DriveAction / FileVersion / FolderLink). |
| `lastdb-python-sdk.json` | Pins the generated LastDB Python client. |
| `src/` | Command line entrypoint and modules. |
| `ci/proof.py` | Static checks, plus the disposable-node M1 story on two devices and the M2 shared-folder, roles, team-drive, and grant-removal proofs across parallel shards: off creates no drive database, on creates one, write one action, restart, rebuild the folder tree, create MoveBox, pair a second local device, replay crossed moves, round-trip files, list thumbnails, list three versions, resolve offline conflict copies in any arrival order, trash and restore, delete forever, open text, images and PDFs after listings appear without downloading, require the same tree on both devices, ask People to create one shared folder database with a FolderLink in My Drive on both devices, copy a live personal folder with subfolders and versions into a shared database with matching hashes, move a file both ways between personal and shared with matching hashes, prove RolesBox grants, prove an Org team drive with a writer FolderLink and file add, prove share remove still readable until the grant end and refused after it, prove a Deliver link for an accountless reader, prove the short M2 story across a shared folder, team drive, roles, move, link, and removal, prove a 100 MiB file round trip with LastDB chunking on the writer only, prove pin/unpin offline keep-on-device with a chunked file, prove usage matches synthetic files with snapshot staging off and on, and stop. |
| `.github/workflows/` | `ci-required` and the shared app CI callers. |
