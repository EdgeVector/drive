"""Create a drive database and write or read one DriveAction.

The personal drive is the database `setting on` creates. `drive show` opens
that same database again after a node restart. Folder commands replay those
actions into the current tree.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import secrets

from errors import AppError
from schemas import ACTIONS, DRIVE_ACTION, FILE_VERSION, QUALIFIED


ROOT = Path(__file__).resolve().parents[1]
DRIVE_SCHEMA = "lastdrive/" + DRIVE_ACTION
FILE_SCHEMA = "lastdrive/" + FILE_VERSION
DRIVE_SCHEMAS = list(QUALIFIED)


def manifest_schemas():
    manifest = json.loads((ROOT / "lastdb-app.json").read_text(encoding="utf-8"))
    declared = []
    for item in manifest.get("schemas") or []:
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise AppError("the manifest names a schema with no name")
        schema = {
            "name": "lastdrive/" + name,
            "descriptive_name": item.get("descriptive_name") or name,
            "purpose_statement": item.get("purpose_statement") or "",
            "record_keys": item["record_keys"],
            "fields": item.get("fields") or {},
        }
        if item.get("file_required") is True:
            schema["file_required"] = True
        declared.append(schema)
    if [item["name"] for item in declared] != list(QUALIFIED):
        raise AppError("the manifest schemas are not DriveAction, FileVersion and FolderLink")
    return declared


def require_name(value, label):
    if not isinstance(value, str) or not value or len(value) > 128:
        raise AppError(f"name the {label}")
    if any(ord(ch) < 32 for ch in value):
        raise AppError(f"the {label} has a control character")
    return value


_STAMP = "%Y%m%dT%H%M%S%fZ"
_STAMP_LEN = 22


def _stamp_text(value):
    if not isinstance(value, str) or len(value) < _STAMP_LEN:
        return ""
    stamp = value[:_STAMP_LEN]
    try:
        datetime.strptime(stamp, _STAMP)
    except ValueError:
        return ""
    return stamp


def _next_stamp(stamp):
    moment = datetime.strptime(stamp, _STAMP).replace(tzinfo=timezone.utc)
    try:
        return (moment + timedelta(microseconds=1)).strftime(_STAMP)
    except OverflowError:
        return ""


def _successor(after):
    """A printable id that sorts after `after` and stays within 128 characters.

    The tail is random so two devices that observed the same id do not mint
    the same successor.
    """
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    chars = list(after)
    for index in range(len(chars) - 1, -1, -1):
        position = alphabet.find(chars[index])
        if position >= 0 and position + 1 < len(alphabet):
            chars[index] = alphabet[position + 1]
            for tail in range(index + 1, len(chars)):
                chars[tail] = alphabet[secrets.randbelow(len(alphabet))]
            return "".join(chars)
    extra = "-" + secrets.token_hex(4)
    if len(after) + len(extra) <= 128:
        return after + extra
    if len(after) < 128:
        return after + alphabet[secrets.randbelow(len(alphabet))]
    raise AppError("action id is too long")


def action_id(after=""):
    """A time-ordered action id: UTC timestamp, then a random suffix.

    `after` is the latest action id this device has already seen. A clock that
    is behind still produces an id that sorts after that action. The id stays
    within 128 characters across later writes.
    """
    stamp = datetime.now(timezone.utc).strftime(_STAMP)
    candidate = stamp + "-" + secrets.token_hex(4)
    if not isinstance(after, str) or not after or candidate > after:
        return candidate
    observed = _stamp_text(after)
    logical = observed if observed > stamp else stamp
    bumped = _next_stamp(logical) if logical else ""
    if bumped:
        candidate = bumped + "-" + secrets.token_hex(4)
        if candidate > after and len(candidate) <= 128:
            return candidate
    candidate = _successor(after)
    if len(candidate) > 128:
        raise AppError("action id is too long")
    return candidate


def latest_action_id(client, database, drive):
    latest = ""
    for row in client.read_range(database, DRIVE_SCHEMA, drive):
        key = row.get("key") if isinstance(row, dict) and isinstance(row.get("key"), dict) else {}
        action_key = key.get("range")
        if isinstance(action_key, str) and action_key > latest:
            latest = action_key
    return latest


def declare_drive_schemas(client, database):
    placed = []
    for schema in manifest_schemas():
        reply = client.declare_schema(database, schema)
        schema_name = reply.get("schema_name") if isinstance(reply, dict) else None
        if schema_name != schema["name"]:
            raise AppError(f"LastDB did not place {schema['name']}")
        placed.append(schema_name)
    return placed


def create_drive_database(client, name):
    name = require_name(name, "drive database with --name")
    created = client.database_create(name)
    row = created.get("database") if isinstance(created, dict) else None
    if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
        raise AppError("LastDB created a database with no id")
    return {
        "database": row["id"],
        "name": row.get("name") or name,
    }


def create_drive(client, name):
    created = create_drive_database(client, name)
    database = created["database"]
    placed = declare_drive_schemas(client, database)
    return {
        "database": database,
        "name": created["name"],
        "drive": database,
        "schemas": placed,
    }


def prepare_action(client, database, *, drive, action, item_id, item_kind, parent_id, name,
                   new_parent_id="", action_key=None, expected_version=None):
    """Build one DriveAction mutation. Does not write it."""
    database = client.database_id(require_name(database, "database with --db"))
    drive = require_name(drive, "drive with --drive")
    if action not in ACTIONS:
        raise AppError("unknown DriveAction kind")
    item_id = require_name(item_id, "item with --item")
    if item_kind not in ("folder", "file"):
        raise AppError("item kind is folder or file")
    if not isinstance(parent_id, str) or len(parent_id) > 128:
        raise AppError("parent id is a string")
    name = name if isinstance(name, str) else ""
    new_parent_id = new_parent_id if isinstance(new_parent_id, str) else ""
    from links import refuse_linked_parent
    if action in ("create_folder", "add_file"):
        refuse_linked_parent(client, database, parent_id)
    elif action == "move":
        refuse_linked_parent(client, database, new_parent_id)
    key = action_key or action_id(latest_action_id(client, database, drive))
    key = require_name(key, "action id with --id")
    record = {
        "action": action,
        "item_id": item_id,
        "item_kind": item_kind,
        "parent_id": parent_id,
        "actor_id": client.node_public_key(),
        "name": name,
        "new_parent_id": new_parent_id,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if isinstance(expected_version, str) and expected_version:
        record["expected_version"] = require_name(expected_version, "expected version")
    mutation = {
        "schema": DRIVE_SCHEMA,
        "op": "create",
        "key": {"hash": drive, "range": key},
        "record": record,
    }
    return database, drive, key, record, mutation


def write_action(client, database, *, drive, action, item_id, item_kind, parent_id, name,
                 new_parent_id="", action_key=None, expected_version=None):
    from roles import require_attach, require_propose, require_write
    database = client.database_id(require_name(database, "database with --db"))
    if action in ("add_file", "replace_contents"):
        require_attach(client, database)
    elif action == "delete_forever":
        require_write(client, database, "delete forever")
    elif action in ("create_folder", "rename", "move", "trash", "restore"):
        label = {
            "create_folder": "create a folder",
            "rename": "rename",
            "move": "move",
            "trash": "trash",
            "restore": "restore",
        }[action]
        require_propose(client, database, label)
    database, drive, key, record, mutation = prepare_action(
        client, database, drive=drive, action=action, item_id=item_id, item_kind=item_kind,
        parent_id=parent_id, name=name, new_parent_id=new_parent_id, action_key=action_key,
        expected_version=expected_version)
    revision = client.write(database, [mutation])[0]
    return {
        "database": database,
        "drive": drive,
        "action_id": key,
        "revision": revision,
        "record": record,
    }


def show_action(client, database, *, drive, action_key):
    database = client.database_id(require_name(database, "database with --db"))
    drive = require_name(drive, "drive with --drive")
    action_key = require_name(action_key, "action id with --id")
    results = client.read([{
        "kind": "key",
        "database": database,
        "schema": DRIVE_SCHEMA,
        "key": {"hash": drive, "range": action_key},
    }])
    result = results[0]
    if not isinstance(result, dict):
        raise AppError("LastDB returned an invalid read result")
    if result.get("kind") == "error":
        error = result.get("error") if isinstance(result.get("error"), dict) else {}
        raise AppError(error.get("message") or error.get("code") or "read failed")
    rows = result.get("records")
    if not isinstance(rows, list) or not rows:
        raise AppError("no DriveAction at that key")
    row = rows[0]
    fields = row.get("record") if isinstance(row, dict) else None
    revision = row.get("revision") if isinstance(row, dict) else None
    if not isinstance(fields, dict) or not isinstance(revision, str) or not revision:
        raise AppError("LastDB returned an invalid DriveAction")
    return {
        "database": database,
        "drive": drive,
        "action_id": action_key,
        "revision": revision,
        "record": fields,
    }
