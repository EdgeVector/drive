# LastDrive compatibility

LastDrive 0.0.29 requires App API 6 and People `^5.0.0` (People is used from M2
for shared folders and Org team drives). LastDrive stays off until `lastdrive setting on`. With it
off, no drive database is created. Turning it on creates one personal drive
database. A second device that already holds that database adopts the same id.
`lastdrive drive show` opens that same database again after a node restart.
`lastdrive pin FOLDER --db DB` records a per-device pin under the app data
directory and downloads that folder's published files, including subfolders.
A FolderLink pin follows the shared or team-drive database. Pinning a parent
folder also downloads files in FolderLinks under that folder. `lastdrive unpin`
clears the pin and leaves placed exports as a cache. `lastdrive pinned` lists
pins on this device. Listing a pinned database downloads files that arrived
after the pin and skips a file whose current version is already placed;
LastDrive has no follower process of its own. An explicit pin still checks
size and SHA-256.
`lastdrive usage` shows the logical size of current files from LastDB
`file.size`, per folder and in total, for the personal drive and each shared
folder or team drive. Old versions and trash are not counted. A chunked file
counts in full. `on_device_bytes` counts that size only when LastDB reports
`file.local` on this device. Snapshot staging copies are not added again.
A linked database is counted once when two visible folders point at it.
A share this node can no longer read is listed as unavailable and left out
of the total; the personal drive and other readable shares still report.
`lastdrive folder create` and `lastdrive folder list` replay DriveAction
records into the current tree. Name and parent are separate fields; each
keeps the write with the highest action id. A move that would put a folder
inside itself stays pending until it becomes valid, and is otherwise undone
and shown by `lastdrive activity list`. `lastdrive file add` copies the source
into a private snapshot under the app data directory, then stores that
snapshot as a FileVersion with its attached file, and a preview of at most
65536 bytes in inline_file. Files up to 33554403 bytes attach as one blob.
Larger files up to 268435456 bytes use LastDB's native 16 MiB chunking when
the node has `LASTDB_FILE_CHUNKS=1`. When that setting is off, add is refused
with a plain line that names `LASTDB_FILE_CHUNKS=1`. Over 268435456 bytes is
refused with LastDB's limit. LastDrive 0.0.24 lists and downloads a chunked
file written by this version; its record fields stay the same. When LastDB
refuses a call with `needs_upgrade`, LastDrive prints one line that names the
database that refused the call, including a shared folder reached from another
`--db`, and says to update LastDB. It does not print the HTTP status. LastDrive does no splitting of its own. The
FileVersion range id and the `add_file` action id are the same value.
`lastdrive file replace`
writes another FileVersion and a `replace_contents` action that share one
version id, in one LastDB write, and records the expected base version on that
action (the current published version, or `--version`). Among replaces from
the same base, the highest action id keeps the original name; every other
replace becomes a conflict copy named
`stem (conflict YYYY-MM-DD HHMM xxxx).ext` from the losing action id. Older
`replace_contents` actions without `expected_version` keep last-writer-wins.
A FileVersion is current on the original file only after that contents action
is present and did not lose a same-base conflict. LastDB links the attached
path, so a successful add or replace keeps the snapshot. A failed write
removes the snapshot only after confirming that FileVersion was not written.
`lastdrive folder list` shows those thumbnails without reading the attached
file. `lastdrive file get` downloads the current version and checks size and
SHA-256, placing only that version's attached file. When LastDB lists
`transfersProgress`, `lastdrive transfers` lists active uploads and
downloads, `file add --wait` follows the background upload on stderr, and
`file get` or a pin download prints progress while a transfer row is active.
JSON replies stay unchanged. A node that does not list that operation prints
no progress lines, and `transfers` says progress needs a newer LastDB. `lastdrive file open`
opens text, images, and PDFs the same way: it checks size and SHA-256, prints
UTF-8 text, and writes an image or PDF to `--out`. Any other type is refused
before the attached file is fetched, so the caller uses `file get`. A second
device lists names from the actions and FileVersion records without fetching
attached files, and downloads only when a file is opened. `lastdrive version
list` lists every published version sorted by version id. `lastdrive version
get` opens one older version. Only a write grant can attach files. `lastdrive
trash put` marks a folder or file trashed. `lastdrive trash restore` clears
that mark. A restored item returns to its parent when that parent is live, and
shows at the drive root when the parent is trashed or deleted forever.
Restoring the parent later does not move the item back. Trashing a folder is
one action; its children hide with it and return when the folder is restored.
`lastdrive trash purge` deletes a trashed item forever and refuses a live
item. Purging a folder also removes every descendant still under it and those
files' version records. Trash keeps items until they are deleted forever.
`lastdrive share create --name NAME` asks People to create one shared database
per shared folder (`people db create NAME --app lastdrive`), places LastDrive
schemas there, writes one root `create_folder` named NAME in that database,
and places a FolderLink folder of the same name at the personal drive root.
`lastdrive share create --folder ID` copies a live personal folder and every
published file version into a new shared database, keeps the private folder and
its trash unchanged, and writes the FolderLink only after every copied hash
matches. Copied versions keep a separate local snapshot so the personal
originals stay readable. A shared snapshot is written atomically. When NAME is already at the personal root, the link
is named `NAME (shared)` within the 128-character name limit; if that name is
taken too the command refuses. A retry finds the same unfinished shared
database from local progress, including the personal-root link folder. That
database is unpublished until the FolderLink exists, so the retry clears every
DriveAction, FileVersion, attached file, and namespaced snapshot LastDrive
wrote there, then copies the current live private source again. A FolderLink
anywhere in the personal drive, including one moved off the root, means the
database is already published and the retry does not clear it. A copied
conflict copy keeps its current name and parent. An older add whose FileVersion id differs from the
`add_file` action is copied under that FileVersion id. A conflict copy stays in
the shared folder when its original file has moved out; the original's other
private versions are not copied. A conflict replace is copied only when its conflict copy is still a live file
inside the shared folder. A trashed or purged conflict copy stays out of the
shared database, including shared trash. Each copied FileVersion keeps the source record's `file_media_type`.
Purging a shared copy removes that shared snapshot and any older unscoped
snapshot for a version this purge deleted, and leaves the private original
readable, including a personal replacement snapshot that has not published a
FileVersion yet. A file added or replaced in the shared database keeps its
snapshot under that database. `lastdrive folder list` on the personal drive shows that folder,
and listing it follows the FolderLink and shows the shared database root.
Pairing copies shared databases that already exist. A second device paired
after the shared folder exists can list that folder through the FolderLink.
Creating, adding, or moving an item into that FolderLink folder is refused;
open the shared database with `--db NAME` and write there. It grants nobody.
`lastdrive share accept` places a FolderLink at the member's personal drive
root after the shared database arrives (additive display only; grants are
unchanged). When the preferred name is taken it uses `NAME (shared)` within
the 128-character limit and refuses if that is taken too. Existing members may
keep using `--db`. `lastdrive team create --name NAME` asks People for an Org
database (`people db create NAME --org`), attaches LastDrive
(`people db attach-app`), publishes optional FolderLink `kind=team` for
members, writes a root folder, and places a team FolderLink in My Drive. The
creator owns that team drive. `lastdrive team open --name NAME` links an Org
database only when this node is its publisher. Members join with
`share grant` / `share accept`; there are no member-created sibling drives.
`lastdrive team list` lists team FolderLinks. Writers need the write role to
attach files on a shared folder or team drive; org admins do not get write
automatically. Older LastDrive versions ignore FolderLink.kind.
`lastdrive share remove FOLDER --person NAME` is owner-only. It asks People to
stop renewing that person's grant. Access ends at the current grant end; there
is no revoke. The command prints `access ends at ...` and that renewal has
stopped. `share members` shows `access_until` and `pending_end` while that
period remains. Files the member already downloaded stay on their device. The
member's FolderLink stays in My Drive. Listing or opening the shared folder
after the end fails with one line: `access to FOLDER ended on DATE`. Optional
FolderLink.access_until stores that UTC date; older LastDrive versions ignore
it.
`lastdrive share link FOLDER --out FILE` is owner-only and shared-folder only.
It asks People for public read (`grant set DB any --role read`) and writes a
Deliver consent file (`invite --open`). The link is the live shared folder.
Readers use the same `share accept`. Links last until ended, on People's
default grant length; a later default length can be added in one place with
no new flag. `lastdrive share link-end FOLDER` stops renewing public read
(`grant remove DB any`) and prints when access ends and that renewal has
stopped. `share members` shows the public read entry when it is present.
These commands need People 5.7.1 or newer. On older People they refuse with
one line: `needs People 5.7.1 or newer`. Other commands keep working.
`lastdrive file move FILE_ID --db SOURCE --to-db DEST [--parent DEST_PARENT]`
copies one live file's published versions into another drive database, checks
every hash, then trashes the original. Move works in both directions between
the personal drive and a shared folder. The destination keeps the same file id
and each version's stored media type. A destination parent that already has
that name is refused with a message to rename first. A destination that already
holds that file id live, or only in trash, is refused unless local progress
marks an unfinished move of that same file. An interrupted move leaves the
source file live. A retry clears any unfinished destination copy of that file
and copies the current source again, including after the source was renamed.
If the source history or name changes before the original is trashed, the move
stops and leaves the source live. A conflict copy moves with the same file id. Returning a purged original
keeps a live conflict copy's birth version and the actions that still make
that copy a loser.
After that id was purged on the destination, the prior delete-forever stays and
the copied add uses a new action id so the same version ids publish again.
Same-database moves stay on `action write --action move`. Existing personal
folders stay unchanged. The app
is experimental. Increment the minor version on an incompatible change and the
patch version on a compatible fix.

Preserve the DriveAction, FileVersion and FolderLink schema names and primary
keys. DriveAction is HashRange: drive, then a time-ordered action id.
FileVersion is HashRange: file id, then version id, with `file_required`.
FolderLink is Hash: folder id, with optional `kind` (`team` for Org team
drives). LastDrive adds its own schemas and databases and
changes nothing in how existing databases sync. New record fields are optional
additions, so older LastDrive versions keep working.

`lastdb-app.json` supplies the app version. The SDK revision has an independent
lifecycle. Keep older releases available to nodes that serve their API.
