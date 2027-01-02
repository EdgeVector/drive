"""FolderLink records in the personal drive.

A FolderLink hash key is a personal folder id. Its database_id is the shared
folder or team-drive database that folder opens. Listing that folder follows
the link. Optional kind=team marks an Org team drive; older clients ignore it.
Optional access_until (YYYY-MM-DD) records when a removed member's grant ends;
older clients ignore it. The FolderLink itself stays after access ends.

A well-known FolderLink marker may also live in the linked database itself so
a member who accepts a share can learn the kind after sync. A per-member
access-until notice uses hash key access-until:<nodeKey> in that database.
"""

from __future__ import annotations

from drive import require_name
from errors import AppError
from schemas import FOLDER_LINK


LINK_SCHEMA = "lastdrive/" + FOLDER_LINK
HEX32 = frozenset("0123456789abcdef")
TEAM_KIND = "team"
# Marker key inside a shared/org database. Not a personal folder id.
DRIVE_KIND_KEY = "lastdrive-kind"
ACCESS_UNTIL_PREFIX = "access-until:"


def _database_id(value, label):
    if not isinstance(value, str) or len(value) != 64:
        raise AppError(f"{label} is not a database id")
    if any(ch not in HEX32 for ch in value):
        raise AppError(f"{label} is not a database id")
    return value


def _normalize_kind(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise AppError("FolderLink.kind must be a string")
    if value != TEAM_KIND:
        raise AppError("FolderLink.kind must be team when set")
    return TEAM_KIND


def _normalize_access_until(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise AppError("FolderLink.access_until must be a string")
    text = value.strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise AppError("FolderLink.access_until must be YYYY-MM-DD")
    year, month, day = text[0:4], text[5:7], text[8:10]
    if not (year.isdigit() and month.isdigit() and day.isdigit()):
        raise AppError("FolderLink.access_until must be YYYY-MM-DD")
    return text


def access_until_notice_key(node_key):
    node_key = _database_id(node_key, "member node key")
    return ACCESS_UNTIL_PREFIX + node_key


def folder_link(client, database, folder_id):
    """Read one FolderLink, or None when that folder is not a shared link."""
    database = client.database_id(require_name(database, "database with --db"))
    folder_id = require_name(folder_id, "folder id")
    row = client.read_hash(database, LINK_SCHEMA, folder_id)
    if row is None:
        return None
    if not isinstance(row, dict):
        raise AppError("LastDB returned an invalid FolderLink")
    fields = row.get("record")
    revision = row.get("revision")
    if not isinstance(fields, dict) or not isinstance(revision, str) or not revision:
        raise AppError("LastDB returned an invalid FolderLink")
    linked = fields.get("database_id")
    out = {
        "folder_id": folder_id,
        "database_id": _database_id(linked, "FolderLink.database_id"),
        "revision": revision,
    }
    kind = fields.get("kind")
    if isinstance(kind, str) and kind:
        out["kind"] = _normalize_kind(kind)
    access_until = _normalize_access_until(fields.get("access_until"))
    if access_until is not None:
        out["access_until"] = access_until
    return out


def refuse_linked_parent(client, database, parent_id):
    """Writes under a FolderLink belong in the shared database, not My Drive."""
    if not parent_id:
        return
    if folder_link(client, database, parent_id) is not None:
        raise AppError("write inside a shared folder with --db on that database")


def write_folder_link(client, database, *, folder_id, linked_database, kind=None,
                      access_until=None):
    """Create one FolderLink in the personal drive."""
    database = client.database_id(require_name(database, "database with --db"))
    folder_id = require_name(folder_id, "folder id")
    linked_database = _database_id(linked_database, "shared database id")
    kind = _normalize_kind(kind)
    access_until = _normalize_access_until(access_until)
    if linked_database == database:
        raise AppError("a FolderLink cannot point at the personal drive")
    if folder_link(client, database, folder_id) is not None:
        raise AppError("that folder already links a shared folder")
    record = {"database_id": linked_database}
    if kind is not None:
        record["kind"] = kind
    if access_until is not None:
        record["access_until"] = access_until
    mutation = {
        "schema": LINK_SCHEMA,
        "op": "create",
        "key": {"hash": folder_id},
        "record": record,
    }
    revision = client.write(database, [mutation])[0]
    out = {
        "database": database,
        "folder_id": folder_id,
        "database_id": linked_database,
        "revision": revision,
    }
    if kind is not None:
        out["kind"] = kind
    if access_until is not None:
        out["access_until"] = access_until
    return out


def set_personal_access_until(client, database, *, folder_id, access_until):
    """Update optional access_until on an existing personal FolderLink."""
    database = client.database_id(require_name(database, "database with --db"))
    folder_id = require_name(folder_id, "folder id")
    access_until = _normalize_access_until(access_until)
    if access_until is None:
        raise AppError("FolderLink.access_until must be YYYY-MM-DD")
    current = folder_link(client, database, folder_id)
    if current is None:
        raise AppError("that folder does not link a shared folder")
    if current.get("access_until") == access_until:
        return current
    record = {"database_id": current["database_id"]}
    if current.get("kind"):
        record["kind"] = current["kind"]
    record["access_until"] = access_until
    mutation = {
        "schema": LINK_SCHEMA,
        "op": "replace",
        "key": {"hash": folder_id},
        "revision": current["revision"],
        "record": record,
    }
    revision = client.write(database, [mutation])[0]
    out = dict(current)
    out["revision"] = revision
    out["access_until"] = access_until
    return out


def clear_personal_access_until(client, database, *, folder_id):
    """Drop a cached access_until after access is granted again."""
    database = client.database_id(require_name(database, "database with --db"))
    folder_id = require_name(folder_id, "folder id")
    current = folder_link(client, database, folder_id)
    if current is None:
        raise AppError("that folder does not link a shared folder")
    if not current.get("access_until"):
        return current
    record = {"database_id": current["database_id"]}
    if current.get("kind"):
        record["kind"] = current["kind"]
    mutation = {
        "schema": LINK_SCHEMA,
        "op": "replace",
        "key": {"hash": folder_id},
        "revision": current["revision"],
        "record": record,
    }
    revision = client.write(database, [mutation])[0]
    out = dict(current)
    out["revision"] = revision
    out.pop("access_until", None)
    return out


def write_access_until_notice(client, database, *, node_key, access_until):
    """Publish when one member's grant ends so they can sync the date before cut-off."""
    database = client.database_id(require_name(database, "database with --db"))
    access_until = _normalize_access_until(access_until)
    if access_until is None:
        raise AppError("FolderLink.access_until must be YYYY-MM-DD")
    key = access_until_notice_key(node_key)
    record = {"database_id": database, "access_until": access_until}
    existing = folder_link(client, database, key)
    if existing is None:
        mutation = {
            "schema": LINK_SCHEMA,
            "op": "create",
            "key": {"hash": key},
            "record": record,
        }
    else:
        mutation = {
            "schema": LINK_SCHEMA,
            "op": "replace",
            "key": {"hash": key},
            "revision": existing["revision"],
            "record": record,
        }
    revision = client.write(database, [mutation])[0]
    return {
        "folder_id": key,
        "database_id": database,
        "access_until": access_until,
        "revision": revision,
    }


def read_access_until(client, database, node_key):
    """Read a shared-DB access-until notice for one member, or None."""
    try:
        row = folder_link(client, database, access_until_notice_key(node_key))
    except AppError:
        return None
    if row is None:
        return None
    return row.get("access_until")


def clear_access_until_notice(client, database, node_key):
    """Remove a member's pending-end notice after access is granted again."""
    database = client.database_id(require_name(database, "database with --db"))
    key = access_until_notice_key(node_key)
    existing = folder_link(client, database, key)
    if existing is None:
        return None
    client.write(database, [{
        "schema": LINK_SCHEMA,
        "op": "delete",
        "key": {"hash": key},
        "revision": existing["revision"],
    }])
    return key


def write_drive_kind(client, database, kind):
    """Publish the drive kind into the linked database for members after accept."""
    database = client.database_id(require_name(database, "database with --db"))
    kind = _normalize_kind(kind)
    if kind is None:
        raise AppError("name the drive kind")
    existing = folder_link(client, database, DRIVE_KIND_KEY)
    if existing is not None:
        if existing.get("kind") == kind and existing.get("database_id") == database:
            return existing
        raise AppError("that database already has a different drive kind")
    # Self-referential marker in the linked DB; not a personal My Drive link.
    mutation = {
        "schema": LINK_SCHEMA,
        "op": "create",
        "key": {"hash": DRIVE_KIND_KEY},
        "record": {"database_id": database, "kind": kind},
    }
    revision = client.write(database, [mutation])[0]
    return {
        "folder_id": DRIVE_KIND_KEY,
        "database_id": database,
        "kind": kind,
        "revision": revision,
    }


def read_drive_kind(client, database):
    """Read the published drive kind from the linked database, or None."""
    try:
        row = folder_link(client, database, DRIVE_KIND_KEY)
    except AppError:
        return None
    if row is None:
        return None
    return row.get("kind")
