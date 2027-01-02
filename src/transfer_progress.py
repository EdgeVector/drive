"""Attached-file transfer progress when LastDB advertises transfersProgress.

LastDB returns from write once the record is local; the upload continues in
the background. A read may also finish while a background transfer for the
same content is already underway. Progress lines go to stderr. A node that
does not list transfersProgress prints nothing extra. A missing transfer row
counts as done.
"""

from __future__ import annotations

import sys
import threading
import time

from lastdb_app_python import connect


_POLL_S = 0.05
_START_S = 10
_MIB = 1024 * 1024
_STEP = _MIB
_UNAVAILABLE = "transfer progress needs a newer LastDB"


def feature_advertised(client):
    """True when GET /app/v6/features lists transfersProgress."""
    return _advertised(_inner(client))


def list_transfers(client):
    """Active transfers as plain lines, or a note that progress is unavailable."""
    inner = _inner(client)
    if not _advertised(inner):
        return {
            "kind": "text",
            "text": _UNAVAILABLE + "\n",
            "transfers": [],
            "message": _UNAVAILABLE,
        }
    rows = _all_rows(inner)
    names = _names_by_sha(client)
    lines = [_format_row(row, names.get(row.get("sha") or "")) for row in rows]
    if not lines:
        return {
            "kind": "text",
            "text": "no active transfers\n",
            "transfers": [],
            "message": "no active transfers",
        }
    return {
        "kind": "text",
        "text": "\n".join(lines) + "\n",
        "transfers": [_public_row(row, names.get(row.get("sha") or "")) for row in rows],
        "message": None,
    }


def wait_transfer(client, sha, name, direction, *, timeout=180):
    """Print progress for one SHA until the row finishes or the timeout elapses."""
    inner = _inner(client)
    if not _hex64(sha) or not _advertised(inner):
        return
    stop = threading.Event()
    deadline = threading.Timer(timeout, stop.set)
    deadline.daemon = True
    deadline.start()
    try:
        _follow(inner, sha, name, direction, stop, until_done=True)
    finally:
        stop.set()
        deadline.cancel()


def watch_transfer(client, sha, name, direction):
    """Watch one content SHA while the caller runs a write or read."""
    return _TransferWatch(_inner(client), sha, name, direction)


class _TransferWatch:
    def __init__(self, client, sha, name, direction):
        self.client = client
        self.sha = sha if isinstance(sha, str) else ""
        self.name = name if isinstance(name, str) and name else "file"
        self.direction = direction
        self._stop = threading.Event()
        self._thread = None

    def __enter__(self):
        if not _hex64(self.sha) or not _advertised(self.client):
            return self
        self._thread = threading.Thread(target=self._poll, name="lastdrive-progress", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join()
        return False

    def _poll(self):
        _follow(self.client, self.sha, self.name, self.direction, self._stop, until_done=False)


def _follow(client, sha, name, direction, stop, *, until_done):
    try:
        poller = connect(
            socket_path=_socket_path(client),
            app_id=getattr(client, "app_id", None),
            timeout=5)
        poller.check_version()
    except Exception:
        return
    last_printed = None
    seen = False
    started = time.monotonic()
    while not stop.is_set():
        row = _row_for(poller, sha)
        if row is None:
            if until_done and seen:
                return
            # A finished upload can leave no row. Do not wait out the
            # transfer timeout when the first polls never saw one.
            if until_done and not seen and time.monotonic() - started >= _START_S:
                return
            stop.wait(_POLL_S)
            continue
        seen = True
        last_printed = _print_progress(row, name, direction, last_printed)
        if row.get("state") in ("complete", "failed"):
            if until_done:
                return
        stop.wait(_POLL_S)


def _print_progress(row, name, direction, last_printed):
    chunks_done = row.get("chunks_done")
    chunks_total = row.get("chunks_total")
    if (isinstance(chunks_done, int) and isinstance(chunks_total, int)
            and chunks_total > 0 and chunks_done > 0):
        shown = chunks_done if chunks_done < chunks_total else chunks_total
        key = ("chunks", shown, chunks_total)
        if last_printed != key:
            _print_chunks(direction, name, shown, chunks_total)
            return key
        return last_printed
    done = row.get("bytes_done")
    total = row.get("bytes_total")
    if isinstance(done, int) and isinstance(total, int) and total > 0 and done > 0:
        shown = done if done < total else total - 1
        if (last_printed is None or not isinstance(last_printed, tuple)
                or last_printed[0] != "bytes"
                or shown - last_printed[1] >= _STEP
                or shown < last_printed[1]):
            _print_bytes(direction, name, shown, total)
            return ("bytes", shown, total)
    return last_printed


def _inner(client):
    wrapped = getattr(client, "_client", None)
    return wrapped if wrapped is not None else client


def _socket_path(client):
    path = getattr(client, "socket_path", None)
    if isinstance(path, str) and path:
        return path
    socket = getattr(client, "socket", None)
    if socket is not None:
        return str(socket)
    return None


def _advertised(client):
    cached = getattr(client, "_transfers_progress", None)
    if isinstance(cached, bool):
        return cached
    advertised = False
    try:
        features = client.call("appFeatures")
        operations = features.get("operations") if isinstance(features, dict) else None
        advertised = isinstance(operations, list) and "transfersProgress" in operations
    except Exception:
        advertised = False
    try:
        client._transfers_progress = advertised
    except Exception:
        pass
    return advertised


def _all_rows(client):
    try:
        reply = client.call("transfersProgress", {})
    except Exception:
        return []
    rows = reply.get("transfers") if isinstance(reply, dict) else None
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _row_for(poller, sha):
    try:
        reply = poller.call("transfersProgress", {"sha": sha})
    except Exception:
        return None
    rows = reply.get("transfers") if isinstance(reply, dict) else None
    if not isinstance(rows, list):
        return None
    for row in rows:
        if isinstance(row, dict) and row.get("sha") == sha:
            return row
    return None


def _names_by_sha(client):
    """Map content SHA-256 to a display name from known FileVersion rows."""
    names = {}
    try:
        listed = client.databases_list().get("databases")
    except Exception:
        return names
    if not isinstance(listed, list):
        return names
    try:
        from files import _published_for_file
        from tree import load_tree
    except Exception:
        return names
    for row in listed:
        if not isinstance(row, dict):
            continue
        database = row.get("id")
        if not isinstance(database, str) or not database:
            continue
        try:
            _db, drive, items, _activity, actions = load_tree(client, database)
        except Exception:
            continue
        if not isinstance(items, dict):
            continue
        for item_id, node in items.items():
            if not isinstance(node, dict) or node.get("kind") != "file":
                continue
            try:
                published = _published_for_file(
                    client, database, drive, item_id, node=node, actions=actions)
            except Exception:
                continue
            name = node.get("name")
            if not isinstance(name, str) or not name:
                continue
            for version in published or []:
                sha = version.get("sha256")
                if isinstance(sha, str) and sha:
                    names.setdefault(sha, name)
    return names


def _public_row(row, name):
    out = {
        "sha": row.get("sha"),
        "direction": row.get("direction"),
        "bytes_done": row.get("bytes_done"),
        "bytes_total": row.get("bytes_total"),
        "state": row.get("state"),
        "name": name or None,
    }
    if "chunks_done" in row:
        out["chunks_done"] = row.get("chunks_done")
    if "chunks_total" in row:
        out["chunks_total"] = row.get("chunks_total")
    return out


def _format_row(row, name):
    label = name if isinstance(name, str) and name else (row.get("sha") or "file")[:12]
    direction = row.get("direction")
    chunks_done = row.get("chunks_done")
    chunks_total = row.get("chunks_total")
    if (isinstance(chunks_done, int) and isinstance(chunks_total, int)
            and chunks_total > 0):
        verb = "uploading" if direction == "up" else "downloading"
        return f"{verb} {label} {chunks_done} of {chunks_total} pieces"
    done = row.get("bytes_done")
    total = row.get("bytes_total")
    if isinstance(done, int) and isinstance(total, int) and total > 0:
        return _bytes_line(direction, label, done, total)
    verb = "uploading" if direction == "up" else "downloading"
    return f"{verb} {label}"


def _print_bytes(direction, name, done, total):
    print(_bytes_line(direction, name, done, total), file=sys.stderr, flush=True)


def _print_chunks(direction, name, done, total):
    verb = "uploading" if direction == "up" else "downloading"
    print(f"{verb} {name} {done} of {total} pieces", file=sys.stderr, flush=True)


def _bytes_line(direction, name, done, total):
    verb = "uploading" if direction == "up" else "downloading"
    total_text = _amount(total)
    done_text = _amount(done)
    if done < total and done_text == total_text:
        done_text = f"{done} bytes"
    return f"{verb} {name} {done_text} of {total_text}"


def _amount(nbytes):
    if nbytes < _MIB:
        return f"{nbytes} bytes"
    mib = nbytes / _MIB
    if abs(mib - round(mib)) < 0.05:
        return f"{int(round(mib))} MiB"
    return f"{mib:.1f} MiB"


def _hex64(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )
