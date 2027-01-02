"""Storage use for the personal drive and each shared folder or team drive.

bytes is the logical size of each current file, from LastDB's file.size on
the published FileVersion. Old versions and trash are not counted. A chunked
file counts in full. on_device_bytes counts that same size only when LastDB
reports file.local on this device. Snapshot staging copies are not summed.
"""

from __future__ import annotations

from errors import AppError
from files import _published_for_file
from links import folder_link
from setting import show_drive
from tree import _visible, load_tree, shown_parent


COUNTED = (
    "bytes is the logical size of current files from LastDB file.size. "
    "Old versions and trash are not counted. "
    "on_device_bytes counts that size only when LastDB reports the file on this device."
)


def show_usage(client, database=None):
    """Usage for one database, or for the personal drive and every linked drive."""
    if database:
        report = _database_usage(client, database, name=None, kind="drive", seen=set())
        return _reply([report])
    personal = show_drive(client)
    personal_id = personal["database"]
    reports = [_database_usage(
        client, personal_id, name=personal.get("name") or "lastdrive",
        kind="personal", seen=set())]
    _database, _drive, items, _activity, _actions = load_tree(client, personal_id)
    linked = []
    for node in items.values():
        if not isinstance(node, dict) or node.get("kind") != "folder":
            continue
        if not _visible(items, node):
            continue
        link = folder_link(client, personal_id, node["id"])
        if link is None:
            continue
        kind = "team" if link.get("kind") == "team" else "shared"
        linked.append(_database_usage(
            client, link["database_id"], name=node.get("name"), kind=kind, seen=set()))
    linked.sort(key=lambda row: (row.get("name") or "", row["database"]))
    reports.extend(linked)
    return _reply(reports)


def _reply(reports):
    total = sum(row["bytes"] for row in reports)
    on_device = sum(row["on_device_bytes"] for row in reports)
    lines = [
        COUNTED,
        f"total {total} bytes, {on_device} on this device",
    ]
    for report in reports:
        label = report.get("name") or report["database"]
        lines.append(
            f"{label} {report['bytes']} bytes, {report['on_device_bytes']} on this device")
        for folder in report["folders"]:
            lines.append(
                f"  {folder['name']} {folder['bytes']} bytes, "
                f"{folder['on_device_bytes']} on this device")
    return {
        "kind": "text",
        "text": "\n".join(lines) + "\n",
        "counted": COUNTED,
        "bytes": total,
        "on_device_bytes": on_device,
        "databases": reports,
    }


def _database_usage(client, database, *, name, kind, seen):
    database, drive, items, _activity, actions = load_tree(client, database)
    if database in seen:
        raise AppError("a shared folder link loops back to a database already counted")
    seen.add(database)
    file_bytes = {}
    for item_id, node in items.items():
        if not isinstance(node, dict) or node.get("kind") != "file":
            continue
        if not _visible(items, node):
            continue
        file_bytes[item_id] = _file_bytes(client, database, drive, item_id, node, actions)
    folders = []
    for item_id, node in items.items():
        if not isinstance(node, dict) or node.get("kind") != "folder":
            continue
        if not _visible(items, node):
            continue
        link = folder_link(client, database, item_id)
        if link is not None:
            linked = _database_usage(
                client, link["database_id"], name=node.get("name"),
                kind="team" if link.get("kind") == "team" else "shared",
                seen=seen)
            folders.append({
                "id": item_id,
                "name": node.get("name") or item_id,
                "bytes": linked["bytes"],
                "on_device_bytes": linked["on_device_bytes"],
                "linked_database": link["database_id"],
            })
            continue
        size = 0
        local = 0
        for file_id, (file_size, file_local) in file_bytes.items():
            if _under(items, file_id, item_id):
                size += file_size
                local += file_local
        folders.append({
            "id": item_id,
            "name": node.get("name") or item_id,
            "bytes": size,
            "on_device_bytes": local,
        })
    folders.sort(key=lambda row: (row["name"], row["id"]))
    total = sum(size for size, _local in file_bytes.values())
    on_device = sum(local for _size, local in file_bytes.values())
    # Linked folders are other databases. Their files are not in this tree.
    return {
        "database": database,
        "name": name,
        "kind": kind,
        "bytes": total,
        "on_device_bytes": on_device,
        "folders": folders,
    }


def _file_bytes(client, database, drive, item_id, node, actions):
    versions = _published_for_file(
        client, database, drive, item_id, node=node, actions=actions)
    if not versions:
        raise AppError("a current file has no published version")
    row = versions[-1].get("row")
    marker = row.get("file") if isinstance(row, dict) else None
    if not isinstance(marker, dict):
        raise AppError("LastDB did not report the file size")
    size = marker.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise AppError("LastDB did not report the file size")
    local = marker.get("local")
    on_device = size if isinstance(local, str) and local else 0
    return size, on_device


def _under(items, file_id, folder_id):
    current = shown_parent(items.get(file_id) or {})
    seen = set()
    while current:
        if current == folder_id:
            return True
        if current in seen:
            return False
        seen.add(current)
        parent = items.get(current)
        if parent is None:
            return False
        current = shown_parent(parent)
    return False
