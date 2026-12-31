"""Add a file, replace its contents, list versions, and download one.

A file is a FileVersion record whose attached file holds the bytes, plus an
add_file DriveAction that places it in the tree. Each replace writes a new
FileVersion and a replace_contents action that share the same version id, in
one LastDB write, so the highest committed version id is the last-writer-wins
contents write. A FileVersion is published only when that contents action is
present. A preview of at most 64 KiB is stored in inline_file. Until LastDB's
native chunking lands, one file may be at most 33,554,403 bytes. Only a write
grant can attach files. Add and replace copy the source into a private
snapshot under the app data directory, then hash and attach that snapshot so
later edits of the source cannot change what was stored. The thumbnail is
built from that same snapshot. LastDB links the attached path, so a successful
write keeps the snapshot. A failed write removes the snapshot only after a
read confirms that FileVersion was not written. Download checks the stored
size and SHA-256 before writing the bytes, and fetches only the requested
version's attached file. Version list sorts by version id, so the same
actions and FileVersion set yield the same list in any arrival order.
"""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import secrets
import shutil
from pathlib import Path

from drive import FILE_SCHEMA, _stamp_text, action_id, latest_action_id, prepare_action, require_name
from errors import AppError
from thumbnail import THUMB_LIMIT, make_thumbnail
from tree import _visible, list_actions, load_tree


FILE_LIMIT = 33_554_403
FILE_SCHEMA_NAME = FILE_SCHEMA


def file_id():
    return "d-" + secrets.token_hex(8)


def _digest(path):
    hasher = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
            size += len(chunk)
    return size, hasher.hexdigest()


def _media_type(name):
    guessed, _encoding = mimetypes.guess_type(name)
    return guessed or "application/octet-stream"


def _require_attach(client, database):
    if not client.may_attach_files(database):
        raise AppError("only a write grant can attach files")


def _app_data():
    configured = os.environ.get("LASTDB_APP_DATA")
    if not configured:
        raise AppError("LASTDB_APP_DATA is not set")
    root = Path(configured)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _version_absent(client, database, item, version):
    """True only when a successful read shows this FileVersion was not written."""
    try:
        rows = client.read_range(database, FILE_SCHEMA_NAME, item, file=False)
    except Exception:
        return False
    for row in rows:
        key = row.get("key") if isinstance(row, dict) else None
        if isinstance(key, dict) and key.get("range") == version:
            return False
    return True


def _private_snapshot(source, *, item, version):
    """Copy the source once under app data; hash and attach only that copy."""
    folder = _app_data() / "file-versions" / item / version
    if folder.exists():
        raise AppError("a file version snapshot already exists")
    folder.mkdir(parents=True, exist_ok=False)
    target = folder / "bytes"
    try:
        shutil.copyfile(source, target)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder, target


def _thumbnail_path(item, version):
    """A fixed local basename. The display name is metadata only."""
    folder = _app_data() / "thumbnails" / item / version
    if folder.exists():
        raise AppError("a file thumbnail already exists")
    folder.mkdir(parents=True, exist_ok=False)
    return folder, folder / "bytes"


def _version_row(client, database, item, version):
    rows = client.read_range(database, FILE_SCHEMA_NAME, item, file=False)
    for row in rows:
        key = row.get("key") if isinstance(row, dict) else None
        if isinstance(key, dict) and key.get("range") == version:
            return row
    return None


def _prepare_version(source, *, item, version, stored_name):
    """Snapshot, hash, and thumbnail one version. The caller writes it."""
    if source.stat().st_size > FILE_LIMIT:
        raise AppError("a file may be at most 33554403 bytes until LastDB chunking lands")
    folder, snapshot = _private_snapshot(source, item=item, version=version)
    thumb_folder = None
    try:
        size, digest = _digest(snapshot)
        if size > FILE_LIMIT:
            raise AppError("a file may be at most 33554403 bytes until LastDB chunking lands")
        media = _media_type(stored_name)
        try:
            thumb_bytes, thumb_media, thumb_name = make_thumbnail(
                snapshot, name=stored_name, digest=digest)
        except ValueError as error:
            raise AppError(str(error)) from error
        if not thumb_bytes or len(thumb_bytes) > THUMB_LIMIT:
            raise AppError("a thumbnail may be at most 65536 bytes")
        thumb_folder, thumb_path = _thumbnail_path(item, version)
        thumb_path.write_bytes(thumb_bytes)
        thumb_hash = hashlib.sha256(thumb_bytes).hexdigest()
        mutation = {
            "schema": FILE_SCHEMA_NAME,
            "op": "create",
            "key": {"hash": item, "range": version},
            "record": {
                "file_size_bytes": size,
                "file_media_type": media,
                "file_sha256": digest,
            },
            "file": {
                "path": str(snapshot),
                "name": stored_name,
                "media_type": media,
            },
            "inline_file": {
                "path": str(thumb_path.resolve()),
                "name": thumb_name,
                "media_type": thumb_media,
            },
        }
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        if thumb_folder is not None:
            shutil.rmtree(thumb_folder, ignore_errors=True)
        raise
    return {
        "folder": folder,
        "thumb_folder": thumb_folder,
        "thumb_hash": thumb_hash,
        "mutation": mutation,
        "size": size,
        "sha256": digest,
        "media_type": media,
    }


def _commit_version(client, database, *, item, version, prepared, action_mutation):
    """Write the FileVersion and its contents action together."""
    try:
        client.write(database, [prepared["mutation"], action_mutation])
    except Exception:
        # LastDB links the attach path. A write error does not prove the
        # FileVersion never landed, so keep the snapshot unless a read shows
        # that version is absent. The thumbnail path is only the write source.
        if _version_absent(client, database, item, version):
            shutil.rmtree(prepared["folder"], ignore_errors=True)
            if prepared["thumb_folder"] is not None:
                shutil.rmtree(prepared["thumb_folder"], ignore_errors=True)
        raise
    stored = _version_row(client, database, item, version)
    inline = stored.get("inline_file") if isinstance(stored, dict) else None
    thumb_folder = prepared["thumb_folder"]
    if isinstance(inline, dict) and inline.get("blob_id") == prepared["thumb_hash"] and thumb_folder is not None:
        shutil.rmtree(thumb_folder, ignore_errors=True)
    return {
        "size": prepared["size"],
        "sha256": prepared["sha256"],
        "media_type": prepared["media_type"],
        "thumbnail": thumbnail_view(inline) if isinstance(inline, dict) else None,
    }


def _next_contents_id(client, database, drive, item=None):
    """Mint a version id after every action and FileVersion id already seen."""
    latest = latest_action_id(client, database, drive)
    if item:
        for row in client.read_range(database, FILE_SCHEMA_NAME, item, file=False):
            key = row.get("key") if isinstance(row, dict) and isinstance(row.get("key"), dict) else {}
            version = key.get("range")
            if isinstance(version, str) and version > latest:
                latest = version
    return action_id(latest)


def add_file(client, database, *, path, parent_id="", name=None):
    database, drive, items, _activity = load_tree(client, database)
    _require_attach(client, database)
    source = Path(path)
    if not source.is_file():
        raise AppError("name a local file with --path")
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if parent_id:
        parent = items.get(parent_id)
        if parent is None or parent["kind"] != "folder" or not _visible(items, parent):
            raise AppError("no folder at that parent")
    stored_name = require_name(name if isinstance(name, str) and name else source.name,
                               "file name with --name")
    item = file_id()
    version = _next_contents_id(client, database, drive)
    prepared = _prepare_version(source, item=item, version=version, stored_name=stored_name)
    _database, _drive, action_key, _record, action_mutation = prepare_action(
        client, database, drive=drive, action="add_file", item_id=item,
        item_kind="file", parent_id=parent_id, name=stored_name, action_key=version)
    stored = _commit_version(
        client, database, item=item, version=version, prepared=prepared,
        action_mutation=action_mutation)
    return {
        "database": database,
        "drive": drive,
        "file": {
            "id": item,
            "kind": "file",
            "name": stored_name,
            "parent_id": parent_id,
            "version_id": version,
            "size": stored["size"],
            "sha256": stored["sha256"],
            "media_type": stored["media_type"],
            "thumbnail": stored["thumbnail"],
        },
        "action_id": action_key,
    }


def replace_file(client, database, *, file_id, path):
    """Add a new FileVersion for an existing file and write replace_contents."""
    database, drive, items, _activity = load_tree(client, database)
    _require_attach(client, database)
    file_id = require_name(file_id, "file id")
    node = items.get(file_id)
    if node is None or node["kind"] != "file" or not _visible(items, node):
        raise AppError("no file at that id")
    source = Path(path)
    if not source.is_file():
        raise AppError("name a local file with --path")
    version = _next_contents_id(client, database, drive, item=file_id)
    prepared = _prepare_version(
        source, item=file_id, version=version, stored_name=node["name"])
    _database, _drive, action_key, _record, action_mutation = prepare_action(
        client, database, drive=drive, action="replace_contents", item_id=file_id,
        item_kind="file", parent_id=node["parent_id"], name="", action_key=version)
    stored = _commit_version(
        client, database, item=file_id, version=version, prepared=prepared,
        action_mutation=action_mutation)
    return {
        "database": database,
        "drive": drive,
        "file": {
            "id": file_id,
            "kind": "file",
            "name": node["name"],
            "parent_id": node["parent_id"],
            "version_id": version,
            "size": stored["size"],
            "sha256": stored["sha256"],
            "media_type": stored["media_type"],
            "thumbnail": stored["thumbnail"],
        },
        "action_id": action_key,
    }


def list_files(client, database, *, parent_id=""):
    database, drive, items, _activity = load_tree(client, database)
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if parent_id:
        parent = items.get(parent_id)
        if parent is None or parent["kind"] != "folder" or not _visible(items, parent):
            raise AppError("no folder at that parent")
    children = []
    for node in items.values():
        if node["kind"] == "file" and node["parent_id"] == parent_id and _visible(items, node):
            children.append({
                "id": node["id"],
                "kind": "file",
                "name": node["name"],
                "parent_id": node["parent_id"],
            })
    attach_thumbnails(client, database, children, drive=drive)
    children.sort(key=lambda item: (item["name"], item["id"]))
    return {
        "database": database,
        "drive": drive,
        "parent_id": parent_id,
        "items": children,
    }


def thumbnail_view(marker):
    """The inline preview a listing can show without the attached file."""
    if marker is None:
        return None
    if not isinstance(marker, dict):
        raise AppError("LastDB returned an invalid thumbnail")
    size = marker.get("size")
    blob = marker.get("blob_id")
    data = marker.get("data")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0 or size > THUMB_LIMIT:
        raise AppError("a thumbnail is larger than 65536 bytes")
    if not isinstance(blob, str) or len(blob) != 64:
        raise AppError("a thumbnail has no SHA-256")
    if not isinstance(data, str):
        raise AppError("LastDB returned a thumbnail with no bytes")
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception as error:
        raise AppError("LastDB returned a thumbnail with invalid bytes") from error
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != blob:
        raise AppError("a thumbnail failed the size or SHA-256 check")
    media = marker.get("media_type")
    name = marker.get("name")
    return {
        "name": name if isinstance(name, str) else "",
        "media_type": media if isinstance(media, str) else "",
        "size": size,
        "sha256": blob,
        "data": data,
    }


def _version_fields(row):
    if not isinstance(row, dict):
        raise AppError("LastDB returned an invalid FileVersion")
    key = row.get("key") if isinstance(row.get("key"), dict) else {}
    version = key.get("range")
    if not isinstance(version, str) or not version:
        raise AppError("a FileVersion has no version id")
    fields = row.get("record") if isinstance(row.get("record"), dict) else None
    if not isinstance(fields, dict):
        raise AppError("LastDB returned an invalid FileVersion")
    size = fields.get("file_size_bytes")
    digest = fields.get("file_sha256")
    media = fields.get("file_media_type")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise AppError("the file version has no size")
    if not isinstance(digest, str) or len(digest) != 64:
        raise AppError("the file version has no SHA-256")
    return {
        "version_id": version,
        "size": size,
        "sha256": digest,
        "media_type": media if isinstance(media, str) else "",
        "row": row,
    }


def versions_from_rows(rows):
    """Build the version list from FileVersion rows. Arrival order does not matter."""
    items = []
    seen = set()
    for row in rows:
        item = _version_fields(row)
        if item["version_id"] in seen:
            raise AppError("a FileVersion id was repeated")
        seen.add(item["version_id"])
        items.append({
            "version_id": item["version_id"],
            "size": item["size"],
            "sha256": item["sha256"],
            "media_type": item["media_type"],
        })
    items.sort(key=lambda item: item["version_id"])
    return items


def _contents_action_ids(actions, file_id):
    ids = []
    add_id = None
    for entry in actions:
        record = entry.get("record") if isinstance(entry, dict) else None
        if not isinstance(record, dict) or record.get("item_id") != file_id:
            continue
        kind = record.get("action")
        action_key = entry.get("action_id")
        if not isinstance(action_key, str) or not action_key:
            continue
        if kind == "add_file":
            add_id = action_key
            ids.append(action_key)
        elif kind == "replace_contents":
            ids.append(action_key)
    return set(ids), add_id


def _legacy_initial(version_id, add_id):
    """True when an unmatched FileVersion was written before the add_file action."""
    version_stamp = _stamp_text(version_id)
    add_stamp = _stamp_text(add_id)
    if version_stamp and add_stamp and version_stamp != add_stamp:
        return version_stamp < add_stamp
    return version_id < add_id


def published_versions(rows, actions, file_id):
    """Versions whose contents action is present. Arrival order does not matter.

    A FileVersion is published when its id matches an add_file or
    replace_contents action for this file. Older LastDrive adds used a
    different id for the FileVersion and the add_file action; that initial
    unmatched FileVersion is kept only when it precedes the add action.
    An unmatched later FileVersion is an unpublished write and is omitted.
    """
    parsed = []
    seen = set()
    for row in rows:
        item = _version_fields(row)
        if item["version_id"] in seen:
            raise AppError("a FileVersion id was repeated")
        seen.add(item["version_id"])
        parsed.append(item)
    parsed.sort(key=lambda item: item["version_id"])
    action_ids, add_id = _contents_action_ids(actions, file_id)
    matched = [item for item in parsed if item["version_id"] in action_ids]
    matched_ids = {item["version_id"] for item in matched}
    published = list(matched)
    if add_id and add_id not in matched_ids:
        unmatched = [item for item in parsed if item["version_id"] not in action_ids]
        legacy = [item for item in unmatched if _legacy_initial(item["version_id"], add_id)]
        if legacy:
            published.append(legacy[0])
    published.sort(key=lambda item: item["version_id"])
    return [{
        "version_id": item["version_id"],
        "size": item["size"],
        "sha256": item["sha256"],
        "media_type": item["media_type"],
        "row": item["row"],
    } for item in published]


def _published_for_file(client, database, drive, file_id):
    actions = list_actions(client, database, drive)
    rows = client.read_range(database, FILE_SCHEMA_NAME, file_id, file=False)
    return published_versions(rows, actions, file_id)


def list_versions(client, database, *, file_id):
    database, drive, items, _activity = load_tree(client, database)
    file_id = require_name(file_id, "file id")
    node = items.get(file_id)
    if node is None or node["kind"] != "file" or not _visible(items, node):
        raise AppError("no file at that id")
    versions = _published_for_file(client, database, drive, file_id)
    if not versions:
        raise AppError("no version for that file")
    return {
        "database": database,
        "drive": drive,
        "file_id": file_id,
        "name": node["name"],
        "items": [{
            "version_id": item["version_id"],
            "size": item["size"],
            "sha256": item["sha256"],
            "media_type": item["media_type"],
        } for item in versions],
    }


def _current_published(client, database, drive, item_id):
    versions = _published_for_file(client, database, drive, item_id)
    if not versions:
        return None
    return versions[-1]


def attach_thumbnails(client, database, children, *, drive=None):
    """Add each file's current published thumbnail. Does not read the attached file."""
    if drive is None:
        drive = database
    actions = list_actions(client, database, drive)
    for child in children:
        if child.get("kind") != "file":
            continue
        rows = client.read_range(database, FILE_SCHEMA_NAME, child["id"], file=False)
        versions = published_versions(rows, actions, child["id"])
        row = versions[-1]["row"] if versions else None
        child["thumbnail"] = thumbnail_view(row.get("inline_file") if isinstance(row, dict) else None)


def _version_record(client, database, drive, item_id, version_id=None, *, file=False):
    versions = _published_for_file(client, database, drive, item_id)
    if not versions:
        raise AppError("no version for that file")
    if version_id is None:
        chosen = versions[-1]
    else:
        chosen = next((item for item in versions if item["version_id"] == version_id), None)
        if chosen is None:
            raise AppError("no version at that id")
    if not file:
        return chosen["version_id"], chosen["row"]
    row = client.read_key(
        database, FILE_SCHEMA_NAME, item_id, chosen["version_id"], file=True)
    if row is None:
        raise AppError("no version at that id")
    return chosen["version_id"], row


def _placed_path(marker):
    if not isinstance(marker, dict):
        raise AppError("LastDB returned no attached file")
    for field in ("local", "path"):
        value = marker.get(field)
        if isinstance(value, str) and value:
            placed = Path(value)
            if placed.is_file():
                return placed
    raise AppError("LastDB did not place the attached file")


def _copy_version(client, database, *, file_id, out, version_id=None):
    database, drive, items, _activity = load_tree(client, database)
    file_id = require_name(file_id, "file id")
    node = items.get(file_id)
    if node is None or node["kind"] != "file" or not _visible(items, node):
        raise AppError("no file at that id")
    if version_id is not None:
        version_id = require_name(version_id, "version id")
    version, row = _version_record(client, database, drive, file_id, version_id, file=True)
    fields = row.get("record") if isinstance(row.get("record"), dict) else None
    if not isinstance(fields, dict):
        raise AppError("LastDB returned an invalid FileVersion")
    expected_size = fields.get("file_size_bytes")
    expected_hash = fields.get("file_sha256")
    if not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size < 0:
        raise AppError("the file version has no size")
    if not isinstance(expected_hash, str) or len(expected_hash) != 64:
        raise AppError("the file version has no SHA-256")
    placed = _placed_path(row.get("file"))
    size, digest = _digest(placed)
    marker = row.get("file") if isinstance(row.get("file"), dict) else {}
    marker_size = marker.get("size")
    if size != expected_size or digest != expected_hash:
        raise AppError("download failed the size or SHA-256 check")
    if isinstance(marker_size, int) and marker_size != expected_size:
        raise AppError("download failed the size or SHA-256 check")
    destination = Path(out)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(placed.read_bytes())
    written_size, written_hash = _digest(destination)
    if written_size != expected_size or written_hash != expected_hash:
        destination.unlink(missing_ok=True)
        raise AppError("download failed the size or SHA-256 check")
    return {
        "database": database,
        "drive": drive,
        "file_id": file_id,
        "version_id": version,
        "name": node["name"],
        "size": expected_size,
        "sha256": expected_hash,
        "media_type": fields.get("file_media_type") or "",
        "out": str(destination),
    }


def get_file(client, database, *, file_id, out):
    return _copy_version(client, database, file_id=file_id, out=out)


def get_version(client, database, *, file_id, version_id, out):
    return _copy_version(client, database, file_id=file_id, out=out, version_id=version_id)
