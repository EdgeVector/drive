"""Shared folders: one People database per shared folder.

share create --name asks People for an empty shared database, writes the first
root create_folder there, then places a FolderLink at the personal drive root.

share create --folder copies a live personal folder and its published file
versions into a new shared database. The private folder stays until the owner
removes it. The FolderLink is written only after every copied hash matches, so
an interrupted run never shows two copies in My Drive. A retry resumes the same
unfinished shared database from a local progress file.
"""

from __future__ import annotations

import json
import shutil

from drive import DRIVE_SCHEMAS, prepare_action, require_name, write_action
from errors import AppError
from files import (
    FILE_SCHEMA_NAME,
    _commit_version,
    _contents_action_ids,
    _digest,
    _load_version,
    _placed_path,
    _prepare_version,
    _published_for_file,
    _require_attach,
    _version_fields,
    conflict_item_id,
    conflict_losers,
    published_versions,
)
from links import folder_link, write_folder_link
from people import create_app_database
from setting import data_dir, require_on, show_drive
from trash import (
    _drop_gone_snapshots,
    _revision,
    _version_key,
    list_trash,
    purge_item,
    restore_item,
    trash_item,
)
from tree import (
    _visible,
    create_folder,
    folder_id as mint_folder_id,
    in_trash,
    list_actions,
    list_folder,
    load_tree,
    shown_parent,
)


_NAME_LIMIT = 128
_SHARED_MARKER = " (shared)"
_PROGRESS_DIR = "share-existing"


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


def _personal_root_names(client, personal_database):
    listed = list_folder(client, personal_database)
    names = set()
    for item in listed.get("items") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            names.add(item["name"])
    return names


def _personal_root_name_taken(client, personal_database, name):
    return name in _personal_root_names(client, personal_database)


def shared_link_name(name):
    """Build NAME (shared), shortening the stem so the result stays within 128."""
    name = name if isinstance(name, str) and name else "folder"
    marker = _SHARED_MARKER
    budget = _NAME_LIMIT - len(marker)
    if budget < 1:
        return marker.strip()[:_NAME_LIMIT]
    if len(name) > budget:
        name = name[:budget]
    return name + marker


def link_folder_name(preferred, taken):
    """Choose a personal-root name for the FolderLink."""
    if preferred not in taken:
        return preferred
    alternate = shared_link_name(preferred)
    if alternate not in taken:
        return alternate
    raise AppError(
        "a folder named that and the shared link name are already at the personal drive root")


def _progress_path(client, folder_id):
    folder = data_dir(client) / _PROGRESS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    return folder / (folder_id + ".json")


def _read_progress(client, folder_id):
    path = _progress_path(client, folder_id)
    if not path.is_file():
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(body, dict):
        return None
    database = body.get("database_id")
    name = body.get("name")
    if not isinstance(database, str) or len(database) != 64:
        return None
    if not isinstance(name, str) or not name:
        return None
    out = {"database_id": database, "name": name, "path": path}
    link_folder_id = body.get("link_folder_id")
    link_name = body.get("link_name")
    if isinstance(link_folder_id, str) and link_folder_id:
        out["link_folder_id"] = link_folder_id
    if isinstance(link_name, str) and link_name:
        out["link_name"] = link_name
    return out


def _write_progress(client, folder_id, *, database_id, name,
                    link_folder_id=None, link_name=None):
    path = _progress_path(client, folder_id)
    body = {
        "database_id": database_id,
        "name": name,
        "source_folder_id": folder_id,
    }
    existing = _read_progress(client, folder_id)
    if existing is not None and existing.get("database_id") == database_id:
        if isinstance(existing.get("link_folder_id"), str):
            body["link_folder_id"] = existing["link_folder_id"]
        if isinstance(existing.get("link_name"), str):
            body["link_name"] = existing["link_name"]
    if isinstance(link_folder_id, str) and link_folder_id:
        body["link_folder_id"] = link_folder_id
    if isinstance(link_name, str) and link_name:
        body["link_name"] = link_name
    path.write_text(json.dumps(body, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _clear_progress(client, folder_id):
    path = _progress_path(client, folder_id)
    path.unlink(missing_ok=True)


def _database_present(client, database_id):
    for row in client.databases_list().get("databases") or []:
        if isinstance(row, dict) and row.get("id") == database_id:
            return True
    return False


def _live_children(items, parent_id):
    rows = []
    for node in items.values():
        if not isinstance(node, dict):
            continue
        if shown_parent(node) != parent_id:
            continue
        if not _visible(items, node):
            continue
        rows.append(node)
    rows.sort(key=lambda node: (node.get("name") or "", node.get("id") or ""))
    return rows


def _ensure_folder(client, database, *, item_id, name, parent_id):
    database, drive, items, _activity, _actions = load_tree(client, database)
    existing = items.get(item_id)
    if existing is not None:
        if existing.get("kind") != "folder":
            raise AppError("the shared database already has a non-folder at that id")
        return {
            "id": item_id,
            "kind": "folder",
            "name": existing.get("name") or name,
            "parent_id": shown_parent(existing),
        }
    written = write_action(
        client, database, drive=drive, action="create_folder", item_id=item_id,
        item_kind="folder", parent_id=parent_id, name=name)
    return {
        "id": item_id,
        "kind": "folder",
        "name": name,
        "parent_id": parent_id,
        "action_id": written["action_id"],
    }


def _ensure_personal_link_folder(client, personal_database, *, item_id, name):
    """Create or reuse the personal-root folder that will hold the FolderLink."""
    personal_database, drive, items, _activity, _actions = load_tree(
        client, personal_database)
    existing = items.get(item_id)
    if existing is not None:
        if existing.get("kind") != "folder" or not _visible(items, existing):
            raise AppError("the personal drive already has that shared link folder id")
        if shown_parent(existing) != "":
            raise AppError("the shared link folder is not at the personal drive root")
        return {
            "folder": {
                "id": item_id,
                "kind": "folder",
                "name": existing.get("name") or name,
                "parent_id": "",
            },
            "action_id": None,
        }
    written = write_action(
        client, personal_database, drive=drive, action="create_folder",
        item_id=item_id, item_kind="folder", parent_id="", name=name)
    return {
        "folder": {
            "id": item_id,
            "kind": "folder",
            "name": name,
            "parent_id": "",
        },
        "action_id": written["action_id"],
    }


def _shared_version_row(client, database, file_id, version_id):
    for row in client.read_range(database, FILE_SCHEMA_NAME, file_id, file=False):
        item = _version_fields(row)
        if item["version_id"] == version_id:
            return item
    return None


def _contents_history(actions, file_id):
    """Contents writes for one file, including replaces that later lost a conflict."""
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
    """FileVersion id for an add. Older adds stored a different initial version id."""
    if _shared_version_row(client, database, file_id, add_id) is not None:
        return add_id
    rows = client.read_range(database, FILE_SCHEMA_NAME, file_id, file=False)
    published = published_versions(rows, actions, file_id)
    action_ids, _add_id = _contents_action_ids(actions, file_id)
    for item in published:
        version_id = item.get("version_id")
        if isinstance(version_id, str) and version_id and version_id not in action_ids:
            return version_id
    raise AppError("a personal file version is missing")


def _resolved_contents_history(client, database, file_id, actions):
    history = _contents_history(actions, file_id)
    if history and history[0]["action"] == "add_file":
        history[0] = dict(history[0])
        history[0]["version_id"] = _published_add_version(
            client, database, file_id, history[0]["version_id"], actions)
    return history


def _private_conflict_replace(actions, items, source_id, version_id):
    """Skip a losing replace unless its conflict copy is live inside the shared folder."""
    if version_id not in conflict_losers(actions):
        return False
    copy_id = conflict_item_id(version_id)
    node = items.get(copy_id)
    return not (
        isinstance(node, dict)
        and node.get("kind") == "file"
        and _visible(items, node)
        and _is_descendant(items, copy_id, source_id)
    )


def _conflict_source_in_folder(items, source_id, folder_id):
    """True when the conflict original is still a live file under the shared folder."""
    node = items.get(source_id) if isinstance(source_id, str) else None
    if not isinstance(node, dict) or node.get("kind") != "file":
        return False
    if not _visible(items, node):
        return False
    return _is_descendant(items, source_id, folder_id)


def _ensure_shared_ancestors(client, shared_database, personal_items, parent_id, root_id):
    """Create the personal folder chain for a file copied ahead of its parent walk."""
    if not parent_id or parent_id == root_id:
        return
    chain = []
    current = parent_id
    seen = set()
    while current and current != root_id and current not in seen:
        seen.add(current)
        node = personal_items.get(current)
        if not isinstance(node, dict) or node.get("kind") != "folder" or not _visible(personal_items, node):
            raise AppError("a folder under the shared source is missing")
        chain.append(node)
        current = shown_parent(node)
    if current != root_id:
        raise AppError("a folder under the shared source is missing")
    for node in reversed(chain):
        _ensure_folder(
            client, shared_database, item_id=node["id"], name=node["name"],
            parent_id=shown_parent(node) or "")


def _load_stored_version(client, database, *, file_id, version_id):
    """Download one stored FileVersion, including a replace that lost a conflict."""
    row = client.read_key(
        database, FILE_SCHEMA_NAME, file_id, version_id, file=True)
    if row is None:
        raise AppError("no version at that id")
    item = _version_fields(row)
    placed = _placed_path(row.get("file"))
    size, digest = _digest(placed)
    if size != item["size"] or digest != item["sha256"]:
        raise AppError("download failed the size or SHA-256 check")
    payload = placed.read_bytes()
    return {
        "size": item["size"],
        "sha256": item["sha256"],
        "payload": payload,
    }


def _refuse_nested_links(client, personal_database, items, source_id):
    """A FolderLink inside the source would copy as an empty ordinary folder."""
    stack = [source_id]
    while stack:
        parent_id = stack.pop()
        for child in _live_children(items, parent_id):
            if child.get("kind") != "folder":
                continue
            if folder_link(client, personal_database, child["id"]) is not None:
                raise AppError("that folder contains a shared folder link")
            stack.append(child["id"])


def _delete_shared_version(client, shared_database, storage_id, version_id):
    """Remove one shared FileVersion and its namespaced snapshot."""
    row = None
    for candidate in client.read_range(
            shared_database, FILE_SCHEMA_NAME, storage_id, file=False):
        if _version_key(candidate) == version_id:
            row = candidate
            break
    if row is None:
        return
    client.write(shared_database, [{
        "schema": FILE_SCHEMA_NAME,
        "op": "delete",
        "key": {"hash": storage_id, "range": version_id},
        "revision": _revision(row),
    }])
    _drop_gone_snapshots(
        client, shared_database, {storage_id}, {}, set(), {storage_id: {version_id}})


def _write_copied_version(client, personal_database, shared_database, *, file_id, name,
                          parent_id, version_id, action, expected_version, storage_id,
                          existing, source_storage_id=None):
    read_id = source_storage_id or storage_id
    present = _shared_version_row(client, shared_database, storage_id, version_id)
    meta = _shared_version_row(client, personal_database, read_id, version_id)
    if meta is None:
        raise AppError("a personal file version is missing")
    rewrite_record = False
    if present is not None:
        if (present["sha256"] == meta["sha256"] and present["size"] == meta["size"]
                and present.get("media_type") == meta.get("media_type")):
            return
        _delete_shared_version(client, shared_database, storage_id, version_id)
        rewrite_record = True
    loaded = _load_stored_version(
        client, personal_database, file_id=read_id, version_id=version_id)
    if loaded["sha256"] != meta["sha256"] or loaded["size"] != meta["size"]:
        raise AppError("download failed the size or SHA-256 check")
    staging = data_dir(client) / "share-copy" / file_id
    staging.mkdir(parents=True, exist_ok=True)
    source = staging / (version_id + ".bytes")
    try:
        source.write_bytes(loaded["payload"])
        prepared = _prepare_version(
            source, item=storage_id, version=version_id, stored_name=name,
            namespace=shared_database, media_type=meta.get("media_type") or "")
        if (prepared["sha256"] != meta["sha256"] or prepared["size"] != meta["size"]
                or prepared.get("media_type") != meta.get("media_type")):
            shutil.rmtree(prepared["folder"], ignore_errors=True)
            if prepared.get("thumb_folder") is not None:
                shutil.rmtree(prepared["thumb_folder"], ignore_errors=True)
            prepared = _prepare_version(
                source, item=storage_id, version=version_id, stored_name=name,
                namespace=shared_database, media_type=meta.get("media_type") or "")
        if (prepared["sha256"] != meta["sha256"] or prepared["size"] != meta["size"]
                or prepared.get("media_type") != meta.get("media_type")):
            raise AppError("the shared file version failed the size or SHA-256 check")
        if rewrite_record:
            client.write(shared_database, [prepared["mutation"]])
            stored = _shared_version_row(client, shared_database, storage_id, version_id)
            if (stored is None or stored["sha256"] != meta["sha256"]
                    or stored["size"] != meta["size"]
                    or stored.get("media_type") != meta.get("media_type")):
                raise AppError("the shared file version failed the size or SHA-256 check")
            return
        shared_database, drive, _items, _activity, _actions = load_tree(
            client, shared_database)
        if action == "add_file" and existing is None:
            _database, _drive, _key, _record, action_mutation = prepare_action(
                client, shared_database, drive=drive, action="add_file",
                item_id=file_id, item_kind="file", parent_id=parent_id,
                name=name, action_key=version_id)
        else:
            _database, _drive, _key, _record, action_mutation = prepare_action(
                client, shared_database, drive=drive, action="replace_contents",
                item_id=file_id, item_kind="file", parent_id=parent_id,
                name="", action_key=version_id,
                expected_version=expected_version or None)
        stored = _commit_version(
            client, shared_database, item=storage_id, version=version_id,
            prepared=prepared, action_mutation=action_mutation)
        if (stored["sha256"] != meta["sha256"] or stored["size"] != meta["size"]
                or stored.get("media_type") != meta.get("media_type")):
            raise AppError("the shared file version failed the size or SHA-256 check")
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _ensure_file_versions(client, personal_database, shared_database, *, file_node, parent_id,
                          personal_items, personal_actions, source_id):
    """Copy one file's contents history so shared conflict copies can replay."""
    _require_attach(client, shared_database)
    file_id = file_node["id"]
    name = file_node["name"]
    conflict_source = file_node.get("conflict_source_id")
    if isinstance(conflict_source, str) and conflict_source:
        if _conflict_source_in_folder(personal_items, conflict_source, source_id):
            source_node = personal_items.get(conflict_source)
            source_parent = shown_parent(source_node) or parent_id
            _ensure_shared_ancestors(
                client, shared_database, personal_items, source_parent, source_id)
            _ensure_file_versions(
                client, personal_database, shared_database, file_node=source_node,
                parent_id=source_parent, personal_items=personal_items,
                personal_actions=personal_actions, source_id=source_id)
            shared_database, _drive, shared_items, _activity, _actions = load_tree(
                client, shared_database)
            if shared_items.get(file_id) is None:
                raise AppError("a conflict copy could not be reproduced in the shared database")
            history = _contents_history(personal_actions, file_id)
            for row in history:
                if row["action"] == "replace_contents" and _private_conflict_replace(
                        personal_actions, personal_items, source_id, row["version_id"]):
                    continue
                _write_copied_version(
                    client, personal_database, shared_database, file_id=file_id, name=name,
                    parent_id=parent_id, version_id=row["version_id"], action=row["action"],
                    expected_version=row["expected_version"], storage_id=file_id,
                    existing=shared_items.get(file_id))
            return
        birth_id = file_node.get("conflict_version_id")
        if not isinstance(birth_id, str) or not birth_id:
            raise AppError("a conflict copy is missing its birth version")
        shared_database, _drive, shared_items, _activity, _actions = load_tree(
            client, shared_database)
        existing = shared_items.get(file_id)
        if existing is not None and existing.get("kind") != "file":
            raise AppError("the shared database already has a non-file at that id")
        birth_on_source = _shared_version_row(
            client, shared_database, conflict_source, birth_id)
        # A retry after the original left the folder may already have the
        # conflict copy from the original's losing replace. That action key
        # is occupied, and the birth bytes stay under the original file id.
        if existing is not None and birth_on_source is not None:
            history = _contents_history(personal_actions, file_id)
            for row in history:
                if row["version_id"] == birth_id:
                    continue
                if row["action"] == "replace_contents" and _private_conflict_replace(
                        personal_actions, personal_items, source_id, row["version_id"]):
                    continue
                _write_copied_version(
                    client, personal_database, shared_database, file_id=file_id, name=name,
                    parent_id=parent_id, version_id=row["version_id"], action=row["action"],
                    expected_version=row["expected_version"], storage_id=file_id,
                    existing=existing)
            return
        _write_copied_version(
            client, personal_database, shared_database, file_id=file_id, name=name,
            parent_id=parent_id, version_id=birth_id, action="add_file",
            expected_version="", storage_id=file_id, existing=existing,
            source_storage_id=conflict_source)
        history = _contents_history(personal_actions, file_id)
        for row in history:
            if row["action"] == "replace_contents" and _private_conflict_replace(
                    personal_actions, personal_items, source_id, row["version_id"]):
                continue
            _write_copied_version(
                client, personal_database, shared_database, file_id=file_id, name=name,
                parent_id=parent_id, version_id=row["version_id"], action=row["action"],
                expected_version=row["expected_version"], storage_id=file_id,
                existing={"id": file_id, "kind": "file"})
        return

    history = _resolved_contents_history(
        client, personal_database, file_id, personal_actions)
    if not history:
        versions = _published_for_file(
            client, personal_database, personal_database, file_id,
            node=file_node, actions=personal_actions)
        if not versions:
            raise AppError("a file under the shared folder has no published version")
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

    shared_database, _drive, shared_items, _activity, _actions = load_tree(
        client, shared_database)
    existing = shared_items.get(file_id)
    if existing is not None and existing.get("kind") != "file":
        raise AppError("the shared database already has a non-file at that id")
    for row in history:
        if row["action"] == "replace_contents" and _private_conflict_replace(
                personal_actions, personal_items, source_id, row["version_id"]):
            continue
        _write_copied_version(
            client, personal_database, shared_database, file_id=file_id, name=name,
            parent_id=parent_id, version_id=row["version_id"], action=row["action"],
            expected_version=row["expected_version"], storage_id=file_id,
            existing=existing)
        existing = {"id": file_id, "kind": "file"}


def _copy_tree(client, personal_database, shared_database, *, source_id, source_name):
    """Copy the live folder tree into the shared database. Trash is left private."""
    personal_database, _drive, personal_items, _activity, personal_actions = load_tree(
        client, personal_database)
    source = personal_items.get(source_id)
    if source is None or source.get("kind") != "folder" or not _visible(personal_items, source):
        raise AppError("no live folder at that id")
    if source.get("name") != source_name:
        raise AppError("that folder changed name while sharing")

    root = _ensure_folder(
        client, shared_database, item_id=source_id, name=source_name, parent_id="")
    stack = [(source_id, source_id)]
    copied_files = 0
    while stack:
        personal_parent, shared_parent = stack.pop()
        personal_database, _drive, personal_items, _activity, personal_actions = load_tree(
            client, personal_database)
        children = _live_children(personal_items, personal_parent)
        deferred = []
        for child in children:
            if child["kind"] == "folder":
                if folder_link(client, personal_database, child["id"]) is not None:
                    raise AppError("that folder contains a shared folder link")
                _ensure_folder(
                    client, shared_database, item_id=child["id"], name=child["name"],
                    parent_id=shared_parent)
                stack.append((child["id"], child["id"]))
            elif child["kind"] == "file" and child.get("conflict_source_id"):
                deferred.append(child)
            elif child["kind"] == "file":
                _ensure_file_versions(
                    client, personal_database, shared_database, file_node=child,
                    parent_id=shared_parent, personal_items=personal_items,
                    personal_actions=personal_actions, source_id=source_id)
                copied_files += 1
        for child in deferred:
            _ensure_file_versions(
                client, personal_database, shared_database, file_node=child,
                parent_id=shared_parent, personal_items=personal_items,
                personal_actions=personal_actions, source_id=source_id)
            copied_files += 1
    return root, copied_files


def _is_descendant(items, item_id, root_id):
    if item_id == root_id:
        return True
    seen = set()
    current = item_id
    while current and current not in seen:
        seen.add(current)
        node = items.get(current)
        if not isinstance(node, dict):
            return False
        parent = shown_parent(node)
        if parent == root_id:
            return True
        current = parent
    return False


def _live_descendant_ids(items, root_id):
    ids = set()
    stack = [root_id]
    while stack:
        parent_id = stack.pop()
        for child in _live_children(items, parent_id):
            ids.add(child["id"])
            if child.get("kind") == "folder":
                stack.append(child["id"])
    return ids


def _restore_shared_chain(client, shared_database, items, item_id, source_id):
    chain = []
    current = item_id
    seen = set()
    while current and current != source_id and current not in seen:
        seen.add(current)
        node = items.get(current)
        if not isinstance(node, dict):
            break
        if node.get("trashed"):
            chain.append(current)
        current = shown_parent(node)
    for restore_id in reversed(chain):
        shared_database, _drive, items, _activity, _actions = load_tree(
            client, shared_database)
        node = items.get(restore_id)
        if not isinstance(node, dict) or not node.get("trashed"):
            continue
        restore_item(client, shared_database, item_id=restore_id)


def _purge_excluded_shared_items(client, shared_database, shared_items, *, source_id,
                                 personal_live):
    """Delete forever every shared item that is not a live personal source descendant."""
    extras = []
    for item_id, node in shared_items.items():
        if item_id == source_id or not isinstance(node, dict):
            continue
        if not _is_descendant(shared_items, item_id, source_id):
            continue
        if item_id in personal_live and _visible(shared_items, node):
            continue
        if item_id in personal_live:
            continue
        extras.append(node)
    extra_ids = {node["id"] for node in extras}
    roots = [node for node in extras if shown_parent(node) not in extra_ids]
    roots.sort(key=lambda node: node["id"])
    for node in roots:
        item_id = node["id"]
        current = shared_items.get(item_id)
        if current is None:
            continue
        if not in_trash(shared_items, current):
            trash_item(client, shared_database, item_id=item_id)
        purge_item(client, shared_database, item_id=item_id)
        shared_database, _drive, shared_items, _activity, _actions = load_tree(
            client, shared_database)


def _expected_shared_versions(client, personal_database, *, file_node, personal_items,
                              personal_actions, source_id):
    """Version ids and storage ids that a live personal file may keep in the shared DB."""
    file_id = file_node["id"]
    conflict_source = file_node.get("conflict_source_id")
    expected = {}
    if isinstance(conflict_source, str) and conflict_source:
        if not _conflict_source_in_folder(personal_items, conflict_source, source_id):
            birth_id = file_node.get("conflict_version_id")
            if isinstance(birth_id, str) and birth_id:
                expected[(file_id, birth_id)] = file_id
                expected[(conflict_source, birth_id)] = conflict_source
            history = _contents_history(personal_actions, file_id)
            for row in history:
                if row["action"] == "replace_contents" and _private_conflict_replace(
                        personal_actions, personal_items, source_id, row["version_id"]):
                    continue
                expected[(file_id, row["version_id"])] = file_id
            return expected
    history = _resolved_contents_history(
        client, personal_database, file_id, personal_actions)
    if not history:
        versions = _published_for_file(
            client, personal_database, personal_database, file_id,
            node=file_node, actions=personal_actions)
        for version in versions:
            storage_id = version.get("storage_id") or file_id
            expected[(storage_id, version["version_id"])] = storage_id
            if storage_id != file_id:
                expected[(file_id, version["version_id"])] = file_id
        return expected
    for row in history:
        if row["action"] == "replace_contents" and _private_conflict_replace(
                personal_actions, personal_items, source_id, row["version_id"]):
            continue
        expected[(file_id, row["version_id"])] = file_id
    return expected


def _shared_file_storage_ids(shared_items, shared_actions, *, source_id):
    """Storage ids that may still hold FileVersions under the shared source tree."""
    scanned = set()
    for item_id, node in shared_items.items():
        if item_id == source_id or not isinstance(node, dict):
            continue
        if not _is_descendant(shared_items, item_id, source_id):
            continue
        if node.get("kind") != "file":
            continue
        scanned.add(item_id)
        conflict_source = node.get("conflict_source_id")
        if isinstance(conflict_source, str) and conflict_source:
            scanned.add(conflict_source)
    for entry in shared_actions or []:
        if not isinstance(entry, dict):
            continue
        record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
        if record.get("action") not in ("add_file", "replace_contents"):
            continue
        item_id = record.get("item_id")
        if isinstance(item_id, str) and item_id:
            scanned.add(item_id)
    return scanned


def _drop_excluded_shared_versions(client, personal_database, shared_database, *, source_id):
    """Remove leftover FileVersions that are not part of the live personal source."""
    personal_database, _drive, personal_items, _activity, personal_actions = load_tree(
        client, personal_database)
    shared_database, _shared_drive, shared_items, _shared_activity, shared_actions = load_tree(
        client, shared_database)
    personal_live = _live_descendant_ids(personal_items, source_id)
    keep = {}
    for item_id in sorted(personal_live):
        node = personal_items.get(item_id)
        if not isinstance(node, dict) or node.get("kind") != "file":
            continue
        for (storage_id, version_id), _storage in _expected_shared_versions(
                client, personal_database, file_node=node, personal_items=personal_items,
                personal_actions=personal_actions, source_id=source_id).items():
            keep.setdefault(storage_id, set()).add(version_id)

    scanned = set(keep)
    scanned.update(_shared_file_storage_ids(shared_items, shared_actions, source_id=source_id))

    doomed = set()
    deleted_births = set()
    deleted_by_file = {}
    for storage_id in sorted(scanned):
        kept = keep.get(storage_id, set())
        for row in client.read_range(shared_database, FILE_SCHEMA_NAME, storage_id, file=False):
            version_id = _version_key(row)
            if version_id in kept:
                continue
            client.write(shared_database, [{
                "schema": FILE_SCHEMA_NAME,
                "op": "delete",
                "key": {"hash": storage_id, "range": version_id},
                "revision": _revision(row),
            }])
            doomed.add(storage_id)
            deleted_births.add((storage_id, version_id))
            deleted_by_file.setdefault(storage_id, set()).add(version_id)
    if doomed:
        _drop_gone_snapshots(
            client, shared_database, doomed, keep, deleted_births, deleted_by_file)


def _restore_live_shared_items(client, shared_database, *, source_id, personal_live):
    for item_id in sorted(personal_live):
        shared_database, _drive, shared_items, _activity, _actions = load_tree(
            client, shared_database)
        node = shared_items.get(item_id)
        if isinstance(node, dict) and not _visible(shared_items, node):
            _restore_shared_chain(
                client, shared_database, shared_items, item_id, source_id)


def _match_live_shared_items(client, personal_database, shared_database, *, source_id):
    """Move retained shared items to the current live personal parents."""
    personal_database, _drive, personal_items, _activity, _actions = load_tree(
        client, personal_database)
    shared_database, drive, shared_items, _shared_activity, _shared_actions = load_tree(
        client, shared_database)
    personal_live = _live_descendant_ids(personal_items, source_id)
    for item_id in sorted(personal_live):
        personal = personal_items.get(item_id)
        shared = shared_items.get(item_id)
        if not isinstance(personal, dict) or not isinstance(shared, dict):
            continue
        if not _visible(shared_items, shared):
            continue
        wanted_name = personal.get("name") or ""
        wanted_parent = shown_parent(personal)
        if shared.get("name") != wanted_name:
            write_action(
                client, shared_database, drive=drive, action="rename", item_id=item_id,
                item_kind=shared.get("kind") or personal.get("kind"),
                parent_id=shown_parent(shared), name=wanted_name)
            shared_database, drive, shared_items, _shared_activity, _shared_actions = load_tree(
                client, shared_database)
            shared = shared_items.get(item_id) or shared
        if shown_parent(shared) != wanted_parent:
            write_action(
                client, shared_database, drive=drive, action="move", item_id=item_id,
                item_kind=shared.get("kind") or personal.get("kind"),
                parent_id=shown_parent(shared), name=shared.get("name") or wanted_name,
                new_parent_id=wanted_parent)
            shared_database, drive, shared_items, _shared_activity, _shared_actions = load_tree(
                client, shared_database)


def _reconcile_shared_tree(client, personal_database, shared_database, *, source_id, source_name):
    """Make the unfinished shared tree match the current live personal source."""
    personal_database, _drive, personal_items, _activity, _actions = load_tree(
        client, personal_database)
    personal_live = _live_descendant_ids(personal_items, source_id)

    _restore_live_shared_items(
        client, shared_database, source_id=source_id, personal_live=personal_live)
    _match_live_shared_items(
        client, personal_database, shared_database, source_id=source_id)

    shared_database, drive, shared_items, _shared_activity, _shared_actions = load_tree(
        client, shared_database)
    personal_database, _drive, personal_items, _activity, _actions = load_tree(
        client, personal_database)
    personal_live = _live_descendant_ids(personal_items, source_id)
    _purge_excluded_shared_items(
        client, shared_database, shared_items, source_id=source_id,
        personal_live=personal_live)

    _restore_live_shared_items(
        client, shared_database, source_id=source_id, personal_live=personal_live)

    shared_database, drive, shared_items, _shared_activity, _shared_actions = load_tree(
        client, shared_database)
    shared_root = shared_items.get(source_id)
    if isinstance(shared_root, dict) and shared_root.get("name") != source_name:
        write_action(
            client, shared_database, drive=drive, action="rename", item_id=source_id,
            item_kind="folder", parent_id="", name=source_name)

    _match_live_shared_items(
        client, personal_database, shared_database, source_id=source_id)


def _assert_live_trees_match(client, personal_database, shared_database, *, source_id, source_name):
    personal_database, _drive, personal_items, _activity, _actions = load_tree(
        client, personal_database)
    shared_database, _shared_drive, shared_items, _shared_activity, _shared_actions = load_tree(
        client, shared_database)
    shared_root = shared_items.get(source_id)
    if (shared_root is None or shared_root.get("kind") != "folder"
            or shared_root.get("name") != source_name or not _visible(shared_items, shared_root)):
        raise AppError("the shared folder no longer matches the private source")
    personal_live = _live_descendant_ids(personal_items, source_id)
    for item_id, node in shared_items.items():
        if item_id == source_id or not isinstance(node, dict):
            continue
        if not _is_descendant(shared_items, item_id, source_id):
            continue
        if item_id not in personal_live:
            raise AppError("the shared folder still holds an excluded private item")
        if not _visible(shared_items, node):
            raise AppError("the shared folder still holds an excluded private item")
    stack = [source_id]
    while stack:
        parent_id = stack.pop()
        personal_children = _live_children(personal_items, parent_id)
        shared_children = _live_children(shared_items, parent_id)
        personal_ids = [child["id"] for child in personal_children]
        shared_ids = [child["id"] for child in shared_children]
        if personal_ids != shared_ids:
            raise AppError("the shared folder no longer matches the private source")
        for personal, shared in zip(personal_children, shared_children):
            if (personal.get("kind") != shared.get("kind")
                    or personal.get("name") != shared.get("name")):
                raise AppError("the shared folder no longer matches the private source")
            if personal.get("kind") == "folder":
                stack.append(personal["id"])


def _verify_copied_hashes(client, personal_database, shared_database, *, source_id):
    """Require the shared DB to hold exactly the live personal source files and versions."""
    personal_database, _drive, personal_items, _activity, personal_actions = load_tree(
        client, personal_database)
    shared_database, _shared_drive, shared_items, _shared_activity, shared_actions = load_tree(
        client, shared_database)
    checked = []
    expected_all = {}
    stack = [source_id]
    while stack:
        parent_id = stack.pop()
        for child in _live_children(personal_items, parent_id):
            if child["kind"] == "folder":
                shared = shared_items.get(child["id"])
                if shared is None or shared.get("kind") != "folder":
                    raise AppError("a shared subfolder is missing after the copy")
                stack.append(child["id"])
                continue
            if child["kind"] != "file":
                continue
            expected = _expected_shared_versions(
                client, personal_database, file_node=child, personal_items=personal_items,
                personal_actions=personal_actions, source_id=source_id)
            expected_all.update(expected)
            versions = _published_for_file(
                client, personal_database, personal_database, child["id"],
                node=child, actions=personal_actions)
            for version in versions:
                storage_id = version.get("storage_id") or child["id"]
                present = _shared_version_row(
                    client, shared_database, storage_id, version["version_id"])
                if present is None and storage_id != child["id"]:
                    present = _shared_version_row(
                        client, shared_database, child["id"], version["version_id"])
                if present is None:
                    raise AppError("a shared file version is missing after the copy")
                if (present["sha256"] != version["sha256"] or present["size"] != version["size"]
                        or present.get("media_type") != version.get("media_type")):
                    raise AppError("a shared file version failed the size or SHA-256 check")
                checked.append({
                    "file_id": child["id"],
                    "version_id": version["version_id"],
                    "sha256": version["sha256"],
                    "size": version["size"],
                    "media_type": version.get("media_type") or "",
                })
    keep_by_storage = {}
    for (storage_id, version_id), _storage in expected_all.items():
        keep_by_storage.setdefault(storage_id, set()).add(version_id)
    scanned = set(keep_by_storage)
    scanned.update(_shared_file_storage_ids(shared_items, shared_actions, source_id=source_id))
    for storage_id in sorted(scanned):
        kept = keep_by_storage.get(storage_id, set())
        for row in client.read_range(shared_database, FILE_SCHEMA_NAME, storage_id, file=False):
            version_id = _version_key(row)
            if version_id not in kept:
                raise AppError("the shared folder still holds an excluded private version")
    shared_trash = list_trash(client, shared_database).get("items") or []
    personal_live = _live_descendant_ids(personal_items, source_id)
    for item in shared_trash:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id:
            continue
        if item_id in personal_live or item_id == source_id:
            raise AppError("the shared folder still holds an excluded private item")
        node = shared_items.get(item_id)
        if isinstance(node, dict) and _is_descendant(shared_items, item_id, source_id):
            raise AppError("the shared folder still holds an excluded private item")
        personal_node = personal_items.get(item_id)
        if isinstance(personal_node, dict) and _is_descendant(personal_items, item_id, source_id):
            raise AppError("the shared folder still holds an excluded private item")
    return checked


def create_shared_folder(client, name):
    """Create one empty shared folder database and link it from the personal drive."""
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


def share_existing_folder(client, folder_id):
    """Copy one live personal folder into a shared database and link it when done."""
    require_on(client)
    personal = show_drive(client)
    personal_database = personal["database"]
    folder_id = require_name(folder_id, "folder id with --folder")
    if folder_link(client, personal_database, folder_id) is not None:
        raise AppError("that folder already links a shared folder")

    personal_database, _drive, items, _activity, _actions = load_tree(
        client, personal_database)
    source = items.get(folder_id)
    if source is None or source.get("kind") != "folder" or not _visible(items, source):
        raise AppError("no live folder at that id")
    source_name = source["name"]
    if not isinstance(source_name, str) or not source_name:
        raise AppError("that folder has no name")
    _refuse_nested_links(client, personal_database, items, folder_id)

    before_personal = list_folder(client, personal_database)
    before_items = before_personal.get("items")
    before_trash = list_trash(client, personal_database).get("items")

    progress = _read_progress(client, folder_id)
    created_meta = None
    if progress is not None and _database_present(client, progress["database_id"]):
        database = progress["database_id"]
        shared_name = progress["name"]
        if database == personal_database:
            raise AppError("share progress points at the personal drive")
    else:
        created_meta = create_app_database(source_name)
        database = created_meta["database"]
        if database == personal_database:
            raise AppError("People returned the personal drive as a shared folder")
        for expected in DRIVE_SCHEMAS:
            short = expected.split("/", 1)[-1]
            if (expected not in created_meta["schemas"]
                    and short not in created_meta["schemas"]):
                raise AppError(f"People did not place {expected} in the shared database")
        shared_name = created_meta["name"] or source_name
        _write_progress(client, folder_id, database_id=database, name=shared_name)

    root, _copied_files = _copy_tree(
        client, personal_database, database,
        source_id=folder_id, source_name=source_name)
    _reconcile_shared_tree(
        client, personal_database, database,
        source_id=folder_id, source_name=source_name)
    root, _copied_files = _copy_tree(
        client, personal_database, database,
        source_id=folder_id, source_name=source_name)
    _drop_excluded_shared_versions(
        client, personal_database, database, source_id=folder_id)
    checked = _verify_copied_hashes(
        client, personal_database, database, source_id=folder_id)
    _assert_live_trees_match(
        client, personal_database, database,
        source_id=folder_id, source_name=source_name)

    progress = _read_progress(client, folder_id) or {}
    link_folder_id = progress.get("link_folder_id")
    link_name = progress.get("link_name")
    if not (isinstance(link_folder_id, str) and link_folder_id
            and isinstance(link_name, str) and link_name):
        taken = _personal_root_names(client, personal_database)
        link_name = link_folder_name(source_name, taken)
        link_folder_id = mint_folder_id()
        _write_progress(
            client, folder_id, database_id=database, name=shared_name,
            link_folder_id=link_folder_id, link_name=link_name)

    personal_folder = _ensure_personal_link_folder(
        client, personal_database, item_id=link_folder_id, name=link_name)
    existing_link = folder_link(client, personal_database, link_folder_id)
    if existing_link is not None:
        if existing_link["database_id"] != database:
            raise AppError("that shared link folder already points at another database")
        link = existing_link
    else:
        link = write_folder_link(
            client, personal_database,
            folder_id=link_folder_id,
            linked_database=database)
    _clear_progress(client, folder_id)
    _personal_unchanged(client, personal)

    after_personal = list_folder(client, personal_database)
    after_items = after_personal.get("items") or []
    _personal_database, _drive, after_tree, _activity, _actions = load_tree(
        client, personal_database)
    private = after_tree.get(folder_id)
    if (private is None or private.get("kind") != "folder"
            or not _visible(after_tree, private)):
        raise AppError("sharing removed the private folder from My Drive")
    after_trash = list_trash(client, personal_database).get("items")
    if after_trash != before_trash:
        raise AppError("sharing changed trash in the personal drive")
    link_id = personal_folder["folder"]["id"]
    kept_before = [
        item for item in (before_items or [])
        if not (isinstance(item, dict) and item.get("id") == link_id)
    ]
    kept_after = [
        item for item in after_items
        if not (isinstance(item, dict) and item.get("id") == link_id)
    ]
    if kept_after != kept_before:
        raise AppError("sharing changed an existing personal folder")

    shared_list = list_folder(client, database)
    return {
        "database": database,
        "drive": database,
        "name": shared_name,
        "app_id": (created_meta or {}).get("app_id") or "lastdrive",
        "schemas": (created_meta or {}).get("schemas"),
        "folder": {
            "id": root["id"],
            "kind": "folder",
            "name": source_name,
            "parent_id": "",
        },
        "source": {
            "id": folder_id,
            "name": source_name,
            "parent_id": shown_parent(source),
        },
        "copied": checked,
        "link": {
            "folder": personal_folder["folder"],
            "action_id": personal_folder["action_id"],
            "database_id": link["database_id"],
            "revision": link["revision"],
        },
        "personal": {
            "database": personal_database,
            "name": personal["name"],
            "items": after_items,
        },
        "shared_items": shared_list.get("items"),
    }
