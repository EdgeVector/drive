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
    clear_personal_access_until,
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
    date = ended_on.strip() if isinstance(ended_on, str) and ended_on.strip() else None
    if date:
        return f"access to {name.strip()} ended on {date}"
    return f"access to {name.strip()} ended"


def _personal_link_for_selector(client, selector):
    """Personal FolderLink and folder name for a shared database id or folder name."""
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
    named = None
    for item_id, node in items.items():
        if not isinstance(node, dict) or node.get("kind") != "folder":
            continue
        link = folder_link(client, personal_database, item_id)
        if link is None:
            continue
        name = node.get("name") if isinstance(node.get("name"), str) else item_id
        if link.get("database_id") == selector:
            return personal_database, link, name
        if isinstance(selector, str) and name == selector:
            named = (personal_database, link, name)
    if named is not None:
        return named
    return personal_database, None, None


def _listed_name(client, database):
    try:
        return database_access(client, database).get("name")
    except AppError:
        return None


def _recover_access_until(client, link):
    """Grant end date from the FolderLink or the shared-DB notice. Never today's date."""
    if isinstance(link, dict):
        linked = link.get("database_id")
        if isinstance(linked, str) and linked:
            try:
                notice = read_access_until(client, linked, client.node_public_key())
            except AppError:
                notice = None
            if isinstance(notice, str) and notice.strip():
                return notice.strip()
        stored = link.get("access_until")
        if isinstance(stored, str) and stored.strip():
            return stored.strip()
    return None


def raise_if_missing_shared_ended(client, selector):
    """Raise the ended-access line when --db names a FolderLink whose grant ended."""
    _personal_database, link, name = _personal_link_for_selector(client, selector)
    if link is None:
        return
    linked = link.get("database_id")
    if isinstance(linked, str) and can_read(client, linked):
        return
    raise_if_access_ended(client, linked or selector, folder_name=name, link=link)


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
    if notice_date:
        if link.get("access_until") == notice_date:
            return link
        return set_personal_access_until(
            client, personal_database, folder_id=link["folder_id"], access_until=notice_date)
    if link.get("access_until"):
        return clear_personal_access_until(
            client, personal_database, folder_id=link["folder_id"])
    return link


def raise_if_access_ended(client, database, *, folder_name=None, link=None):
    """Refuse when this node may no longer read the shared database."""
    selector = database
    try:
        database = client.database_id(database) if database else database
    except AppError:
        database = selector
    if isinstance(database, str) and can_read(client, database):
        return
    personal_database, personal_link, linked_name = _personal_link_for_selector(
        client, database if isinstance(database, str) else selector)
    if personal_link is None and isinstance(selector, str) and selector != database:
        personal_database, personal_link, linked_name = _personal_link_for_selector(
            client, selector)
    if link is None:
        link = personal_link
    name = folder_name or linked_name or _listed_name(client, database) or "shared folder"
    ended_on = _recover_access_until(client, link)
    if not ended_on:
        ended_on = _recover_access_until(client, personal_link)
    if ended_on and personal_database and isinstance(personal_link, dict) and personal_link.get("folder_id"):
        if personal_link.get("access_until") != ended_on:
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
