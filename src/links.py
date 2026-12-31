"""FolderLink records in the personal drive.

A FolderLink hash key is a personal folder id. Its database_id is the shared
folder database that folder opens. Listing that folder follows the link.
"""

from __future__ import annotations

from drive import require_name
from errors import AppError
from schemas import FOLDER_LINK


LINK_SCHEMA = "lastdrive/" + FOLDER_LINK
HEX32 = frozenset("0123456789abcdef")


def _database_id(value, label):
    if not isinstance(value, str) or len(value) != 64:
        raise AppError(f"{label} is not a database id")
    if any(ch not in HEX32 for ch in value):
        raise AppError(f"{label} is not a database id")
    return value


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
    return {
        "folder_id": folder_id,
        "database_id": _database_id(linked, "FolderLink.database_id"),
        "revision": revision,
    }


def refuse_linked_parent(client, database, parent_id):
    """Writes under a FolderLink belong in the shared database, not My Drive."""
    if not parent_id:
        return
    if folder_link(client, database, parent_id) is not None:
        raise AppError("write inside a shared folder with --db on that database")


def write_folder_link(client, database, *, folder_id, linked_database):
    """Create one FolderLink in the personal drive."""
    database = client.database_id(require_name(database, "database with --db"))
    folder_id = require_name(folder_id, "folder id")
    linked_database = _database_id(linked_database, "shared database id")
    if linked_database == database:
        raise AppError("a FolderLink cannot point at the personal drive")
    if folder_link(client, database, folder_id) is not None:
        raise AppError("that folder already links a shared folder")
    mutation = {
        "schema": LINK_SCHEMA,
        "op": "create",
        "key": {"hash": folder_id},
        "record": {"database_id": linked_database},
    }
    revision = client.write(database, [mutation])[0]
    return {
        "database": database,
        "folder_id": folder_id,
        "database_id": linked_database,
        "revision": revision,
    }
