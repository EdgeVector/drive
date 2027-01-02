"""Shared-folder role checks from the node's may flags.

People's roles are read, submit, and write. Only write may attach files.
Submit may propose create_folder, rename, move, trash, and restore. Read
only opens and downloads.
"""

from __future__ import annotations

from errors import AppError


def database_access(client, database):
    """Return the databases-list row for one id, or an empty dict."""
    database = client.database_id(database) if database else database
    for row in client.databases_list().get("databases") or []:
        if isinstance(row, dict) and row.get("id") == database:
            return row
    return {}


def may_flags(client, database):
    """Read may.* for a database. A missing may object keeps full local access."""
    row = database_access(client, database)
    if not isinstance(row.get("may"), dict):
        return {
            "read": True,
            "write": True,
            "propose": True,
            "attach_files": True,
            "grant": True,
        }
    may = row["may"]
    return {
        "read": may.get("read") is True,
        "write": may.get("write") is True,
        "propose": may.get("propose") is True,
        "attach_files": may.get("attach_files") is True,
        "grant": may.get("grant") is True,
    }


def require_attach(client, database):
    if not may_flags(client, database)["attach_files"]:
        # Shared folders and team drives both need write to attach files.
        raise AppError("a write role is needed to attach files")


def require_propose(client, database, action):
    """Refuse when this node may neither write nor propose the named action."""
    may = may_flags(client, database)
    if may["write"] or may["propose"]:
        return
    raise AppError(f"a submit role is needed to {action}")


def require_write(client, database, action):
    if may_flags(client, database)["write"]:
        return
    raise AppError(f"a write role is needed to {action}")


def require_grant(client, database):
    if may_flags(client, database)["grant"]:
        return
    raise AppError("only the owner can grant access")


def require_owner_remove(client, database):
    if may_flags(client, database)["grant"]:
        return
    raise AppError("only the owner can remove access")


def require_owner_link(client, database, *, ending=False):
    if may_flags(client, database)["grant"]:
        return
    if ending:
        raise AppError("only the owner can end a link")
    raise AppError("only the owner can create a link")


def can_read(client, database):
    """True when this node may still read the shared database."""
    row = None
    for item in client.databases_list().get("databases") or []:
        if not isinstance(item, dict):
            continue
        if item.get("id") == database or item.get("name") == database:
            row = item
            break
    if not row:
        return False
    may = row.get("may") if isinstance(row.get("may"), dict) else None
    if may is None:
        # Local-only databases without may keep full access.
        return True
    return may.get("read") is True
