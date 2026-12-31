"""Shared folders: one People database per shared folder.

M2-1 creates the shared database through People and writes the first
create_folder action there. FolderLink in the personal drive is M2-2.
"""

from __future__ import annotations

from drive import DRIVE_SCHEMAS
from errors import AppError
from people import create_app_database
from setting import require_on, show_drive
from tree import create_folder, list_actions


def _personal_unchanged(client, before):
    after = show_drive(client)
    if after.get("database") != before.get("database"):
        raise AppError("creating a shared folder changed the personal drive id")
    if after.get("name") != before.get("name"):
        raise AppError("creating a shared folder renamed the personal drive")
    return after


def _already_started(client, database):
    actions = list_actions(client, database, database)
    return len(actions) > 0


def create_shared_folder(client, name):
    """Create one shared folder database through People and seed its root folder."""
    require_on(client)
    personal = show_drive(client)
    created = create_app_database(name)
    database = created["database"]
    if database == personal["database"]:
        raise AppError("People returned the personal drive as a shared folder")
    for expected in DRIVE_SCHEMAS:
        short = expected.split("/", 1)[-1]
        if expected not in created["schemas"] and short not in created["schemas"]:
            raise AppError(f"People did not place {expected} in the shared database")
    if _already_started(client, database):
        raise AppError("that shared folder already exists")
    folder = create_folder(client, database, name=created["name"] or name, parent_id="")
    _personal_unchanged(client, personal)
    return {
        "database": database,
        "drive": database,
        "name": created["name"] or name,
        "app_id": created["app_id"],
        "schemas": created["schemas"],
        "folder": folder["folder"],
        "action_id": folder["action_id"],
        "personal": {
            "database": personal["database"],
            "name": personal["name"],
        },
    }
