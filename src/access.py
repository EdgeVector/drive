"""Ended shared-folder access after People stops renewing a grant.

There is no revoke. After share remove, the member keeps read until the
current grant end. Files already downloaded stay on their device. The
FolderLink stays in My Drive; listing or opening the shared folder after
the end fails with one clear line that names the folder and the end date.
"""

from __future__ import annotations

import time

from errors import AppError
from links import (
    folder_link,
    read_access_until,
    set_personal_access_until,
)
from roles import can_read, database_access
from setting import show_drive


def format_access_date(until_ms):
    """UTC calendar date for the access-ended message."""
    if not isinstance(until_ms, int) or isinstance(until_ms, bool) or until_ms <= 0:
        return None
    return time.strftime("%Y-%m-%d", time.gmtime(until_ms / 1000.0))


def format_access_ends_at(until_ms):
    """RFC 3339 UTC instant for share remove output."""
    if not isinstance(until_ms, int) or isinstance(until_ms, bool) or until_ms <= 0:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(until_ms / 1000.0))


def access_ended_message(folder_name, ended_on):
    name = folder_name if isinstance(folder_name, str) and folder_name.strip() else "shared folder"
    date = ended_on if isinstance(ended_on, str) and ended_on.strip() else format_access_date(
        int(time.time() * 1000))
    return f"access to {name.strip()} ended on {date}"


def _personal_link_for_database(client, linked_database):
    """Personal FolderLink and folder name that open this shared database."""
    personal = show_drive(client)
    personal_database = personal.get("database")
    if not isinstance(personal_database, str) or not personal_database:
        return None, None, None
    # Read personal actions directly so a lost shared DB cannot recurse here.
    from tree import list_actions, open_drive, replay

    try:
        personal_database, drive = open_drive(client, personal_database)
        actions = list_actions(client, personal_database, drive)
        items, _activity = replay(actions)
    except AppError:
        return personal_database, None, None
    for item_id, node in items.items():
        if not isinstance(node, dict) or node.get("kind") != "folder":
            continue
        link = folder_link(client, personal_database, item_id)
        if link is None or link.get("database_id") != linked_database:
            continue
        name = node.get("name") if isinstance(node.get("name"), str) else item_id
        return personal_database, link, name
    return personal_database, None, None


def sync_access_until_from_notice(client, personal_database, link, *, self_key=None):
    """Copy a shared-DB access-until notice onto the personal FolderLink while readable."""
    if not isinstance(link, dict):
        return link
    linked = link.get("database_id")
    if not isinstance(linked, str) or not linked:
        return link
    if self_key is None:
        self_key = client.node_public_key()
    notice_date = read_access_until(client, linked, self_key)
    if not notice_date:
        return link
    if link.get("access_until") == notice_date:
        return link
    return set_personal_access_until(
        client, personal_database, folder_id=link["folder_id"], access_until=notice_date)


def raise_if_access_ended(client, database, *, folder_name=None, link=None):
    """Refuse when this node may no longer read the shared database."""
    selector = database
    try:
        database = client.database_id(database) if database else database
    except AppError:
        database = selector
    if isinstance(database, str) and can_read(client, database):
        return
    personal_database, personal_link, linked_name = _personal_link_for_database(
        client, database if isinstance(database, str) else selector)
    if link is None:
        link = personal_link
    name = folder_name or linked_name or database_access(client, database).get("name") or "shared folder"
    ended_on = None
    if isinstance(link, dict):
        ended_on = link.get("access_until")
    if not ended_on and isinstance(personal_link, dict):
        ended_on = personal_link.get("access_until")
    if not ended_on:
        ended_on = format_access_date(int(time.time() * 1000))
        if personal_database and isinstance(personal_link, dict) and personal_link.get("folder_id"):
            try:
                set_personal_access_until(
                    client, personal_database,
                    folder_id=personal_link["folder_id"], access_until=ended_on)
            except AppError:
                pass
    raise AppError(access_ended_message(name, ended_on))


def _folder_name(client, personal_database, parent_id):
    from tree import list_actions, open_drive, replay

    try:
        personal_database, drive = open_drive(client, personal_database)
        items, _activity = replay(list_actions(client, personal_database, drive))
        node = items.get(parent_id)
        if isinstance(node, dict) and isinstance(node.get("name"), str):
            return node["name"]
    except AppError:
        return None
    return None


def follow_shared_folder(client, personal_database, parent_id, link):
    """Follow a FolderLink, syncing a pending end date while access remains."""
    from tree import list_folder

    linked = link["database_id"]
    folder_name = _folder_name(client, personal_database, parent_id)
    if can_read(client, linked):
        link = sync_access_until_from_notice(client, personal_database, link) or link
        return list_folder(client, linked, parent_id="")
    raise_if_access_ended(client, linked, folder_name=folder_name, link=link)


def follow_shared_files(client, personal_database, parent_id, link):
    """Same as follow_shared_folder for file list."""
    from files import list_files

    linked = link["database_id"]
    folder_name = _folder_name(client, personal_database, parent_id)
    if can_read(client, linked):
        link = sync_access_until_from_notice(client, personal_database, link) or link
        return list_files(client, linked, parent_id="")
    raise_if_access_ended(client, linked, folder_name=folder_name, link=link)


def ensure_readable_shared(client, database):
    """Guard direct --db access to a shared folder after the grant end."""
    personal = show_drive(client)
    personal_database = personal.get("database")
    if isinstance(personal_database, str) and database == personal_database:
        return
    row = None
    for item in client.databases_list().get("databases") or []:
        if not isinstance(item, dict):
            continue
        if item.get("id") == database or item.get("name") == database:
            row = item
            break
    if row is None:
        # The shared database left this node's list after the grant end.
        raise_if_access_ended(client, database)
        return
    if row.get("default") is True:
        return
    # Owned shares keep grant:true; members lose may.read when the grant ends.
    may = row.get("may") if isinstance(row.get("may"), dict) else None
    if may is not None and may.get("grant") is True:
        return
    if may is not None and may.get("read") is not True:
        raise_if_access_ended(client, database)
