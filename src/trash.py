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

import shutil

from drive import FILE_SCHEMA, require_name, write_action
from errors import AppError
from files import _app_data, conflict_item_id, conflict_losers
from tree import in_trash, load_tree, replay, shown_parent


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


def _without_purge(actions):
    kept = []
    for entry in actions:
        record = entry.get("record") if isinstance(entry, dict) else None
        if isinstance(record, dict) and record.get("action") == "delete_forever":
            continue
        kept.append(entry)
    items, _activity = replay(kept)
    return items


def _purged(actions, item_id):
    for entry in actions:
        record = entry.get("record") if isinstance(entry, dict) else None
        if (isinstance(record, dict) and record.get("action") == "delete_forever"
                and record.get("item_id") == item_id):
            return entry
    return None


def _delete_absent_versions(client, database, actions, live_items):
    """Remove FileVersions only for items an applied purge removed. Safe to retry.

    A file whose parent action has not arrived yet is absent from the tree and
    is not deleted. Replaying without delete_forever shows which items a purge
    actually removed.
    """
    keep = _surviving_births(live_items)
    existed = _without_purge(actions)
    removed = sorted(item_id for item_id in existed if item_id not in live_items)
    doomed = {
        item_id for item_id in removed
        if isinstance(existed.get(item_id), dict) and existed[item_id].get("kind") == "file"
    }
    mutations = []
    seen = set()
    deleted_by_file = {}

    def enqueue(hash_key, row):
        version = _version_key(row)
        marker = (hash_key, version)
        if marker in seen:
            return
        seen.add(marker)
        deleted_by_file.setdefault(hash_key, set()).add(version)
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
    deleted_births = set()
    for loser in sorted(conflict_losers(actions)):
        copy_id = conflict_item_id(loser)
        source = source_of.get(loser)
        if copy_id in live_items or copy_id not in existed or not isinstance(source, str) or not source:
            continue
        if loser in keep.get(source, set()):
            continue
        deleted_births.add((source, loser))
        for row in client.read_range(database, FILE_SCHEMA_NAME, source, file=False):
            if _version_key(row) == loser:
                enqueue(source, row)
                break

    for start in range(0, len(mutations), _WRITE_LIMIT):
        client.write(database, mutations[start:start + _WRITE_LIMIT])
    _drop_gone_snapshots(client, database, doomed, keep, deleted_births, deleted_by_file)
    return len(mutations), removed


def _snapshot_base(client, database):
    """Personal snapshots stay unscoped. A shared copy is under its database id."""
    from setting import show_drive
    root = _app_data() / "file-versions"
    if database == show_drive(client).get("database"):
        return root
    return root / database


def _drop_snapshot(base, file_id, version):
    folder = base / file_id / version
    shutil.rmtree(folder, ignore_errors=True)
    parent = base / file_id
    if parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()


def _personal_has_version(client, personal_database, file_id, version):
    """True when the personal drive still holds this FileVersion, or the read failed."""
    try:
        rows = client.read_range(
            personal_database, FILE_SCHEMA_NAME, file_id, file=False)
    except Exception:
        return True
    for row in rows:
        if _version_key(row) == version:
            return True
    return False


def _drop_unscoped_shared_snapshots(client, personal_database, keep, deleted_by_file, deleted_births):
    """Drop older shared snapshots that were written before namespacing.

    Only versions this purge deleted from the shared database are removed.
    Leave an unscoped snapshot when the personal drive still holds that version,
    and leave a personal replacement snapshot that this purge never deleted.
    """
    root = _app_data() / "file-versions"
    for file_id, versions in sorted((deleted_by_file or {}).items()):
        kept = set(keep.get(file_id, set()))
        for version in sorted(versions):
            if version in kept:
                continue
            if _personal_has_version(client, personal_database, file_id, version):
                continue
            _drop_snapshot(root, file_id, version)
    for source, version in sorted(deleted_births):
        if version in keep.get(source, set()):
            continue
        if _personal_has_version(client, personal_database, source, version):
            continue
        _drop_snapshot(root, source, version)


def _drop_gone_snapshots(client, database, doomed, keep, deleted_births, deleted_by_file=None):
    """Remove snapshots only for versions this purge deleted.

    A replacement in progress has a snapshot before its FileVersion exists.
    Leave every snapshot that purge did not confirm deleted. Shared copies use
    the shared database namespace, so purging them leaves personal snapshots.
    """
    from setting import show_drive
    base = _snapshot_base(client, database)
    for file_id in sorted(doomed):
        folder = base / file_id
        kept = set(keep.get(file_id, set()))
        present = set()
        for row in client.read_range(database, FILE_SCHEMA_NAME, file_id, file=False):
            present.add(_version_key(row))
        if not folder.is_dir():
            continue
        for child in list(folder.iterdir()):
            if child.name in kept or child.name in present:
                continue
            _drop_snapshot(base, file_id, child.name)
    for source, version in sorted(deleted_births):
        if version in keep.get(source, set()):
            continue
        present = False
        for row in client.read_range(database, FILE_SCHEMA_NAME, source, file=False):
            if _version_key(row) == version:
                present = True
                break
        if not present:
            _drop_snapshot(base, source, version)
    personal_database = show_drive(client).get("database")
    if database != personal_database:
        _drop_unscoped_shared_snapshots(
            client, personal_database, keep, deleted_by_file, deleted_births)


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
    removed_versions, removed = _delete_absent_versions(client, database, actions, live)
    return {
        "database": database,
        "drive": drive,
        "item": {
            "id": item_id,
            "kind": node["kind"],
            "name": node["name"],
        },
        "removed": removed,
        "removed_versions": removed_versions,
        "action_id": action_key,
    }
