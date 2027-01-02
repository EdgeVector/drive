"""Add a file, replace its contents, list versions, download, and open one.

A file is a FileVersion record whose attached file holds the bytes, plus an
add_file DriveAction that places it in the tree. Each replace writes a new
FileVersion and a replace_contents action that share the same version id, in
one LastDB write, and records the expected base version on that action. Among
replaces from the same base, the highest action id keeps the original name;
every other replace becomes a conflict copy with a deterministic name. A
FileVersion is published on the original file only when its contents action is
present and did not lose that conflict. Older replace_contents actions without
expected_version keep last-writer-wins. A preview of at most 64 KiB is stored
in inline_file. Files up to 33,554,403 bytes attach as one blob. Larger files
use LastDB's native 16 MiB chunking when the node has LASTDB_FILE_CHUNKS=1,
up to 268,435,456 bytes. LastDrive does no splitting of its own. The app API
exposes no chunking capability, so an over-limit refuse from LastDB is how
this process learns the node does not accept chunked writes. Only a write
grant can attach files. Add and replace copy the source into a private
snapshot under the app data directory, then hash and attach that snapshot so
later edits of the source cannot change what was stored. The thumbnail is
built from that same snapshot. LastDB links the attached path, so a
successful write keeps the snapshot. A failed write removes the snapshot
only after a read confirms that FileVersion was not written. Download checks
the stored size and SHA-256 on the path LastDB placed, then copies that path
in chunks so a large file is never held in memory. Open uses that same
checked path for text, images, and PDFs only; any other type is refused so
the caller uses file get. Listings read FileVersion without the attached
file, so a second device sees names before any download. Version list sorts
by version id, so the same actions and FileVersion set yield the same list
and the same conflict copies in any arrival order.
"""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import secrets
import shutil
import tempfile
from pathlib import Path

from drive import FILE_SCHEMA, _stamp_text, action_id, latest_action_id, prepare_action, require_name
from errors import AppError
from thumbnail import THUMB_LIMIT, make_thumbnail
from transfer_progress import wait_transfer, watch_transfer
from tree import _visible, list_actions, load_tree, shown_parent


# Single-blob ceiling (32 MiB − 29). Same value when LASTDB_FILE_CHUNKS is off.
FILE_LIMIT = 33_554_403
# LastDB chunked ceiling when LASTDB_FILE_CHUNKS=1 (256 MiB).
CHUNKED_FILE_LIMIT = 268_435_456
CHUNKING_OFF_MESSAGE = (
    "large files need LastDB's large-file setting (LASTDB_FILE_CHUNKS=1) on this device"
)
FILE_SCHEMA_NAME = FILE_SCHEMA
_NAME_LIMIT = 128


def _size_message(size):
    return f"the file is {size} bytes; a record file holds at most {CHUNKED_FILE_LIMIT} bytes"


def _refuse_oversize(size):
    """Refuse before snapshot when the file is over LastDB's chunked ceiling."""
    if size > CHUNKED_FILE_LIMIT:
        raise AppError(_size_message(size))


def _attach_error(error):
    """Map LastDB's single-blob refuse to the large-file setting message.

    LastDB returns `invalid_request` with
    `a record file holds at most 33554403 bytes` when chunked writes are off.
    There is no app-API capability for LASTDB_FILE_CHUNKS.
    """
    detail = getattr(error, "detail", None)
    text = detail if isinstance(detail, str) and detail else str(error)
    if str(FILE_LIMIT) in text and "record file holds at most" in text:
        return AppError(CHUNKING_OFF_MESSAGE)
    return error


def write_attached(client, database, mutations):
    """Write mutations that attach a file; translate chunking-off refuses."""
    try:
        client.write(database, mutations)
    except Exception as error:
        mapped = _attach_error(error)
        if mapped is error:
            raise
        raise mapped from error


def file_id():
    return "d-" + secrets.token_hex(8)


def conflict_item_id(action_id_value):
    """A stable file id for the conflict copy born from a losing replace."""
    digest = hashlib.sha256(("conflict:" + action_id_value).encode("utf-8")).hexdigest()
    return "c-" + digest[:16]


def conflict_marker(action_id_value):
    """The deterministic conflict marker taken only from the losing action id."""
    stamp = _stamp_text(action_id_value)
    if stamp:
        date = f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}"
        hhmm = stamp[9:13]
    else:
        date = "0000-00-00"
        hhmm = "0000"
    tail = action_id_value[-4:] if len(action_id_value) >= 4 else action_id_value.ljust(4, "0")
    return f"(conflict {date} {hhmm} {tail})"


def conflict_file_name(original_name, action_id_value):
    """Name a conflict copy: marker before the extension, stem shortened if needed.

    The marker is never shortened. If the extension leaves no room for a stem,
    the marker goes at the end and the rest of the name is shortened so the
    result stays within 128 characters and tree load never fails.
    """
    name = original_name if isinstance(original_name, str) and original_name else "file"
    marker = " " + conflict_marker(action_id_value)
    if "." in name and not name.startswith("."):
        cut = name.rfind(".")
        stem = name[:cut]
        suffix = name[cut:]
    else:
        stem = name
        suffix = ""
    budget = _NAME_LIMIT - len(marker) - len(suffix)
    if budget >= 1:
        if len(stem) > budget:
            stem = stem[:budget]
        return stem + marker + suffix
    room = _NAME_LIMIT - len(marker)
    if room < 1:
        return conflict_marker(action_id_value)[:_NAME_LIMIT]
    return name[:room] + marker


def conflict_losers(actions):
    """Losing replace_contents action ids: same file and base, lower than the winner.

    Arrival order does not matter. Replaces without expected_version are legacy
    last-writer-wins and never become conflict copies.
    """
    groups = {}
    for entry in actions:
        if not isinstance(entry, dict):
            continue
        record = entry.get("record") if isinstance(entry.get("record"), dict) else None
        if not isinstance(record, dict) or record.get("action") != "replace_contents":
            continue
        expected = record.get("expected_version")
        item = record.get("item_id")
        action_key = entry.get("action_id")
        if not isinstance(expected, str) or not expected:
            continue
        if not isinstance(item, str) or not item:
            continue
        if not isinstance(action_key, str) or not action_key:
            continue
        groups.setdefault((item, expected), []).append(action_key)
    losers = set()
    for members in groups.values():
        if len(members) < 2:
            continue
        winner = max(members)
        for action_key in members:
            if action_key != winner:
                losers.add(action_key)
    return losers


def birth_conflict_copy(items, source, action_id_value):
    """Create the conflict-copy file for a losing replace, using the name now."""
    if not isinstance(source, dict) or source.get("kind") != "file":
        return None
    item = conflict_item_id(action_id_value)
    if item in items:
        return items[item]
    node = {
        "id": item,
        "kind": "file",
        "name": conflict_file_name(source.get("name") or "file", action_id_value),
        "parent_id": source.get("parent_id") or "",
        "trashed": bool(source.get("trashed")),
        "detached": bool(source.get("detached")),
        "conflict_source_id": source.get("id"),
        "conflict_version_id": action_id_value,
    }
    items[item] = node
    return node


def materialize_conflict_copies(items, actions):
    """Fill any conflict copy replay did not yet create. Same actions, same copies."""
    losers = conflict_losers(actions)
    if not losers:
        return []
    by_id = {}
    for entry in actions:
        action_key = entry.get("action_id") if isinstance(entry, dict) else None
        if action_key in losers:
            by_id[action_key] = entry
    created = []
    for action_key in sorted(losers):
        entry = by_id.get(action_key)
        if entry is None:
            continue
        record = entry.get("record") if isinstance(entry.get("record"), dict) else {}
        source_id = record.get("item_id")
        source = items.get(source_id) if isinstance(source_id, str) else None
        node = birth_conflict_copy(items, source, action_key)
        if node is not None:
            created.append(node)
    return created


def annotate_conflict_activity(activity, actions):
    """Mark losing replaces as preserved conflict copies."""
    losers = conflict_losers(actions)
    if not losers:
        return activity
    for event in activity:
        if event.get("action_id") in losers and event.get("action") == "replace_contents":
            event["applied"] = True
            event["reason"] = "conflict_copy"
    return activity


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


def _copy_checked(source, *, out, expected_size, expected_hash):
    """Copy a placed file to out without loading it, then check size and hash."""
    destination = Path(out)
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp_name = tempfile.mkstemp(
        prefix=destination.name + ".", suffix=".partial", dir=destination.parent)
    os.close(handle)
    temporary = Path(tmp_name)
    try:
        shutil.copyfile(source, temporary)
        written_size, written_hash = _digest(temporary)
        if written_size != expected_size or written_hash != expected_hash:
            temporary.unlink(missing_ok=True)
            raise AppError("download failed the size or SHA-256 check")
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return str(destination)


def _media_type(name):
    guessed, _encoding = mimetypes.guess_type(name)
    return guessed or "application/octet-stream"


def _require_attach(client, database):
    from roles import require_attach
    require_attach(client, database)


def _database_namespace(client, database):
    """Personal writes stay unscoped. A shared database keeps its own snapshots."""
    from setting import show_drive
    if database == show_drive(client).get("database"):
        return None
    return database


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


def _snapshot_dir(item, version, *, namespace=None):
    """Personal snapshots stay at file-versions/item/version.

    A shared copy uses file-versions/database/item/version so the same ids can
    be written without touching the personal originals. LastDB links the attach
    path, so a successful write keeps that snapshot.
    """
    root = _app_data() / "file-versions"
    if namespace:
        return root / namespace / item / version
    return root / item / version


def _thumbnail_dir(item, version, *, namespace=None):
    root = _app_data() / "thumbnails"
    if namespace:
        return root / namespace / item / version
    return root / item / version


def _private_snapshot(source, *, item, version, namespace=None):
    """Copy the source once under app data; hash and attach only that copy.

    Shared copies write `bytes.partial` first, then rename. A retry reuses a
    namespaced snapshot only when its size and SHA-256 still match the source.
    """
    folder = _snapshot_dir(item, version, namespace=namespace)
    target = folder / "bytes"
    if folder.exists():
        if namespace and target.is_file():
            source_size, source_hash = _digest(source)
            snap_size, snap_hash = _digest(target)
            if snap_size == source_size and snap_hash == source_hash:
                return folder, target
        if namespace:
            shutil.rmtree(folder, ignore_errors=True)
        else:
            raise AppError("a file version snapshot already exists")
    folder.mkdir(parents=True, exist_ok=False)
    partial = folder / "bytes.partial"
    try:
        shutil.copyfile(source, partial)
        os.replace(partial, target)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder, target


def _thumbnail_path(item, version, *, namespace=None):
    """A fixed local basename. The display name is metadata only."""
    folder = _thumbnail_dir(item, version, namespace=namespace)
    if folder.exists():
        if namespace:
            shutil.rmtree(folder, ignore_errors=True)
        else:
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


def _prepare_version(source, *, item, version, stored_name, namespace=None, media_type=None):
    """Snapshot, hash, and thumbnail one version. The caller writes it.

    `media_type` keeps a copied FileVersion's stored type. Omitting it derives the
    type from `stored_name`, which ordinary add and replace still do.
    """
    _refuse_oversize(source.stat().st_size)
    folder, snapshot = _private_snapshot(
        source, item=item, version=version, namespace=namespace)
    thumb_folder = None
    try:
        size, digest = _digest(snapshot)
        _refuse_oversize(size)
        if isinstance(media_type, str) and media_type:
            media = media_type
        else:
            media = _media_type(stored_name)
        try:
            thumb_bytes, thumb_media, thumb_name = make_thumbnail(
                snapshot, name=stored_name, digest=digest)
        except ValueError as error:
            raise AppError(str(error)) from error
        if not thumb_bytes or len(thumb_bytes) > THUMB_LIMIT:
            raise AppError("a thumbnail may be at most 65536 bytes")
        thumb_folder, thumb_path = _thumbnail_path(
            item, version, namespace=namespace)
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
        write_attached(client, database, [prepared["mutation"], action_mutation])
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


def add_file(client, database, *, path, parent_id="", name=None, wait=False):
    database, drive, items, _activity, _actions = load_tree(client, database)
    _require_attach(client, database)
    source = Path(path)
    if not source.is_file():
        raise AppError("name a local file with --path")
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if parent_id:
        parent = items.get(parent_id)
        if parent is None or parent["kind"] != "folder" or not _visible(items, parent):
            raise AppError("no folder at that parent")
        from links import refuse_linked_parent
        refuse_linked_parent(client, database, parent_id)
    stored_name = require_name(name if isinstance(name, str) and name else source.name,
                               "file name with --name")
    item = file_id()
    version = _next_contents_id(client, database, drive)
    prepared = _prepare_version(
        source, item=item, version=version, stored_name=stored_name,
        namespace=_database_namespace(client, database))
    _database, _drive, action_key, _record, action_mutation = prepare_action(
        client, database, drive=drive, action="add_file", item_id=item,
        item_kind="file", parent_id=parent_id, name=stored_name, action_key=version)
    stored = _commit_version(
        client, database, item=item, version=version, prepared=prepared,
        action_mutation=action_mutation)
    if wait:
        # The write returns once the record is local; --wait follows the upload.
        wait_transfer(client, stored["sha256"], stored_name, "up")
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


def replace_file(client, database, *, file_id, path, version=None):
    """Add a new FileVersion for an existing file and write replace_contents.

    The expected base is the current published version, or `--version` when
    given. That base is stored on the action so concurrent replaces from the
    same base resolve to one winner and deterministic conflict copies.
    """
    database, drive, items, _activity, actions = load_tree(client, database)
    _require_attach(client, database)
    file_id = require_name(file_id, "file id")
    node = items.get(file_id)
    if node is None or node["kind"] != "file" or not _visible(items, node):
        raise AppError("no file at that id")
    source = Path(path)
    if not source.is_file():
        raise AppError("name a local file with --path")
    published = _published_for_file(
        client, database, drive, file_id, node=node, actions=actions)
    if not published:
        raise AppError("no version for that file")
    if version is None:
        expected = published[-1]["version_id"]
    else:
        expected = require_name(version, "version with --version")
        if not any(item["version_id"] == expected for item in published):
            raise AppError("no version at that id")
    # New versions of a conflict copy are stored under the conflict file id.
    # Birth bytes of a conflict copy stay under the source file id.
    version_id = _next_contents_id(client, database, drive, item=file_id)
    prepared = _prepare_version(
        source, item=file_id, version=version_id, stored_name=node["name"],
        namespace=_database_namespace(client, database))
    _database, _drive, action_key, _record, action_mutation = prepare_action(
        client, database, drive=drive, action="replace_contents", item_id=file_id,
        item_kind="file", parent_id=node["parent_id"], name="", action_key=version_id,
        expected_version=expected)
    stored = _commit_version(
        client, database, item=file_id, version=version_id, prepared=prepared,
        action_mutation=action_mutation)
    return {
        "database": database,
        "drive": drive,
        "file": {
            "id": file_id,
            "kind": "file",
            "name": node["name"],
            "parent_id": shown_parent(node),
            "version_id": version_id,
            "expected_version": expected,
            "size": stored["size"],
            "sha256": stored["sha256"],
            "media_type": stored["media_type"],
            "thumbnail": stored["thumbnail"],
        },
        "action_id": action_key,
    }


def list_files(client, database, *, parent_id=""):
    database, drive, items, _activity, actions = load_tree(client, database)
    parent_id = parent_id if isinstance(parent_id, str) else ""
    if parent_id:
        parent = items.get(parent_id)
        if parent is None or parent["kind"] != "folder" or not _visible(items, parent):
            raise AppError("no folder at that parent")
        from access import follow_shared_files
        from links import folder_link
        link = folder_link(client, database, parent_id)
        if link is not None:
            linked = follow_shared_files(client, database, parent_id, link)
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
        if node["kind"] == "file" and shown_parent(node) == parent_id and _visible(items, node):
            children.append({
                "id": node["id"],
                "kind": "file",
                "name": node["name"],
                "parent_id": shown_parent(node),
            })
    attach_thumbnails(
        client, database, children, drive=drive, items=items, actions=actions)
    children.sort(key=lambda item: (item["name"], item["id"]))
    # A file listing is also when this device sees the tree.
    from pin import refresh_pins_for_database
    refresh_pins_for_database(client, database)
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
    replace_contents action for this file, and that replace did not lose a
    same-base conflict. Older LastDrive adds used a different id for the
    FileVersion and the add_file action; that initial unmatched FileVersion is
    kept only when it precedes the add action. An unmatched later FileVersion
    is an unpublished write and is omitted.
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
    losers = conflict_losers(actions)
    publishable = action_ids - losers
    matched = [item for item in parsed if item["version_id"] in publishable]
    matched_ids = {item["version_id"] for item in matched}
    published = list(matched)
    if add_id and add_id not in matched_ids and add_id not in losers:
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
        "storage_id": file_id,
    } for item in published]


def _birth_version(client, database, source_id, version_id):
    """Load one FileVersion row that stores a conflict copy's birth bytes."""
    rows = client.read_range(database, FILE_SCHEMA_NAME, source_id, file=False)
    for row in rows:
        item = _version_fields(row)
        if item["version_id"] == version_id:
            return {
                "version_id": item["version_id"],
                "size": item["size"],
                "sha256": item["sha256"],
                "media_type": item["media_type"],
                "row": item["row"],
                "storage_id": source_id,
            }
    return None


def _published_for_file(client, database, drive, file_id, node=None, actions=None):
    if actions is None:
        actions = list_actions(client, database, drive)
    rows = client.read_range(database, FILE_SCHEMA_NAME, file_id, file=False)
    own = published_versions(rows, actions, file_id)
    if not isinstance(node, dict):
        return own
    source_id = node.get("conflict_source_id")
    birth_id = node.get("conflict_version_id")
    if not isinstance(source_id, str) or not source_id:
        return own
    if not isinstance(birth_id, str) or not birth_id:
        return own
    birth = _birth_version(client, database, source_id, birth_id)
    if birth is None:
        return own
    rest = [item for item in own if item["version_id"] != birth_id]
    return [birth] + rest


def list_versions(client, database, *, file_id):
    database, drive, items, _activity, actions = load_tree(client, database)
    file_id = require_name(file_id, "file id")
    node = items.get(file_id)
    if node is None or node["kind"] != "file" or not _visible(items, node):
        raise AppError("no file at that id")
    versions = _published_for_file(
        client, database, drive, file_id, node=node, actions=actions)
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


def attach_thumbnails(client, database, children, *, drive=None, items=None, actions=None):
    """Add each file's current published thumbnail. Does not read the attached file."""
    if drive is None:
        drive = database
    if actions is None:
        actions = list_actions(client, database, drive)
    for child in children:
        if child.get("kind") != "file":
            continue
        node = items.get(child["id"]) if isinstance(items, dict) else None
        versions = _published_for_file(
            client, database, drive, child["id"], node=node, actions=actions)
        row = versions[-1]["row"] if versions else None
        child["thumbnail"] = thumbnail_view(row.get("inline_file") if isinstance(row, dict) else None)


def _version_record(client, database, drive, item_id, version_id=None, *, file=False, node=None, actions=None):
    versions = _published_for_file(
        client, database, drive, item_id, node=node, actions=actions)
    if not versions:
        raise AppError("no version for that file")
    if version_id is None:
        chosen = versions[-1]
    else:
        chosen = next((item for item in versions if item["version_id"] == version_id), None)
        if chosen is None:
            raise AppError("no version at that id")
    storage_id = chosen.get("storage_id") or item_id
    if not file:
        return chosen["version_id"], chosen["row"], storage_id
    name = node.get("name") if isinstance(node, dict) else item_id
    with watch_transfer(client, chosen.get("sha256"), name, "down"):
        row = client.read_key(
            database, FILE_SCHEMA_NAME, storage_id, chosen["version_id"], file=True)
    if row is None:
        raise AppError("no version at that id")
    return chosen["version_id"], row, storage_id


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


def _preview_kind(media_type, name):
    """Classify a file for open: text, image, pdf, or None when preview refuses."""
    media = media_type if isinstance(media_type, str) and media_type else _media_type(name)
    lowered = media.lower()
    if lowered.startswith("text/"):
        return "text", lowered
    if lowered.startswith("image/"):
        return "image", lowered
    if lowered == "application/pdf":
        return "pdf", lowered
    return None, lowered


def _load_version(client, database, *, file_id, version_id=None):
    """Download one published version and check size and SHA-256."""
    database, drive, items, _activity, actions = load_tree(client, database)
    file_id = require_name(file_id, "file id")
    node = items.get(file_id)
    if node is None or node["kind"] != "file" or not _visible(items, node):
        raise AppError("no file at that id")
    if version_id is not None:
        version_id = require_name(version_id, "version id")
    version, row, _storage = _version_record(
        client, database, drive, file_id, version_id, file=True, node=node, actions=actions)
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
    return {
        "database": database,
        "drive": drive,
        "file_id": file_id,
        "version_id": version,
        "name": node["name"],
        "size": expected_size,
        "sha256": expected_hash,
        "media_type": fields.get("file_media_type") or "",
        "path": placed,
    }


def _copy_version(client, database, *, file_id, out, version_id=None):
    loaded = _load_version(client, database, file_id=file_id, version_id=version_id)
    path = _copy_checked(
        loaded["path"],
        out=out,
        expected_size=loaded["size"],
        expected_hash=loaded["sha256"],
    )
    return {
        "database": loaded["database"],
        "drive": loaded["drive"],
        "file_id": loaded["file_id"],
        "version_id": loaded["version_id"],
        "name": loaded["name"],
        "size": loaded["size"],
        "sha256": loaded["sha256"],
        "media_type": loaded["media_type"],
        "out": path,
    }


def open_file(client, database, *, file_id, out=None):
    """Open text, an image, or a PDF after checking size and SHA-256.

    Text is returned in the result. An image or PDF is written to --out.
    Any other media type is refused before the attached file is fetched; use
    file get instead.
    """
    database, drive, items, _activity, actions = load_tree(client, database)
    file_id = require_name(file_id, "file id")
    node = items.get(file_id)
    if node is None or node["kind"] != "file" or not _visible(items, node):
        raise AppError("no file at that id")
    version, row, _storage = _version_record(
        client, database, drive, file_id, None, file=False, node=node, actions=actions)
    fields = row.get("record") if isinstance(row.get("record"), dict) else None
    if not isinstance(fields, dict):
        raise AppError("LastDB returned an invalid FileVersion")
    media_field = fields.get("file_media_type") or ""
    kind, media = _preview_kind(media_field, node["name"])
    if kind is None:
        raise AppError("preview only opens text, images, and PDFs; use file get")
    if kind in ("image", "pdf") and not out:
        raise AppError("open an image or PDF with --out")
    loaded = _load_version(client, database, file_id=file_id)
    if loaded["version_id"] != version:
        raise AppError("the current version changed while opening")
    result = {
        "database": loaded["database"],
        "drive": loaded["drive"],
        "file_id": loaded["file_id"],
        "version_id": loaded["version_id"],
        "name": loaded["name"],
        "kind": kind,
        "size": loaded["size"],
        "sha256": loaded["sha256"],
        "media_type": media,
    }
    if kind == "text":
        try:
            with loaded["path"].open("r", encoding="utf-8", newline="") as handle:
                result["text"] = handle.read()
        except UnicodeDecodeError as error:
            raise AppError("preview only opens UTF-8 text; use file get") from error
        if out:
            result["out"] = _copy_checked(
                loaded["path"],
                out=out,
                expected_size=loaded["size"],
                expected_hash=loaded["sha256"],
            )
        return result
    result["out"] = _copy_checked(
        loaded["path"],
        out=out,
        expected_size=loaded["size"],
        expected_hash=loaded["sha256"],
    )
    return result


def get_file(client, database, *, file_id, out):
    return _copy_version(client, database, file_id=file_id, out=out)


def get_version(client, database, *, file_id, version_id, out):
    return _copy_version(client, database, file_id=file_id, out=out, version_id=version_id)
