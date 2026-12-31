"""LastDrive stays off until it is turned on.

The setting lives in the launcher data directory. A missing file means off, so
installing LastDrive creates no drive database and writes no record. Turning it
on creates one drive database named lastdrive, records that id while LastDrive
is still off, then places the schemas and turns LastDrive on. A later
`setting on` reuses only that saved id. A second device that already holds
that database, after pairing, adopts the same id instead of creating another
drive. After a node restart, `drive show` opens that same saved database. Turning it off leaves that database in place
and refuses drive commands.
"""

from __future__ import annotations

import json

from client import LastDBError
from drive import DRIVE_SCHEMAS, create_drive_database, declare_drive_schemas
from errors import AppError


DRIVE_NAME = "lastdrive"
SETTING_FILE = "setting.json"


def data_dir(client):
    if client.data is None:
        raise AppError("LASTDB_APP_DATA is not set")
    return client.data


def setting_path(client):
    return data_dir(client) / SETTING_FILE


def read_setting(client):
    path = setting_path(client)
    if not path.is_file():
        return {"enabled": False, "drive": None, "name": DRIVE_NAME}
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AppError("the LastDrive setting file is unreadable") from error
    if not isinstance(body, dict):
        raise AppError("the LastDrive setting file is not an object")
    enabled = body.get("enabled") is True
    drive = body.get("drive")
    if drive is not None and (not isinstance(drive, str) or not drive):
        raise AppError("the LastDrive setting names an invalid drive")
    name = body.get("name") if isinstance(body.get("name"), str) and body.get("name") else DRIVE_NAME
    return {"enabled": enabled, "drive": drive if enabled or drive else None, "name": name}


def write_setting(client, *, enabled, drive, name):
    path = setting_path(client)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"enabled": bool(enabled), "drive": drive, "name": name}
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(body, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)
    return body


def require_on(client):
    setting = read_setting(client)
    if not setting["enabled"]:
        raise AppError("LastDrive is off. Turn it on with lastdrive setting on")
    return setting


def database_rows(client):
    rows = client.databases_list().get("databases")
    if not isinstance(rows, list):
        raise AppError("LastDB did not list databases")
    listed = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            raise AppError("LastDB listed a database with no id")
        try:
            schemas = client.schema_names(row["id"])
        except LastDBError as error:
            # A paired device can list a database before the relay opens it.
            if error.status != 503:
                raise
            schemas = []
        listed.append({
            "id": row["id"],
            "name": row.get("name"),
            "schemas": schemas,
        })
    listed.sort(key=lambda item: (item.get("name") or "", item["id"]))
    return listed


def find_drive(client, name):
    for row in client.databases_list().get("databases") or []:
        if isinstance(row, dict) and row.get("name") == name and isinstance(row.get("id"), str):
            return row["id"]
    return None


def database_exists(client, ident):
    for row in client.databases_list().get("databases") or []:
        if isinstance(row, dict) and row.get("id") == ident:
            return True
    return False


def show_setting(client):
    setting = read_setting(client)
    drive = setting["drive"] if setting["enabled"] else None
    return {
        "enabled": setting["enabled"],
        "drive": drive,
        "name": setting["name"],
        "databases": database_rows(client),
    }


def turn_on(client):
    name = DRIVE_NAME
    setting = read_setting(client)
    saved = setting.get("drive")
    if isinstance(saved, str) and saved:
        if not database_exists(client, saved):
            raise AppError("the saved LastDrive database is missing")
        database = saved
        name = setting.get("name") or name
    else:
        existing = find_drive(client, name)
        if existing is not None:
            # Pairing copies the personal drive onto a second device. Adopt that
            # database. A second database with the same name is refused below
            # only when the saved id is missing and the name is ambiguous.
            matches = [
                row["id"] for row in client.databases_list().get("databases") or []
                if isinstance(row, dict) and row.get("name") == name and isinstance(row.get("id"), str)
            ]
            if len(matches) != 1:
                raise AppError("a database named lastdrive already exists")
            database = existing
            write_setting(client, enabled=False, drive=database, name=name)
        else:
            created = create_drive_database(client, name)
            database = created["database"]
            name = created["name"] or name
            write_setting(client, enabled=False, drive=database, name=name)
    schemas = declare_drive_schemas(client, database)
    write_setting(client, enabled=True, drive=database, name=name)
    return {
        "enabled": True,
        "drive": database,
        "database": database,
        "name": name,
        "schemas": schemas,
        "databases": database_rows(client),
    }


def show_drive(client):
    """Open the personal drive saved when LastDrive was turned on."""
    setting = require_on(client)
    database = setting.get("drive")
    if not isinstance(database, str) or not database:
        raise AppError("LastDrive is on but no personal drive is saved")
    if not database_exists(client, database):
        raise AppError("the saved LastDrive database is missing")
    drive_name = setting.get("name") or DRIVE_NAME
    schemas = client.schema_names(database)
    for expected in DRIVE_SCHEMAS:
        if expected not in schemas:
            raise AppError(f"the personal drive is missing {expected}")
    return {
        "database": database,
        "drive": database,
        "name": drive_name,
        "schemas": list(DRIVE_SCHEMAS),
    }


def turn_off(client):
    setting = read_setting(client)
    write_setting(
        client,
        enabled=False,
        drive=setting.get("drive"),
        name=setting.get("name") or DRIVE_NAME,
    )
    return show_setting(client)
