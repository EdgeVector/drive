"""Replay DriveAction records into the current folder tree.

Every device lists the same actions in range order and applies the same loop
rule, so both devices show the same tree. The tree is rebuilt from the actions
on each read. A move that would put a folder inside itself is left undone and
recorded in activity. When two devices move the same folders into each other,
the later action id is the move that is undone.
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


def _overwritten(kind):
    """State an applied action replaces. Independent fields do not supersede each other."""
    return {
        "create_folder": frozenset({"existence"}),
        "add_file": frozenset({"existence"}),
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
        current = node["parent_id"]
    return False


def _apply(items, entry):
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
            node["trashed"] = False
            event["applied"] = True
    elif kind == "delete_forever":
        if item_id not in items:
            event["reason"] = "missing item"
        else:
            del items[item_id]
            event["applied"] = True
    else:
        node = items.get(item_id)
        if node is None:
            event["reason"] = "missing item"
        else:
            event["applied"] = True
    return event


def replay(actions):
    """Apply actions in action-id order. Return items and the activity log.

    A create, rename, or move whose item or parent is created by a later
    action id is held and applied as soon as that prerequisite exists, before
    any later action id. A held action is not applied when a later action on
    the same item already overwrote the same state, so a later move still
    decides the destination and a later rename does not cancel that move.
    """
    items = {}
    outcomes = {}
    applied_for_item = {}
    held = []

    def superseded(entry):
        item_id = _text(entry["record"], "item_id")
        state = _overwritten(_text(entry["record"], "action"))
        if not state:
            return False
        for other_id, other_kind in applied_for_item.get(item_id, []):
            if other_id > entry["action_id"] and state & _overwritten(other_kind):
                return True
        return False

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
        if event["applied"]:
            item_id = _text(entry["record"], "item_id")
            applied_for_item.setdefault(item_id, []).append(
                (entry["action_id"], _text(entry["record"], "action")))

    def retry_held():
        nonlocal held
        progressed = True
        while held and progressed:
            progressed = False
            waiting = []
            for entry in held:
                if superseded(entry):
                    outcomes[entry["action_id"]] = superseded_event(entry)
                    progressed = True
                    continue
                event = _apply(items, entry)
                missing = (event["reason"] in ("missing parent", "missing item")
                           and not event["applied"])
                if missing:
                    waiting.append(entry)
                    continue
                remember(entry, event)
                progressed = True
            held = waiting

    for entry in actions:
        retry_held()
        if superseded(entry):
            outcomes[entry["action_id"]] = superseded_event(entry)
            continue
        event = _apply(items, entry)
        missing = event["reason"] in ("missing parent", "missing item") and not event["applied"]
        if missing:
            held.append(entry)
            continue
        remember(entry, event)
    retry_held()
    for entry in held:
        if superseded(entry):
            outcomes[entry["action_id"]] = superseded_event(entry)
        else:
            outcomes[entry["action_id"]] = _apply(items, entry)
    activity = [outcomes[entry["action_id"]] for entry in actions]
    return items, activity


def _visible(items, node):
    if node["trashed"]:
        return False
    current = node["parent_id"]
    seen = set()
    while current:
        if current in seen:
            return False
        seen.add(current)
        parent = items.get(current)
        if parent is None or parent["trashed"]:
            return False
        current = parent["parent_id"]
    return True


def open_drive(client, database):
    database = client.database_id(require_name(database, "database with --db"))
    return database, database


def load_tree(client, database):
    database, drive = open_drive(client, database)
    actions = list_actions(client, database, drive)
    items, activity = replay(actions)
    return database, drive, items, activity


def create_folder(client, database, *, name, parent_id=""):
    database, drive, items, _activity = load_tree(client, database)
    name = require_name(name, "folder name with --name")
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if parent_id:
        parent = items.get(parent_id)
        if parent is None or parent["kind"] != "folder" or not _visible(items, parent):
            raise AppError("no folder at that parent")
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


def list_folder(client, database, *, parent_id=""):
    database, drive, items, _activity = load_tree(client, database)
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if parent_id:
        parent = items.get(parent_id)
        if parent is None or parent["kind"] != "folder" or not _visible(items, parent):
            raise AppError("no folder at that parent")
    children = []
    for node in items.values():
        if node["parent_id"] == parent_id and _visible(items, node):
            children.append({
                "id": node["id"],
                "kind": node["kind"],
                "name": node["name"],
                "parent_id": node["parent_id"],
            })
    children.sort(key=lambda item: (item["name"], item["id"]))
    return {
        "database": database,
        "drive": drive,
        "parent_id": parent_id,
        "items": children,
    }


def list_activity(client, database):
    database, drive, _items, activity = load_tree(client, database)
    return {
        "database": database,
        "drive": drive,
        "activity": activity,
    }
