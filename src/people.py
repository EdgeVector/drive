"""Run the installed People command as LastDrive's declared dependency.

People creates shared databases. This module only launches the People
command with the same LastDB home the launcher gave LastDrive, matching
`@lastdb/people-client` createAppDatabase, and never uses the owner socket.

The LastDrive launcher already binds People and names that socket in
LASTDB_BOUND_APP_SOCKETS. Inside the app sandbox People cannot bind again,
so the child keeps that map and the sandbox flag, and drops only LastDrive's
own app socket and identity.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

from errors import AppError


APP_ID = "lastdrive"
HEX32 = frozenset("0123456789abcdef")


def _home():
    home = os.environ.get("LASTDB_HOME")
    if not isinstance(home, str) or not home:
        raise AppError("LASTDB_HOME is not set")
    return home


def _people_command():
    path = shutil.which("people")
    if not path:
        raise AppError("People is not installed. Install People, then try again")
    return path


def _child_env():
    """Keep the node home, PATH, and People's bound socket; drop LastDrive's."""
    env = os.environ.copy()
    for key in (
        "LASTDB_SOCKET_PATH",
        "LASTDB_APP",
        "LASTDB_APP_DATA",
        "LASTDB_LAUNCHER_SOCKET_PATH",
        "LASTDB_LAUNCHER_DIR",
    ):
        env.pop(key, None)
    env["LASTDB_HOME"] = _home()
    return env


def create_app_database(name):
    """Ask People to create a whole-database share and place LastDrive schemas."""
    if not isinstance(name, str) or not name.strip():
        raise AppError("name the shared folder with --name")
    name = name.strip()
    if len(name) > 100:
        raise AppError("the shared folder name must be at most 100 characters")
    if any(ord(ch) < 32 for ch in name):
        raise AppError("the shared folder name has a control character")
    if name == "lastdrive" or name == "personal":
        raise AppError("choose a shared folder name other than the personal drive")

    people = _people_command()
    home = _home()
    # Same argv shape as people-client createAppDatabase(name, appId).
    argv = [
        people, "--data-dir", home, "--json",
        "db", "create", f"--app={APP_ID}", "--", name,
    ]
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=180, env=_child_env())
    except subprocess.TimeoutExpired as error:
        raise AppError("People did not finish creating the shared database") from error
    if result.returncode != 0:
        detail = ""
        for line in (result.stderr or "").splitlines():
            if line.startswith("people: "):
                detail = line[len("people: "):].strip()
                break
        if not detail:
            detail = (result.stderr or result.stdout or "People failed").strip().splitlines()
            detail = detail[-1] if detail else "People failed"
        raise AppError(detail)

    try:
        body = json.loads(result.stdout)
    except ValueError as error:
        raise AppError("People did not print JSON for the shared database") from error
    if not isinstance(body, dict):
        raise AppError("People did not return a shared database object")

    database_id = body.get("databaseId")
    if not isinstance(database_id, str) or len(database_id) != 64:
        raise AppError("People did not return a shared database id")
    if any(ch not in HEX32 for ch in database_id):
        raise AppError("People returned an invalid shared database id")
    if body.get("appId") != APP_ID:
        raise AppError("People created a database for a different app")
    schemas = body.get("schemas")
    if not isinstance(schemas, list) or not schemas:
        raise AppError("People did not place LastDrive schemas in the shared database")
    return {
        "database": database_id,
        "name": body.get("name") if isinstance(body.get("name"), str) else name,
        "app_id": APP_ID,
        "app_version": body.get("appVersion"),
        "schemas": list(schemas),
    }
