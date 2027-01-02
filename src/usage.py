"""Storage use for the personal drive and each shared folder or team drive.

bytes is the logical size of each current file, from LastDB's file.size on
the published FileVersion. Old versions and trash are not counted. A chunked
file counts in full. on_device_bytes counts that same size only when LastDB
reports file.local on this device. Snapshot staging copies are not summed.
A linked database is counted once. A share this node can no longer read is
listed as unavailable and left out of the total.
"""

from __future__ import annotations

from errors import AppError
from files import _published_for_file
from links import folder_link
from roles import can_read
from setting import show_drive
from tree import _visible, load_tree, shown_parent


COUNTED = (
    "bytes is the logical size of current files from LastDB file.size. "
    "Old versions and trash are not counted. "
    "on_device_bytes counts that size only when LastDB reports the file on this device. "
    "A linked database is counted once. "
    "A share this node can no longer read is listed as unavailable."
)


def show_usage(client, database=None):
    """Usage for one database, or for the personal drive and every linked drive."""
    cache = {}
    if database:
        report = _database_usage(
            client, database, name=None, kind="drive", path=set(), cache=cache)
        return _reply([report])
    personal = show_drive(client)
    personal_id = personal["database"]
    reports = [_database_usage(
        client, personal_id, name=personal.get("name") or "lastdrive",
        kind="personal", path=set(), cache=cache)]
    _database, _drive, items, _activity, _actions = load_tree(client, personal_id)
    reports.extend(_linked_reports(client, personal_id, items, cache))
    return _reply(reports)


def _linked_reports(client, personal_id, items, cache):
    linked = []
    listed = {personal_id}
    for node in items.values():
        if not isinstance(node, dict) or node.get("kind") != "folder":
            continue
        if not _visible(items, node):
            continue
        link = folder_link(client, personal_id, node["id"])
        if link is None or link["database_id"] in listed:
            continue
        listed.add(link["database_id"])
        kind = "team" if link.get("kind") == "team" else "shared"
        report = dict(_usage_for_link(
            client, link["database_id"], name=node.get("name"), kind=kind,
            path=set(), cache=cache))
        report["name"] = node.get("name")
        report["kind"] = kind
        linked.append(report)
    linked.sort(key=lambda row: (row.get("name") or "", row["database"]))
    return linked


def _reply(reports):
    counted = [row for row in reports if not row.get("unavailable")]
    total = sum(row["bytes"] for row in counted)
    on_device = sum(row["on_device_bytes"] for row in counted)
    lines = [
        COUNTED,
        f"total {total} bytes, {on_device} on this device",
    ]
    for report in reports:
        lines.extend(_report_lines(report))
    return {
        "kind": "text",
        "text": "\n".join(lines) + "\n",
        "counted": COUNTED,
        "bytes": total,
        "on_device_bytes": on_device,
        "databases": reports,
    }


def _report_lines(report):
    label = report.get("name") or report["database"]
    if report.get("unavailable"):
        return [f"{label} unavailable: {report.get('message') or 'access ended'}"]
    lines = [
        f"{label} {report['bytes']} bytes, {report['on_device_bytes']} on this device"]
    for folder in report["folders"]:
        if folder.get("unavailable"):
            lines.append(
                f"  {folder['name']} unavailable: "
                f"{folder.get('message') or 'access ended'}")
            continue
        lines.append(
            f"  {folder['name']} {folder['bytes']} bytes, "
            f"{folder['on_device_bytes']} on this device")
    return lines


def _resolved_id(client, database):
    try:
        return client.database_id(database)
    except AppError:
        return database


def _database_usage(client, database, *, name, kind, path, cache):
    database, drive, items, _activity, actions = load_tree(client, database)
    if database in path:
        raise AppError("a shared folder link loops back to a database already counted")
    if database in cache:
        return cache[database]
    path.add(database)
    try:
        file_bytes = _current_file_bytes(client, database, drive, items, actions)
        folders = _folder_rows(
            client, database, items, file_bytes, path=path, cache=cache)
    finally:
        path.remove(database)
    total = sum(size for size, _local in file_bytes.values())
    on_device = sum(local for _size, local in file_bytes.values())
    report = {
        "database": database,
        "name": name,
        "kind": kind,
        "bytes": total,
        "on_device_bytes": on_device,
        "folders": folders,
    }
    cache[database] = report
    return report


def _current_file_bytes(client, database, drive, items, actions):
    file_bytes = {}
    for item_id, node in items.items():
        if not isinstance(node, dict) or node.get("kind") != "file":
            continue
        if not _visible(items, node):
            continue
        file_bytes[item_id] = _file_bytes(client, database, drive, item_id, node, actions)
    return file_bytes


def _folder_rows(client, database, items, file_bytes, *, path, cache):
    folders = []
    for item_id, node in items.items():
        if not isinstance(node, dict) or node.get("kind") != "folder":
            continue
        if not _visible(items, node):
            continue
        link = folder_link(client, database, item_id)
        if link is not None:
            folders.append(_linked_folder_row(
                client, item_id, node, link, path=path, cache=cache))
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
    return folders


def _linked_folder_row(client, item_id, node, link, *, path, cache):
    kind = "team" if link.get("kind") == "team" else "shared"
    linked = _usage_for_link(
        client, link["database_id"], name=node.get("name"), kind=kind,
        path=path, cache=cache)
    row = {
        "id": item_id,
        "name": node.get("name") or item_id,
        "linked_database": link["database_id"],
    }
    if linked.get("unavailable"):
        row["unavailable"] = True
        row["message"] = linked.get("message")
        row["bytes"] = None
        row["on_device_bytes"] = None
        return row
    row["bytes"] = linked["bytes"]
    row["on_device_bytes"] = linked["on_device_bytes"]
    return row


def _usage_for_link(client, database, *, name, kind, path, cache):
    resolved = _resolved_id(client, database)
    if resolved in path:
        raise AppError("a shared folder link loops back to a database already counted")
    if resolved in cache:
        return cache[resolved]
    if not can_read(client, resolved):
        report = _unavailable(client, resolved, name=name, kind=kind)
        cache[resolved] = report
        return report
    return _database_usage(
        client, resolved, name=name, kind=kind, path=path, cache=cache)


def _unavailable(client, database, *, name, kind):
    from access import raise_if_access_ended
    try:
        raise_if_access_ended(client, database, folder_name=name)
    except AppError as error:
        message = str(error)
    else:
        message = "access to this shared folder ended"
    return {
        "database": database,
        "name": name,
        "kind": kind,
        "bytes": 0,
        "on_device_bytes": 0,
        "folders": [],
        "unavailable": True,
        "message": message,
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
