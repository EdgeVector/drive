"""Shared folders: one People database per shared folder.

share create asks People for the shared database, writes the first root
create_folder there, then places a FolderLink folder at the personal drive
root so My Drive shows the shared folder.
"""

from __future__ import annotations

from drive import DRIVE_SCHEMAS
from errors import AppError
from links import write_folder_link
from people import create_app_database
from setting import require_on, show_drive
from tree import create_folder, list_actions, list_folder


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


def _personal_root_name_taken(client, personal_database, name):
    listed = list_folder(client, personal_database)
    for item in listed.get("items") or []:
        if isinstance(item, dict) and item.get("name") == name:
            return True
    return False


def create_shared_folder(client, name):
    """Create one shared folder database and link it from the personal drive."""
    require_on(client)
    personal = show_drive(client)
    personal_database = personal["database"]
    folder_name = name.strip() if isinstance(name, str) else ""
    if _personal_root_name_taken(client, personal_database, folder_name):
        raise AppError("a folder with that name is already at the personal drive root")
    created = create_app_database(name)
    database = created["database"]
    if database == personal_database:
        raise AppError("People returned the personal drive as a shared folder")
    for expected in DRIVE_SCHEMAS:
        short = expected.split("/", 1)[-1]
        if expected not in created["schemas"] and short not in created["schemas"]:
            raise AppError(f"People did not place {expected} in the shared database")
    if _already_started(client, database):
        raise AppError("that shared folder already exists")
    shared_name = created["name"] or folder_name
    folder = create_folder(client, database, name=shared_name, parent_id="")
    personal_folder = create_folder(
        client, personal_database, name=shared_name, parent_id="")
    link = write_folder_link(
        client, personal_database,
        folder_id=personal_folder["folder"]["id"],
        linked_database=database)
    _personal_unchanged(client, personal)
    personal_list = list_folder(client, personal_database)
    return {
        "database": database,
        "drive": database,
        "name": shared_name,
        "app_id": created["app_id"],
        "schemas": created["schemas"],
        "folder": folder["folder"],
        "action_id": folder["action_id"],
        "link": {
            "folder": personal_folder["folder"],
            "action_id": personal_folder["action_id"],
            "database_id": link["database_id"],
            "revision": link["revision"],
        },
        "personal": {
            "database": personal_database,
            "name": personal["name"],
            "items": personal_list.get("items"),
        },
    }
