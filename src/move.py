"""Move one file between the personal drive and a shared database.

`lastdrive file move FILE_ID --db SOURCE --to-db DEST [--parent DEST_PARENT]`
copies the file's published version history into the destination database,
checks every hash, then trashes the original. Same-database moves stay on
`action write --action move`. An interrupted run leaves the source file live.
A retry finds local progress for that file id, clears any unfinished destination
copy of that file, and copies the current source again from scratch.
"""

from __future__ import annotations

import json
import shutil

from drive import (
    DRIVE_SCHEMA,
    action_id,
    latest_action_id,
    prepare_action,
    require_name,
    write_action,
)
from errors import AppError
from files import (
    FILE_SCHEMA_NAME,
    _commit_version,
    _contents_action_ids,
    _database_namespace,
    _digest,
    _placed_path,
    _prepare_version,
    _published_for_file,
    _require_attach,
    _version_fields,
    conflict_losers,
    published_versions,
    write_attached,
)
from links import refuse_linked_parent
from setting import data_dir, require_on, show_drive
from trash import _drop_gone_snapshots, _revision, _version_key, trash_item
from tree import _visible, list_actions, load_tree, shown_parent


_PROGRESS_DIR = "file-move"
_WRITE_LIMIT = 1024
_STAGING = "file-move-copy"


def _progress_path(client, file_id):
    folder = data_dir(client) / _PROGRESS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    return folder / (file_id + ".json")


def _read_progress(client, file_id):
    path = _progress_path(client, file_id)
    if not path.is_file():
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(body, dict):
        return None
    source = body.get("source_database")
    dest = body.get("dest_database")
    parent = body.get("parent_id")
    name = body.get("name")
    if not isinstance(source, str) or len(source) != 64:
        return None
    if not isinstance(dest, str) or len(dest) != 64:
        return None
    if not isinstance(parent, str):
        return None
    if not isinstance(name, str) or not name:
        return None
    return {
        "source_database": source,
        "dest_database": dest,
        "parent_id": parent,
        "name": name,
        "path": path,
    }


def _write_progress(client, file_id, *, source_database, dest_database, parent_id, name):
    path = _progress_path(client, file_id)
    body = {
        "file_id": file_id,
        "source_database": source_database,
        "dest_database": dest_database,
        "parent_id": parent_id,
        "name": name,
    }
    path.write_text(json.dumps(body, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _clear_progress(client, file_id):
    _progress_path(client, file_id).unlink(missing_ok=True)


def _write_deletes(client, database, mutations):
    for start in range(0, len(mutations), _WRITE_LIMIT):
        client.write(database, mutations[start:start + _WRITE_LIMIT])


def _version_row(client, database, file_id, version_id):
    for row in client.read_range(database, FILE_SCHEMA_NAME, file_id, file=False):
        item = _version_fields(row)
        if item["version_id"] == version_id:
            return item
    return None


def _contents_history(actions, file_id):
    rows = []
    for entry in actions or []:
        if not isinstance(entry, dict):
            continue
        record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
        if record.get("item_id") != file_id:
            continue
        kind = record.get("action")
        if kind not in ("add_file", "replace_contents"):
            continue
        version_id = entry.get("action_id")
        if not isinstance(version_id, str) or not version_id:
            continue
        expected = record.get("expected_version")
        rows.append({
            "version_id": version_id,
            "action": kind,
            "expected_version": expected if isinstance(expected, str) else "",
        })
    rows.sort(key=lambda row: row["version_id"])
    return rows


def _published_add_version(client, database, file_id, add_id, actions):
    if _version_row(client, database, file_id, add_id) is not None:
        return add_id
    rows = client.read_range(database, FILE_SCHEMA_NAME, file_id, file=False)
    published = published_versions(rows, actions, file_id)
    action_ids, _add_id = _contents_action_ids(actions, file_id)
    for item in published:
        version_id = item.get("version_id")
        if isinstance(version_id, str) and version_id and version_id not in action_ids:
            return version_id
    raise AppError("a file version is missing")


def _resolved_contents_history(client, database, file_id, actions):
    """Return the add version first, even when its action id sorts last."""
    history = _contents_history(actions, file_id)
    add = None
    rest = []
    for row in history:
        if row["action"] == "add_file":
            add = dict(row)
            continue
        rest.append(row)
    if add is None:
        return history
    add["version_id"] = _published_add_version(
        client, database, file_id, add["version_id"], actions)
    return [add] + rest


def _losing_replace(actions, version_id):
    return version_id in conflict_losers(actions)


def _load_stored_version(client, database, *, file_id, version_id):
    row = client.read_key(
        database, FILE_SCHEMA_NAME, file_id, version_id, file=True)
    if row is None:
        raise AppError("no version at that id")
    item = _version_fields(row)
    placed = _placed_path(row.get("file"))
    size, digest = _digest(placed)
    if size != item["size"] or digest != item["sha256"]:
        raise AppError("download failed the size or SHA-256 check")
    return {
        "size": item["size"],
        "sha256": item["sha256"],
        "media_type": item.get("media_type") or "",
        "payload": placed.read_bytes(),
    }


def _delete_dest_version(client, dest_database, storage_id, version_id):
    row = None
    for candidate in client.read_range(
            dest_database, FILE_SCHEMA_NAME, storage_id, file=False):
        if _version_key(candidate) == version_id:
            row = candidate
            break
    if row is None:
        return
    client.write(dest_database, [{
        "schema": FILE_SCHEMA_NAME,
        "op": "delete",
        "key": {"hash": storage_id, "range": version_id},
        "revision": _revision(row),
    }])
    _drop_gone_snapshots(
        client, dest_database, {storage_id}, {}, set(), {storage_id: {version_id}})


def _conflict_keep(client, dest_database, file_id):
    """Birth versions and actions a conflict copy of this file still needs.

    Purge of the original keeps those birth versions. A later return must not
    delete them, or the losing replace and the winning replace that still make
    the copy a loser. Actions at or before the birth keep the original present
    when that losing replace applies.
    """
    dest_database, _drive, items, _activity, actions = load_tree(client, dest_database)
    births = set()
    keep_actions = set()
    groups = {}
    for node in items.values():
        if not isinstance(node, dict) or node.get("kind") != "file":
            continue
        if node.get("conflict_source_id") != file_id:
            continue
        birth = node.get("conflict_version_id")
        if isinstance(birth, str) and birth:
            births.add(birth)
    for entry in actions:
        record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
        if record.get("item_id") != file_id:
            continue
        action_key = entry.get("action_id")
        if record.get("action") == "delete_forever" and isinstance(action_key, str):
            keep_actions.add(action_key)
        if record.get("action") != "replace_contents":
            continue
        expected = record.get("expected_version")
        if isinstance(expected, str) and expected and isinstance(action_key, str):
            groups.setdefault(expected, []).append(action_key)
    for birth in births:
        keep_actions.add(birth)
        expected = ""
        for entry in actions:
            if entry.get("action_id") != birth:
                continue
            record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
            value = record.get("expected_version")
            if isinstance(value, str):
                expected = value
            break
        for action_key in groups.get(expected, []):
            keep_actions.add(action_key)
        for entry in actions:
            record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
            action_key = entry.get("action_id")
            if record.get("item_id") == file_id and isinstance(action_key, str) and action_key <= birth:
                keep_actions.add(action_key)
    return births, keep_actions


def _drop_unkept_snapshots(client, dest_database, file_id, kept):
    root = data_dir(client)
    namespace = _database_namespace(client, dest_database)
    bases = []
    if namespace:
        bases.append(root / "file-versions" / namespace / file_id)
        bases.append(root / "thumbnails" / namespace / file_id)
    else:
        bases.append(root / "file-versions" / file_id)
        bases.append(root / "thumbnails" / file_id)
    for folder in bases:
        if not folder.is_dir():
            continue
        for child in list(folder.iterdir()):
            if child.name in kept:
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)


def _clear_unfinished_dest(client, dest_database, file_id):
    """Remove one unfinished destination copy so a retry can start clean."""
    births, keep_actions = _conflict_keep(client, dest_database, file_id)
    actions = list_actions(client, dest_database, dest_database)
    version_deletes = []
    for row in client.read_range(dest_database, FILE_SCHEMA_NAME, file_id, file=False):
        version_id = _version_key(row)
        if version_id in births:
            continue
        version_deletes.append({
            "schema": FILE_SCHEMA_NAME,
            "op": "delete",
            "key": {"hash": file_id, "range": version_id},
            "revision": _revision(row),
        })
    _write_deletes(client, dest_database, version_deletes)
    action_deletes = []
    for entry in actions:
        record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
        if record.get("item_id") != file_id:
            continue
        # A prior delete-forever must stay, or replay can rebirth a conflict copy
        # and an older add id would sort before that purge.
        if entry.get("action_id") in keep_actions or record.get("action") == "delete_forever":
            continue
        action_deletes.append({
            "schema": DRIVE_SCHEMA,
            "op": "delete",
            "key": {"hash": dest_database, "range": entry["action_id"]},
            "revision": entry["revision"],
        })
    _write_deletes(client, dest_database, action_deletes)
    _drop_unkept_snapshots(client, dest_database, file_id, births)
    shutil.rmtree(data_dir(client) / _STAGING / file_id, ignore_errors=True)
    for row in client.read_range(dest_database, FILE_SCHEMA_NAME, file_id, file=False):
        if _version_key(row) not in births:
            raise AppError("the unfinished destination copy could not be cleared")
    for entry in list_actions(client, dest_database, dest_database):
        record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
        if record.get("item_id") != file_id:
            continue
        if entry.get("action_id") in keep_actions or record.get("action") == "delete_forever":
            continue
        raise AppError("the unfinished destination copy could not be cleared")


def _action_taken(client, database, action_key):
    for entry in list_actions(client, database, database):
        if entry.get("action_id") == action_key:
            return True
    return False


def _kept_replace(client, database, file_id, version_id):
    """The kept replace that already publishes this version id, if it is still there."""
    for entry in list_actions(client, database, database):
        if entry.get("action_id") != version_id:
            continue
        record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
        return (record.get("item_id") == file_id
                and record.get("action") == "replace_contents")
    return False


def _latest_purge(client, database, file_id):
    latest = ""
    for entry in list_actions(client, database, database):
        record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
        if record.get("item_id") != file_id or record.get("action") != "delete_forever":
            continue
        action_key = entry.get("action_id")
        if isinstance(action_key, str) and action_key > latest:
            latest = action_key
    return latest


def _copy_action_key(client, dest_database, file_id, version_id, action):
    """Keep the source version id when that action id can still create the file."""
    taken = _action_taken(client, dest_database, version_id)
    purge = _latest_purge(client, dest_database, file_id) if action == "add_file" else ""
    if action == "add_file" and (taken or (purge and version_id <= purge)):
        return action_id(latest_action_id(client, dest_database, dest_database))
    if taken:
        raise AppError("a destination action id is already used")
    return version_id


def _write_copied_version(client, source_database, dest_database, *, file_id, name,
                          parent_id, version_id, action, expected_version,
                          existing, source_storage_id=None):
    read_id = source_storage_id or file_id
    namespace = _database_namespace(client, dest_database)
    present = _version_row(client, dest_database, file_id, version_id)
    meta = _version_row(client, source_database, read_id, version_id)
    if meta is None:
        raise AppError("a file version is missing")
    rewrite_record = False
    if present is not None:
        if (present["sha256"] == meta["sha256"] and present["size"] == meta["size"]
                and present.get("media_type") == meta.get("media_type")):
            return
        _delete_dest_version(client, dest_database, file_id, version_id)
        rewrite_record = True
    loaded = _load_stored_version(
        client, source_database, file_id=read_id, version_id=version_id)
    if loaded["sha256"] != meta["sha256"] or loaded["size"] != meta["size"]:
        raise AppError("download failed the size or SHA-256 check")
    staging = data_dir(client) / _STAGING / file_id
    staging.mkdir(parents=True, exist_ok=True)
    source = staging / (version_id + ".bytes")
    try:
        source.write_bytes(loaded["payload"])
        prepared = _prepare_version(
            source, item=file_id, version=version_id, stored_name=name,
            namespace=namespace, media_type=meta.get("media_type") or "")
        if (prepared["sha256"] != meta["sha256"] or prepared["size"] != meta["size"]
                or prepared.get("media_type") != meta.get("media_type")):
            shutil.rmtree(prepared["folder"], ignore_errors=True)
            if prepared.get("thumb_folder") is not None:
                shutil.rmtree(prepared["thumb_folder"], ignore_errors=True)
            prepared = _prepare_version(
                source, item=file_id, version=version_id, stored_name=name,
                namespace=namespace, media_type=meta.get("media_type") or "")
        if (prepared["sha256"] != meta["sha256"] or prepared["size"] != meta["size"]
                or prepared.get("media_type") != meta.get("media_type")):
            raise AppError("the destination file version failed the size or SHA-256 check")
        if rewrite_record:
            write_attached(client, dest_database, [prepared["mutation"]])
            stored = _version_row(client, dest_database, file_id, version_id)
            if (stored is None or stored["sha256"] != meta["sha256"]
                    or stored["size"] != meta["size"]
                    or stored.get("media_type") != meta.get("media_type")):
                raise AppError("the destination file version failed the size or SHA-256 check")
            return
        if action == "replace_contents" and _kept_replace(
                client, dest_database, file_id, version_id):
            write_attached(client, dest_database, [prepared["mutation"]])
            stored = _version_row(client, dest_database, file_id, version_id)
            if (stored is None or stored["sha256"] != meta["sha256"]
                    or stored["size"] != meta["size"]
                    or stored.get("media_type") != meta.get("media_type")):
                raise AppError("the destination file version failed the size or SHA-256 check")
            return
        dest_database, drive, _items, _activity, _actions = load_tree(client, dest_database)
        if action == "add_file" and existing is None:
            _database, _drive, _key, _record, action_mutation = prepare_action(
                client, dest_database, drive=drive, action="add_file",
                item_id=file_id, item_kind="file", parent_id=parent_id,
                name=name, action_key=_copy_action_key(
                    client, dest_database, file_id, version_id, "add_file"))
        else:
            _database, _drive, _key, _record, action_mutation = prepare_action(
                client, dest_database, drive=drive, action="replace_contents",
                item_id=file_id, item_kind="file", parent_id=parent_id,
                name="", action_key=_copy_action_key(
                    client, dest_database, file_id, version_id, "replace_contents"),
                expected_version=expected_version or None)
        stored = _commit_version(
            client, dest_database, item=file_id, version=version_id,
            prepared=prepared, action_mutation=action_mutation)
        if (stored["sha256"] != meta["sha256"] or stored["size"] != meta["size"]
                or stored.get("media_type") != meta.get("media_type")):
            raise AppError("the destination file version failed the size or SHA-256 check")
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _place_copied_file(client, dest_database, *, file_id, name, parent_id):
    dest_database, drive, items, _activity, _actions = load_tree(client, dest_database)
    node = items.get(file_id)
    if (not isinstance(node, dict) or node.get("kind") != "file"
            or not _visible(items, node)):
        raise AppError("a copied file is missing from the destination database")
    if node.get("name") != name:
        write_action(
            client, dest_database, drive=drive, action="rename", item_id=file_id,
            item_kind="file", parent_id=shown_parent(node), name=name)
        dest_database, drive, items, _activity, _actions = load_tree(
            client, dest_database)
        node = items.get(file_id)
        if not isinstance(node, dict):
            raise AppError("a copied file is missing from the destination database")
    current_parent = shown_parent(node)
    if current_parent != parent_id:
        write_action(
            client, dest_database, drive=drive, action="move", item_id=file_id,
            item_kind="file", parent_id=current_parent,
            name=node.get("name") or name, new_parent_id=parent_id)


def _refuse_dest_name(items, parent_id, name, file_id):
    """Refuse when another live child already uses this name."""
    for node in items.values():
        if not isinstance(node, dict):
            continue
        if shown_parent(node) != parent_id or not _visible(items, node):
            continue
        if node.get("name") == name and node.get("id") != file_id:
            raise AppError(
                "the destination already has that name; rename one of the files first")


def _copy_file_versions(client, source_database, dest_database, *, file_node, parent_id,
                        source_items, source_actions):
    _require_attach(client, dest_database)
    refuse_linked_parent(client, dest_database, parent_id)
    file_id = file_node["id"]
    name = file_node["name"]
    conflict_source = file_node.get("conflict_source_id")
    if isinstance(conflict_source, str) and conflict_source:
        birth_id = file_node.get("conflict_version_id")
        if not isinstance(birth_id, str) or not birth_id:
            raise AppError("a conflict copy is missing its birth version")
        dest_database, _drive, dest_items, _activity, _actions = load_tree(
            client, dest_database)
        existing = dest_items.get(file_id)
        if existing is not None and existing.get("kind") != "file":
            raise AppError("the destination database already has a non-file at that id")
        _write_copied_version(
            client, source_database, dest_database, file_id=file_id, name=name,
            parent_id=parent_id, version_id=birth_id, action="add_file",
            expected_version="", existing=existing,
            source_storage_id=conflict_source)
        history = _contents_history(source_actions, file_id)
        for row in history:
            if row["action"] == "replace_contents" and _losing_replace(
                    source_actions, row["version_id"]):
                continue
            _write_copied_version(
                client, source_database, dest_database, file_id=file_id, name=name,
                parent_id=parent_id, version_id=row["version_id"], action=row["action"],
                expected_version=row["expected_version"],
                existing={"id": file_id, "kind": "file"})
        _place_copied_file(
            client, dest_database, file_id=file_id, name=name, parent_id=parent_id)
        return

    history = _resolved_contents_history(
        client, source_database, file_id, source_actions)
    if not history:
        versions = _published_for_file(
            client, source_database, source_database, file_id,
            node=file_node, actions=source_actions)
        if not versions:
            raise AppError("that file has no published version")
        history = [{
            "version_id": versions[0]["version_id"],
            "action": "add_file",
            "expected_version": "",
        }]
        for version in versions[1:]:
            history.append({
                "version_id": version["version_id"],
                "action": "replace_contents",
                "expected_version": "",
            })

    dest_database, _drive, dest_items, _activity, _actions = load_tree(
        client, dest_database)
    existing = dest_items.get(file_id)
    if existing is not None and existing.get("kind") != "file":
        raise AppError("the destination database already has a non-file at that id")
    for row in history:
        if row["action"] == "replace_contents" and _losing_replace(
                source_actions, row["version_id"]):
            continue
        _write_copied_version(
            client, source_database, dest_database, file_id=file_id, name=name,
            parent_id=parent_id, version_id=row["version_id"], action=row["action"],
            expected_version=row["expected_version"], existing=existing)
        existing = {"id": file_id, "kind": "file"}
    _place_copied_file(
        client, dest_database, file_id=file_id, name=name, parent_id=parent_id)


def _expected_versions(client, source_database, *, file_node, source_items, source_actions):
    file_id = file_node["id"]
    expected = {}
    conflict_source = file_node.get("conflict_source_id")
    if isinstance(conflict_source, str) and conflict_source:
        birth_id = file_node.get("conflict_version_id")
        if isinstance(birth_id, str) and birth_id:
            expected[(file_id, birth_id)] = conflict_source
        for row in _contents_history(source_actions, file_id):
            if row["action"] == "replace_contents" and _losing_replace(
                    source_actions, row["version_id"]):
                continue
            expected[(file_id, row["version_id"])] = file_id
        return expected
    history = _resolved_contents_history(
        client, source_database, file_id, source_actions)
    if not history:
        versions = _published_for_file(
            client, source_database, source_database, file_id,
            node=file_node, actions=source_actions)
        for version in versions:
            expected[(file_id, version["version_id"])] = file_id
        return expected
    for row in history:
        if row["action"] == "replace_contents" and _losing_replace(
                source_actions, row["version_id"]):
            continue
        expected[(file_id, row["version_id"])] = file_id
    return expected


def _verify_copied_hashes(client, source_database, dest_database, *, file_node,
                          source_items, source_actions):
    expected = _expected_versions(
        client, source_database, file_node=file_node, source_items=source_items,
        source_actions=source_actions)
    checked = []
    file_id = file_node["id"]
    for (storage_id, version_id), read_id in sorted(expected.items()):
        meta = _version_row(client, source_database, read_id, version_id)
        if meta is None and read_id != file_id:
            meta = _version_row(client, source_database, file_id, version_id)
        if meta is None:
            raise AppError("a file version is missing")
        present = _version_row(client, dest_database, storage_id, version_id)
        if present is None:
            raise AppError("a destination file version is missing after the copy")
        if (present["sha256"] != meta["sha256"] or present["size"] != meta["size"]
                or present.get("media_type") != meta.get("media_type")):
            raise AppError("a destination file version failed the size or SHA-256 check")
        checked.append({
            "file_id": file_id,
            "version_id": version_id,
            "sha256": meta["sha256"],
            "size": meta["size"],
            "media_type": meta.get("media_type") or "",
        })
    kept = {version_id for (_storage, version_id) in expected}
    births, _keep_actions = _conflict_keep(client, dest_database, file_id)
    kept.update(births)
    for row in client.read_range(dest_database, FILE_SCHEMA_NAME, file_id, file=False):
        if _version_key(row) not in kept:
            raise AppError("the destination still holds an excluded file version")
    return checked


def move_file(client, file_id, *, source_database, dest_database, parent_id=""):
    """Copy one live file into another drive database, then trash the original."""
    from roles import require_attach, require_write
    require_on(client)
    personal = show_drive(client)
    file_id = require_name(file_id, "file id")
    source_database = client.database_id(require_name(source_database, "database with --db"))
    dest_database = client.database_id(require_name(dest_database, "database with --to-db"))
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if source_database == dest_database:
        raise AppError("use action write --action move to move inside one database")
    # Crossing databases copies bytes into the destination, then trashes the source.
    require_attach(client, dest_database)
    require_write(client, source_database, "move a file across databases")

    source_database, _drive, source_items, _activity, source_actions = load_tree(
        client, source_database)
    source = source_items.get(file_id)
    progress = _read_progress(client, file_id)

    if source is None or source.get("kind") != "file" or not _visible(source_items, source):
        if progress is not None and progress["source_database"] == source_database:
            dest_database, _ddrive, dest_items, _dactivity, _dactions = load_tree(
                client, dest_database)
            dest = dest_items.get(file_id)
            if (isinstance(dest, dict) and dest.get("kind") == "file"
                    and _visible(dest_items, dest)
                    and shown_parent(dest) == progress["parent_id"]):
                _clear_progress(client, file_id)
                return {
                    "file": {
                        "id": file_id,
                        "kind": "file",
                        "name": dest.get("name") or progress["name"],
                        "parent_id": shown_parent(dest),
                    },
                    "source_database": source_database,
                    "dest_database": dest_database,
                    "copied": [],
                    "trashed": True,
                    "resumed": True,
                }
        raise AppError("no live file at that id")

    name = source.get("name")
    if not isinstance(name, str) or not name:
        raise AppError("that file has no name")

    dest_database, dest_drive, dest_items, _dactivity, _dactions = load_tree(
        client, dest_database)
    if parent_id:
        parent = dest_items.get(parent_id)
        if parent is None or parent.get("kind") != "folder" or not _visible(dest_items, parent):
            raise AppError("no live folder at that destination parent")
    refuse_linked_parent(client, dest_database, parent_id)

    existing_dest = dest_items.get(file_id)
    unfinished = (
        progress is not None
        and progress["source_database"] == source_database
        and progress["dest_database"] == dest_database
    )
    if isinstance(existing_dest, dict) and existing_dest.get("kind") == "file" and not unfinished:
        if _visible(dest_items, existing_dest):
            raise AppError("that file is already in the destination database")
        raise AppError("that file id is already in the destination trash; purge it first")

    _write_progress(
        client, file_id, source_database=source_database,
        dest_database=dest_database, parent_id=parent_id, name=name)
    needs_clear = unfinished
    if not needs_clear:
        if client.read_range(dest_database, FILE_SCHEMA_NAME, file_id, file=False):
            needs_clear = True
        else:
            for entry in list_actions(client, dest_database, dest_database):
                record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
                if record.get("item_id") == file_id:
                    needs_clear = True
                    break
    if needs_clear:
        _clear_unfinished_dest(client, dest_database, file_id)

    source_database, _drive, source_items, _activity, source_actions = load_tree(
        client, source_database)
    source = source_items.get(file_id)
    if source is None or source.get("kind") != "file" or not _visible(source_items, source):
        raise AppError("no live file at that id")
    name = source["name"]

    _copy_file_versions(
        client, source_database, dest_database, file_node=source,
        parent_id=parent_id, source_items=source_items, source_actions=source_actions)
    checked = _verify_copied_hashes(
        client, source_database, dest_database, file_node=source,
        source_items=source_items, source_actions=source_actions)

    dest_database, dest_drive, dest_items, _dactivity, _dactions = load_tree(
        client, dest_database)
    _refuse_dest_name(dest_items, parent_id, name, file_id)
    placed = dest_items.get(file_id)
    if (placed is None or placed.get("kind") != "file" or not _visible(dest_items, placed)
            or shown_parent(placed) != parent_id or placed.get("name") != name):
        raise AppError("the destination file is missing after the copy")

    source_database, _drive, source_items, _activity, source_actions = load_tree(
        client, source_database)
    still = source_items.get(file_id)
    if still is None or still.get("kind") != "file" or not _visible(source_items, still):
        raise AppError("the source file changed while moving")
    if still.get("name") != name:
        raise AppError("the source file changed while moving")
    current = _expected_versions(
        client, source_database, file_node=still, source_items=source_items,
        source_actions=source_actions)
    copied = {(row["file_id"], row["version_id"]): row for row in checked}
    if set(current) != set(copied):
        raise AppError("the source file changed while moving")
    for (storage_id, version_id), read_id in current.items():
        meta = _version_row(client, source_database, read_id, version_id)
        if meta is None and read_id != file_id:
            meta = _version_row(client, source_database, file_id, version_id)
        prior = copied.get((storage_id, version_id))
        if (meta is None or prior is None
                or meta["sha256"] != prior["sha256"] or meta["size"] != prior["size"]
                or (meta.get("media_type") or "") != (prior.get("media_type") or "")):
            raise AppError("the source file changed while moving")

    dest_database, dest_drive, dest_items, _dactivity, _dactions = load_tree(
        client, dest_database)
    placed = dest_items.get(file_id)
    if (placed is None or placed.get("kind") != "file" or not _visible(dest_items, placed)
            or shown_parent(placed) != parent_id or placed.get("name") != name):
        raise AppError("the destination file is missing after the copy")
    for row in checked:
        present = _version_row(client, dest_database, row["file_id"], row["version_id"])
        if (present is None or present["sha256"] != row["sha256"]
                or present["size"] != row["size"]
                or (present.get("media_type") or "") != (row.get("media_type") or "")):
            raise AppError("a destination file version failed the size or SHA-256 check")

    trashed = trash_item(client, source_database, item_id=file_id)
    _clear_progress(client, file_id)

    dest_database, dest_drive, dest_items, _dactivity, _dactions = load_tree(
        client, dest_database)
    final = dest_items.get(file_id)
    if final is None or not _visible(dest_items, final):
        raise AppError("the destination file is missing after the move")
    source_database, _drive, source_items, _activity, _sactions = load_tree(
        client, source_database)
    left = source_items.get(file_id)
    if left is not None and _visible(source_items, left):
        raise AppError("the source file is still live after the move")

    return {
        "file": {
            "id": file_id,
            "kind": "file",
            "name": final.get("name") or name,
            "parent_id": shown_parent(final),
        },
        "source_database": source_database,
        "dest_database": dest_database,
        "copied": checked,
        "trash": trashed,
        "personal": {
            "database": personal["database"],
            "name": personal["name"],
        },
    }
