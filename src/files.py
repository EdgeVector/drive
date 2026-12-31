"""Add a file and download its current version.

A file is a FileVersion record whose attached file holds the bytes, plus an
add_file DriveAction that places it in the tree. Until LastDB's native
chunking lands, one file may be at most 33,554,403 bytes. Only a write grant
can attach files. Add copies the source into a private snapshot under the app data directory,
then hashes and attaches that snapshot so later edits of the source cannot
change what was stored. LastDB links the attached path, so a successful add
keeps the snapshot. A failed add removes the snapshot only after a read
confirms that FileVersion was not written. Download checks the stored size
and SHA-256 before writing the bytes.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import secrets
import shutil
from pathlib import Path

from drive import FILE_SCHEMA, action_id, latest_action_id, require_name, write_action
from errors import AppError
from tree import _visible, load_tree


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


def add_file(client, database, *, path, parent_id="", name=None):
    database, drive, items, _activity = load_tree(client, database)
    _require_attach(client, database)
    source = Path(path)
    if not source.is_file():
        raise AppError("name a local file with --path")
    if source.stat().st_size > FILE_LIMIT:
        raise AppError("a file may be at most 33554403 bytes until LastDB chunking lands")
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if parent_id:
        parent = items.get(parent_id)
        if parent is None or parent["kind"] != "folder" or not _visible(items, parent):
            raise AppError("no folder at that parent")
    stored_name = require_name(name if isinstance(name, str) and name else source.name,
                               "file name with --name")
    item = file_id()
    version = action_id(latest_action_id(client, database, drive))
    folder, snapshot = _private_snapshot(source, item=item, version=version)
    try:
        size, digest = _digest(snapshot)
        if size > FILE_LIMIT:
            raise AppError("a file may be at most 33554403 bytes until LastDB chunking lands")
        media = _media_type(stored_name)
        client.write(database, [{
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
        }])
    except Exception:
        # LastDB links the attach path. A write error does not prove the
        # FileVersion never landed, so keep the snapshot unless a read shows
        # that version is absent.
        if _version_absent(client, database, item, version):
            shutil.rmtree(folder, ignore_errors=True)
        raise
    written = write_action(
        client, database, drive=drive, action="add_file", item_id=item,
        item_kind="file", parent_id=parent_id, name=stored_name)
    return {
        "database": database,
        "drive": drive,
        "file": {
            "id": item,
            "kind": "file",
            "name": stored_name,
            "parent_id": parent_id,
            "version_id": version,
            "size": size,
            "sha256": digest,
            "media_type": media,
        },
        "action_id": written["action_id"],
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
    children.sort(key=lambda item: (item["name"], item["id"]))
    return {
        "database": database,
        "drive": drive,
        "parent_id": parent_id,
        "items": children,
    }


def _latest_version(client, database, item_id):
    rows = client.read_range(database, FILE_SCHEMA_NAME, item_id, file=True)
    latest = None
    for row in rows:
        if not isinstance(row, dict):
            raise AppError("LastDB returned an invalid FileVersion")
        key = row.get("key") if isinstance(row.get("key"), dict) else {}
        version = key.get("range")
        if not isinstance(version, str) or not version:
            raise AppError("a FileVersion has no version id")
        if latest is None or version > latest[0]:
            latest = (version, row)
    if latest is None:
        raise AppError("no version for that file")
    return latest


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


def get_file(client, database, *, file_id, out):
    database, drive, items, _activity = load_tree(client, database)
    file_id = require_name(file_id, "file id")
    node = items.get(file_id)
    if node is None or node["kind"] != "file" or not _visible(items, node):
        raise AppError("no file at that id")
    version, row = _latest_version(client, database, file_id)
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
