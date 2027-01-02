"""Shared folders: one People database per shared folder.

share create --name asks People for an empty shared database, writes the first
root create_folder there, then places a FolderLink at the personal drive root.

share create --folder copies a live personal folder and its published file
versions into a new shared database. The private folder stays until the owner
removes it. The FolderLink is written only after every copied hash matches, so
an interrupted run never shows two copies in My Drive. A retry finds the same
unfinished shared database from a local progress file, clears every LastDrive
record and namespaced snapshot there, and copies the current live source again.
A FolderLink anywhere in the personal drive means the database is already
published, so a retry does not clear it.
"""

from __future__ import annotations

import json
import shutil
import time

from drive import DRIVE_SCHEMA, DRIVE_SCHEMAS, prepare_action, require_name, write_action
from errors import AppError
from files import (
    FILE_SCHEMA_NAME,
    _commit_version,
    _contents_action_ids,
    _digest,
    _placed_path,
    _prepare_version,
    _published_for_file,
    _require_attach,
    _version_fields,
    conflict_item_id,
    conflict_losers,
    published_versions,
    write_attached,
)
from access import format_access_date, format_access_ends_at
from links import (
    TEAM_KIND,
    folder_link,
    read_drive_kind,
    clear_access_until_notice,
    write_access_until_notice,
    write_folder_link,
)
from people import (
    PUBLIC_READ,
    accept_consent,
    create_app_database,
    grant_public_read,
    grant_remove,
    grant_role,
    list_grants,
    mint_consent,
    mint_open_consent,
    require_people_for_links,
    show_database,
)
from roles import require_grant, require_owner_link, require_owner_remove
from setting import data_dir, require_on, show_drive
from trash import (
    _drop_gone_snapshots,
    _revision,
    _version_key,
    list_trash,
    restore_item,
)
from tree import (
    _visible,
    create_folder,
    folder_id as mint_folder_id,
    list_actions,
    list_folder,
    load_tree,
    shown_parent,
)

_ACCEPT_WAIT_S = 60


_NAME_LIMIT = 128
_SHARED_MARKER = " (shared)"
_PROGRESS_DIR = "share-existing"
_WRITE_LIMIT = 1024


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


def _namespace_storage_ids(client, database):
    """File and folder ids that still have a namespaced snapshot or thumbnail."""
    found = set()
    root = data_dir(client)
    for kind in ("file-versions", "thumbnails"):
        base = root / kind / database
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if child.is_dir() and child.name:
                found.add(child.name)
    return found


def _write_deletes(client, database, mutations):
    for start in range(0, len(mutations), _WRITE_LIMIT):
        client.write(database, mutations[start:start + _WRITE_LIMIT])


def _personal_folder_links(client, personal_database, shared_database, link_folder_id=None):
    """Return every personal FolderLink that publishes this shared database.

    The saved link folder id is checked first. A published link can later sit
    outside the personal root, so every personal folder is checked as well.
    """
    seen = set()
    candidates = []
    if isinstance(link_folder_id, str) and link_folder_id:
        candidates.append(link_folder_id)
        seen.add(link_folder_id)
    personal_database, _drive, items, _activity, _actions = load_tree(
        client, personal_database)
    for item_id, node in items.items():
        if (isinstance(item_id, str) and item_id not in seen
                and isinstance(node, dict) and node.get("kind") == "folder"):
            candidates.append(item_id)
            seen.add(item_id)
    found = []
    for folder_id in candidates:
        link = folder_link(client, personal_database, folder_id)
        if link is not None and link.get("database_id") == shared_database:
            found.append(link)
    return found


def _personal_folder_link(client, personal_database, shared_database, link_folder_id=None):
    """Return the personal FolderLink that publishes this shared database, if any."""
    links = _personal_folder_links(
        client, personal_database, shared_database, link_folder_id)
    return links[0] if links else None


def _first_visible_folder_link(client, personal_database, shared_database):
    personal_database, _drive, items, _activity, _actions = load_tree(
        client, personal_database)
    for link in _personal_folder_links(client, personal_database, shared_database):
        node = items.get(link.get("folder_id"))
        if isinstance(node, dict) and _visible(items, node):
            return link
    return None


def _visible_personal_folder_link(client, personal_database, shared_database):
    """Return a visible personal FolderLink, restoring a trashed link folder.

    A published but hidden link is not treated as placed. Search every matching
    link, not only the first. If a link folder itself is in trash, restore it.
    If every match is still hidden after that, return nothing so a new visible
    root link can be written.
    """
    visible = _first_visible_folder_link(client, personal_database, shared_database)
    if visible is not None:
        return visible
    personal_database, _drive, items, _activity, _actions = load_tree(
        client, personal_database)
    restored = False
    for link in _personal_folder_links(client, personal_database, shared_database):
        folder_id = link.get("folder_id")
        node = items.get(folder_id)
        if isinstance(node, dict) and node.get("trashed"):
            restore_item(client, personal_database, item_id=folder_id)
            restored = True
    if not restored:
        return None
    return _first_visible_folder_link(client, personal_database, shared_database)


def _clear_unpublished_shared(client, shared_database, personal_database):
    """Wipe LastDrive records and snapshots in an unpublished shared database.

    The database id stays the same so a retry does not leave an orphan. Private
    drive records and personal snapshots are not touched.
    """
    if shared_database == personal_database:
        raise AppError("share progress points at the personal drive")
    actions = list_actions(client, shared_database, shared_database)
    storage_ids = _namespace_storage_ids(client, shared_database)
    for entry in actions:
        record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
        item_id = record.get("item_id")
        if isinstance(item_id, str) and item_id:
            storage_ids.add(item_id)
    version_deletes = []
    for storage_id in sorted(storage_ids):
        for row in client.read_range(
                shared_database, FILE_SCHEMA_NAME, storage_id, file=False):
            version_id = _version_key(row)
            version_deletes.append({
                "schema": FILE_SCHEMA_NAME,
                "op": "delete",
                "key": {"hash": storage_id, "range": version_id},
                "revision": _revision(row),
            })
    _write_deletes(client, shared_database, version_deletes)
    action_deletes = []
    for entry in actions:
        action_deletes.append({
            "schema": DRIVE_SCHEMA,
            "op": "delete",
            "key": {"hash": shared_database, "range": entry["action_id"]},
            "revision": entry["revision"],
        })
    _write_deletes(client, shared_database, action_deletes)
    root = data_dir(client)
    shutil.rmtree(root / "file-versions" / shared_database, ignore_errors=True)
    shutil.rmtree(root / "thumbnails" / shared_database, ignore_errors=True)
    shutil.rmtree(root / "share-copy", ignore_errors=True)
    if list_actions(client, shared_database, shared_database):
        raise AppError("the unfinished shared database could not be cleared")
    for storage_id in sorted(storage_ids):
        if client.read_range(shared_database, FILE_SCHEMA_NAME, storage_id, file=False):
            raise AppError("the unfinished shared database could not be cleared")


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
            write_attached(client, shared_database, [prepared["mutation"]])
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
            _place_copied_file(
                client, shared_database, file_id=file_id, name=name, parent_id=parent_id)
            return
        birth_id = file_node.get("conflict_version_id")
        if not isinstance(birth_id, str) or not birth_id:
            raise AppError("a conflict copy is missing its birth version")
        shared_database, _drive, shared_items, _activity, _actions = load_tree(
            client, shared_database)
        existing = shared_items.get(file_id)
        if existing is not None and existing.get("kind") != "file":
            raise AppError("the shared database already has a non-file at that id")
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
        _place_copied_file(
            client, shared_database, file_id=file_id, name=name, parent_id=parent_id)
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


def _place_copied_file(client, shared_database, *, file_id, name, parent_id):
    """Apply the live source name and parent to a copied file.

    A conflict copy is born from the original file's history, which does not
    carry a later rename or move of the conflict copy itself.
    """
    shared_database, drive, items, _activity, _actions = load_tree(
        client, shared_database)
    node = items.get(file_id)
    if (not isinstance(node, dict) or node.get("kind") != "file"
            or not _visible(items, node)):
        raise AppError("a copied file is missing from the shared database")
    if node.get("name") != name:
        write_action(
            client, shared_database, drive=drive, action="rename", item_id=file_id,
            item_kind="file", parent_id=shown_parent(node), name=name)
        shared_database, drive, items, _activity, _actions = load_tree(
            client, shared_database)
        node = items.get(file_id)
        if not isinstance(node, dict):
            raise AppError("a copied file is missing from the shared database")
    current_parent = shown_parent(node)
    if current_parent != parent_id:
        write_action(
            client, shared_database, drive=drive, action="move", item_id=file_id,
            item_kind="file", parent_id=current_parent,
            name=node.get("name") or name, new_parent_id=parent_id)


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

    saved_link_id = None
    if progress is not None:
        saved_link_id = progress.get("link_folder_id")
    published_link = _personal_folder_link(
        client, personal_database, database, link_folder_id=saved_link_id)
    published = published_link is not None
    if progress is not None and database == progress["database_id"] and not published:
        _clear_unpublished_shared(client, database, personal_database)

    if published:
        checked = []
        root = {
            "id": folder_id,
            "kind": "folder",
            "name": source_name,
            "parent_id": "",
        }
    else:
        root, _copied_files = _copy_tree(
            client, personal_database, database,
            source_id=folder_id, source_name=source_name)
        checked = _verify_copied_hashes(
            client, personal_database, database, source_id=folder_id)
        _assert_live_trees_match(
            client, personal_database, database,
            source_id=folder_id, source_name=source_name)

    if published_link is not None:
        link = published_link
        link_folder_id = link["folder_id"]
        personal_database, _drive, link_items, _activity, _actions = load_tree(
            client, personal_database)
        existing_folder = link_items.get(link_folder_id)
        if existing_folder is None or existing_folder.get("kind") != "folder":
            raise AppError("the published shared link folder is missing")
        personal_folder = {
            "folder": {
                "id": link_folder_id,
                "kind": "folder",
                "name": existing_folder.get("name") or "",
                "parent_id": shown_parent(existing_folder),
            },
            "action_id": None,
        }
    else:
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


_HEX32 = frozenset("0123456789abcdef")
_ROLES = frozenset({"read", "submit", "write"})


def _is_database_id(value):
    return (
        isinstance(value, str) and len(value) == 64
        and all(ch in _HEX32 for ch in value)
    )


def resolve_shared_folder(client, folder):
    """Resolve a shared folder id, FolderLink id/name, or database name to its database id."""
    if not isinstance(folder, str) or not folder.strip():
        raise AppError("name the shared folder")
    folder = folder.strip()
    if _is_database_id(folder):
        return folder
    try:
        return client.database_id(folder)
    except AppError:
        pass
    personal = show_drive(client)
    personal_database = personal["database"]
    personal_database, _drive, items, _activity, _actions = load_tree(
        client, personal_database)
    by_id = None
    by_name = None
    for item_id, node in items.items():
        if not isinstance(node, dict) or node.get("kind") != "folder":
            continue
        if not _visible(items, node):
            continue
        link = folder_link(client, personal_database, item_id)
        if link is None:
            continue
        if item_id == folder:
            by_id = link["database_id"]
            break
        if node.get("name") == folder:
            by_name = link["database_id"]
    if by_id is not None:
        return by_id
    if by_name is not None:
        return by_name
    raise AppError("no shared folder at that name or id")


def require_shared_folder_link(client, database):
    """Deliver links apply to whole-database shared folders only."""
    personal = show_drive(client)
    personal_database = personal.get("database") if isinstance(personal, dict) else None
    if database == personal_database:
        raise AppError("links are for shared folders only")
    if read_drive_kind(client, database) == TEAM_KIND:
        raise AppError("links are for shared folders only")


def grant_access(client, folder, *, person, role, out):
    """Grant one saved contact a role and write the consent file."""
    require_on(client)
    if role not in _ROLES:
        raise AppError("role must be read, submit, or write")
    if not isinstance(person, str) or not person.strip():
        raise AppError("name the person with --person")
    person = person.strip()
    if not isinstance(out, str) or not out:
        raise AppError("write the consent file with --out")
    database = resolve_shared_folder(client, folder)
    require_grant(client, database)
    applied = grant_role(database, person, role)
    receipt = mint_consent(database, person, out)
    try:
        shown = show_database(database)
    except AppError:
        shown = {}
    try:
        grants = list_grants(database)
    except AppError:
        grants = []
    try:
        node_key = _person_node_key(shown, person, grants)
        clear_access_until_notice(client, database, node_key)
    except AppError:
        pass
    return {
        "database": database,
        "person": person,
        "role": role,
        "out": out,
        "consent": receipt.get("consent"),
        "grant": applied,
        "owner_key": client.node_public_key(),
    }


def _sharing_maps(shown):
    sharing = shown.get("sharing") if isinstance(shown, dict) else None
    if not isinstance(sharing, dict):
        sharing = {}
    ends = sharing.get("grantEnds") if isinstance(sharing.get("grantEnds"), dict) else {}
    renew = sharing.get("renewUntil") if isinstance(sharing.get("renewUntil"), dict) else {}
    return sharing, ends, renew


def _person_node_key(shown, person, grants):
    """Resolve a contact name or node key to the roster node key."""
    if isinstance(person, str) and len(person) == 64 and all(ch in "0123456789abcdef" for ch in person):
        return person
    sharing = shown.get("sharing") if isinstance(shown, dict) else None
    roster = sharing.get("members") if isinstance(sharing, dict) else None
    if isinstance(roster, list):
        matches = []
        for row in roster:
            if not isinstance(row, dict):
                continue
            key = row.get("nodeKey") or row.get("node_key")
            label = row.get("name") or row.get("user") or row.get("person")
            if isinstance(label, str) and label.casefold() == person.casefold():
                if isinstance(key, str) and len(key) == 64:
                    matches.append(key)
        if len(matches) == 1:
            return matches[0]
    if isinstance(grants, list):
        matches = []
        for row in grants:
            if not isinstance(row, dict):
                continue
            key = row.get("nodeKey") or row.get("node_key")
            label = row.get("user") or row.get("name") or row.get("person")
            if isinstance(label, str) and label.casefold() == person.casefold():
                if isinstance(key, str) and len(key) == 64:
                    matches.append(key)
        if len(matches) == 1:
            return matches[0]
    raise AppError(f"no shared-folder member named {person}")


def remove_access(client, folder, *, person):
    """Stop renewing one person's grant. Access ends at the current grant end.

    Files the member already downloaded stay on their device. Their FolderLink
    stays in My Drive; listing or opening the shared folder fails after the end.
    """
    require_on(client)
    if not isinstance(person, str) or not person.strip():
        raise AppError("name the person with --person")
    person = person.strip()
    database = resolve_shared_folder(client, folder)
    require_owner_remove(client, database)
    applied = grant_remove(database, person)
    try:
        shown = show_database(database)
    except AppError:
        shown = {}
    try:
        grants = list_grants(database)
    except AppError:
        grants = []
    node_key = _person_node_key(shown, person, grants)
    _sharing, ends, renew = _sharing_maps(shown)
    until_ms = ends.get(node_key)
    if type(until_ms) is not int:
        # Removal just landed; poll People briefly via show (each call waits on the node).
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and type(until_ms) is not int:
            try:
                shown = show_database(database)
            except AppError:
                break
            _sharing, ends, renew = _sharing_maps(shown)
            until_ms = ends.get(node_key)
            if type(until_ms) is int:
                break
    if type(until_ms) is not int:
        raise AppError("People did not report when access ends for that person")
    until_date = format_access_date(until_ms)
    ends_at = format_access_ends_at(until_ms)
    notice = write_access_until_notice(
        client, database, node_key=node_key, access_until=until_date)
    renew_ms = renew.get(node_key)
    now_ms = int(time.time() * 1000)
    renewal_stopped = type(renew_ms) is not int or renew_ms <= now_ms
    return {
        "database": database,
        "person": person,
        "node_key": node_key,
        "access_ends_at": ends_at,
        "access_until": until_date,
        "access_until_ms": until_ms,
        "renewal_stopped": renewal_stopped,
        "notice": notice,
        "remove": applied,
        "message": (
            f"access ends at {ends_at}; renewal has stopped. "
            "Files already downloaded stay on the member's device"
        ),
    }


def create_link(client, folder, *, out):
    """Grant public read on a shared folder and write a Deliver consent file.

    The consent opens the live shared folder. Links last until ended, on
    People's default grant length. Readers use the same `share accept`.
    """
    require_on(client)
    require_people_for_links()
    if not isinstance(out, str) or not out:
        raise AppError("write the consent file with --out")
    database = resolve_shared_folder(client, folder)
    require_shared_folder_link(client, database)
    require_owner_link(client, database)
    applied = grant_public_read(database)
    receipt = mint_open_consent(database, out)
    return {
        "database": database,
        "out": out,
        "consent": receipt.get("consent"),
        "grant": applied,
        "owner_key": client.node_public_key(),
        "role": "read",
        "public_read": True,
    }


def end_link(client, folder):
    """Stop renewing public read. Access ends at the current grant end."""
    require_on(client)
    require_people_for_links()
    database = resolve_shared_folder(client, folder)
    require_shared_folder_link(client, database)
    require_owner_link(client, database, ending=True)
    applied = grant_remove(database, PUBLIC_READ)
    try:
        shown = show_database(database)
    except AppError:
        shown = {}
    _sharing, ends, renew = _sharing_maps(shown)
    until_ms = ends.get(PUBLIC_READ)
    if type(until_ms) is not int and isinstance(applied, dict):
        until_ms = applied.get("untilMs")
        if type(until_ms) is not int:
            rows = applied.get("databases") if isinstance(applied.get("databases"), list) else []
            for row in rows:
                if isinstance(row, dict) and type(row.get("untilMs")) is int:
                    until_ms = row["untilMs"]
                    break
    if type(until_ms) is not int:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and type(until_ms) is not int:
            try:
                shown = show_database(database)
            except AppError:
                break
            _sharing, ends, renew = _sharing_maps(shown)
            until_ms = ends.get(PUBLIC_READ)
            if type(until_ms) is int:
                break
    if type(until_ms) is not int:
        raise AppError("People did not report when access ends for the link")
    until_date = format_access_date(until_ms)
    ends_at = format_access_ends_at(until_ms)
    renew_ms = renew.get(PUBLIC_READ)
    now_ms = int(time.time() * 1000)
    renewal_stopped = type(renew_ms) is not int or renew_ms <= now_ms
    return {
        "database": database,
        "public_read": True,
        "access_ends_at": ends_at,
        "access_until": until_date,
        "access_until_ms": until_ms,
        "renewal_stopped": renewal_stopped,
        "remove": applied,
        "message": (
            f"access ends at {ends_at}; renewal has stopped. "
            "Files already downloaded stay on the reader's device"
        ),
    }


def _schemas_ready(client, database):
    """True when LastDrive schemas are present on the joined database."""
    try:
        names = client.schema_names(database)
    except AppError:
        return False
    wanted = {"lastdrive/DriveAction", "DriveAction"}
    return any(name in wanted or str(name).endswith("/DriveAction") for name in names)


def _await_accept_kind(client, database):
    """Learn the drive kind after the shared log arrives. No sleeps: each probe waits on the node.

    Readiness is schema presence, not whether the drive already holds actions, so a
    fully synced empty shared folder can still be accepted.
    """
    deadline = time.monotonic() + _ACCEPT_WAIT_S
    ready = False
    while time.monotonic() < deadline:
        kind = read_drive_kind(client, database)
        if kind == TEAM_KIND:
            return TEAM_KIND
        if _schemas_ready(client, database):
            ready = True
            try:
                actions = list_actions(client, database, database)
            except AppError:
                actions = None
            kind = read_drive_kind(client, database)
            if kind == TEAM_KIND:
                return TEAM_KIND
            # A published LastDrive share writes a root folder. Once those
            # actions are visible and the team marker is absent, this is a
            # shared folder. An empty drive keeps waiting for a team marker
            # until the deadline, then accepts as a shared folder.
            if isinstance(actions, list) and actions:
                return None
    if ready:
        return TEAM_KIND if read_drive_kind(client, database) == TEAM_KIND else None
    raise AppError("the shared database did not arrive in time")


def _ensure_accept_folder_link(client, database, *, preferred_name, kind=None):
    """Place a personal-root FolderLink for a joined shared folder or team drive."""
    personal = show_drive(client)
    personal_database = personal["database"]
    existing = _visible_personal_folder_link(client, personal_database, database)
    if existing is not None:
        from access import sync_access_until_from_notice
        from roles import can_read
        if can_read(client, database):
            try:
                synced = sync_access_until_from_notice(
                    client, personal_database, existing)
            except AppError:
                synced = None
            if isinstance(synced, dict):
                existing = synced
        name = preferred_name
        listed = list_folder(client, personal_database)
        for item in listed.get("items") or []:
            if isinstance(item, dict) and item.get("id") == existing["folder_id"]:
                if isinstance(item.get("name"), str) and item["name"]:
                    name = item["name"]
                break
        return {
            "folder": {
                "id": existing["folder_id"],
                "kind": "folder",
                "name": name,
                "parent_id": "",
            },
            "database_id": database,
            "kind": existing.get("kind"),
            "revision": existing.get("revision"),
            "existing": True,
        }
    preferred = preferred_name if isinstance(preferred_name, str) and preferred_name.strip() else "Shared"
    preferred = preferred.strip()
    taken = _personal_root_names(client, personal_database)
    link_name = link_folder_name(preferred, taken)
    personal_folder = create_folder(
        client, personal_database, name=link_name, parent_id="")
    link = write_folder_link(
        client, personal_database,
        folder_id=personal_folder["folder"]["id"],
        linked_database=database,
        kind=kind)
    out = {
        "folder": personal_folder["folder"],
        "action_id": personal_folder["action_id"],
        "database_id": link["database_id"],
        "revision": link["revision"],
        "existing": False,
    }
    if link.get("kind"):
        out["kind"] = link["kind"]
    return out


def accept_share(client, consent, *, owner_key, name=None):
    """Accept a consent file and place a personal FolderLink for display."""
    require_on(client)
    if not isinstance(consent, str) or not consent:
        raise AppError("pass the consent file to share accept")
    body = accept_consent(consent, owner_key, name=name)
    database = body.get("database")
    if not _is_database_id(database):
        raise AppError("People did not return the shared database id")
    preferred = body.get("name") if isinstance(body.get("name"), str) else name
    if not isinstance(preferred, str) or not preferred.strip():
        preferred = "Shared"
    kind = _await_accept_kind(client, database)
    link = _ensure_accept_folder_link(
        client, database, preferred_name=preferred.strip(), kind=kind)
    return {
        "database": database,
        "name": preferred.strip(),
        "owner_key": owner_key,
        "accepted": body,
        "kind": kind,
        "link": link,
    }


def list_members(client, folder):
    """List who has access, pending grant ends, and waiting proposals."""
    require_on(client)
    database = resolve_shared_folder(client, folder)
    waiting = client.pending_proposal_count(database)
    self_key = client.node_public_key()
    members = []
    seen = set()
    try:
        shown = show_database(database)
    except AppError:
        shown = {}
    _sharing, ends, renew = _sharing_maps(shown)
    now_ms = int(time.time() * 1000)

    def add_member(key, role, name=None):
        if not isinstance(key, str) or key in seen or role not in _ROLES:
            return
        seen.add(key)
        label = name if isinstance(name, str) and name else key
        row = {
            "person": label,
            "node_key": key,
            "role": role,
            "proposals_waiting": waiting if key == self_key else 0,
        }
        if key == PUBLIC_READ:
            row["public_read"] = True
            row["person"] = PUBLIC_READ
        until_ms = ends.get(key)
        if type(until_ms) is int:
            row["access_until_ms"] = until_ms
            until_date = format_access_date(until_ms)
            if until_date:
                row["access_until"] = until_date
            renew_ms = renew.get(key)
            # Renewal stopped and the current period has not ended yet.
            if (type(renew_ms) is not int or renew_ms <= now_ms) and until_ms > now_ms:
                row["pending_end"] = True
                row["renewal_stopped"] = True
            elif type(renew_ms) is int and renew_ms <= now_ms:
                row["renewal_stopped"] = True
        members.append(row)

    roster = []
    sharing = shown.get("sharing") if isinstance(shown.get("sharing"), dict) else None
    if isinstance(sharing, dict) and isinstance(sharing.get("members"), list):
        roster = sharing["members"]
    elif isinstance(shown.get("members"), list):
        roster = shown["members"]
    for row in roster:
        if not isinstance(row, dict):
            continue
        add_member(
            row.get("nodeKey") or row.get("node_key") or row.get("signer"),
            row.get("role"),
            row.get("name") or row.get("user") or row.get("person"))
    try:
        grants = list_grants(database)
    except AppError:
        grants = []
    for row in grants:
        if not isinstance(row, dict):
            continue
        add_member(
            row.get("nodeKey") or row.get("node_key") or row.get("signer"),
            row.get("role"),
            row.get("user") or row.get("name") or row.get("person"))
    sharing = shown.get("sharing") if isinstance(shown.get("sharing"), dict) else {}
    if sharing.get("any") == "read" or PUBLIC_READ in seen:
        add_member(PUBLIC_READ, "read", PUBLIC_READ)
        for row in members:
            if row.get("node_key") == PUBLIC_READ:
                row["public_read"] = True
                row["person"] = PUBLIC_READ
    row = client.database_row(database)
    if isinstance(row, dict):
        owner = row.get("owner")
        self_role = row.get("role")
        if isinstance(owner, str) and owner:
            if owner == self_key:
                add_member(owner, self_role if self_role in _ROLES else "write", "owner")
            else:
                # The databases-list role is this node's grant, not the owner's.
                add_member(owner, "write", None)
        if self_key != owner:
            add_member(self_key, self_role,
                       "me" if self_role in _ROLES else None)
    members.sort(key=lambda item: (item["person"], item["node_key"]))
    return {
        "database": database,
        "members": members,
    }
