# LastDrive compatibility

LastDrive 0.0.1 requires App API 6 and People `^5.0.0` (People is used from M2
for shared folders). The command line for folders, files, versions and trash is
still landing. The app is experimental. Increment the minor version on an
incompatible change and the patch version on a compatible fix.

Preserve DriveAction, FileVersion and FolderLink schema names and primary keys
once they are declared. LastDrive adds its own schemas and databases and changes
nothing in how existing databases sync. New record fields are optional
additions, so older LastDrive versions keep working.

`lastdb-app.json` supplies the app version. The SDK revision has an independent
lifecycle. Keep older releases available to nodes that serve their API.
