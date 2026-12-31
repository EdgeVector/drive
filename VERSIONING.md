# LastDrive compatibility

LastDrive 0.0.3 requires App API 6 and People `^5.0.0` (People is used from M2
for shared folders). `lastdrive drive create`, `lastdrive action write` and
`lastdrive action show` create a drive database and round-trip one DriveAction.
The command line for folders, files, versions and trash is still landing. The
app is experimental. Increment the minor version on an incompatible change and
the patch version on a compatible fix.

Preserve the DriveAction, FileVersion and FolderLink schema names and primary
keys. DriveAction is HashRange: drive, then a time-ordered action id.
FileVersion is HashRange: file id, then version id, with `file_required`.
FolderLink is Hash: folder id. LastDrive adds its own schemas and databases and
changes nothing in how existing databases sync. New record fields are optional
additions, so older LastDrive versions keep working.

`lastdb-app.json` supplies the app version. The SDK revision has an independent
lifecycle. Keep older releases available to nodes that serve their API.
