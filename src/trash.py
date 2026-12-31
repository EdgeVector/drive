"""Trash, restore, and delete forever.

Trash and restore are DriveActions. Restore clears the trash mark. Listings
place a restored item at view time: if its parent is live it goes back in
place; if its parent is trashed or deleted forever it shows at the drive
root. Restoring the parent later does not move that item back. Trashing a
folder is one action; children stay as they are and hide with the folder.
Delete forever removes version records. A folder purge also removes every
descendant still listed under it. Purge refuses an item that is not in trash.
Trash keeps items until the user deletes them forever. There is no automatic
expiry.
"""

from drive import FILE_SCHEMA, require_name, write_action
from errors import AppError
from files import conflict_item_id, conflict_losers
from tree import in_trash, load_tree, shown_parent


FILE_SCHEMA_NAME = FILE_SCHEMA
_WRITE_LIMIT = 1024


def _item(items, item_id):
    item_id = require_name(item_id, "item with --item")
    node = items.get(item_id)
    if node is None:
        raise AppError("no item at that id")
    return item_id, node


def trash_item(client, database, *, item_id):
    database, drive, items, _activity, _actions = load_tree(client, database)
    item_id, node = _item(items, item_id)
    written = write_action(
        client, database, drive=drive, action="trash", item_id=item_id,
        item_kind=node["kind"], parent_id=node.get("parent_id") or "",
        name=node.get("name") or "")
    return {
        "database": database,
        "drive": drive,
        "item": {
            "id": item_id,
            "kind": node["kind"],
            "name": node["name"],
            "parent_id": shown_parent(node),
            "trashed": True,
        },
        "action_id": written["action_id"],
    }


def restore_item(client, database, *, item_id):
    database, drive, items, _activity, _actions = load_tree(client, database)
    item_id, node = _item(items, item_id)
    if not in_trash(items, node):
        raise AppError("that item is not in trash")
    written = write_action(
        client, database, drive=drive, action="restore", item_id=item_id,
        item_kind=node["kind"], parent_id=node.get("parent_id") or "",
        name=node.get("name") or "")
    database, drive, items, _activity, _actions = load_tree(client, database)
    restored = items.get(item_id) or node
    return {
        "database": database,
        "drive": drive,
        "item": {
            "id": item_id,
            "kind": restored["kind"],
            "name": restored["name"],
            "parent_id": shown_parent(restored),
            "trashed": False,
        },
        "action_id": written["action_id"],
    }


def list_trash(client, database):
    database, drive, items, _activity, _actions = load_tree(client, database)
    rows = []
    for node in items.values():
        if not node.get("trashed"):
            continue
        rows.append({
            "id": node["id"],
            "kind": node["kind"],
            "name": node["name"],
            "parent_id": shown_parent(node),
            "trashed": True,
        })
    rows.sort(key=lambda item: (item["name"], item["id"]))
    return {
        "database": database,
        "drive": drive,
        "items": rows,
    }


def _revision(row):
    revision = row.get("revision") if isinstance(row, dict) else None
    if not isinstance(revision, str) or not revision:
        raise AppError("a FileVersion has no revision")
    return revision


def _version_key(row):
    key = row.get("key") if isinstance(row, dict) and isinstance(row.get("key"), dict) else {}
    version = key.get("range")
    if not isinstance(version, str) or not version:
        raise AppError("a FileVersion has no version id")
    return version


def _surviving_births(items):
    """Birth version ids that a live conflict copy still needs."""
    keep = {}
    for node in items.values():
        if not isinstance(node, dict) or node.get("kind") != "file":
            continue
        source = node.get("conflict_source_id")
        birth = node.get("conflict_version_id")
        if isinstance(source, str) and source and isinstance(birth, str) and birth:
            keep.setdefault(source, set()).add(birth)
    return keep


def _known_file_ids(actions):
    found = set()
    for entry in actions:
        record = entry.get("record") if isinstance(entry, dict) else None
        if not isinstance(record, dict):
            continue
        item = record.get("item_id")
        if not isinstance(item, str) or not item:
            continue
        if record.get("action") in ("add_file", "replace_contents") or record.get("item_kind") == "file":
            found.add(item)
    for loser in conflict_losers(actions):
        found.add(conflict_item_id(loser))
    return found


def _purged(actions, item_id):
    for entry in actions:
        record = entry.get("record") if isinstance(entry, dict) else None
        if (isinstance(record, dict) and record.get("action") == "delete_forever"
                and record.get("item_id") == item_id):
            return entry
    return None


def _delete_absent_versions(client, database, actions, live_items):
    """Remove FileVersions for files replay no longer has. Safe to retry."""
    keep = _surviving_births(live_items)
    doomed = {file_id for file_id in _known_file_ids(actions) if file_id not in live_items}
    mutations = []
    seen = set()

    def enqueue(hash_key, row):
        version = _version_key(row)
        marker = (hash_key, version)
        if marker in seen:
            return
        seen.add(marker)
        mutations.append({
            "schema": FILE_SCHEMA_NAME,
            "op": "delete",
            "key": {"hash": hash_key, "range": version},
            "revision": _revision(row),
        })

    for file_id in sorted(doomed):
        kept = keep.get(file_id, set())
        for row in client.read_range(database, FILE_SCHEMA_NAME, file_id, file=False):
            if _version_key(row) in kept:
                continue
            enqueue(file_id, row)

    source_of = {}
    for entry in actions:
        record = entry.get("record") if isinstance(entry, dict) else None
        if isinstance(record, dict) and record.get("action") == "replace_contents":
            source_of[entry.get("action_id")] = record.get("item_id")
    for loser in sorted(conflict_losers(actions)):
        copy_id = conflict_item_id(loser)
        source = source_of.get(loser)
        if copy_id in live_items or not isinstance(source, str) or not source:
            continue
        if loser in keep.get(source, set()):
            continue
        for row in client.read_range(database, FILE_SCHEMA_NAME, source, file=False):
            if _version_key(row) == loser:
                enqueue(source, row)
                break

    for start in range(0, len(mutations), _WRITE_LIMIT):
        client.write(database, mutations[start:start + _WRITE_LIMIT])
    return len(mutations), sorted(doomed)


def purge_item(client, database, *, item_id):
    database, drive, items, _activity, actions = load_tree(client, database)
    item_id = require_name(item_id, "item with --item")
    node = items.get(item_id)
    written = None
    if node is None:
        prior = _purged(actions, item_id)
        if prior is None:
            raise AppError("no item at that id")
        record = prior.get("record") if isinstance(prior.get("record"), dict) else {}
        node = {
            "kind": record.get("item_kind") if record.get("item_kind") in ("folder", "file") else "file",
            "name": record.get("name") if isinstance(record.get("name"), str) else "",
        }
        action_key = prior.get("action_id")
    else:
        if not in_trash(items, node):
            raise AppError("that item is not in trash")
        # Write the purge first so version cleanup follows the replayed tree.
        # A descendant that moved out before this action stays alive with its versions.
        written = write_action(
            client, database, drive=drive, action="delete_forever", item_id=item_id,
            item_kind=node["kind"], parent_id=node.get("parent_id") or "",
            name=node.get("name") or "")
        action_key = written["action_id"]
    database, drive, live, _activity, actions = load_tree(client, database)
    removed_versions, doomed = _delete_absent_versions(client, database, actions, live)
    return {
        "database": database,
        "drive": drive,
        "item": {
            "id": item_id,
            "kind": node["kind"],
            "name": node["name"],
        },
        "removed": doomed,
        "removed_versions": removed_versions,
        "action_id": action_key,
    }
