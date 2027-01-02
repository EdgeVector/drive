"""LastDrive's adapter over the generated LastDB app API 6 client."""

from pathlib import Path
import json
import os
import time

from errors import AppError
from lastdb_app_python import (
    ApiError,
    ContractError,
    TransportError,
    connect,
)

_PENDING_DIR = "pending-proposals"
_PENDING_WAIT_S = 120


class LastDBError(AppError):
    """A refusal returned by the generated LastDB app client."""

    def __init__(self, error, request=None):
        self.method = error.method
        self.path = error.path
        self.status = error.status
        self.body = error.envelope
        self.retry_after = error.retry_after
        details = self.body.get("error", {}) if isinstance(self.body, dict) else {}
        self.code = details.get("code") if isinstance(details, dict) else None
        self.detail = details.get("message") if isinstance(details, dict) else None
        self.index = details.get("index") if isinstance(details, dict) else None
        self.reason = details.get("reason") if isinstance(details, dict) else None
        self.error_detail = details.get("detail") if isinstance(details, dict) else None
        self.database = _request_database(request)
        super().__init__(f"{self.method} {self.path} returned HTTP {self.status} ({self.detail or self.code})")


class Client:
    """Use only the launcher-provided app socket and generated operation ids."""

    def __init__(self):
        socket_path = os.environ.get("LASTDB_SOCKET_PATH")
        if not socket_path:
            raise AppError(
                "LASTDB_SOCKET_PATH is not set. Launch with "
                "`lastdb app run lastdrive lastdrive ...` "
                "or `lastdb dev exec --as-app lastdrive owner -- lastdrive ...`"
            )
        self.socket = Path(socket_path)
        self.app_id = os.environ.get("LASTDB_APP") or "lastdrive"
        self.data = Path(os.environ["LASTDB_APP_DATA"]) if os.environ.get("LASTDB_APP_DATA") else None
        self._client = connect(socket_path=str(self.socket), app_id=self.app_id, timeout=120)
        self._version = None

    def call(self, operation_id, request=None):
        if self._version is None:
            self.version()
        try:
            return self._client.call(operation_id, request)
        except ApiError as error:
            raise LastDBError(error, request) from error
        except (ContractError, TransportError) as error:
            raise AppError(f"LastDB {operation_id} failed ({error})") from error

    def version(self):
        """Read the app version and require the client's exact API version."""
        try:
            if self._version is None:
                self._version = self._client.check_version()
            return self._version
        except ApiError as error:
            raise LastDBError(error) from error
        except (ContractError, TransportError) as error:
            raise AppError(f"LastDB app version check failed ({error})") from error

    def databases_list(self):
        return self.call("databases", {"action": "list"})

    def database_row(self, database):
        for row in self.databases_list().get("databases") or []:
            if isinstance(row, dict) and row.get("id") == database:
                return row
        return None

    def may_attach_files(self, database):
        row = self.database_row(database)
        if row is None:
            return False
        may = row.get("may") if isinstance(row.get("may"), dict) else {}
        return may.get("attach_files") is True

    def schema_names(self, database):
        reply = self.call("databases", {
            "action": "schemas",
            "database": database,
            "include_definition_ids": True,
        })
        rows = reply.get("schemas") if isinstance(reply, dict) else None
        if not isinstance(rows, list):
            raise AppError("LastDB did not list schemas")
        names = []
        for row in rows:
            name = row.get("name") if isinstance(row, dict) else None
            if not isinstance(name, str) or not name:
                raise AppError("LastDB listed a schema with no name")
            names.append(name)
        names.sort()
        return names

    def database_create(self, name, database=None):
        request = {"action": "create", "name": name}
        if database:
            request["database"] = database
        return self.call("databases", request)

    def declare_schema(self, database, schema):
        return self.call("databases", {
            "action": "declare_schema",
            "database": database,
            "schema": schema,
        })

    def database_id(self, selector):
        rows = self.databases_list()["databases"]
        named = None
        for row in rows:
            ident = row["id"]
            if ident == selector:
                return ident
            if row.get("name") == selector:
                named = ident
        if named:
            return named
        raise AppError(f"no database named {selector}")

    def read(self, reads):
        results = self.call("read", {"reads": reads})["results"]
        if len(results) != len(reads):
            raise AppError("LastDB returned an incomplete read batch")
        return results

    def read_key(self, database, schema, hash_key, range_key=None, *, file=False):
        """One record by hash, or by hash and range. file=True places only that attached file."""
        key = {"hash": hash_key}
        if range_key is not None:
            key["range"] = range_key
        item = {
            "kind": "key",
            "database": database,
            "schema": schema,
            "key": key,
        }
        if file:
            item["file"] = True
        result = self.read([item])[0]
        if not isinstance(result, dict):
            raise AppError("LastDB returned an invalid key result")
        if result.get("kind") == "error":
            error = result.get("error") if isinstance(result.get("error"), dict) else {}
            raise AppError(error.get("message") or error.get("code") or "key read failed")
        rows = result.get("records")
        if result.get("kind") != "records" or not isinstance(rows, list):
            raise AppError("LastDB returned an invalid key page")
        if not rows:
            return None
        return rows[0]

    def read_hash(self, database, schema, hash_key, *, file=False):
        """One Hash-primary record."""
        return self.read_key(database, schema, hash_key, file=file)

    def read_range(self, database, schema, hash_key, *, limit=100, file=False):
        """Every record under one hash, in range order, following next_cursor."""
        found = []
        cursor = None
        while True:
            item = {
                "kind": "range",
                "database": database,
                "schema": schema,
                "range": {"kind": "all", "hash": hash_key},
                "limit": limit,
            }
            if file:
                item["file"] = True
            if cursor is not None:
                item["cursor"] = cursor
            result = self.read([item])[0]
            if not isinstance(result, dict):
                raise AppError("LastDB returned an invalid range result")
            if result.get("kind") == "error":
                error = result.get("error") if isinstance(result.get("error"), dict) else {}
                raise AppError(error.get("message") or error.get("code") or "range read failed")
            rows = result.get("records")
            if result.get("kind") != "records" or not isinstance(rows, list):
                raise AppError("LastDB returned an invalid range page")
            found.extend(rows)
            cursor = result.get("next_cursor")
            if cursor is None:
                return found
            if not isinstance(cursor, str) or not cursor:
                raise AppError("LastDB returned an invalid range cursor")

    def write_status(self, database, mutation_id):
        reply = self.call("databases", {
            "action": "write_status",
            "database": database,
            "mutation_id": mutation_id,
        })
        if not isinstance(reply, dict):
            raise AppError("LastDB did not return a write status")
        return reply

    def _pending_path(self, database):
        if self.data is None:
            raise AppError("LASTDB_APP_DATA is not set")
        folder = self.data / _PENDING_DIR
        folder.mkdir(parents=True, exist_ok=True)
        return folder / (database + ".json")

    def _read_pending(self, database):
        path = self._pending_path(database)
        if not path.is_file():
            return []
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return []
        if not isinstance(body, list):
            return []
        out = []
        for item in body:
            if not isinstance(item, dict):
                continue
            mutation_id = item.get("mutation_id")
            if isinstance(mutation_id, str) and mutation_id:
                out.append({"mutation_id": mutation_id})
        return out

    def _write_pending(self, database, rows):
        path = self._pending_path(database)
        path.write_text(json.dumps(rows, sort_keys=True) + "\n", encoding="utf-8")

    def track_pending(self, database, mutation_id):
        rows = self._read_pending(database)
        if any(row.get("mutation_id") == mutation_id for row in rows):
            return
        rows.append({"mutation_id": mutation_id})
        self._write_pending(database, rows)

    def clear_pending(self, database, mutation_id):
        rows = [
            row for row in self._read_pending(database)
            if row.get("mutation_id") != mutation_id
        ]
        self._write_pending(database, rows)

    def pending_proposal_count(self, database):
        """How many of this node's submit proposals still wait on the owner."""
        row = self.database_row(database)
        publish = row.get("publish") if isinstance(row, dict) else None
        if isinstance(publish, dict) and isinstance(publish.get("pending"), int):
            if publish["pending"] > 0:
                return publish["pending"]
        count = 0
        for item in self._read_pending(database):
            mutation_id = item.get("mutation_id")
            try:
                status = self.write_status(database, mutation_id).get("status")
            except AppError:
                continue
            if status == "pending":
                count += 1
            elif status in ("published", "not_accepted", "unknown"):
                self.clear_pending(database, mutation_id)
        return count

    def _await_published(self, database, mutation_id):
        deadline = time.monotonic() + _PENDING_WAIT_S
        last = None
        while time.monotonic() < deadline:
            reply = self.write_status(database, mutation_id)
            last = reply.get("status")
            if last == "published":
                self.clear_pending(database, mutation_id)
                return
            if last == "not_accepted":
                self.clear_pending(database, mutation_id)
                raise AppError("the owner did not accept that change")
            if last == "unknown":
                raise AppError("LastDB lost track of that pending write")
            # write_status returns at once and wakes this node's sync. Poll
            # again with no sleep: each probe waits on the node.
        raise AppError(
            f"the owner did not publish that change ({last or 'pending'})")

    def write(self, database, mutations):
        reply = self.call("write", {"database": database, "mutations": mutations})
        status = reply.get("status")
        if status == "applied":
            revisions = reply.get("revisions")
            if not isinstance(revisions, list) or len(revisions) != len(mutations):
                raise AppError(
                    "LastDB returned a write reply with no revision for each mutation")
            return revisions
        if status == "pending":
            mutation_id = reply.get("mutation_id")
            if not isinstance(mutation_id, str) or not mutation_id:
                raise AppError("LastDB queued a write with no mutation id")
            self.track_pending(database, mutation_id)
            self._await_published(database, mutation_id)
            return [""] * len(mutations)
        raise AppError("LastDB queued this write; LastDrive requires an applied write")

    def node_public_key(self):
        return self.version()["signer"]


def _request_database(request):
    """The one database a refused request named, when it named exactly one."""
    if not isinstance(request, dict):
        return None
    database = request.get("database")
    if isinstance(database, str) and database.strip():
        return database.strip()
    reads = request.get("reads")
    if not isinstance(reads, list):
        return None
    found = []
    for item in reads:
        ident = item.get("database") if isinstance(item, dict) else None
        if isinstance(ident, str) and ident.strip() and ident.strip() not in found:
            found.append(ident.strip())
    if len(found) == 1:
        return found[0]
    return None
