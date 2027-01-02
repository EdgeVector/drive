"""Team drives: Org databases from People, shown through FolderLink.

team create asks People for an Org database, attaches LastDrive, seeds the
root folder, publishes kind=team for members, and places a FolderLink at the
personal root. team open does the same for an Org database this node publishes.
Members join with share grant and share accept; they do not create sibling
team drives. Writers need the write role to attach files.
"""

from __future__ import annotations

from errors import AppError
from links import TEAM_KIND, folder_link, read_drive_kind, write_drive_kind, write_folder_link
from people import attach_app, create_org_database, list_databases
from roles import may_flags
from setting import require_on, show_drive
from share import (
    _already_started,
    _visible_personal_folder_link,
    _personal_unchanged,
    link_folder_name,
)
from tree import create_folder, list_folder


def _require_publisher(client, database):
    may = may_flags(client, database)
    if not may["grant"]:
        raise AppError("only the organization publisher can open a team drive")


def _resolve_owned_org(name):
    if not isinstance(name, str) or not name.strip():
        raise AppError("name the team drive with --name")
    name = name.strip()
    rows = list_databases()
    matched = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("name") == name or row.get("id") == name:
            matched = row
            break
    if matched is None:
        raise AppError("no organization database at that name")
    database = matched.get("id")
    if not isinstance(database, str) or len(database) != 64:
        raise AppError("People did not return an organization database id")
    return {
        "database": database,
        "name": matched.get("name") if isinstance(matched.get("name"), str) else name,
        "row": matched,
    }


def _place_team_link(client, personal_database, *, database, preferred_name):
    existing = _visible_personal_folder_link(client, personal_database, database)
    if existing is not None:
        folder_id = existing["folder_id"]
        name = preferred_name
        listed = list_folder(client, personal_database)
        for item in listed.get("items") or []:
            if isinstance(item, dict) and item.get("id") == folder_id:
                if isinstance(item.get("name"), str) and item["name"]:
                    name = item["name"]
                break
        return {
            "folder": {
                "id": folder_id,
                "kind": "folder",
                "name": name,
                "parent_id": "",
            },
            "database_id": database,
            "kind": existing.get("kind"),
            "revision": existing.get("revision"),
            "action_id": None,
            "existing": True,
        }
    taken = set()
    listed = list_folder(client, personal_database)
    for item in listed.get("items") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            taken.add(item["name"])
    link_name = link_folder_name(preferred_name, taken)
    personal_folder = create_folder(
        client, personal_database, name=link_name, parent_id="")
    link = write_folder_link(
        client, personal_database,
        folder_id=personal_folder["folder"]["id"],
        linked_database=database,
        kind=TEAM_KIND)
    return {
        "folder": personal_folder["folder"],
        "action_id": personal_folder["action_id"],
        "database_id": link["database_id"],
        "kind": link.get("kind"),
        "revision": link["revision"],
        "existing": False,
    }


def _ensure_team_ready(client, database, *, org_name):
    """Attach LastDrive, publish kind=team, and seed the root folder if needed."""
    binding = attach_app(database, org=org_name)
    database = binding["database"]
    if read_drive_kind(client, database) != TEAM_KIND:
        write_drive_kind(client, database, TEAM_KIND)
    folder = None
    action_id = None
    if not _already_started(client, database):
        created = create_folder(client, database, name=org_name, parent_id="")
        folder = created["folder"]
        action_id = created["action_id"]
    else:
        listed = list_folder(client, database)
        items = listed.get("items") or []
        if items and isinstance(items[0], dict):
            folder = items[0]
    return {
        "database": database,
        "binding": binding,
        "folder": folder,
        "action_id": action_id,
    }


def create_team_drive(client, name):
    """Create an Org team drive and link it from the personal drive."""
    require_on(client)
    personal = show_drive(client)
    personal_database = personal["database"]
    created = create_org_database(name)
    database = created["database"]
    org_name = created["name"]
    if database == personal_database:
        raise AppError("People returned the personal drive as a team drive")
    ready = _ensure_team_ready(client, database, org_name=org_name)
    database = ready["database"]
    link = _place_team_link(
        client, personal_database, database=database, preferred_name=org_name)
    _personal_unchanged(client, personal)
    personal_list = list_folder(client, personal_database)
    return {
        "database": database,
        "drive": database,
        "name": org_name,
        "kind": TEAM_KIND,
        "folder": ready.get("folder"),
        "action_id": ready.get("action_id"),
        "binding": ready.get("binding"),
        "link": {
            "folder": link["folder"],
            "action_id": link.get("action_id"),
            "database_id": link["database_id"],
            "kind": link.get("kind"),
            "revision": link.get("revision"),
        },
        "personal": {
            "database": personal_database,
            "name": personal["name"],
            "items": personal_list.get("items"),
        },
    }


def open_team_drive(client, name):
    """Link an existing Org database this node publishes as a team drive."""
    require_on(client)
    personal = show_drive(client)
    personal_database = personal["database"]
    resolved = _resolve_owned_org(name)
    database = resolved["database"]
    org_name = resolved["name"]
    if database == personal_database:
        raise AppError("the personal drive is not a team drive")
    _require_publisher(client, database)
    ready = _ensure_team_ready(client, database, org_name=org_name)
    database = ready["database"]
    link = _place_team_link(
        client, personal_database, database=database, preferred_name=org_name)
    personal_list = list_folder(client, personal_database)
    return {
        "database": database,
        "drive": database,
        "name": org_name,
        "kind": TEAM_KIND,
        "folder": ready.get("folder"),
        "action_id": ready.get("action_id"),
        "binding": ready.get("binding"),
        "link": {
            "folder": link["folder"],
            "action_id": link.get("action_id"),
            "database_id": link["database_id"],
            "kind": link.get("kind"),
            "revision": link.get("revision"),
            "existing": link.get("existing"),
        },
        "personal": {
            "database": personal_database,
            "name": personal["name"],
            "items": personal_list.get("items"),
        },
    }


def list_team_drives(client):
    """List team-drive FolderLinks at the personal drive root."""
    require_on(client)
    personal = show_drive(client)
    personal_database = personal["database"]
    listed = list_folder(client, personal_database)
    teams = []
    for item in listed.get("items") or []:
        if not isinstance(item, dict) or item.get("kind") != "folder":
            continue
        if item.get("shared") is not True:
            continue
        if item.get("kind_link") == TEAM_KIND or item.get("team") is True:
            teams.append({
                "id": item.get("id"),
                "name": item.get("name"),
                "database_id": item.get("database_id"),
                "kind": TEAM_KIND,
            })
            continue
        link = folder_link(client, personal_database, item.get("id"))
        if link is not None and link.get("kind") == TEAM_KIND:
            teams.append({
                "id": item.get("id"),
                "name": item.get("name"),
                "database_id": link.get("database_id"),
                "kind": TEAM_KIND,
            })
    teams.sort(key=lambda row: (row.get("name") or "", row.get("id") or ""))
    return {
        "database": personal_database,
        "items": teams,
    }
