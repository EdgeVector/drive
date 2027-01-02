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
from pathlib import Path

from errors import AppError


APP_ID = "lastdrive"
HEX32 = frozenset("0123456789abcdef")
PEOPLE_LINK_MIN = (5, 7, 1)
PEOPLE_LINK_NEED = "needs People 5.7.1 or newer"
PUBLIC_READ = "any"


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


def _people_failure(result, fallback):
    detail = ""
    for line in (result.stderr or "").splitlines():
        if line.startswith("people: "):
            detail = line[len("people: "):].strip()
            break
    if not detail:
        detail = (result.stderr or result.stdout or fallback).strip().splitlines()
        detail = detail[-1] if detail else fallback
    raise AppError(detail)


def _parse_people_version(text):
    if not isinstance(text, str):
        return None
    parts = text.strip().split(".")
    if len(parts) < 3:
        return None
    try:
        return tuple(int(part) for part in parts[:3])
    except ValueError:
        return None


def _installed_people_version():
    """Read People lastdb-app.json from the installed command or app home."""
    candidates = []
    try:
        command = Path(_people_command()).resolve()
    except (AppError, OSError):
        command = None
    if command is not None:
        for parent in (command.parent, *command.parents):
            candidates.append(parent / "lastdb-app.json")
    home = os.environ.get("LASTDB_HOME")
    if isinstance(home, str) and home:
        root = Path(home)
        candidates.extend((
            root / "apps" / "people" / "lastdb-app.json",
            root / "app" / "people" / "lastdb-app.json",
        ))
    seen = set()
    for candidate in candidates:
        path = os.fspath(candidate)
        if path in seen:
            continue
        seen.add(path)
        try:
            body = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(body, dict) or body.get("app_id") != "people":
            continue
        parsed = _parse_people_version(body.get("version"))
        if parsed is not None:
            return parsed
    return None


def _people_grant_help():
    """People `grant set --help` text. Older People omit public-read `any`."""
    people = _people_command()
    home = _home()
    try:
        result = subprocess.run(
            [people, "--data-dir", home, "grant", "set", "--help"],
            capture_output=True, text=True, timeout=30, env=_child_env())
    except subprocess.TimeoutExpired as error:
        raise AppError(PEOPLE_LINK_NEED) from error
    return (result.stdout or "") + "\n" + (result.stderr or "")


def require_people_for_links():
    """Deliver links need People 5.7.1 grant set/remove for `any`."""
    version = _installed_people_version()
    help_text = _people_grant_help()
    has_public_read = "`any` for public read" in help_text or "any` for public read" in help_text
    if version is not None and version < PEOPLE_LINK_MIN:
        raise AppError(PEOPLE_LINK_NEED)
    if not has_public_read:
        raise AppError(PEOPLE_LINK_NEED)
    if version is not None and version >= PEOPLE_LINK_MIN:
        return version
    if has_public_read:
        return PEOPLE_LINK_MIN
    raise AppError(PEOPLE_LINK_NEED)


def _link_grant_length():
    """Grant length for Deliver links. None keeps People's default.

    A later default length (for example 7d) belongs here. There is no CLI flag.
    """
    return None


def _proof_grant_length():
    """Optional short People grant length for the remove proof only.

    Production grants keep People's default. The remove shard sets
    LASTDRIVE_PROOF_GRANT_LENGTH, and also writes the same length into
    LASTDB_HOME so the sandboxed LastDrive process can read it.
    """
    value = os.environ.get("LASTDRIVE_PROOF_GRANT_LENGTH")
    if isinstance(value, str) and value.strip():
        return value.strip()
    home = os.environ.get("LASTDB_HOME")
    if isinstance(home, str) and home:
        path = os.path.join(home, "lastdrive-proof-grant-length")
        try:
            text = open(path, encoding="utf-8").read().strip()
        except OSError:
            text = ""
        if text:
            return text
    return None


def _run_people(argv, *, timeout=180, stdin=None, root_flags=None):
    people = _people_command()
    home = _home()
    extra = [flag for flag in (root_flags or ()) if isinstance(flag, str) and flag]
    full = [people, "--data-dir", home, "--json", *extra, *argv]
    try:
        result = subprocess.run(
            full, capture_output=True, text=True, timeout=timeout,
            env=_child_env(), input=stdin)
    except subprocess.TimeoutExpired as error:
        raise AppError("People did not finish in time") from error
    if result.returncode != 0:
        _people_failure(result, "People failed")
    text = (result.stdout or "").strip()
    if not text:
        return None
    try:
        body = json.loads(text)
    except ValueError as error:
        raise AppError("People did not print JSON") from error
    return body


def _checked_share_name(name, *, label="shared folder"):
    if not isinstance(name, str) or not name.strip():
        raise AppError(f"name the {label} with --name")
    name = name.strip()
    if len(name) > 100:
        raise AppError(f"the {label} name must be at most 100 characters")
    if any(ord(ch) < 32 for ch in name):
        raise AppError(f"the {label} name has a control character")
    if name == "lastdrive" or name == "personal":
        raise AppError(f"choose a {label} name other than the personal drive")
    return name


def create_app_database(name):
    """Ask People to create a whole-database share and place LastDrive schemas."""
    name = _checked_share_name(name)

    # Same argv shape as people-client createAppDatabase(name, appId).
    body = _run_people(["db", "create", f"--app={APP_ID}", "--", name], timeout=180)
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


def create_org_database(name):
    """Ask People to create an empty Org database (writers get write grants later)."""
    name = _checked_share_name(name, label="team drive")
    body = _run_people(["db", "create", "--org", "--", name], timeout=180)
    if not isinstance(body, dict):
        raise AppError("People did not return an organization database object")
    database_id = body.get("databaseId") or body.get("id") or body.get("database")
    if not isinstance(database_id, str) or len(database_id) != 64:
        raise AppError("People did not return an organization database id")
    if any(ch not in HEX32 for ch in database_id):
        raise AppError("People returned an invalid organization database id")
    return {
        "database": database_id,
        "name": body.get("name") if isinstance(body.get("name"), str) else name,
    }


def attach_app(database, app=APP_ID, *, org=None, command=None):
    """Prepare an installed app on an owned or joined Org database and save its binding."""
    if not isinstance(database, str) or not database.strip():
        raise AppError("name the organization database")
    database = database.strip()
    if len(database) == 64 and all(ch in HEX32 for ch in database):
        database = _database_id(database)
    if not isinstance(app, str) or not app.strip():
        raise AppError("name the app to attach")
    app = app.strip()
    argv = ["db", "attach-app", database, app]
    if isinstance(org, str) and org.strip():
        argv.extend(["--org", org.strip()])
    if isinstance(command, str) and command.strip():
        argv.extend(["--command", command.strip()])
    body = _run_people(argv, timeout=180)
    if not isinstance(body, dict):
        raise AppError("People did not return an app binding")
    database_id = body.get("databaseId")
    if not isinstance(database_id, str) or len(database_id) != 64:
        raise AppError("People did not return a bound database id")
    if any(ch not in HEX32 for ch in database_id):
        raise AppError("People returned an invalid bound database id")
    return {
        "org": body.get("org") if isinstance(body.get("org"), str) else org,
        "app_id": body.get("appId") if isinstance(body.get("appId"), str) else app,
        "database": database_id,
        "command": body.get("command") if isinstance(body.get("command"), str) else app,
    }


def list_databases():
    """List owned and received People databases."""
    body = _run_people(["db", "list"], timeout=60)
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        rows = body.get("databases") or body.get("items")
        if isinstance(rows, list):
            return rows
    raise AppError("People did not list databases")


_ROLES = frozenset({"read", "submit", "write"})


def _database_id(value, label="database id"):
    if not isinstance(value, str) or len(value) != 64:
        raise AppError(f"{label} is not a database id")
    if any(ch not in HEX32 for ch in value):
        raise AppError(f"{label} is not a database id")
    return value


def _grant_confirmed(body, database):
    if not isinstance(body, dict) or body.get("applied") is not True:
        return False
    if body.get("pending"):
        return False
    rows = body.get("databases") or []
    if not isinstance(rows, list) or not rows:
        return True
    matched = [row for row in rows if isinstance(row, dict)
               and row.get("databaseId") == database]
    if not matched:
        return True
    return all(row.get("status") == "confirmed" for row in matched)


def grant_role(database, person, role):
    """Preview then apply one person's chain grant on a shared database."""
    database = _database_id(database)
    if not isinstance(person, str) or not person.strip():
        raise AppError("name the person with --person")
    person = person.strip()
    if role not in _ROLES:
        raise AppError("role must be read, submit, or write")
    # Root --grant-length only when the remove proof asks for a short period.
    length = _proof_grant_length()
    root_flags = ("--grant-length", length) if length else ()
    applied = None
    for _attempt in range(4):
        if applied is None:
            preview = _run_people(
                ["grant", "set", database, person, "--role", role],
                timeout=120, root_flags=root_flags)
            if not isinstance(preview, dict):
                raise AppError("People did not preview the grant")
            token = preview.get("token")
            if not isinstance(token, str) or not token:
                raise AppError("People did not return a grant preview token")
            try:
                applied = _run_people(
                    ["grant", "set", database, person, "--role", role,
                     "--apply", "--token", token],
                    timeout=180, root_flags=root_flags)
            except AppError as error:
                if "sharing changed since the preview" in str(error):
                    applied = None
                    continue
                raise
        else:
            applied = _run_people(
                ["db", "retry", database], timeout=180, root_flags=root_flags)
        if _grant_confirmed(applied, database):
            return applied
    raise AppError("People did not confirm the grant")


def grant_public_read(database):
    """Preview then apply People public read: grant set DB any --role read."""
    database = _database_id(database)
    require_people_for_links()
    length = _link_grant_length()
    root_flags = ("--grant-length", length) if length else ()
    applied = None
    for _attempt in range(4):
        if applied is None:
            preview = _run_people(
                ["grant", "set", database, PUBLIC_READ, "--role", "read"],
                timeout=120, root_flags=root_flags)
            if not isinstance(preview, dict):
                raise AppError("People did not preview public read")
            token = preview.get("token")
            if not isinstance(token, str) or not token:
                raise AppError("People did not return a public-read preview token")
            try:
                applied = _run_people(
                    ["grant", "set", database, PUBLIC_READ, "--role", "read",
                     "--apply", "--token", token],
                    timeout=180, root_flags=root_flags)
            except AppError as error:
                if "sharing changed since the preview" in str(error):
                    applied = None
                    continue
                raise
        else:
            applied = _run_people(
                ["db", "retry", database], timeout=180, root_flags=root_flags)
        if _grant_confirmed(applied, database):
            return applied
    raise AppError("People did not confirm public read")


def grant_remove(database, person):
    """Preview then apply People grant remove: renewal stops at the current end."""
    database = _database_id(database)
    if not isinstance(person, str) or not person.strip():
        raise AppError("name the person with --person")
    person = person.strip()
    applied = None
    for _attempt in range(4):
        if applied is None:
            preview = _run_people(
                ["grant", "remove", database, person], timeout=120)
            if not isinstance(preview, dict):
                raise AppError("People did not preview the grant remove")
            token = preview.get("token")
            if not isinstance(token, str) or not token:
                raise AppError("People did not return a grant remove preview token")
            try:
                applied = _run_people(
                    ["grant", "remove", database, person,
                     "--apply", "--token", token],
                    timeout=180)
            except AppError as error:
                if "sharing changed since the preview" in str(error):
                    applied = None
                    continue
                raise
        else:
            applied = _run_people(["db", "retry", database], timeout=180)
        if _grant_confirmed(applied, database):
            return applied
    raise AppError("People did not confirm the grant remove")


def mint_open_consent(database, out_path):
    """Mint a Deliver consent file after public read (`invite --open`)."""
    database = _database_id(database)
    require_people_for_links()
    if not isinstance(out_path, str) or not out_path:
        raise AppError("write the consent file with --out")
    body = _run_people(
        ["invite", database, "--open", "--out", out_path], timeout=120)
    if not isinstance(body, dict):
        raise AppError("People did not mint a Deliver consent code")
    consent = body.get("consent")
    if not isinstance(consent, str) or not consent.startswith("people-consent-v1."):
        try:
            text = open(out_path, encoding="utf-8").read().strip()
        except OSError as error:
            raise AppError("People did not write the Deliver consent file") from error
        if not text.startswith("people-consent-v1."):
            raise AppError("People did not mint a Deliver consent code")
        consent = text
        body = dict(body)
        body["consent"] = consent
    return body


def mint_consent(database, person, out_path):
    """Mint a hand-off consent file after a chain grant."""
    database = _database_id(database)
    if not isinstance(person, str) or not person.strip():
        raise AppError("name the person with --person")
    person = person.strip()
    if not isinstance(out_path, str) or not out_path:
        raise AppError("write the consent file with --out")
    body = _run_people(
        ["invite", database, person, "--out", out_path], timeout=120)
    if not isinstance(body, dict):
        raise AppError("People did not mint a consent code")
    consent = body.get("consent")
    if not isinstance(consent, str) or not consent.startswith("people-consent-v1."):
        # Invite with --out may only write the file.
        try:
            text = open(out_path, encoding="utf-8").read().strip()
        except OSError as error:
            raise AppError("People did not write the consent file") from error
        if not text.startswith("people-consent-v1."):
            raise AppError("People did not mint a consent code")
        consent = text
        body = dict(body)
        body["consent"] = consent
    return body


def accept_consent(consent_path, publisher_key, *, name=None):
    """Accept a People consent code from a verified publisher key."""
    if not isinstance(consent_path, str) or not consent_path:
        raise AppError("pass the consent file to share accept")
    if not isinstance(publisher_key, str) or len(publisher_key) != 64:
        raise AppError("pass the owner's node key with --from")
    if any(ch not in HEX32 for ch in publisher_key):
        raise AppError("pass the owner's node key with --from")
    argv = ["db", "accept", consent_path, "--publisher", publisher_key]
    if isinstance(name, str) and name.strip():
        argv.extend(["--name", name.strip()])
    body = _run_people(argv, timeout=180)
    if not isinstance(body, dict):
        raise AppError("People did not accept the consent code")
    database_id = body.get("id") or body.get("databaseId") or body.get("database")
    if isinstance(database_id, str) and len(database_id) == 64:
        body = dict(body)
        body["database"] = database_id
    return body


def list_grants(database):
    """List active People grants on one database."""
    database = _database_id(database)
    body = _run_people(["grant", "list", database], timeout=60)
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        rows = body.get("grants") or body.get("members") or body.get("items")
        if isinstance(rows, list):
            return rows
    raise AppError("People did not list grants")


def show_database(database):
    """Show one People database, its roster, and any pending change."""
    database = _database_id(database)
    body = _run_people(["db", "show", database], timeout=60)
    if not isinstance(body, dict):
        raise AppError("People did not show the database")
    return body


def own_contact_key(out_path):
    """Write this node's contact file and return its node key."""
    if not isinstance(out_path, str) or not out_path:
        raise AppError("write the contact file with --out")
    body = _run_people(["contact", "--out", out_path], timeout=60)
    if not isinstance(body, dict):
        raise AppError("People did not make a contact")
    key = body.get("nodeKey")
    if not isinstance(key, str) or len(key) != 64:
        raise AppError("People did not return a node key")
    if any(ch not in HEX32 for ch in key):
        raise AppError("People returned an invalid node key")
    return key
