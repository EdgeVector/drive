"""Replay DriveAction records into the current folder tree.

Every device rebuilds the tree from the same actions and the same rule, so
both devices show the same tree. A move that would put a folder inside itself
is left undone and recorded in activity. When two devices move the same
folders into each other, the later action id is the move that is undone.
"""

from __future__ import annotations

import secrets

from drive import DRIVE_SCHEMA, require_name, write_action
from errors import AppError


def folder_id():
    return "f-" + secrets.token_hex(8)


def list_actions(client, database, drive):
    rows = client.read_range(database, DRIVE_SCHEMA, drive)
    actions = []
    for row in rows:
        if not isinstance(row, dict):
            raise AppError("LastDB returned an invalid DriveAction")
        key = row.get("key") if isinstance(row.get("key"), dict) else {}
        action_key = key.get("range")
        fields = row.get("record")
        revision = row.get("revision")
        if not isinstance(action_key, str) or not action_key:
            raise AppError("a DriveAction has no action id")
        if not isinstance(fields, dict) or not isinstance(revision, str) or not revision:
            raise AppError("LastDB returned an invalid DriveAction")
        actions.append({
            "action_id": action_key,
            "revision": revision,
            "record": fields,
        })
    actions.sort(key=lambda item: item["action_id"])
    return actions


def _text(record, field):
    value = record.get(field)
    return value if isinstance(value, str) else ""


def _fields_written(kind):
    """Which item fields an action writes. Name and parent are independent."""
    return {
        "create_folder": frozenset({"existence", "name", "parent"}),
        "add_file": frozenset({"existence", "name", "parent"}),
        "rename": frozenset({"name"}),
        "move": frozenset({"parent"}),
        "replace_contents": frozenset({"contents"}),
        "trash": frozenset({"trashed"}),
        "restore": frozenset({"trashed"}),
        "delete_forever": frozenset({"existence"}),
    }.get(kind, frozenset())


def _parent_chain_hits(items, start, target):
    seen = set()
    current = start
    while current:
        if current == target:
            return True
        if current in seen:
            return True
        seen.add(current)
        node = items.get(current)
        if node is None:
            return False
        current = shown_parent(node)
    return False


def _apply(items, entry, losers=None):
    record = entry["record"]
    kind = _text(record, "action")
    item_id = _text(record, "item_id")
    event = {
        "action_id": entry["action_id"],
        "action": kind,
        "item_id": item_id,
        "applied": False,
        "reason": "",
    }
    if not item_id or kind not in (
        "create_folder", "add_file", "rename", "move",
        "replace_contents", "trash", "restore", "delete_forever",
    ):
        event["reason"] = "ignored"
        return event
    if kind in ("create_folder", "add_file"):
        if item_id in items:
            event["reason"] = "already exists"
            return event
        parent_id = _text(record, "parent_id")
        if parent_id and (parent_id not in items or items[parent_id]["kind"] != "folder"
                          or items[parent_id]["trashed"]):
            event["reason"] = "missing parent"
            return event
        items[item_id] = {
            "id": item_id,
            "kind": "folder" if kind == "create_folder" else "file",
            "name": _text(record, "name"),
            "parent_id": parent_id,
            "trashed": False,
            "detached": False,
        }
        event["applied"] = True
    elif kind == "rename":
        node = items.get(item_id)
        if node is None or node["trashed"]:
            event["reason"] = "missing item"
        else:
            node["name"] = _text(record, "name")
            event["applied"] = True
    elif kind == "move":
        node = items.get(item_id)
        new_parent = _text(record, "new_parent_id")
        if node is None or node["trashed"]:
            event["reason"] = "missing item"
        elif new_parent and (new_parent not in items or items[new_parent]["kind"] != "folder"
                             or items[new_parent]["trashed"]):
            event["reason"] = "missing parent"
        elif new_parent and _parent_chain_hits(items, new_parent, item_id):
            event["reason"] = "loop"
        else:
            node["parent_id"] = new_parent
            node["detached"] = False
            event["applied"] = True
    elif kind == "trash":
        node = items.get(item_id)
        if node is None:
            event["reason"] = "missing item"
        else:
            node["trashed"] = True
            event["applied"] = True
    elif kind == "restore":
        node = items.get(item_id)
        if node is None:
            event["reason"] = "missing item"
        else:
            # Restore only clears the trash mark. Display location is derived
            # from the parent at this action: a missing or trashed parent
            # shows the item at the drive root, and a later parent restore
            # does not move it back.
            node["trashed"] = False
            # A prior restore that already placed the item at the root stays
            # there across a later trash and restore. Otherwise detach when
            # the parent is missing or not visible, including a trashed ancestor.
            if node.get("detached"):
                node["detached"] = True
            else:
                parent_id = node.get("parent_id") or ""
                parent = items.get(parent_id) if parent_id else None
                node["detached"] = bool(parent_id) and (
                    parent is None or parent.get("kind") != "folder"
                    or not _visible(items, parent))
            event["applied"] = True
    elif kind == "delete_forever":
        if item_id not in items:
            event["reason"] = "missing item"
        else:
            for doomed in [item_id, *descendants_under(items, item_id)]:
                items.pop(doomed, None)
            event["applied"] = True
    else:
        node = items.get(item_id)
        if node is None:
            event["reason"] = "missing item"
        elif losers and entry["action_id"] in losers:
            from files import birth_conflict_copy
            birth_conflict_copy(items, node, entry["action_id"])
            event["applied"] = True
            event["reason"] = "conflict_copy"
        else:
            event["applied"] = True
    return event


def replay(actions):
    """Rebuild the folder tree from DriveActions.

    Replay rule: sort by action_id. Name and parent are separate fields; each
    keeps the write with the highest action id. A move or create whose parent
    is missing, or a move that would create a cycle, stays pending until it
    becomes valid, then competes by its own action id. The same action set
    always yields the same tree.
    """
    from files import conflict_losers
    losers = conflict_losers(actions)
    ordered = sorted(actions, key=lambda entry: entry["action_id"])
    items = {}
    outcomes = {}
    field_write = {}
    pending = []

    def superseded(entry):
        # A losing same-base replace still becomes a conflict copy even when a
        # later contents write already won on the original file.
        if entry["action_id"] in losers:
            return False
        item_id = _text(entry["record"], "item_id")
        fields = _fields_written(_text(entry["record"], "action"))
        if not fields:
            return False
        for field in fields:
            winner = field_write.get((item_id, field))
            if winner is None or winner <= entry["action_id"]:
                return False
        return True

    def superseded_event(entry):
        return {
            "action_id": entry["action_id"],
            "action": _text(entry["record"], "action"),
            "item_id": _text(entry["record"], "item_id"),
            "applied": False,
            "reason": "superseded",
        }

    def remember(entry, event):
        outcomes[entry["action_id"]] = event
        if not event["applied"]:
            return
        item_id = _text(entry["record"], "item_id")
        kind = _text(entry["record"], "action")
        for field in _fields_written(kind):
            current = field_write.get((item_id, field))
            if current is None or entry["action_id"] > current:
                field_write[(item_id, field)] = entry["action_id"]
            if kind == "delete_forever" and field == "existence":
                for key in list(field_write):
                    if key[0] not in items:
                        del field_write[key]

    def unfinished(event):
        return (not event["applied"]
                and event["reason"] in ("missing parent", "missing item", "loop"))

    def drain_pending():
        pending.sort(key=lambda entry: entry["action_id"])
        progressed = True
        while pending and progressed:
            progressed = False
            waiting = []
            for entry in pending:
                if entry["action_id"] in outcomes:
                    progressed = True
                    continue
                if superseded(entry):
                    outcomes[entry["action_id"]] = superseded_event(entry)
                    progressed = True
                    continue
                event = _apply(items, entry, losers)
                if unfinished(event):
                    waiting.append(entry)
                    continue
                remember(entry, event)
                progressed = True
            pending[:] = waiting
            pending.sort(key=lambda entry: entry["action_id"])

    for entry in ordered:
        drain_pending()
        if superseded(entry):
            outcomes[entry["action_id"]] = superseded_event(entry)
            continue
        event = _apply(items, entry, losers)
        if unfinished(event):
            pending.append(entry)
            continue
        remember(entry, event)
    drain_pending()
    for entry in pending:
        if entry["action_id"] in outcomes:
            continue
        if superseded(entry):
            outcomes[entry["action_id"]] = superseded_event(entry)
        else:
            outcomes[entry["action_id"]] = _apply(items, entry, losers)
    activity = [outcomes[entry["action_id"]] for entry in ordered]
    return items, activity


def shown_parent(node):
    """Where a live item is listed. Detached items show at the drive root."""
    if not isinstance(node, dict):
        return ""
    if node.get("detached"):
        return ""
    parent_id = node.get("parent_id")
    return parent_id if isinstance(parent_id, str) else ""


def descendants_under(items, ancestor_id):
    """Ids still listed under ancestor_id, following shown parents."""
    found = []
    if not isinstance(ancestor_id, str) or not ancestor_id:
        return found
    for node in items.values():
        if not isinstance(node, dict) or node.get("id") == ancestor_id:
            continue
        current = shown_parent(node)
        seen = set()
        while current:
            if current == ancestor_id:
                found.append(node["id"])
                break
            if current in seen:
                break
            seen.add(current)
            parent = items.get(current)
            if parent is None:
                break
            current = shown_parent(parent)
    found.sort()
    return found


def in_trash(items, node):
    """True when the item is trashed or hidden because an ancestor is trashed."""
    if not isinstance(node, dict):
        return False
    if node.get("trashed"):
        return True
    return not _visible(items, node)


def _visible(items, node):
    if node["trashed"]:
        return False
    current = shown_parent(node)
    seen = set()
    while current:
        if current in seen:
            return False
        seen.add(current)
        parent = items.get(current)
        if parent is None or parent["trashed"]:
            return False
        current = shown_parent(parent)
    return True


def open_drive(client, database):
    selector = require_name(database, "database with --db")
    try:
        database = client.database_id(selector)
    except AppError:
        # An expired shared database can leave this node's list. Direct --db
        # listing and file opening must still name the FolderLink and end date.
        from access import raise_if_missing_shared_ended
        raise_if_missing_shared_ended(client, selector)
        raise
    return database, database


def load_tree(client, database):
    database, drive = open_drive(client, database)
    from access import ensure_readable_shared
    ensure_readable_shared(client, database)
    actions = list_actions(client, database, drive)
    items, activity = replay(actions)
    return database, drive, items, activity, actions


def create_folder(client, database, *, name, parent_id=""):
    database, drive, items, _activity, _actions = load_tree(client, database)
    name = require_name(name, "folder name with --name")
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if parent_id:
        parent = items.get(parent_id)
        if parent is None or parent["kind"] != "folder" or not _visible(items, parent):
            raise AppError("no folder at that parent")
        from links import refuse_linked_parent
        refuse_linked_parent(client, database, parent_id)
    item_id = folder_id()
    written = write_action(
        client, database, drive=drive, action="create_folder", item_id=item_id,
        item_kind="folder", parent_id=parent_id, name=name)
    return {
        "database": database,
        "drive": drive,
        "folder": {
            "id": item_id,
            "kind": "folder",
            "name": name,
            "parent_id": parent_id,
        },
        "action_id": written["action_id"],
    }


def _annotate_links(client, database, children):
    from links import TEAM_KIND, folder_link
    for item in children:
        if item.get("kind") != "folder":
            continue
        link = folder_link(client, database, item["id"])
        if link is None:
            continue
        from access import sync_access_until_from_notice
        from roles import can_read
        linked = link.get("database_id")
        if isinstance(linked, str) and can_read(client, linked):
            try:
                synced = sync_access_until_from_notice(client, database, link)
            except AppError:
                synced = None
            if isinstance(synced, dict):
                link = synced
        item["database_id"] = link["database_id"]
        item["shared"] = True
        if link.get("kind") == TEAM_KIND:
            item["kind_link"] = TEAM_KIND
            item["team"] = True


def list_folder(client, database, *, parent_id=""):
    database, drive, items, _activity, actions = load_tree(client, database)
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if parent_id:
        parent = items.get(parent_id)
        if parent is None or parent["kind"] != "folder" or not _visible(items, parent):
            raise AppError("no folder at that parent")
        from access import follow_shared_folder
        from links import folder_link
        link = folder_link(client, database, parent_id)
        if link is not None:
            linked = follow_shared_folder(client, database, parent_id, link)
            # Listing a FolderLink is when this device sees the shared tree.
            from pin import refresh_pins_for_database
            refresh_pins_for_database(client, link["database_id"])
            return {
                "database": database,
                "drive": drive,
                "parent_id": parent_id,
                "linked_database": link["database_id"],
                "items": linked.get("items") or [],
            }
    children = []
    for node in items.values():
        if shown_parent(node) == parent_id and _visible(items, node):
            children.append({
                "id": node["id"],
                "kind": node["kind"],
                "name": node["name"],
                "parent_id": shown_parent(node),
            })
    _annotate_links(client, database, children)
    from files import attach_thumbnails
    attach_thumbnails(
        client, database, children, drive=drive, items=items, actions=actions)
    children.sort(key=lambda item: (item["name"], item["id"]))
    # A listing is when this device sees the tree. Download newly synced files
    # under pins here; LastDrive has no follower process of its own.
    from pin import refresh_pins_for_database
    refresh_pins_for_database(client, database)
    return {
        "database": database,
        "drive": drive,
        "parent_id": parent_id,
        "items": children,
    }


def list_activity(client, database):
    database, drive, _items, activity, _actions = load_tree(client, database)
    return {
        "database": database,
        "drive": drive,
        "activity": activity,
    }
