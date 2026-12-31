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
lastdb dev up
lastdb dev exec owner -- lastdb app install --from-checkout . --accept-install
lastdb dev exec owner -- lastdb app run lastdrive lastdrive check
lastdb dev exec owner -- lastdb app run lastdrive lastdrive --help
```

`lastdb dev up` starts a loopback relay and an owner node. No cloud account is
required. `lastdrive --help` lists the commands. Folders, files, versions and
trash land in later milestones; this checkout is the M0 repo skeleton.

## Layout

| Path | Purpose |
| --- | --- |
| `lastdb-app.json` | App manifest (`app_id` lastdrive, App API 6). |
| `lastdb-python-sdk.json` | Pins the generated LastDB Python client. |
| `src/` | Command line entrypoint and modules. |
| `ci/proof.py` | End-to-end proofs (`--static` for PR CI today). |
| `.github/workflows/` | `ci-required` and the shared app CI callers. |
