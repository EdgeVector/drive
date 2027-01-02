#!/usr/bin/env python3
"""Prove LastDrive on disposable local nodes.

`--static` checks the manifest shape, dual-gate workflow pins, generated
client pin, and that the command grammar compiles. With no flag, the proof
runs `lastdb dev check`, installs the app from this checkout on a disposable
local node, shows that LastDrive is off and no drive database exists, turns
LastDrive on, writes one DriveAction, reads it back, restarts the node
without deleting it, opens the same personal drive again, rebuilds the
folder tree from actions, pairs a second local device of the same person,
replays the same actions including crossed moves, and checks that both
devices show the same tree. It also replays one fixed set of conflicting
actions in several arrival orders and requires the same tree every time,
round-trips synthetic files of several sizes and types, refuses a file one
byte over the 33554403-byte limit, shows that mutating the source after add
leaves the stored SHA-256 matched to the downloaded bytes, and shows that a
folder listing returns thumbnails without downloading the full files, and
lists three versions of one file so each opens with its own hash. The same
FileVersion set yields the same version list in any arrival order. Two
devices replacing the same file from the same base keep both edits: the
highest action id keeps the original name, and the other becomes a
deterministic conflict copy, the same in any arrival order. Trash, restore,
and delete forever hide and remove items; a restore whose parent is gone
shows the item at the drive root, and the same trash actions replay to the
same tree in any arrival order. On the second device, a folder listing shows
text, image, and PDF names before any attached file is downloaded; file open
then checks each hash, prints text, writes the image and PDF, and refuses a
binary with a message to use file get. The same live run is the M1 story on
two devices: setting on, folders, add and get, thumbnails, versions, conflict
copies, trash, restore, delete forever, and open, with both devices ending on
the same tree. Offline replay of the same actions in any arrival order still
reaches one tree. After that, `share create` asks People for one shared
database, writes the first root folder there, places a FolderLink at the
personal drive root, and shows that shared folder in My Drive on both devices.
A move or create into that FolderLink is refused, so the personal item stays
in My Drive. `share create --folder` then copies a live personal folder with
subfolders and published versions into a new shared database, keeps the private
copy and trash unchanged, writes the FolderLink only after every hash matches,
and shows that link on both devices. A renamed conflict copy moved into a
subfolder keeps that name and parent. The main share-existing path shows the
ShareMe FolderLink on both devices. A retry then clears the unfinished shared
database and copies the current live source again; that retry is checked on
the owner, and does not wait for the second device to re-list the shared
folder. `file move` then copies a file between the personal drive and a shared
folder both ways, checks every hash, trashes the original only after those
checks, and a retry after an interrupted move clears the unfinished
destination copy. A conflict copy moves the same way, including back after
its destination trash is purged. Returning a purged original leaves that
original's live conflict copy readable. MoveBox is created before the second
device is paired, so pairing copies that shared database and both devices can
list the moved file inside it. Then one RolesBox folder and file are shared
with three synthetic people on the local relay at read, submit, and write.
Each allowed action works; each refusal names the role needed. share members
shows a submit proposal waiting while the owner is stopped. The three person
homes install People while the rest of that shard runs, so the roles
section does not spend the gate budget on those installs. After each accept
the proof polls until that person's granted role is live. The roles section
does not re-list on a paired second device.
Product gates run twelve shards in parallel, each with its own local relay:
`--shard=m1` covers the offline proofs and M0/M1 on two devices;
`--shard=share` covers empty shared-folder create and sharing a live folder
(including retry); `--shard=move` covers file move both ways;
`--shard=roles` covers RolesBox grants; `--shard=team` covers an Org team
drive, the owner's FolderLink, a write grant plus accept, the member's
FolderLink, a writer file add, and an owner hash match; `--shard=remove`
covers share remove with a short proof-only grant length, still-readable
before the grant end, refused after it, and the FolderLink end-date error;
`--shard=link` covers an owner Deliver link, an accountless reader who
accepts, lists, and downloads, a refused write, the owner's replacement
visible to the reader, and `share link-end` reporting the end;
`--shard=m2` is the short cross-feature story: an owner, a writer, a
submitter, a reader, and a link reader on one local relay, a shared folder
plus a team drive, roles allowed and refused, one move across databases, a
read-only link, and share remove ending access;
`--shard=large` covers a 100 MiB file on two devices with
`LASTDB_FILE_CHUNKS=1` on the writer only: interrupt and retry of add and
get, listing and get on the second device, a hash match, and no retired
blob/put|get|list|drop traffic. When the node advertises transfersProgress,
the shard watches the writer's background upload until bytes_done reaches the
total and the second device's sync download until chunks_done rises;
otherwise it requires no progress lines and prints a skip note;
`--shard=pin` covers pin/unpin on two devices with
`LASTDB_FILE_CHUNKS=1` on the writer: a pinned folder works offline, an
unpinned never-opened small file fails offline, and a file added after pin
downloads when the second device lists it.
`--shard=usage` covers storage use with `LASTDB_FILE_CHUNKS=1` on the
writer: a small file and a chunked file, usage matching those sizes, the
same totals with snapshot staging off and on, a shared folder, a team
drive, and usage dropping after the files are removed.
`--shard=compat` covers the LastDB-without-chunking refusal, LastDrive
0.0.24 listing and downloading a chunked file on the same drive, and the
plain needs-upgrade line.
No flag runs the full story in one process for a local proof. `--manifest`
stops after the checkout install. Nothing in this file sleeps. A command
runs once. `lastdb dev up` returns when the node is ready. Sync and the
second node are polled until ready.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from drive import action_id as mint_action_id  # noqa: E402
from files import (  # noqa: E402
    CHUNKED_FILE_LIMIT,
    CHUNKING_OFF_MESSAGE,
    conflict_file_name,
    conflict_item_id,
    conflict_losers,
    conflict_marker,
    published_versions,
    versions_from_rows,
)
from tree import replay, shown_parent  # noqa: E402


class ProofError(Exception):
    pass


def show(text):
    if not text:
        return
    for line in text.splitlines()[-40:]:
        print(line, flush=True)


def run(argv, *, timeout, echo=True):
    shown = " ".join(shlex.quote(part) for part in argv)
    print("+ " + shown, flush=True)
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, cwd=ROOT)
    except subprocess.TimeoutExpired as error:
        raise ProofError(f"command exceeded {timeout}s: {argv[0]}") from error
    if result.returncode != 0:
        show(result.stdout)
        show(result.stderr)
        raise ProofError(f"command failed ({result.returncode}): {argv[0]}")
    if echo:
        show(result.stdout)
    return result


def require(condition, message):
    if not condition:
        raise ProofError(message)


def compile_sources():
    modules = sorted(str(path) for path in (ROOT / "src").glob("*.py"))
    modules.append(str(ROOT / "src" / "lastdrive"))
    modules.append(str(ROOT / "ci" / "proof.py"))
    modules.append(str(ROOT / "scripts" / "check-app-versioning.py"))
    run([sys.executable, "-B", "-m", "py_compile", *modules], timeout=30)

    manifest_text = (ROOT / "lastdb-app.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    require(manifest["app_id"] == "lastdrive", "app_id is not lastdrive")
    require(manifest.get("app_api_version") == 6, "app_api_version is not 6")
    require(re.fullmatch(r"\d+\.\d+\.\d+", manifest.get("version") or "") is not None, "version is not semver")
    require(manifest.get("audience") == "public", "audience is not public")
    require(manifest.get("metadata", {}).get("category") == "productivity",
            "store category is not productivity")
    require("alternates" not in manifest_text, "the manifest names alternates")
    require("field_data_classifications" not in manifest_text,
            "the manifest names field_data_classifications")
    require(manifest["dependencies"] == {"people": "^5.0.0"},
            "dependencies are not people ^5.0.0")
    require(manifest["access"]["extensions"] == ["databases", "changes"],
            "extensions are not databases and changes")
    from schemas import ACTIONS, HASH_RANGE, QUALIFIED, SCHEMAS

    require([item.get("name") for item in manifest.get("schemas") or []] == list(SCHEMAS),
            "schemas must list DriveAction, FileVersion and FolderLink")
    require(manifest["access"]["read"] == list(QUALIFIED),
            "access.read is not the three lastdrive schemas")
    require(manifest["access"]["write"] == list(QUALIFIED),
            "access.write is not the three lastdrive schemas")
    by_name = {item["name"]: item for item in manifest["schemas"]}
    for name in SCHEMAS:
        schema = by_name[name]
        keys = schema.get("record_keys")
        require(isinstance(keys, dict) and set(keys) == {"primary"},
                f"{name} record_keys must name only primary")
        primary = keys["primary"]
        if name in HASH_RANGE:
            require(primary == {"kind": "hash_range", "range_type": "string"},
                    f"{name} primary key is not hash_range string")
        else:
            require(primary == {"kind": "hash"}, f"{name} primary key is not hash")
    require(by_name["FileVersion"].get("file_required") is True,
            "FileVersion must set file_required so contents are the attached file")
    require("file_required" not in by_name["DriveAction"]
            and "file_required" not in by_name["FolderLink"],
            "only FileVersion carries an attached file")
    action_fields = by_name["DriveAction"]["fields"]
    for field in ("action", "item_id", "item_kind", "parent_id", "actor_id"):
        require(field in action_fields, f"DriveAction is missing {field}")
    for kind in ACTIONS:
        require(kind in action_fields["action"]["description"],
                f"DriveAction.action does not name {kind}")
    version_fields = by_name["FileVersion"]["fields"]
    for field, kind in (("file_size_bytes", "integer"),
                        ("file_media_type", "string"),
                        ("file_sha256", "string")):
        require(version_fields.get(field, {}).get("type") == kind,
                f"FileVersion.{field} is not {kind}")
    require("inline_file" in by_name["FileVersion"]["purpose_statement"],
            "FileVersion must say the thumbnail goes in inline_file")
    require(by_name["FolderLink"]["fields"].get("database_id", {}).get("type") == "string",
            "FolderLink must name the shared database id")
    require(by_name["FolderLink"]["fields"].get("kind", {}).get("type") == "string",
            "FolderLink must allow optional kind for team drives")
    require("team" in by_name["FolderLink"]["fields"]["kind"]["description"],
            "FolderLink.kind must name team")
    require(by_name["FolderLink"]["fields"].get("access_until", {}).get("type") == "string",
            "FolderLink must allow optional access_until after grant removal")
    require("YYYY-MM-DD" in by_name["FolderLink"]["fields"]["access_until"]["description"],
            "FolderLink.access_until must be a UTC date")
    require("downloaded" in by_name["FolderLink"]["fields"]["access_until"]["description"].lower(),
            "FolderLink.access_until must say downloaded files stay")
    require(manifest["run"]["entrypoint"] == "src/lastdrive", "entrypoint is not src/lastdrive")
    require(manifest["install"]["links"] == [{"source": "src/lastdrive", "command": "lastdrive"}],
            "install link is not lastdrive")

    pin = json.loads((ROOT / "lastdb-python-sdk.json").read_text(encoding="utf-8"))
    require(pin["app_api_version"] == 6, "SDK pin is not App API 6")
    require(pin["source"] == "https://github.com/EdgeVector/lastdb.git", "SDK source is wrong")
    require(re.fullmatch(r"[0-9a-f]{40}", pin["revision"] or "") is not None, "SDK revision is not a SHA")
    require(pin["generator"] == "scripts/ci/python_sdk_gen.py", "SDK generator path is wrong")
    require(pin["output"] == "src/lastdb_app_python.py", "SDK output path is wrong")
    require(pin.get("minimum_python") == "3.9", "minimum_python is not 3.9")

    generated = (ROOT / "src" / "lastdb_app_python.py").read_text(encoding="utf-8")
    require(generated.startswith("# GENERATED by scripts/ci/python_sdk_gen.py"),
            "lastdb_app_python.py is not the generated client")
    require("APP_API_VERSION = 6" in generated, "the generated client is not pinned to App API 6")

    layer = (ROOT / ".ci-layer.toml").read_text(encoding="utf-8")
    require('layer = "app"' in layer, ".ci-layer.toml layer is not app")
    require("lastdb" in layer and "homebrew-lastdb" in layer,
            ".ci-layer.toml must depend on lastdb and homebrew-lastdb")

    versioning = json.loads((ROOT / "app-versioning.json").read_text(encoding="utf-8"))
    require(versioning["policy_version"] == 1, "app-versioning policy_version is not 1")
    require(versioning["stability"] == "experimental", "stability is not experimental")
    require(versioning["compatibility_contract"] == "VERSIONING.md", "compatibility contract path wrong")
    require((ROOT / "VERSIONING.md").read_text(encoding="utf-8").strip(), "VERSIONING.md is empty")
    require("Apache License" in (ROOT / "LICENSE").read_text(encoding="utf-8"),
            "LICENSE is not Apache-2.0")

    gates = (ROOT / ".github" / "workflows" / "product-gates.yml").read_text(encoding="utf-8")
    required = (ROOT / ".github" / "workflows" / "ci-required.yml").read_text(encoding="utf-8")
    evidence = (ROOT / ".github" / "workflows" / "generated-evidence.yml").read_text(encoding="utf-8")
    publish = (ROOT / ".github" / "workflows" / "publish-app.yml").read_text(encoding="utf-8")
    pin_sha = "fc6a0f1858d73d9c90bfb2f38333714629510855"
    require(gates.count(f"app-lastdb-gates.yml@{pin_sha}") == 12,
            "product-gates must pin twelve EdgeVector/.github app-lastdb-gates shard jobs")
    require("pull_request_target" not in gates and "pull_request_target" not in required,
            "CI must not use pull_request_target")
    require("secrets." not in gates, "product-gates must not read repository secrets")
    require(re.search(r"(?m)^\s*(sleep|wait)\b", gates) is None, "product-gates waits")
    require("lastdrive-lastdb-gates-required" in gates, "the aggregate required job name is missing")
    require("lastdrive-m1-required" in gates
            and "lastdrive-share-required" in gates
            and "lastdrive-move-required" in gates
            and "lastdrive-roles-required" in gates
            and "lastdrive-team-required" in gates
            and "lastdrive-remove-required" in gates
            and "lastdrive-link-required" in gates
            and "lastdrive-m2-required" in gates
            and "lastdrive-large-required" in gates
            and "lastdrive-pin-required" in gates
            and "lastdrive-usage-required" in gates
            and "lastdrive-compat-required" in gates,
            "product-gates must name each shard's dual-channel required job")
    require("bash ci/gates_command.sh m1" in gates
            and "bash ci/gates_command.sh share" in gates
            and "bash ci/gates_command.sh move" in gates
            and "bash ci/gates_command.sh roles" in gates
            and "bash ci/gates_command.sh team" in gates
            and "bash ci/gates_command.sh remove" in gates
            and "bash ci/gates_command.sh link" in gates
            and "bash ci/gates_command.sh m2" in gates
            and "bash ci/gates_command.sh large" in gates
            and "bash ci/gates_command.sh pin" in gates
            and "bash ci/gates_command.sh usage" in gates
            and "bash ci/gates_command.sh compat" in gates,
            "product-gates must run all twelve proof shards")
    require("product-gates.yml" in required and "product-gates:" in required,
            "ci-required must call product-gates")
    require(re.search(r"(?m)^  pull_request:\s*$", required) is not None,
            "ci-required must run on pull_request")
    require("generated-evidence" in evidence, "generated-evidence workflow is missing its job")
    require("app-publish.yml@" in publish, "publish-app must call the shared app-publish workflow")
    require(re.search(r"(?m)^\s*workflow_run\s*:", publish) is None,
            "publish-app must not auto-publish via a workflow_run trigger")
    require(re.search(r"(?m)^\s*workflow_dispatch\s*:", publish) is not None,
            "publish-app must keep a manual workflow_dispatch trigger")
    require("Auto-publish stays off until the maintainer approves" in publish,
            "publish-app must say auto-publish stays off until the maintainer approves")
    require((ROOT / ".github" / "dependabot.yml").is_file(), "dependabot.yml is missing")
    require((ROOT / "ci" / "fetch_people.sh").is_file(), "ci/fetch_people.sh is missing")
    require((ROOT / "ci" / "fetch_people_link.sh").is_file(),
            "ci/fetch_people_link.sh is missing")
    prepare = (ROOT / "ci" / "gates_prepare.sh").read_text(encoding="utf-8")
    command = (ROOT / "ci" / "gates_command.sh").read_text(encoding="utf-8")
    require("fetch_people.sh" in prepare, "gates_prepare must fetch People")
    link_fetch = (ROOT / "ci" / "fetch_people_link.sh").read_text(encoding="utf-8")
    require("e39d679199dc12f822be1ad23ed9f0c2b43b53fa" in link_fetch
            and "5.7.1" in link_fetch,
            "the link shard must pin People 5.7.1 until the registry lists it")
    require(re.search(r"(?m)^\s+return 0\s*$", link_fetch) is not None
            and re.search(r"(?m)^\s+exit 0\s*$", link_fetch) is None,
            "the sourced link People fetch must return when the registry release is new enough")
    require("fetch_people_link.sh" in command,
            "gates_command must use People 5.7.1 on the link shard")
    require("scripts/registry-prepare.sh" in prepare,
            "gates_prepare must prebuild People once for every device install")
    require("PEOPLE_SOURCE" in command, "gates_command must require PEOPLE_SOURCE")
    require('test -x "$PEOPLE_SOURCE/dist/people"' in command,
            "gates_command must require the prebuilt People binary")
    require("people-cargo-shim" in command and "--bin people" in command
            and 'cp "$prebuilt"' in command,
            "gates_command must reuse the prebuilt People binary on later cargo builds")
    require("CARGO_TARGET_DIR" in command,
            "gates_command must keep the shared People cargo target")
    require("ci/proof.py --static" in command, "gates_command must run the static proof")
    require('python3 -B ci/proof.py --shard="$shard"' in command,
            "gates_command must run one drive proof shard")
    require('grep -Fxq "drive proof shard ${shard} passed"' in command,
            "gates_command must fail unless the shard printed its pass line")
    require("nightly link shard must use registry People 5.7.1" in command,
            "gates_command must keep the nightly link shard on registry People 5.7.1")
    require("m1|share|move|roles|team|remove|link|m2|large|pin|usage|compat" in command,
            "gates_command must accept the twelve proof shard names")
    require('"$shard" = m2' in command or "link|m2" in command or "m2|link" in command,
            "gates_command must use People 5.7.1 on the m2 shard")
    require("LASTDRIVE_PROOF_GRANT_LENGTH" in command,
            "gates_command must keep the proof-only short grant length")

    proof = Path(__file__).read_text(encoding="utf-8")
    require(("time" + ".sleep") not in proof and ("asyncio" + ".sleep") not in proof, "the proof waits")
    require(not (ROOT / "tests").exists(), "this milestone has no unit tests")
    require("LASTDB_FILE_CHUNKS" in proof
            and "blob/put" in proof and "prove_large_file" in proof,
            "the large shard must restart with LASTDB_FILE_CHUNKS and assert no blob/put traffic")
    require("SIGKILL" in proof and "interrupted upload" in proof and "interrupted download" in proof,
            "the large shard must interrupt and retry a 100 MiB upload and download")
    require("transfersProgress" in proof and "transfer progress skipped" in proof
            and "bytes_done" in proof and "chunks_done" in proof
            and "transfer progress needs a newer LastDB" in proof,
            "the large shard must check background transfer progress or print a skip note")
    require("transfers" in (ROOT / "src" / "cli.py").read_text(encoding="utf-8"),
            "the CLI must list a transfers command")
    require("--wait" in (ROOT / "src" / "cli.py").read_text(encoding="utf-8"),
            "file add must offer --wait for upload progress")
    require("prove_pin_offline" in proof
            and "pin offline proof passed" in proof
            and "_stop_session_relay" in proof,
            "the pin shard must stop the relay and prove offline pin behavior")
    require("prove_storage_usage" in proof
            and "usage proof passed" in proof
            and ".snapshot-files-" in proof
            and "usage" in (ROOT / "src" / "cli.py").read_text(encoding="utf-8"),
            "the usage shard must check storage use with snapshot staging off and on")
    for name in ("files.py", "move.py", "share.py"):
        source = (ROOT / "src" / name).read_text(encoding="utf-8")
        require(".read_bytes()" not in source,
                f"{name} must copy a placed file without loading it whole")

    client = (ROOT / "src" / "client.py").read_text(encoding="utf-8")
    require("lastdb_api 3.0.0" not in client, "the client still names lastdb_api 3.0.0")
    # app-ci-rules-ok: Reject obsolete routes in client source. This loop sends no requests.
    for old in ("/v1/version", "/v1/read", "/v1/write", "/v1/x/changes"):
        require(old not in client, f"the client still names {old}")
    require("check_version()" in client and "'appVersion'" in generated,
            "the client does not use the generated appVersion operation")

    grammar = run([sys.executable, "-B", str(ROOT / "src" / "lastdrive"), "--help"], timeout=15)
    for noun in ("check", "setting", "drive", "action", "folder", "activity", "file",
                 "version", "trash", "pin", "unpin", "pinned", "transfers", "share", "team", "usage"):
        require(noun in grammar.stdout, f"lastdrive --help does not list {noun}")
    for noun in ("setting", "drive", "action", "folder", "activity", "file",
                 "version", "trash", "share", "team"):
        help_text = run(
            [sys.executable, "-B", str(ROOT / "src" / "lastdrive"), noun, "--help"],
            timeout=15).stdout
        if noun == "file":
            require("open" in help_text, "lastdrive file --help does not list open")
            require("move" in help_text, "lastdrive file --help does not list move")
            add_help = run(
                [sys.executable, "-B", str(ROOT / "src" / "lastdrive"),
                 "file", "add", "--help"],
                timeout=15).stdout
            require("--wait" in add_help, "file add help must list --wait")
        if noun == "share":
            require("create" in help_text, "lastdrive share --help does not list create")
            require("grant" in help_text, "lastdrive share --help does not list grant")
            require("accept" in help_text, "lastdrive share --help does not list accept")
            require("remove" in help_text, "lastdrive share --help does not list remove")
            require("members" in help_text, "lastdrive share --help does not list members")
            require("link" in help_text, "lastdrive share --help does not list link")
            require("link-end" in help_text, "lastdrive share --help does not list link-end")
            link_help = run(
                [sys.executable, "-B", str(ROOT / "src" / "lastdrive"),
                 "share", "link", "--help"],
                timeout=15).stdout
            require("owner" in link_help.lower(),
                    "share link help must say only the owner can create a link")
            require("5.7.1" in link_help,
                    "share link help must name People 5.7.1")
            link_end_help = run(
                [sys.executable, "-B", str(ROOT / "src" / "lastdrive"),
                 "share", "link-end", "--help"],
                timeout=15).stdout
            require("renewal" in link_end_help.lower() and "ends" in link_end_help.lower(),
                    "share link-end help must say access ends and renewal stopped")
            require("owner" in link_end_help.lower(),
                    "share link-end help must say only the owner can end a link")
            require("Writers need write" in help_text or "writers need write" in help_text.lower(),
                    "share grant help must say writers need write to attach files")
            remove_help = run(
                [sys.executable, "-B", str(ROOT / "src" / "lastdrive"),
                 "share", "remove", "--help"],
                timeout=15).stdout
            require("downloaded" in remove_help.lower() or "already" in remove_help.lower(),
                    "share remove help must say downloaded files stay")
            require("owner" in remove_help.lower(),
                    "share remove help must say only the owner can remove")
        if noun == "team":
            require("create" in help_text, "lastdrive team --help does not list create")
            require("open" in help_text, "lastdrive team --help does not list open")
            require("list" in help_text, "lastdrive team --help does not list list")
            require("write" in help_text.lower() and "attach" in help_text.lower(),
                    "team help must say writers need write to attach files")

    people_src = (ROOT / "src" / "people.py").read_text(encoding="utf-8")
    share_src = (ROOT / "src" / "share.py").read_text(encoding="utf-8")
    roles_src = (ROOT / "src" / "roles.py").read_text(encoding="utf-8")
    team_src = (ROOT / "src" / "team.py").read_text(encoding="utf-8")
    links_src = (ROOT / "src" / "links.py").read_text(encoding="utf-8")
    require("grant_role" in people_src and "mint_consent" in people_src
            and "accept_consent" in people_src and "list_grants" in people_src
            and "grant_remove" in people_src
            and "grant_public_read" in people_src and "mint_open_consent" in people_src,
            "People helpers must wrap grant, invite, accept, grant list, grant remove, and public read")
    require("needs People 5.7.1 or newer" in people_src
            and "require_people_for_links" in people_src
            and "_link_grant_length" in people_src,
            "Deliver links must require People 5.7.1 and keep grant length in one place")
    require("LASTDRIVE_PROOF_GRANT_LENGTH" in people_src
            and "lastdrive-proof-grant-length" in people_src,
            "People grant_role must honor the proof-only short grant length")
    require("create_org_database" in people_src and "attach_app" in people_src,
            "People helpers must wrap org create and attach-app for team drives")
    require("grant_access" in share_src and "accept_share" in share_src
            and "remove_access" in share_src
            and "list_members" in share_src and "proposals_waiting" in share_src
            and "create_link" in share_src and "end_link" in share_src,
            "share grant/accept/remove/link/members must list members and waiting proposals")
    require("public_read" in share_src and "links are for shared folders only" in share_src,
            "share members must show public read, and links must stay on shared folders")
    require("access_until" in share_src and "pending_end" in share_src
            and "renewal_stopped" in share_src,
            "share members must show access_until and pending end after remove")
    require("access ends at" in share_src and "renewal has stopped" in share_src,
            "share remove must print access ends at and renewal stopped")
    access_src = (ROOT / "src" / "access.py").read_text(encoding="utf-8")
    require("access to " in access_src and "ended on" in access_src,
            "access.py must raise access to FOLDER ended on DATE")
    require("raise_if_missing_shared_ended" in access_src,
            "direct --db access after the shared database leaves the list must use the ended-access error")
    require("Never today's date" in access_src,
            "the grant end date must come from the notice or FolderLink, not the observation date")
    require("clear_access_until_notice" in share_src
            and "clear_personal_access_until" in access_src,
            "regranting access must clear a previous removal date")
    require("downloaded" in access_src.lower() or "downloaded" in share_src.lower(),
            "removal docs must say downloaded files stay")
    require("_ensure_accept_folder_link" in share_src and "link_folder_name" in share_src,
            "share accept must place a member FolderLink with the NAME (shared) rule")
    require("_schemas_ready" in share_src and "schema_names" in share_src,
            "share accept must wait for LastDrive schemas, not DriveAction records")
    require("_visible_personal_folder_link" in share_src
            and "_visible_personal_folder_link" in team_src,
            "team open and share accept must require a visible FolderLink")
    require("create_team_drive" in team_src and "open_team_drive" in team_src
            and "list_team_drives" in team_src,
            "team create/open/list must be implemented")
    require("TEAM_KIND" in links_src and "write_drive_kind" in links_src
            and "read_drive_kind" in links_src,
            "FolderLink must support optional kind=team")
    require("a write role is needed to attach files" in roles_src,
            "role refusals must say a write role is needed to attach files")
    require("write_status" in client and "pending_proposal_count" in client
            and "_await_published" in client,
            "client.write must poll write_status for submit proposals")
    require(("time" + ".sleep") not in client and ("asyncio" + ".sleep") not in client,
            "the client waits with sleep")
    tree_src = (ROOT / "src" / "tree.py").read_text(encoding="utf-8")
    files_src = (ROOT / "src" / "files.py").read_text(encoding="utf-8")
    drive_src = (ROOT / "src" / "drive.py").read_text(encoding="utf-8")
    require("owner.sock" not in people_src and "owner.sock" not in share_src
            and "owner.sock" not in links_src and "owner.sock" not in team_src,
            "shared-folder code must not name the owner socket path")
    require("/api/v2/" not in people_src and "/api/v2/" not in share_src
            and "/api/v2/" not in links_src and "/api/v2/" not in team_src,
            "shared-folder code must stay on the app public boundary")
    require("database_create" not in share_src and "database_create" not in team_src,
            "share create must not create the database itself")
    require("create_app_database" in share_src and "create_folder" in share_src,
            "share create must ask People, then write the first folder")
    require("write_folder_link" in share_src and "FolderLink" in links_src,
            "share create must write a FolderLink in the personal drive")
    require("share_existing_folder" in share_src and "shared_link_name" in share_src,
            "share create --folder must copy an existing personal folder")
    require("_write_progress" in share_src and "_clear_progress" in share_src,
            "share create --folder must resume from local progress")
    require("link_folder_id" in share_src and "_ensure_personal_link_folder" in share_src,
            "share create --folder must reuse the same link folder on retry")
    require("namespace=shared_database" in share_src and "namespace" in files_src,
            "share create --folder must snapshot copied versions apart from personal originals")
    require("_clear_unpublished_shared" in share_src and "_assert_live_trees_match" in share_src,
            "share create --folder must clear an unfinished shared database and match the live source")
    published_src = share_src.split("def _personal_folder_link", 1)[1].split(
        "def _clear_unpublished_shared", 1)[0]
    require("load_tree" in published_src and "link_folder_id" in published_src
            and "list_folder" not in published_src,
            "share create --folder must find a published FolderLink outside the personal root")
    require("_place_copied_file" in share_src and "def _place_copied_file" in share_src,
            "share create --folder must keep a conflict copy's current name and parent")
    require("_reconcile_shared_tree" not in share_src and "_restore_shared_chain" not in share_src
            and "_match_live_shared_items" not in share_src
            and "birth_on_source" not in share_src,
            "share create --folder must recopy a retry instead of reconciling a half-copied tree")
    clear_src = share_src.split("def _clear_unpublished_shared", 1)[1].split(
        "def _live_children", 1)[0]
    require("\"op\": \"delete\"" in clear_src and "DRIVE_SCHEMA" in clear_src
            and "FILE_SCHEMA_NAME" in clear_src and "file-versions" in clear_src,
            "share create --folder must clear shared actions, versions, and namespaced snapshots")
    require("_expected_shared_versions" in share_src and "_shared_file_storage_ids" in share_src,
            "share create --folder must scan shared actions for leftover FileVersions")
    require("kept_before" in share_src and "kept_after" in share_src,
            "share create --folder must ignore a resumed link folder in both listings")
    require("_contents_history" in share_src and "conflict_source_id" in share_src,
            "share create --folder must copy conflict history with the same action ids")
    require("_published_add_version" in share_src and "_resolved_contents_history" in share_src,
            "share create --folder must copy a legacy initial FileVersion")
    require("source_storage_id" in share_src and "_conflict_source_in_folder" in share_src,
            "share create --folder must copy a conflict file whose original left the folder")
    require("_private_conflict_replace" in share_src,
            "share create --folder must skip a conflict copy that is not live in the folder")
    require("media_type=meta.get" in share_src,
            "share create --folder must keep each copied version's stored media type")
    trash_src = (ROOT / "src" / "trash.py").read_text(encoding="utf-8")
    files_src = (ROOT / "src" / "files.py").read_text(encoding="utf-8")
    require("_snapshot_base" in trash_src and "_drop_unscoped_shared_snapshots" in trash_src,
            "purge must drop shared snapshots without removing personal originals")
    require("deleted_by_file" in trash_src and "folder.iterdir()" not in trash_src.split(
                "def _drop_unscoped_shared_snapshots", 1)[1].split("def _drop_gone_snapshots", 1)[0],
            "purge must drop unscoped snapshots only for versions deleted from the shared database")
    require("_database_namespace" in files_src,
            "a shared database write must keep its snapshot apart from personal originals")
    require("media_type=None" in files_src,
            "copied FileVersions must be able to keep a stored media type")
    require("bytes.partial" in files_src and "os.replace" in files_src,
            "shared snapshots must be written atomically before a retry reuses them")
    write_copied_src = share_src.split("def _write_copied_version", 1)[1].split(
        "def _ensure_file_versions", 1)[0]
    require(write_copied_src.index("prepared[\"sha256\"] != meta[\"sha256\"]")
            < write_copied_src.index("_commit_version"),
            "share create --folder must check a copied snapshot hash before publishing it")
    require("_delete_shared_version" in write_copied_src,
            "share create --folder must replace a shared version that no longer matches")
    require("_refuse_nested_links" in share_src,
            "share create --folder must refuse a source that contains a FolderLink")
    require("def share_existing_folder" in share_src, "share create --folder handler is missing")
    require("load_tree" in share_src.split("def share_existing_folder", 1)[1],
            "share create --folder must confirm the private folder from the full tree")
    share_existing_src = share_src.split("def share_existing_folder", 1)[1]
    require("_verify_copied_hashes" in share_existing_src
            and "write_folder_link" in share_existing_src
            and share_existing_src.index("_verify_copied_hashes")
            < share_existing_src.index("write_folder_link"),
            "share create --folder must write the FolderLink only after hashes match")
    require("_clear_unpublished_shared" in share_existing_src
            and share_existing_src.index("_clear_unpublished_shared")
            < share_existing_src.index("_copy_tree")
            and share_existing_src.index("_copy_tree")
            < share_existing_src.index("_verify_copied_hashes"),
            "share create --folder must clear a retry, then copy the live source, then verify hashes")
    require("_clear_progress" in share_existing_src
            and share_existing_src.index("write_folder_link")
            < share_existing_src.index("_clear_progress"),
            "share create --folder must clear progress only after the FolderLink")
    require("ShareMe (shared) appeared in My Drive on both devices" in proof,
            "share-existing must still prove the FolderLink on the second device")
    require(("both devices did not show the " + "RetryMe conflict copy") not in proof
            and ("both devices did not show the " + "CleanMe conflict copy") not in proof
            and ("the second device did not see the " + "RetryMe base version") not in proof
            and ("the second device did not see the " + "CleanMe base version") not in proof,
            "share-existing retry must not wait for a second-device re-list")
    require("folder_link" in tree_src and "linked_database" in tree_src,
            "folder list must follow a FolderLink into the shared database")
    require("raise_if_missing_shared_ended" in tree_src,
            "open_drive must check ended access before a missing database error")
    require("refuse_linked_parent" in links_src and "refuse_linked_parent" in tree_src
            and "refuse_linked_parent" in files_src
            and "refuse_linked_parent" in drive_src,
            "writes beneath a FolderLink must stay in the shared database")
    require('db", "create"' in people_src and "--app=" in people_src,
            "People invoke must run db create --app")
    require("LASTDB_SOCKET_PATH" in people_src and "pop" in people_src,
            "People invoke must drop LastDrive's app socket before launching People")
    child_env = people_src.split("def _child_env", 1)[1].split("\ndef ", 1)[0]
    require("LASTDB_BOUND_APP_SOCKETS" not in child_env,
            "People invoke must keep the launcher's dependency sockets")
    require("LASTDB_IN_APP_SANDBOX" not in child_env,
            "People invoke must keep the app sandbox flag")

    move_src = (ROOT / "src" / "move.py").read_text(encoding="utf-8")
    commands_src = (ROOT / "src" / "commands.py").read_text(encoding="utf-8")
    require("def move_file" in move_src and "move_file" in commands_src,
            "file move must copy across databases through move_file")
    require("_clear_unfinished_dest" in move_src and "_verify_copied_hashes" in move_src,
            "file move must clear an unfinished destination copy and verify hashes")
    require("trash_item" in move_src, "file move must trash the original after the copy")
    move_fn = move_src.split("def move_file", 1)[1]
    require(move_fn.index("_verify_copied_hashes") < move_fn.index("trash_item")
            and move_fn.index("_refuse_dest_name") < move_fn.index("trash_item")
            and move_fn.index("trash_item") < move_fn.rindex("_clear_progress"),
            "file move must verify hashes and the destination name before trashing the original")
    require("_write_progress" in move_src and "_clear_unfinished_dest" in move_fn
            and move_fn.index("_write_progress") < move_fn.index("_copy_file_versions"),
            "file move must record progress and clear an unfinished destination before copying")
    require("rename one of the files first" in move_src,
            "file move must refuse a destination name clash with a rename-first message")
    require("use action write --action move" in move_src,
            "file move must refuse a same-database move")
    require("/api/v2/" not in move_src and "owner.sock" not in move_src,
            "file move must stay on the app public boundary")
    require("media_type=meta.get" in move_src,
            "file move must keep each copied version's stored media type")

    allowed = {".py", ".json", ".yml", ".yaml", ".md", ".gitignore", ".sh", ".toml"}
    for path in ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
            continue
        if path.suffix not in allowed and path.name != "lastdrive":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        blocked = ("-----BE" + "GIN ", "gh" + "p_", "github_" + "pat_")
        require(not any(needle in text for needle in blocked), f"{path} holds key material or a token")
    print("static checks passed", flush=True)


def lastdb_bin():
    path = os.environ.get("LASTDB_BIN")
    if path:
        binary = Path(path) / "lastdb"
        require(binary.is_file(), f"LASTDB_BIN has no lastdb: {binary}")
        return str(binary)
    found = shutil_which("lastdb")
    require(found, "lastdb is not on PATH")
    return found


def shutil_which(name):
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(folder) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


def people_source():
    """The People release the workflow fetched from the App Registry."""
    value = os.environ.get("PEOPLE_SOURCE")
    require(bool(value), "PEOPLE_SOURCE is not set; fetch People with ci/fetch_people.sh")
    source = Path(value).resolve()
    manifest = source / "lastdb-app.json"
    require(manifest.is_file(), "the People release has no manifest")
    body = json.loads(manifest.read_text(encoding="utf-8"))
    require(body.get("app_id") == "people", "the People release is a different app")
    version = body.get("version") or ""
    require(isinstance(version, str) and version.startswith("5."),
            "People is not a 5.x release matching lastdrive's dependency")
    require((source / "src" / "people").is_file(), "the People release has no src/people")
    print(f"People release: {version}", flush=True)
    return source


def ensure_launcher(binary):
    """Restricted installs need the lastdb launcher at ~/.local/bin/lastdb."""
    destination = Path.home() / ".local" / "bin" / "lastdb"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        require(destination.is_file() and os.access(destination, os.X_OK),
                f"the lastdb launcher at {destination} is not an executable file")
        return destination
    destination.symlink_to(Path(binary).resolve())
    print(f"+ ln -s {Path(binary).resolve()} {destination}", flush=True)
    return destination


def app_json(lastdb_env, args):
    result = lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "run",
                         "lastdrive", "lastdrive", "--json", *args], timeout=60)
    try:
        body = json.loads(result.stdout)
    except ValueError as error:
        raise ProofError("lastdrive did not print JSON") from error
    require(isinstance(body, dict), "lastdrive did not print a JSON object")
    return body


def owner_json(lastdb_env, args):
    result = lastdb_env(["dev", "exec", "owner", "--", "lastdb", *args], timeout=60)
    try:
        body = json.loads(result.stdout)
    except ValueError as error:
        raise ProofError("lastdb did not print JSON") from error
    return body


def database_snapshot(rows):
    require(isinstance(rows, list), "database list is not an array")
    snapshot = []
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"],
                "database list has a row with no id")
        snapshot.append({"id": row["id"], "name": row.get("name")})
    snapshot.sort(key=lambda item: (item.get("name") or "", item["id"]))
    return snapshot


def schemas_by_id(rows):
    require(isinstance(rows, list), "setting show did not list databases")
    found = {}
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("id"), str),
                "setting show listed a database with no id")
        schemas = row.get("schemas")
        require(isinstance(schemas, list) and all(isinstance(name, str) for name in schemas),
                "setting show listed schemas that are not names")
        found[row["id"]] = list(schemas)
    return found


def require_ready_owner(up_result):
    session = json.loads(up_result.stdout)
    nodes = session.get("nodes") if isinstance(session, dict) else None
    require(isinstance(nodes, list) and nodes and nodes[0].get("ready") is True,
            "lastdb dev up did not report a ready owner node")
    return session


def daemon_bin(binary):
    daemon = Path(binary).resolve().with_name("lastdbd")
    require(daemon.is_file(), f"lastdbd is missing beside {binary}")
    return str(daemon)


def device_env(home, relay, *, pairing=False, mailbox="", file_chunks=False):
    env = os.environ.copy()
    home = Path(home)
    env["LASTDB_HOME"] = str(home)
    env["LASTDB_SOCKET_PATH"] = str(home / "owner.sock")
    env["LASTDB_APPS_ROOT"] = str(home.parent / "b-apps")
    env["LASTDB_DEV_ACTIVE"] = "1"
    env["LASTDB_RELAY_URL"] = relay
    env["LASTDB_DEV_LOCAL_RELAY"] = "1"
    if file_chunks:
        env["LASTDB_FILE_CHUNKS"] = "1"
    else:
        env.pop("LASTDB_FILE_CHUNKS", None)
    if pairing:
        env["LASTDB_PAIRING"] = "1"
        env["LASTDB_DEV_LOCAL_MAILBOX"] = mailbox
    else:
        env.pop("LASTDB_PAIRING", None)
        env.pop("LASTDB_DEV_LOCAL_MAILBOX", None)
    return env


def poll_until(deadline, probe, message):
    """Retry probe until it returns a value. No sleep: each probe waits on the node."""
    while True:
        value = probe()
        if value is not None:
            return value
        if time.monotonic() >= deadline:
            raise ProofError(message)


class _Mailbox(BaseHTTPRequestHandler):
    """Loopback mailbox used only to pair the second local device."""

    def do_POST(self):
        body = json.loads(self._read() or b"{}")
        address = body.get("address")
        if self.path != "/mailbox/v5/upload" or not isinstance(address, str) or not address:
            self._send(404, b"")
            return
        key = "m/" + address
        port = self.server.server_address[1]
        payload = json.dumps({
            "url": f"http://127.0.0.1:{port}/{key}",
            "expires_in_seconds": 300,
            "key": key,
        }).encode()
        self._send(200, payload)

    def do_PUT(self):
        key = self.path.lstrip("/")
        data = self._read()
        if key in self.server.objects:
            self._send(412, b"")
            return
        self.server.objects[key] = data
        self._send(200, b"")

    def do_GET(self):
        data = self.server.objects.get(self.path.lstrip("/"))
        if data is None:
            self._send(404, b"")
            return
        self._send(200, data)

    def do_DELETE(self):
        self.server.objects.pop(self.path.lstrip("/"), None)
        self._send(204, b"")

    def log_message(self, fmt, *args):
        return

    def _read(self):
        return self.rfile.read(int(self.headers.get("Content-Length", "0")))

    def _send(self, status, body):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if body:
            self.wfile.write(body)


def start_mailbox():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Mailbox)
    server.objects = {}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    return server, origin


def run_device(binary, home, relay, args, *, timeout, pairing=False, mailbox="", expect=0):
    argv = [binary, "--data-dir", str(home), *args]
    shown = " ".join(shlex.quote(part) for part in argv)
    print("+ " + shown, flush=True)
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout,
            env=device_env(home, relay, pairing=pairing, mailbox=mailbox))
    except subprocess.TimeoutExpired as error:
        raise ProofError(f"command exceeded {timeout}s: {args[0]}") from error
    if expect is not None and result.returncode != expect:
        show(result.stdout)
        show(result.stderr)
        raise ProofError(f"command failed ({result.returncode}): lastdb {' '.join(args)}")
    show(result.stdout)
    return result


def device_json(binary, home, relay, args, *, timeout, pairing=False, mailbox=""):
    result = run_device(binary, home, relay, args, timeout=timeout, pairing=pairing, mailbox=mailbox)
    try:
        body = json.loads(result.stdout)
    except ValueError as error:
        raise ProofError("device command did not print JSON") from error
    require(isinstance(body, dict), "device command did not print a JSON object")
    return body


def app_on(binary, home, relay, args, *, timeout=60):
    return device_json(
        binary, home, relay,
        ["app", "run", "lastdrive", "lastdrive", "--json", *args],
        timeout=timeout)


def wait_ready(binary, home, relay, timeout):
    deadline = time.monotonic() + timeout

    def probe():
        result = subprocess.run(
            [binary, "--data-dir", str(home), "status", "--json", "--timeout", "2"],
            capture_output=True, text=True, timeout=10,
            env=device_env(home, relay))
        if result.returncode == 0:
            return True
        return None

    poll_until(deadline, probe, "the second device did not become ready")


def start_node(daemon, binary, home, relay, log_path, *, file_chunks=False):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    log = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [daemon, "--data-dir", str(home)],
        stdout=log, stderr=log,
        env=device_env(home, relay, file_chunks=file_chunks))
    try:
        wait_ready(binary, home, relay, 30)
    except Exception:
        stop_node(proc)
        log.close()
        raise
    return proc, log


def claim_session_process(home, proc):
    """Write process.json so `lastdb dev exec` accepts a start_node owner.

    `lastdb dev` only talks to a node whose home holds a matching process.json
    (see lastdb scripts/dev/processes.py). start_node alone is enough for
    --data-dir calls; claiming makes `dev exec owner` work after `dev stop`.
    """
    home = Path(home)
    require(proc is not None and proc.poll() is None,
            "claim_session_process needs a running process")
    result = subprocess.run(
        ["/bin/ps", "-ww", "-p", str(proc.pid), "-o", "lstart=", "-o", "command="],
        capture_output=True, text=True, env={"LC_ALL": "C"})
    identity = (result.stdout or "").strip()
    require(result.returncode == 0 and identity,
            "could not record the restarted owner process identity")
    path = home / "process.json"
    temporary = path.with_suffix(".new")
    temporary.write_text(
        json.dumps({"pid": proc.pid, "identity": identity}), encoding="utf-8")
    temporary.replace(path)


def stop_node(proc):
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def pair_device(binary, owner_home, device_home, relay, mailbox):
    code = run_device(
        binary, device_home, relay, ["pair", "show-code"],
        timeout=30, pairing=True, mailbox=mailbox).stdout.strip()
    require(code.startswith("LASTDB:JOIN1/"), "the second device did not show a pairing code")
    run_device(
        binary, owner_home, relay, ["pair", "export", code, "--json"],
        timeout=60, pairing=True, mailbox=mailbox)
    preview = device_json(
        binary, device_home, relay, ["pair", "import", "--preview", code, "--json"],
        timeout=60, pairing=True, mailbox=mailbox)
    fingerprint = preview.get("fingerprint")
    require(isinstance(fingerprint, str) and fingerprint, "pairing preview returned no fingerprint")
    names = preview.get("database_names")
    require(isinstance(names, list) and "lastdrive" in names,
            "pairing did not copy the personal drive onto the second device")
    return fingerprint, code


def _action(action_id, **record):
    return {"action_id": action_id, "record": record}


def _tree_fingerprint(items, activity):
    tree = tuple(sorted(
        (node["id"], node["kind"], node["name"], node["parent_id"], node["trashed"],
         bool(node.get("detached")))
        for node in items.values()
    ))
    log = tuple(sorted(
        (row["action_id"], row["action"], row["item_id"], row["applied"], row["reason"])
        for row in activity
    ))
    return tree, log


FILE_LIMIT = 33_554_403  # matches files.FILE_LIMIT (LastDB non-chunked attach)


def wait_second(second, args, check, message, *, timeout=60):
    """Poll the second device until check(body) is true. No sleep."""

    def probe():
        try:
            body = second(args)
        except ProofError:
            return None
        if check(body):
            return body
        return None

    return poll_until(time.monotonic() + timeout, probe, message)


def prove_file_round_trip(lastdb_env, database, *, second=None):
    """Add synthetic files, download them, and refuse one byte over 33554403.

    With LASTDB_FILE_CHUNKS off (the disposable M1 owner), the refuse line is
    CHUNKING_OFF_MESSAGE. Exact 33554403 still round-trips.
    """
    import hashlib
    folder = Path(os.environ.get("TMPDIR") or "/tmp") / "lastdrive-files"
    folder.mkdir(parents=True, exist_ok=True)
    samples = [
        ("empty.txt", b"", "text/plain"),
        ("note.json", b'{"ok":true}\n', "application/json"),
        ("blob.bin", bytes(range(256)) * 256, "application/octet-stream"),
        ("page.html", b"<p>drive</p>\n", "text/html"),
        ("wide.bin", b"W" * (1024 * 1024), "application/octet-stream"),
    ]
    added = []
    total = 0
    for name, payload, _media in samples:
        source = folder / name
        source.write_bytes(payload)
        created = app_json(lastdb_env, [
            "file", "add", "--db", database, "--path", str(source), "--name", name,
        ])
        item = created.get("file") if isinstance(created.get("file"), dict) else {}
        digest = hashlib.sha256(payload).hexdigest()
        require(item.get("size") == len(payload) and item.get("sha256") == digest,
                f"file add did not record size and SHA-256 for {name}")
        out = folder / ("out-" + name)
        got = app_json(lastdb_env, [
            "file", "get", item["id"], "--db", database, "--out", str(out),
        ])
        require(out.read_bytes() == payload, f"download of {name} did not match the bytes added")
        require(got.get("size") == len(payload) and got.get("sha256") == digest,
                f"download of {name} did not check size and SHA-256")
        require(got.get("sha256") == item.get("sha256"),
                f"stored SHA-256 for {name} did not match the download")
        added.append(item.get("id"))
        total += len(payload)
    listed = app_json(lastdb_env, ["file", "list", "--db", database])
    names = [row.get("name") for row in listed.get("items") or [] if isinstance(row, dict)]
    require(set(names) >= {name for name, _payload, _media in samples},
            "file list did not show the files that were added")
    for row in listed.get("items") or []:
        if isinstance(row, dict) and row.get("name") in {name for name, _payload, _media in samples}:
            _require_thumbnail(row, f"file list thumbnail for {row.get('name')}")
    edge = folder / "limit.bin"
    with edge.open("wb") as handle:
        handle.truncate(FILE_LIMIT)
    edged = app_json(lastdb_env, [
        "file", "add", "--db", database, "--path", str(edge), "--name", "limit.bin",
    ])
    edge_item = edged.get("file") if isinstance(edged.get("file"), dict) else {}
    edge_out = folder / "out-limit.bin"
    edge_got = app_json(lastdb_env, [
        "file", "get", edge_item.get("id"), "--db", database, "--out", str(edge_out),
    ])
    require(edge_out.stat().st_size == FILE_LIMIT and edge_got.get("size") == FILE_LIMIT,
            "a file of exactly 33554403 bytes did not round-trip")
    require(edge_got.get("sha256") == edge_item.get("sha256"),
            "stored SHA-256 for the limit file did not match the download")
    added.append(edge_item.get("id"))
    total += FILE_LIMIT
    over = folder / "over-limit.bin"
    with over.open("wb") as handle:
        handle.truncate(FILE_LIMIT + 1)
    refused = lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "run",
                          "lastdrive", "lastdrive", "file", "add", "--db", database,
                          "--path", str(over)], timeout=60, expect=1)
    require(CHUNKING_OFF_MESSAGE in (refused.stderr or ""),
            "a file one byte over the limit was not refused with the large-file setting message")
    # Same-length rewrite of the source after add must not change the stored bytes.
    mutable = folder / "mutable.bin"
    first = b"A" * 4096
    rewritten = b"B" * 4096
    mutable.write_bytes(first)
    muted = app_json(lastdb_env, [
        "file", "add", "--db", database, "--path", str(mutable), "--name", "mutable.bin",
    ])
    muted_item = muted.get("file") if isinstance(muted.get("file"), dict) else {}
    first_digest = hashlib.sha256(first).hexdigest()
    require(muted_item.get("sha256") == first_digest,
            "file add did not store the SHA-256 of the snapshot")
    mutable.write_bytes(rewritten)
    muted_out = folder / "out-mutable.bin"
    muted_got = app_json(lastdb_env, [
        "file", "get", muted_item.get("id"), "--db", database, "--out", str(muted_out),
    ])
    require(muted_out.read_bytes() == first,
            "download changed after the source was rewritten")
    require(muted_got.get("sha256") == first_digest == muted_item.get("sha256"),
            "stored SHA-256 did not match the downloaded bytes after the source changed")
    require(muted_got.get("sha256") != hashlib.sha256(rewritten).hexdigest(),
            "download followed the rewritten source instead of the snapshot")
    muted_thumb = muted_item.get("thumbnail") if isinstance(muted_item.get("thumbnail"), dict) else {}
    listed_after = app_json(lastdb_env, ["file", "list", "--db", database])
    listed_mutable = next((row for row in listed_after.get("items") or []
                           if isinstance(row, dict) and row.get("id") == muted_item.get("id")), None)
    require(isinstance(listed_mutable, dict), "file list lost the rewritten source file")
    listed_thumb = _require_thumbnail(listed_mutable, "thumbnail after source rewrite")
    require(isinstance(muted_thumb.get("sha256"), str)
            and listed_mutable.get("thumbnail", {}).get("sha256") == muted_thumb.get("sha256"),
            "thumbnail changed after the source was rewritten")
    require(listed_thumb != rewritten, "thumbnail followed the rewritten source")
    added.append(muted_item.get("id"))
    total += len(first)
    print(f"file round trip checked {len(added)} files totaling {total} bytes", flush=True)
    print("stored SHA-256 matched downloaded bytes after source rewrite", flush=True)
    if second is None:
        return
    want = set(added)

    def second_lists_files():
        try:
            body = second(["file", "list", "--db", database])
        except ProofError:
            return None
        ids = set(_ids(body))
        if want <= ids:
            return body
        return None

    poll_until(time.monotonic() + 60, second_lists_files,
               "the second device did not list the round-trip files")
    for file_id in added:
        out = folder / ("out-b-" + file_id)
        got = second(["file", "get", file_id, "--db", database, "--out", str(out)])
        require(got.get("file_id") == file_id and isinstance(got.get("sha256"), str),
                "the second device did not download a round-trip file")
        size, digest = _file_digest(out)
        require(size == got.get("size") and digest == got.get("sha256"),
                "the second device download did not match its reported hash")
    print("second device listed and downloaded the round-trip files", flush=True)


LARGE_BYTES = 100 * 1024 * 1024
_RETIRED_BLOB_ROUTES = ("blob/put", "blob/get", "blob/list", "blob/drop")
_ROUTE_RE = re.compile(r"relay route=(\S+) status=(\d+)")


def _relay_process_log(owner_home):
    return Path(owner_home).resolve().parent / "relay" / "process.log"


def _route_counts(path):
    counts = {}
    if not path.is_file():
        return counts
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = _ROUTE_RE.search(line)
        if not match:
            continue
        key = f"{match.group(1)}:{match.group(2)}"
        counts[key] = counts.get(key, 0) + 1
    return counts


def _fill_synthetic(path, nbytes, seed=b"lastdrive-large"):
    """Write nbytes of synthetic content and return the SHA-256 hex digest."""
    import hashlib
    digest = hashlib.sha256()
    with path.open("wb") as out:
        for index, offset in enumerate(range(0, nbytes, 65536)):
            unit = hashlib.sha256(seed + index.to_bytes(8, "big")).digest()
            chunk = (unit * 2048)[: min(65536, nbytes - offset)]
            out.write(chunk)
            digest.update(chunk)
    return digest.hexdigest()


def _large_process_env(binary):
    """Env for a long-running large-file add/get that the proof may interrupt."""
    work = Path(os.environ.get("TMPDIR") or os.environ.get("RUNNER_TEMP") or "/tmp").resolve()
    state = Path(os.environ.get("XDG_STATE_HOME") or (work / "lastdb-state"))
    current = os.environ.copy()
    current["XDG_STATE_HOME"] = str(state)
    current["TMPDIR"] = str(work)
    launcher = Path.home() / ".local" / "bin"
    current["PATH"] = str(Path(binary).resolve().parent) + os.pathsep + str(launcher) + os.pathsep + current.get(
        "PATH", os.defpath)
    return current


def _app_socket(home, binary):
    """App socket path from `lastdb status --json` for one node home."""
    result = subprocess.run(
        [binary, "--data-dir", str(Path(home).resolve()), "status", "--json"],
        capture_output=True, text=True, timeout=30)
    require(result.returncode == 0, "lastdb status --json failed while finding the app socket")
    try:
        payload = json.loads(result.stdout)
    except ValueError as error:
        raise ProofError("lastdb status --json did not print an object") from error
    sock = payload.get("app_socket") if isinstance(payload, dict) else None
    require(isinstance(sock, str) and sock, "lastdb status --json did not name the app socket")
    path = Path(sock)
    require(path.exists(), "the node app socket from lastdb status is not present")
    return path


def _progress_client(home, binary):
    """App client for one node home."""
    from lastdb_app_python import connect
    sock = _app_socket(home, binary)
    client = connect(socket_path=str(sock), app_id="lastdrive", timeout=10)
    client.check_version()
    return client


def _progress_advertised(home, binary):
    client = _progress_client(home, binary)
    reply = client.call("appFeatures")
    operations = reply.get("operations") if isinstance(reply, dict) else None
    return isinstance(operations, list) and "transfersProgress" in operations


def _transfer_row(client, sha):
    reply = client.call("transfersProgress", {"sha": sha})
    rows = reply.get("transfers") if isinstance(reply, dict) else None
    if not isinstance(rows, list):
        return None
    for row in rows:
        if isinstance(row, dict) and row.get("sha") == sha:
            return row
    return None


def _bytes_rose(samples):
    lowest = None
    for value in samples:
        if lowest is None or value < lowest:
            lowest = value
        elif value > lowest:
            return True
    return False


def _has_progress_line(text):
    for line in (text or "").splitlines():
        if line.startswith("uploading ") or line.startswith("downloading "):
            return True
    return False


def _run_capture(argv, env, *, timeout):
    """Run one command, capture stdout/stderr, and fail on a nonzero exit."""
    print("+ " + " ".join(shlex.quote(part) for part in argv), flush=True)
    try:
        proc = subprocess.run(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            cwd=ROOT, env=env, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ProofError(f"command exceeded {timeout}s: {argv[0]}") from error
    if proc.returncode != 0:
        show(proc.stdout)
        show(proc.stderr)
        raise ProofError(f"command failed ({proc.returncode}): {argv[0]}")
    show(proc.stdout)
    return proc.stdout, proc.stderr


def _sample_transfer_field(home, binary, sha, field, samples, totals, stop):
    """Record one transfer field until stop is set."""
    client = _progress_client(home, binary)
    while not stop.is_set():
        try:
            row = _transfer_row(client, sha)
        except Exception:
            row = None
        if not isinstance(row, dict):
            continue
        value = row.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            if not samples or value != samples[-1]:
                samples.append(value)
        if totals is None:
            continue
        total_key = "bytes_total" if field == "bytes_done" else "chunks_total"
        total = row.get(total_key)
        if isinstance(total, int) and not isinstance(total, bool) and total > 0:
            if not totals or total != totals[-1]:
                totals.append(total)


def prove_large_file(lastdb_env, database, *, second, second_holder, owner_home,
                     binary, daemon, relay, work):
    """100 MiB add/get with interrupt-and-retry, on a chunking writer.

    Asserts the local relay saw no retired blob/put|get|list|drop traffic.
    """
    folder = Path(os.environ.get("TMPDIR") or "/tmp") / "lastdrive-large"
    folder.mkdir(parents=True, exist_ok=True)
    relay_log = _relay_process_log(owner_home)
    before = _route_counts(relay_log)
    source = folder / "large-100m.bin"
    digest = _fill_synthetic(source, LARGE_BYTES)
    require(source.stat().st_size == LARGE_BYTES, "the synthetic 100 MiB file was not written")
    add_argv = [
        binary, "dev", "exec", "owner", "--", "lastdb", "app", "run",
        "lastdrive", "lastdrive", "--json",
        "file", "add", "--db", database, "--path", str(source), "--name", "large-100m.bin",
    ]
    env = _large_process_env(binary)
    print("+ " + " ".join(shlex.quote(part) for part in add_argv), flush=True)
    owner_data = Path(owner_home).resolve().parent / "apps" / Path(owner_home).name / "lastdrive" / "data"
    uploader = subprocess.Popen(
        add_argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        cwd=ROOT, env=env)
    upload_killed = False
    deadline = time.monotonic() + 180
    while uploader.poll() is None and time.monotonic() < deadline:
        versions = owner_data / "file-versions"
        started = False
        if versions.is_dir():
            for path in versions.rglob("*"):
                if path.is_file() and path.name in ("bytes.partial", "bytes"):
                    started = True
                    break
        if started and uploader.poll() is None:
            # Observable: LastDrive has started the private snapshot copy.
            uploader.send_signal(signal.SIGKILL)
            upload_killed = True
            break
    try:
        uploader.wait(timeout=30)
    except subprocess.TimeoutExpired as error:
        uploader.kill()
        uploader.wait(timeout=10)
        raise ProofError("interrupted upload did not exit") from error
    require(upload_killed, "the interrupted upload finished before the snapshot copy started")
    listed = app_json(lastdb_env, ["file", "list", "--db", database])
    names = [
        row.get("name") for row in listed.get("items") or []
        if isinstance(row, dict)
    ]
    require("large-100m.bin" not in names,
            "interrupted upload still listed the 100 MiB file")
    print("interrupted upload left the 100 MiB file unlisted", flush=True)

    upload_home = Path(owner_home)
    upload_advertised = _progress_advertised(upload_home, binary)
    download_home = Path(work) / "b"
    download_advertised = _progress_advertised(download_home, binary)
    if upload_advertised != download_advertised:
        raise ProofError("only one device advertised transfersProgress")
    upload_samples = []
    upload_totals = []
    download_samples = []
    progress_stop = threading.Event()
    progress_threads = []
    if upload_advertised:
        # Start before the retry add returns. A later poll can miss the rise
        # if the background upload or the second-device sync has already moved.
        upload_thread = threading.Thread(
            target=_sample_transfer_field,
            args=(upload_home, binary, digest, "bytes_done", upload_samples,
                  upload_totals, progress_stop),
            daemon=True)
        download_thread = threading.Thread(
            target=_sample_transfer_field,
            args=(download_home, binary, digest, "chunks_done", download_samples,
                  None, progress_stop),
            daemon=True)
        upload_thread.start()
        download_thread.start()
        progress_threads.extend((upload_thread, download_thread))
    added_out, added_err = _run_capture(add_argv, env, timeout=180)
    try:
        created = json.loads(added_out)
    except ValueError as error:
        raise ProofError("file add of the 100 MiB file did not print JSON") from error
    item = created.get("file") if isinstance(created, dict) else None
    require(isinstance(item, dict), "file add of the 100 MiB file returned no file")
    require(item.get("size") == LARGE_BYTES and item.get("sha256") == digest,
            "file add did not record size and SHA-256 for the 100 MiB file")
    file_id = item.get("id")
    require(isinstance(file_id, str) and file_id, "file add returned no file id")
    print(f"writer attached 100 MiB file {file_id} after retry", flush=True)
    require(not _has_progress_line(added_err),
            "file add printed progress lines without --wait")
    try:
        transfers_out, transfers_err = _run_capture(
            [binary, "dev", "exec", "owner", "--", "lastdb", "app", "run",
             "lastdrive", "lastdrive", "transfers"],
            env, timeout=30)
        if upload_advertised:
            def upload_finished():
                if (_bytes_rose(upload_samples) and upload_totals
                        and max(upload_samples) >= max(upload_totals)):
                    return True
                return None
            poll_until(time.monotonic() + 180, upload_finished,
                       "upload bytes_done did not rise and reach bytes_total")
            print("background upload bytes_done rose and reached the total", flush=True)
        else:
            require("transfer progress needs a newer LastDB" in (transfers_out or "")
                    or "transfer progress needs a newer LastDB" in (transfers_err or ""),
                    "transfers did not say progress needs a newer LastDB")
            require(not _has_progress_line(transfers_out)
                    and not _has_progress_line(transfers_err),
                    "transfers printed progress lines without transfersProgress")

        def second_lists_large():
            try:
                body = second(["file", "list", "--db", database], timeout=60)
            except ProofError:
                return None
            if not isinstance(body, dict):
                return None
            for row in body.get("items") or []:
                if isinstance(row, dict) and row.get("id") == file_id:
                    return body
            return None

        poll_until(time.monotonic() + 120, second_lists_large,
                   "the second device did not list the 100 MiB file")
        if download_advertised:
            require(_bytes_rose(download_samples),
                    "sync download chunks_done did not rise on the second device")
            print("sync download chunks_done rose on the second device", flush=True)
    finally:
        progress_stop.set()
        for thread in progress_threads:
            thread.join(timeout=5)
    print("second device listed the 100 MiB file", flush=True)

    second_home = download_home
    out = folder / "out-large-100m.bin"
    if out.exists():
        out.unlink()
    placed = Path(work) / "b-apps" / "lastdrive" / "data" / "files" / digest
    if placed.exists():
        placed.unlink()
    get_argv = [
        binary, "--data-dir", str(second_home), "app", "run", "lastdrive", "lastdrive",
        "--json", "file", "get", file_id, "--db", database, "--out", str(out),
    ]
    print("+ " + " ".join(shlex.quote(part) for part in get_argv), flush=True)
    getter = subprocess.Popen(
        get_argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=device_env(second_home, relay))
    download_killed = False
    deadline = time.monotonic() + 180
    while getter.poll() is None and time.monotonic() < deadline:
        bproc = second_holder.get("proc")
        require(bproc is not None and bproc.poll() is None,
                "the second device was not running during download")
        files_dir = Path(work) / "b-apps" / "lastdrive" / "data" / "files"
        started = placed.exists()
        if not started and files_dir.is_dir():
            started = any(path.is_file() for path in files_dir.iterdir())
        if started and getter.poll() is None and not out.exists():
            # Observable: LastDB has started placing the attached file.
            bproc.send_signal(signal.SIGKILL)
            download_killed = True
            break
    try:
        getter.wait(timeout=30)
    except subprocess.TimeoutExpired as error:
        getter.kill()
        getter.wait(timeout=10)
        raise ProofError("interrupted download did not exit") from error
    if second_holder.get("proc") is not None:
        try:
            second_holder["proc"].wait(timeout=10)
        except subprocess.TimeoutExpired:
            second_holder["proc"].kill()
            second_holder["proc"].wait(timeout=10)
    require(download_killed, "the interrupted download finished before placement started")
    require(not out.exists(), "interrupted download left an output file")
    print("interrupted download left no output file", flush=True)

    if second_holder.get("log") is not None:
        second_holder["log"].close()
        second_holder["log"] = None
    second_holder["proc"], second_holder["log"] = start_node(
        daemon, binary, second_home, relay, Path(work) / "device-b.log")
    print("second device restarted after the interrupted download", flush=True)

    got_argv = [
        binary, "--data-dir", str(second_home), "app", "run", "lastdrive", "lastdrive",
        "--json", "file", "get", file_id, "--db", database, "--out", str(out),
    ]
    got_out, got_err = _run_capture(
        got_argv, device_env(second_home, relay), timeout=180)
    try:
        got = json.loads(got_out)
    except ValueError as error:
        raise ProofError("file get of the 100 MiB file did not print JSON") from error
    require(isinstance(got, dict), "file get of the 100 MiB file returned no object")
    size, got_digest = _file_digest(out)
    require(size == LARGE_BYTES and got_digest == digest == got.get("sha256"),
            "the second device download of the 100 MiB file did not match its hash")
    require(got.get("size") == LARGE_BYTES, "file get reported the wrong size")
    print("second device downloaded the 100 MiB file with a matching hash after retry",
          flush=True)
    require("100%" not in (got_err or "") and " done" not in (got_err or ""),
            "file get printed transfer completion before the call returned")
    if not download_advertised:
        require(not _has_progress_line(got_err),
                "file get printed progress lines without transfersProgress")
    if not upload_advertised and not download_advertised:
        print("transfer progress skipped: this LastDB does not advertise transfersProgress",
              flush=True)

    after = _route_counts(relay_log)
    for route in _RETIRED_BLOB_ROUTES:
        for key, count in after.items():
            if not key.startswith(route + ":"):
                continue
            prior = before.get(key, 0)
            require(count <= prior,
                    f"the large shard saw retired relay traffic on {key}")
    over = folder / "over-chunked.bin"
    with over.open("wb") as handle:
        handle.truncate(CHUNKED_FILE_LIMIT + 1)
    refused = lastdb_env([
        "dev", "exec", "owner", "--", "lastdb", "app", "run",
        "lastdrive", "lastdrive", "file", "add", "--db", database,
        "--path", str(over), "--name", "over-chunked.bin",
    ], timeout=60, expect=1)
    text = refused.stderr or ""
    require(str(CHUNKED_FILE_LIMIT) in text and "holds at most" in text,
            "a file over 256 MiB was not refused with LastDB's chunked limit")
    print("large file round trip passed with interrupt retries and no retired blob routes",
          flush=True)


PIN_LARGE_BYTES = 40 * 1024 * 1024


def _relay_listening(url):
    from urllib.parse import urlparse
    import socket
    parsed = urlparse(url)
    try:
        with socket.create_connection((parsed.hostname, parsed.port), timeout=1):
            return True
    except OSError:
        return False


def _stop_session_relay(relay_url, owner_home):
    """Stop only this session's loopback relay. Owner and second-device nodes stay up."""
    process = Path(owner_home).resolve().parent / "relay" / "process.json"
    require(process.is_file(), "the pin shard could not find the local relay process")
    body = json.loads(process.read_text(encoding="utf-8"))
    found = body.get("pid")
    require(isinstance(found, int) and found > 1,
            "the pin shard could not find the local relay process")
    os.kill(found, signal.SIGTERM)
    poll_until(
        time.monotonic() + 15,
        lambda: True if not _relay_listening(relay_url) else None,
        "the local relay still accepted connections after stop")
    return found


def prepare_nested_pin_share(lastdb_env, database, work):
    """Create PinBox with a FolderLink moved under it, before the second device pairs."""
    folder = Path(work) / "pin-files"
    folder.mkdir(parents=True, exist_ok=True)
    box = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "PinBox",
    ])
    box_id = (box.get("folder") or {}).get("id")
    require(isinstance(box_id, str) and box_id, "PinBox create returned no id")
    created_run = lastdb_env([
        "dev", "exec", "owner", "--", "lastdb", "app", "run",
        "lastdrive", "lastdrive", "--json", "share", "create", "--name", "PinShare",
    ], timeout=240)
    created = json.loads(created_run.stdout)
    shared_id = created.get("database")
    shared_root = (created.get("folder") or {}).get("id")
    link_id = ((created.get("link") or {}).get("folder") or {}).get("id")
    require(isinstance(shared_id, str) and len(shared_id) == 64,
            "share create for the nested pin did not return a database id")
    require(isinstance(shared_root, str) and shared_root,
            "share create for the nested pin returned no shared root")
    require(isinstance(link_id, str) and link_id,
            "share create for the nested pin returned no FolderLink")
    app_json(lastdb_env, [
        "action", "write", "--db", database, "--drive", database,
        "--action", "move", "--item", link_id, "--kind", "folder",
        "--parent", "", "--new-parent", box_id,
    ])
    shared_path = folder / "shared.txt"
    shared_bytes = b"pinned-shared\n"
    shared_path.write_bytes(shared_bytes)
    shared_file = app_json(lastdb_env, [
        "file", "add", "--db", shared_id, "--parent", shared_root,
        "--path", str(shared_path), "--name", "shared.txt",
    ])["file"]
    shared_file_id = shared_file["id"]
    require(isinstance(shared_file_id, str) and shared_file_id,
            "nested shared file add returned no id")
    return {
        "box_id": box_id,
        "shared_id": shared_id,
        "shared_root": shared_root,
        "link_id": link_id,
        "shared_file_id": shared_file_id,
        "shared_bytes": shared_bytes,
    }


def prove_pin_offline(lastdb_env, database, *, second, second_holder, owner_home,
                      binary, daemon, relay, work, nested_share):
    """Pin a folder, go offline, open its files; an unpinned small file fails.

    A never-opened unpinned chunked file can still open offline today because
    LastDB installs chunked attachments during sync (eager download). That gap
    is tracked for LastDB; this shard does not assert it.
    """
    import hashlib
    folder = Path(work) / "pin-files"
    folder.mkdir(parents=True, exist_ok=True)

    pin_folder = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "PinMe",
    ])
    pin_id = (pin_folder.get("folder") or {}).get("id")
    require(isinstance(pin_id, str) and pin_id, "pin folder create returned no id")
    nested = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "Nested", "--parent", pin_id,
    ])
    nested_id = (nested.get("folder") or {}).get("id")
    require(isinstance(nested_id, str) and nested_id, "nested folder create returned no id")
    other = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "Other",
    ])
    other_id = (other.get("folder") or {}).get("id")
    require(isinstance(other_id, str) and other_id, "other folder create returned no id")

    small_path = folder / "small.txt"
    nested_path = folder / "nested.txt"
    unread_path = folder / "unread.txt"
    large_path = folder / "pinned-large.bin"
    small_bytes = b"pinned-small\n"
    nested_bytes = b"pinned-nested\n"
    unread_bytes = b"unpinned-unread\n"
    small_path.write_bytes(small_bytes)
    nested_path.write_bytes(nested_bytes)
    unread_path.write_bytes(unread_bytes)
    large_digest = _fill_synthetic(large_path, PIN_LARGE_BYTES, seed=b"lastdrive-pin")

    small = app_json(lastdb_env, [
        "file", "add", "--db", database, "--parent", pin_id,
        "--path", str(small_path), "--name", "small.txt",
    ])["file"]
    nested_file = app_json(lastdb_env, [
        "file", "add", "--db", database, "--parent", nested_id,
        "--path", str(nested_path), "--name", "nested.txt",
    ])["file"]
    large_result = lastdb_env([
        "dev", "exec", "owner", "--", "lastdb", "app", "run",
        "lastdrive", "lastdrive", "--json",
        "file", "add", "--db", database, "--parent", pin_id,
        "--path", str(large_path), "--name", "pinned-large.bin",
    ], timeout=180)
    large = json.loads(large_result.stdout).get("file") or {}
    unread = app_json(lastdb_env, [
        "file", "add", "--db", database, "--parent", other_id,
        "--path", str(unread_path), "--name", "unread.txt",
    ])["file"]
    small_id = small["id"]
    nested_file_id = nested_file["id"]
    large_id = large.get("id")
    unread_id = unread["id"]
    require(isinstance(large_id, str) and large_id, "pinned large file add returned no id")
    require(large.get("size") == PIN_LARGE_BYTES and large.get("sha256") == large_digest,
            "the pinned large file add did not report its hash")

    want_names = {"small.txt", "nested.txt", "pinned-large.bin", "unread.txt"}

    def second_sees_all():
        try:
            root = second(["folder", "list", "--db", database])
            pinned = second(["folder", "list", "--db", database, "--parent", pin_id])
            nested_list = second(["folder", "list", "--db", database, "--parent", nested_id])
            other_list = second(["folder", "list", "--db", database, "--parent", other_id])
        except ProofError:
            return None
        names = set()
        for body in (root, pinned, nested_list, other_list):
            for row in (body.get("items") or []):
                if isinstance(row, dict) and isinstance(row.get("name"), str):
                    names.add(row["name"])
        if want_names <= names:
            return names
        return None

    poll_until(time.monotonic() + 120, second_sees_all,
               "the second device did not list the pin proof files")

    pinned = second(["pin", pin_id, "--db", database], timeout=180)
    require(pinned.get("pinned") is True and pinned.get("folder_id") == pin_id,
            "pin did not record the PinMe folder")
    require(isinstance(pinned.get("files"), list) and len(pinned["files"]) >= 3,
            "pin did not download the files under PinMe")
    print("second device pinned PinMe and downloaded its files", flush=True)

    later_path = folder / "later.txt"
    later_bytes = b"added-after-pin\n"
    later_path.write_bytes(later_bytes)
    later = app_json(lastdb_env, [
        "file", "add", "--db", database, "--parent", pin_id,
        "--path", str(later_path), "--name", "later.txt",
    ])["file"]
    later_id = later["id"]

    def second_sees_later():
        try:
            body = second(["folder", "list", "--db", database, "--parent", pin_id])
        except ProofError:
            return None
        rows = body.get("items") if isinstance(body.get("items"), list) else []
        if any(isinstance(row, dict) and row.get("id") == later_id for row in rows):
            return body
        return None

    # folder list refreshes pins, so later.txt is downloaded while the relay is up.
    poll_until(time.monotonic() + 60, second_sees_later,
               "the second device did not list the file added after pin")
    print("file added after pin listed on the second device", flush=True)

    listed_path = folder / "listed.txt"
    listed_bytes = b"added-after-pin-file-list\n"
    listed_path.write_bytes(listed_bytes)
    listed_file = app_json(lastdb_env, [
        "file", "add", "--db", database, "--parent", pin_id,
        "--path", str(listed_path), "--name", "listed.txt",
    ])["file"]
    listed_id = listed_file["id"]

    def second_file_lists_listed():
        try:
            body = second(["file", "list", "--db", database, "--parent", pin_id])
        except ProofError:
            return None
        rows = body.get("items") if isinstance(body.get("items"), list) else []
        if any(isinstance(row, dict) and row.get("id") == listed_id for row in rows):
            return body
        return None

    # file list refreshes pins too, so listed.txt downloads while the relay is up.
    poll_until(time.monotonic() + 60, second_file_lists_listed,
               "the second device did not file-list the file added after pin")
    print("file added after pin appeared in file list on the second device", flush=True)

    # A trashed pin must still be removable; unpin matches the saved folder id.
    doomed = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "TrashMe",
    ])
    doomed_id = (doomed.get("folder") or {}).get("id")
    require(isinstance(doomed_id, str) and doomed_id, "TrashMe create returned no id")

    def second_sees_trashme():
        try:
            body = second(["folder", "list", "--db", database])
        except ProofError:
            return None
        rows = body.get("items") if isinstance(body.get("items"), list) else []
        if any(isinstance(row, dict) and row.get("id") == doomed_id for row in rows):
            return body
        return None

    poll_until(time.monotonic() + 60, second_sees_trashme,
               "the second device did not list TrashMe")
    pinned_trash = second(["pin", doomed_id, "--db", database])
    require(pinned_trash.get("pinned") is True, "pin of TrashMe failed")
    second(["trash", "put", "--db", database, "--item", doomed_id])
    cleared = second(["unpin", doomed_id, "--db", database])
    require(cleared.get("pinned") is False, "unpin of a trashed folder failed")
    leftover = second(["pinned", "--db", database])
    left_rows = leftover.get("folders") if isinstance(leftover.get("folders"), list) else []
    require(not any(
        isinstance(row, dict) and (
            row.get("folder_id") == doomed_id or row.get("source_folder_id") == doomed_id)
        for row in left_rows),
            "pinned still listed a trashed folder after unpin")
    print("unpin cleared a pin after the folder was trashed", flush=True)

    # A FolderLink moved under an ordinary folder is part of that pin.
    # The shared database is created before pairing so the second device can read it.
    box_id = nested_share["box_id"]
    shared_id = nested_share["shared_id"]
    shared_root = nested_share["shared_root"]
    link_id = nested_share["link_id"]
    shared_file_id = nested_share["shared_file_id"]
    shared_bytes = nested_share["shared_bytes"]

    def second_sees_nested_share():
        try:
            boxed = second(["folder", "list", "--db", database, "--parent", box_id])
            inside = second(["folder", "list", "--db", shared_id, "--parent", shared_root])
        except ProofError:
            return None
        links = boxed.get("items") if isinstance(boxed.get("items"), list) else []
        files = inside.get("items") if isinstance(inside.get("items"), list) else []
        if (any(isinstance(row, dict) and row.get("id") == link_id for row in links)
                and any(isinstance(row, dict) and row.get("id") == shared_file_id for row in files)):
            return inside
        return None

    poll_until(time.monotonic() + 120, second_sees_nested_share,
               "the second device did not list the FolderLink moved under PinBox")
    pinned_box = second(["pin", box_id, "--db", database], timeout=180)
    require(pinned_box.get("pinned") is True, "pin of PinBox failed")
    require(any(isinstance(row, dict) and row.get("id") == shared_file_id
                for row in (pinned_box.get("files") or [])),
            "pin of PinBox did not download the nested shared file")
    print("pin of a folder downloaded a FolderLink nested under it", flush=True)

    _stop_session_relay(relay, owner_home)
    print("local relay stopped for the pin offline check", flush=True)

    for file_id, expected, label in (
        (small_id, small_bytes, "small.txt"),
        (nested_file_id, nested_bytes, "nested.txt"),
        (later_id, later_bytes, "later.txt"),
        (listed_id, listed_bytes, "listed.txt"),
    ):
        out = folder / f"out-{label}"
        got = second([
            "file", "get", file_id, "--db", database, "--out", str(out),
        ], timeout=60)
        require(out.is_file() and out.read_bytes() == expected,
                f"offline get of pinned {label} did not match")
        require(got.get("sha256") == hashlib.sha256(expected).hexdigest(),
                f"offline get of pinned {label} reported the wrong hash")

    large_out = folder / "out-pinned-large.bin"
    got_large = second([
        "file", "get", large_id, "--db", database, "--out", str(large_out),
    ], timeout=180)
    size, digest = _file_digest(large_out)
    require(size == PIN_LARGE_BYTES and digest == large_digest == got_large.get("sha256"),
            "offline get of the pinned large file did not match its hash")
    shared_out = folder / "out-shared.txt"
    got_shared = second([
        "file", "get", shared_file_id, "--db", shared_id, "--out", str(shared_out),
    ], timeout=60)
    require(shared_out.is_file() and shared_out.read_bytes() == shared_bytes,
            "offline get of the nested shared file did not match")
    require(got_shared.get("sha256") == hashlib.sha256(shared_bytes).hexdigest(),
            "offline get of the nested shared file reported the wrong hash")
    print("pinned files opened offline with matching hashes", flush=True)

    unread_out = folder / "out-unread.txt"
    unread_out.unlink(missing_ok=True)
    second_home = Path(work) / "b"
    refused = run_device(
        binary, second_home, relay,
        ["app", "run", "lastdrive", "lastdrive", "--json",
         "file", "get", unread_id, "--db", database, "--out", str(unread_out)],
        timeout=60, expect=None)
    require(refused.returncode != 0,
            "offline get of the unpinned small file succeeded")
    require(not unread_out.is_file(),
            "offline get of the unpinned small file wrote output")
    print("unpinned never-opened small file failed offline with no output", flush=True)

    unpinned = second(["unpin", pin_id, "--db", database])
    require(unpinned.get("pinned") is False, "unpin did not clear the pin")
    listed = second(["pinned", "--db", database])
    rows = listed.get("folders") if isinstance(listed.get("folders"), list) else []
    require(not any(
        isinstance(row, dict) and (
            row.get("folder_id") == pin_id or row.get("source_folder_id") == pin_id)
        for row in rows),
            "pinned still listed PinMe after unpin")
    print("unpin removed PinMe from the pinned list", flush=True)
    # Unpinned chunked offline refusal is deferred until LastDB fetches chunked
    # attachments on demand instead of during sync.
    print("pin offline proof passed", flush=True)


USAGE_CHUNK_BYTES = 40 * 1024 * 1024


def _staging_dirs(home, database):
    data = Path(home) / "databases" / database / "data"
    if not data.is_dir():
        return []
    return [path for path in data.iterdir()
            if path.is_dir() and path.name.startswith(".snapshot-files-")]


def _snapshot_while_watching(binary, home, database, lastdb_env, *, expect_staging):
    """Publish one snapshot and watch for LastDB's private file staging directory."""
    proc = subprocess.Popen(
        [binary, "--data-dir", str(home), "cloud", "snapshot",
         "--database", database, "--wait"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    saw = False
    during = None
    deadline = time.monotonic() + 60
    while proc.poll() is None and time.monotonic() < deadline:
        if _staging_dirs(home, database):
            saw = True
            if expect_staging and during is None:
                during = app_json(lastdb_env, ["usage"])
            break
    try:
        stdout, stderr = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired as error:
        proc.kill()
        proc.communicate(timeout=10)
        raise ProofError("snapshot did not finish") from error
    require(proc.returncode == 0,
            "snapshot failed: " + ((stderr or stdout or "").strip() or "no output"))
    if expect_staging:
        require(saw, "snapshot staging did not appear while local files were linked")
        require(isinstance(during, dict), "usage was not read while snapshot staging was on")
        return during
    require(not saw, "snapshot staging appeared before any local file was linked")
    return None


def _usage_database(body, database):
    for row in body.get("databases") or []:
        if isinstance(row, dict) and row.get("database") == database:
            return row
    raise ProofError("usage did not list database " + database)


def prove_storage_usage(lastdb_env, database, *, binary, owner_home, work):
    """Usage matches current files, including a chunked file, with staging off and on."""
    folder = Path(work) / "usage-files"
    folder.mkdir(parents=True, exist_ok=True)
    _snapshot_while_watching(
        binary, owner_home, database, lastdb_env, expect_staging=False)
    print("snapshot staging stayed off before any file was added", flush=True)

    notes = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "Notes",
    ])
    notes_id = (notes.get("folder") or {}).get("id")
    require(isinstance(notes_id, str) and notes_id, "Notes folder create returned no id")
    small = folder / "small.txt"
    small_bytes = b"usage-small\n"
    small.write_bytes(small_bytes)
    small_file = app_json(lastdb_env, [
        "file", "add", "--db", database, "--parent", notes_id,
        "--path", str(small), "--name", "small.txt",
    ])["file"]
    chunked = folder / "chunked.bin"
    _fill_synthetic(chunked, USAGE_CHUNK_BYTES, seed=b"lastdrive-usage")
    chunked_file = app_json(lastdb_env, [
        "file", "add", "--db", database, "--path", str(chunked), "--name", "chunked.bin",
    ])["file"]
    require(chunked_file.get("size") == USAGE_CHUNK_BYTES,
            "chunked file add did not record the full logical size")

    personal_bytes = len(small_bytes) + USAGE_CHUNK_BYTES
    added = app_json(lastdb_env, ["usage", "--db", database])
    require(added.get("bytes") == personal_bytes
            and added.get("on_device_bytes") == personal_bytes,
            "usage --db did not match the files just added")
    added_db = _usage_database(added, database)
    notes_usage = next(
        (item for item in added_db.get("folders") or []
         if isinstance(item, dict) and item.get("name") == "Notes"),
        None)
    require(isinstance(notes_usage, dict) and notes_usage.get("bytes") == len(small_bytes),
            "folder usage did not match the small file")
    print("usage matched the small file and the full chunked file", flush=True)

    during = _snapshot_while_watching(
        binary, owner_home, database, lastdb_env, expect_staging=True)
    require(during.get("bytes") == personal_bytes
            and during.get("on_device_bytes") == personal_bytes,
            "usage changed while snapshot staging was on")
    print("usage stayed the same while snapshot staging was on", flush=True)

    shared = app_json(lastdb_env, ["share", "create", "--name", "SharedUsage"])
    shared_id = shared.get("database")
    require(isinstance(shared_id, str) and shared_id, "share create returned no database")
    shared_path = folder / "shared.txt"
    shared_bytes = b"usage-shared\n"
    shared_path.write_bytes(shared_bytes)
    app_json(lastdb_env, [
        "file", "add", "--db", shared_id, "--path", str(shared_path), "--name", "shared.txt",
    ])
    team = app_json(lastdb_env, ["team", "create", "--name", "UsageTeam"])
    team_id = team.get("database")
    require(isinstance(team_id, str) and team_id, "team create returned no database")
    team_path = folder / "team.txt"
    team_bytes = b"usage-team\n"
    team_path.write_bytes(team_bytes)
    app_json(lastdb_env, [
        "file", "add", "--db", team_id, "--path", str(team_path), "--name", "team.txt",
    ])

    combined = app_json(lastdb_env, ["usage"])
    shared_row = _usage_database(combined, shared_id)
    team_row = _usage_database(combined, team_id)
    personal_row = _usage_database(combined, database)
    require(personal_row.get("bytes") == personal_bytes,
            "combined usage changed the personal drive total")
    require(shared_row.get("bytes") == len(shared_bytes),
            "shared folder usage did not match the shared file")
    require(team_row.get("bytes") == len(team_bytes),
            "team drive usage did not match the team file")
    expect_total = personal_bytes + len(shared_bytes) + len(team_bytes)
    require(combined.get("bytes") == expect_total,
            "combined usage did not add the shared folder and team drive")
    print("usage listed the shared folder and the team drive", flush=True)

    app_json(lastdb_env, ["trash", "put", "--db", database, "--item", small_file["id"]])
    app_json(lastdb_env, ["trash", "put", "--db", database, "--item", chunked_file["id"]])
    removed = app_json(lastdb_env, ["usage", "--db", database])
    require(removed.get("bytes") == 0 and removed.get("on_device_bytes") == 0,
            "usage still counted files after they were removed")
    print("usage dropped the removed files", flush=True)
    print("usage proof passed", flush=True)


def _png_chunk(tag, data):
    import zlib
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return len(data).to_bytes(4, "big") + tag + data + crc.to_bytes(4, "big")


def _synthetic_png(width, height, seed, *, compress):
    """A real 8-bit RGB PNG. compress=0 keeps a large image over 64 KiB."""
    import zlib
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend(((x * 17 + seed) & 255, (y * 13 + seed) & 255, (x * y + seed) & 255))
    ihdr = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes((8, 2, 0, 0, 0))
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(bytes(raw), compress))
            + _png_chunk(b"IEND", b""))


def _require_thumbnail(row, label):
    import base64
    import hashlib
    thumb = row.get("thumbnail") if isinstance(row, dict) else None
    require(isinstance(thumb, dict), f"{label} is missing")
    size = thumb.get("size")
    digest = thumb.get("sha256")
    data = thumb.get("data")
    require(isinstance(size, int) and 0 < size <= 65536, f"{label} is not within 65536 bytes")
    require(isinstance(digest, str) and len(digest) == 64, f"{label} has no SHA-256")
    require(isinstance(data, str) and data, f"{label} has no bytes")
    raw = base64.b64decode(data, validate=True)
    require(len(raw) == size and hashlib.sha256(raw).hexdigest() == digest,
            f"{label} bytes do not match the stored SHA-256")
    return raw


def _file_digest(path):
    import hashlib
    hasher = hashlib.sha256()
    size = 0
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
            size += len(chunk)
    return size, hasher.hexdigest()


def prove_folder_thumbnails(lastdb_env, database, *, second=None):
    """Folder listing shows thumbnails and does not download the full files."""
    import json
    folder = Path(os.environ.get("TMPDIR") or "/tmp") / "lastdrive-thumbs"
    folder.mkdir(parents=True, exist_ok=True)
    created = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "Photos",
    ])
    parent = (created.get("folder") or {}).get("id")
    require(isinstance(parent, str) and parent, "thumbnail folder create did not return an id")
    small = _synthetic_png(24, 24, 3, compress=9)
    large = _synthetic_png(220, 220, 9, compress=0)
    require(len(small) <= 65536, "the small proof image is larger than 64 KiB")
    require(len(large) > 65536, "the large proof image is not larger than 64 KiB")
    samples = [("small.png", small), ("large.png", large), ("notes.bin", b"N" * 70000)]
    added = {}
    for name, payload in samples:
        source = folder / name
        source.write_bytes(payload)
        body = app_json(lastdb_env, [
            "file", "add", "--db", database, "--path", str(source),
            "--parent", parent, "--name", name,
        ])
        item = body.get("file") if isinstance(body.get("file"), dict) else {}
        require(isinstance(item.get("id"), str) and item.get("id"), f"file add did not return an id for {name}")
        added[name] = item
    listed = app_json(lastdb_env, ["folder", "list", "--db", database, "--parent", parent])
    rows = {row.get("name"): row for row in listed.get("items") or [] if isinstance(row, dict)}
    require(set(rows) == set(added), "folder list did not show the files that were added")
    listing = json.dumps(listed, sort_keys=True)
    require(len(listing) < len(large), "folder list grew as large as the full image")
    small_thumb = _require_thumbnail(rows["small.png"], "small image thumbnail")
    require(small_thumb == small, "a small image thumbnail did not match the image bytes")
    large_thumb = _require_thumbnail(rows["large.png"], "large image thumbnail")
    require(large_thumb.startswith(b"\x89PNG\r\n\x1a\n"), "the large image thumbnail is not a PNG")
    require(len(large_thumb) < len(large), "the large image thumbnail is not smaller than the file")
    notes_thumb = _require_thumbnail(rows["notes.bin"], "binary thumbnail")
    require(notes_thumb.startswith(b"\x89PNG\r\n\x1a\n"), "the binary thumbnail is not a PNG preview")
    require(len(notes_thumb) < 70000, "the binary thumbnail is not smaller than the file")
    sentinel = folder / "sentinel.bin"
    sentinel.write_bytes(b"keep")
    escaped = app_json(lastdb_env, [
        "file", "add", "--db", database, "--path", str(folder / "small.png"),
        "--parent", parent, "--name", str(sentinel),
    ])
    escaped_item = escaped.get("file") if isinstance(escaped.get("file"), dict) else {}
    require(escaped_item.get("name") == str(sentinel),
            "file add did not keep the display name")
    require(sentinel.read_bytes() == b"keep",
            "a display name escaped the thumbnail directory")
    _require_thumbnail(escaped_item, "thumbnail for a path-shaped display name")
    out = folder / "out-large.png"
    got = app_json(lastdb_env, [
        "file", "get", added["large.png"]["id"], "--db", database, "--out", str(out),
    ])
    require(out.read_bytes() == large and got.get("size") == len(large),
            "downloading the large image after the listing did not match")
    print("folder listing showed thumbnails without downloading the full files", flush=True)
    if second is None:
        return

    def second_thumbs():
        try:
            body = second(["folder", "list", "--db", database, "--parent", parent])
        except ProofError:
            return None
        rows = {row.get("name"): row for row in body.get("items") or [] if isinstance(row, dict)}
        if not set(added) <= set(rows):
            return None
        return body, rows

    listed_b, rows_b = poll_until(
        time.monotonic() + 60, second_thumbs,
        "the second device did not list the thumbnail folder")
    listing_b = json.dumps(listed_b, sort_keys=True)
    require(len(listing_b) < len(large),
            "the second-device thumbnail listing grew as large as the full image")
    require(_require_thumbnail(rows_b["small.png"], "second-device small image thumbnail") == small,
            "the second device small image thumbnail did not match the image bytes")
    large_thumb_b = _require_thumbnail(rows_b["large.png"], "second-device large image thumbnail")
    require(large_thumb_b.startswith(b"\x89PNG\r\n\x1a\n") and len(large_thumb_b) < len(large),
            "the second device large image thumbnail was not a smaller PNG")
    print("second device showed thumbnails without downloading the full files", flush=True)


def prove_file_versions(lastdb_env, database, *, second=None):
    """Three versions of one file are listed, and each opens with its own hash."""
    import hashlib
    folder = Path(os.environ.get("TMPDIR") or "/tmp") / "lastdrive-versions"
    folder.mkdir(parents=True, exist_ok=True)
    payloads = [
        ("v1.txt", b"version-one\n"),
        ("v2.txt", b"version-two-bytes\n"),
        ("v3.txt", b"version-three-final\n"),
    ]
    first_path = folder / payloads[0][0]
    first_path.write_bytes(payloads[0][1])
    created = app_json(lastdb_env, [
        "file", "add", "--db", database, "--path", str(first_path), "--name", "story.txt",
    ])
    item = created.get("file") if isinstance(created.get("file"), dict) else {}
    file_id = item.get("id")
    require(isinstance(file_id, str) and file_id, "file add did not return a file id for versions")
    require(item.get("version_id") == created.get("action_id"),
            "add_file did not use the same id for FileVersion and DriveAction")
    versions = [{
        "version_id": item.get("version_id"),
        "sha256": item.get("sha256"),
        "size": item.get("size"),
        "payload": payloads[0][1],
    }]
    for name, payload in payloads[1:]:
        source = folder / name
        source.write_bytes(payload)
        replaced = app_json(lastdb_env, [
            "file", "replace", file_id, "--db", database, "--path", str(source),
        ])
        body = replaced.get("file") if isinstance(replaced.get("file"), dict) else {}
        require(body.get("id") == file_id, "file replace changed the file id")
        require(body.get("version_id") == replaced.get("action_id"),
                "replace_contents did not use the same id for FileVersion and DriveAction")
        digest = hashlib.sha256(payload).hexdigest()
        require(body.get("size") == len(payload) and body.get("sha256") == digest,
                f"file replace did not record size and SHA-256 for {name}")
        versions.append({
            "version_id": body.get("version_id"),
            "sha256": body.get("sha256"),
            "size": body.get("size"),
            "payload": payload,
        })
    require(len(versions) == 3, "the proof did not create three versions")
    require(len({row["version_id"] for row in versions}) == 3,
            "replace reused a version id")
    require(len({row["sha256"] for row in versions}) == 3,
            "the three versions did not each keep their own hash")
    listed = app_json(lastdb_env, ["version", "list", file_id, "--db", database])
    rows = listed.get("items") if isinstance(listed.get("items"), list) else []
    require(len(rows) == 3, "version list did not show three versions")
    require([row.get("version_id") for row in rows] == sorted(row["version_id"] for row in versions),
            "version list was not sorted by version id")
    by_id = {row["version_id"]: row for row in versions}
    for row in rows:
        want = by_id.get(row.get("version_id"))
        require(isinstance(want, dict), "version list named an unknown version")
        require(row.get("sha256") == want["sha256"] and row.get("size") == want["size"],
                "version list did not keep each version's own hash")
        out = folder / ("out-" + row["version_id"])
        got = app_json(lastdb_env, [
            "version", "get", file_id, row["version_id"], "--db", database, "--out", str(out),
        ])
        require(out.read_bytes() == want["payload"],
                "version get did not open that version's own bytes")
        require(got.get("sha256") == want["sha256"] and got.get("size") == want["size"],
                "version get did not check that version's own hash")
    current = versions[-1]
    latest_out = folder / "out-current.txt"
    latest = app_json(lastdb_env, [
        "file", "get", file_id, "--db", database, "--out", str(latest_out),
    ])
    require(latest_out.read_bytes() == current["payload"],
            "file get did not open the latest version after replace")
    require(latest.get("version_id") == current["version_id"]
            and latest.get("sha256") == current["sha256"],
            "file get did not report the latest version id and hash")
    refused = lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "run",
                          "lastdrive", "lastdrive", "file", "replace", file_id,
                          "--db", database, "--path", str(folder / "missing.bin")],
                         timeout=60, expect=1)
    require("local file" in (refused.stderr or "").lower()
            or "name a local file" in (refused.stderr or ""),
            "file replace without a local path was not refused")
    print("three versions of one file listed and each opened with its own hash", flush=True)
    if second is None:
        return
    want_ids = [row["version_id"] for row in versions]

    listed_b = wait_second(
        second, ["version", "list", file_id, "--db", database],
        lambda body: [row.get("version_id") for row in body.get("items") or []
                      if isinstance(row, dict)] == sorted(want_ids),
        "the second device did not list the three versions")
    rows_b = listed_b.get("items") if isinstance(listed_b.get("items"), list) else []
    require([row.get("version_id") for row in rows_b] == sorted(want_ids),
            "the second device version list was not sorted by version id")
    for row in rows_b:
        want = by_id.get(row.get("version_id"))
        require(isinstance(want, dict), "the second device named an unknown version")
        require(row.get("sha256") == want["sha256"] and row.get("size") == want["size"],
                "the second device version list did not keep each version's own hash")
        out = folder / ("out-b-" + row["version_id"])
        got = second([
            "version", "get", file_id, row["version_id"], "--db", database, "--out", str(out),
        ])
        require(out.read_bytes() == want["payload"],
                "the second device did not open that version's own bytes")
        require(got.get("sha256") == want["sha256"] and got.get("size") == want["size"],
                "the second device version get did not check that version's own hash")
    print("second device listed three versions and opened each with its own hash", flush=True)


def prove_version_order_independence():
    """Same FileVersion rows, many arrival orders, one sorted version list."""
    def row(version, size, digest):
        return {
            "key": {"hash": "d-proof", "range": version},
            "record": {
                "file_size_bytes": size,
                "file_media_type": "text/plain",
                "file_sha256": digest,
            },
        }

    rows = [
        row("20260101T000000000001Z-a", 3, "a" * 64),
        row("20260101T000000000002Z-b", 5, "b" * 64),
        row("20260101T000000000003Z-c", 7, "c" * 64),
        row("20260101T000000000010Z-late", 9, "d" * 64),
        row("20260101T000000000004Z-mid", 11, "e" * 64),
    ]
    baseline = None
    orders = [list(rows), list(reversed(rows)), rows[2:] + rows[:2], rows[::2] + rows[1::2]]
    for sample in itertools.permutations(rows):
        orders.append(list(sample))
        if len(orders) >= 30:
            break
    for order in orders:
        listed = versions_from_rows(order)
        fingerprint = tuple(
            (item["version_id"], item["size"], item["sha256"], item["media_type"])
            for item in listed
        )
        if baseline is None:
            baseline = fingerprint
            require([item[0] for item in fingerprint] == sorted(item[0] for item in fingerprint),
                    "version list was not sorted by version id")
            require(len(fingerprint) == len(rows), "version list dropped a FileVersion")
        else:
            require(fingerprint == baseline,
                    "version list changed for another arrival order")
    actions = [
        _action("20260101T000000000001Z-a", action="add_file", item_id="d-proof",
                item_kind="file", parent_id="", name="story.txt"),
        _action("20260101T000000000002Z-b", action="replace_contents", item_id="d-proof",
                item_kind="file", parent_id="", name=""),
        _action("20260101T000000000003Z-c", action="replace_contents", item_id="d-proof",
                item_kind="file", parent_id="", name=""),
        _action("20260101T000000000004Z-mid", action="replace_contents", item_id="d-proof",
                item_kind="file", parent_id="", name=""),
        _action("20260101T000000000010Z-late", action="replace_contents", item_id="d-proof",
                item_kind="file", parent_id="", name=""),
    ]
    orphan = row("20260101T000000000011Z-orphan", 13, "f" * 64)
    published_rows = rows + [orphan]
    published_baseline = None
    published_orders = [list(published_rows)]
    published_orders.append(list(reversed(published_rows)))
    published_orders.append(published_rows[3:] + published_rows[:3])
    for index, sample in enumerate(itertools.permutations(published_rows[:4])):
        published_orders.append(list(sample) + published_rows[4:])
        if index >= 11:
            break
    action_orders = [list(actions), list(reversed(actions)), actions[2:] + actions[:2]]
    for row_order in published_orders:
        for action_order in action_orders:
            listed = published_versions(row_order, action_order, "d-proof")
            fingerprint = tuple(
                (item["version_id"], item["size"], item["sha256"], item["media_type"])
                for item in listed
            )
            if published_baseline is None:
                published_baseline = fingerprint
                require([item[0] for item in fingerprint] == sorted(row["key"]["range"] for row in rows),
                        "published version list included an unpublished FileVersion")
                require(len(fingerprint) == len(rows),
                        "published version list dropped a committed FileVersion")
            else:
                require(fingerprint == published_baseline,
                        "published version list changed for another arrival order")
    legacy_rows = [row("20260101T000000000000Z-legacy", 2, "9" * 64)]
    legacy_actions = [
        _action("20260101T000000000099Z-add", action="add_file", item_id="d-proof",
                item_kind="file", parent_id="", name="legacy.txt"),
    ]
    legacy = published_versions(legacy_rows, legacy_actions, "d-proof")
    require([item["version_id"] for item in legacy] == ["20260101T000000000000Z-legacy"],
            "legacy add_file FileVersion was dropped from the version list")
    partial_rows = [row("20260101T000000000200Z-replace", 4, "8" * 64)]
    partial_actions = [
        _action("20260101T000000000100Z-add", action="add_file", item_id="d-proof",
                item_kind="file", parent_id="", name="story.txt"),
    ]
    partial = published_versions(partial_rows, partial_actions, "d-proof")
    require(partial == [],
            "an unmatched replacement newer than add_file was published as the legacy version")
    print(f"version list order independence held across {len(orders)} arrival orders", flush=True)
    print(f"published version list held across {len(published_orders) * len(action_orders)} arrival orders",
          flush=True)


def prove_conflict_order_independence():
    """Same concurrent replaces, many arrival orders, one winner and one conflict copy."""
    base = "20260101T000000000001Z-base"
    low = "20260101T000000000010Z-lowx"
    high = "20260101T000000000020Z-high"
    file_id = "d-conflict-proof"
    actions = [
        _action(base, action="add_file", item_id=file_id, item_kind="file",
                parent_id="", name="notes.txt"),
        _action(low, action="replace_contents", item_id=file_id, item_kind="file",
                parent_id="", name="", expected_version=base),
        _action(high, action="replace_contents", item_id=file_id, item_kind="file",
                parent_id="", name="", expected_version=base),
    ]

    def row(version, digest):
        return {
            "key": {"hash": file_id, "range": version},
            "record": {
                "file_size_bytes": len(digest),
                "file_media_type": "text/plain",
                "file_sha256": digest,
            },
        }

    rows = [
        row(base, "1" * 64),
        row(low, "a" * 64),
        row(high, "b" * 64),
    ]
    want_conflict_name = conflict_file_name("notes.txt", low)
    want_conflict_id = conflict_item_id(low)
    require(want_conflict_name == "notes (conflict 2026-01-01 0000 lowx).txt",
            f"conflict name was {want_conflict_name}")
    require(want_conflict_name == conflict_file_name("notes.txt", low),
            "conflict name was not deterministic")
    long_stem = "n" * 120 + ".txt"
    shortened = conflict_file_name(long_stem, low)
    require(len(shortened) <= 128 and shortened.endswith(".txt"),
            "a long conflict name was not shortened on the stem")
    require(conflict_marker_ok(shortened, low),
            "shortening a long name changed the conflict marker")
    bare = conflict_file_name("README", low)
    require(bare == "README (conflict 2026-01-01 0000 lowx)",
            f"a name without an extension was {bare}")
    long_ext = "x." + ("e" * 100)
    long_named = conflict_file_name(long_ext, low)
    require(len(long_named) <= 128 and conflict_marker_ok(long_named, low),
            "a long extension made the conflict name unusable")
    rename_id = "20260101T000000000030Z-renm"
    rename_actions = actions + [
        _action(rename_id, action="rename", item_id=want_conflict_id,
                item_kind="file", parent_id="", name="kept-conflict.txt"),
    ]
    baseline = None
    orders = [list(actions), list(reversed(actions)), actions[1:] + actions[:1]]
    for sample in itertools.permutations(actions):
        orders.append(list(sample))
        if len(orders) >= 12:
            break
    rename_orders = [list(rename_actions), list(reversed(rename_actions))]
    row_orders = [list(rows), list(reversed(rows)), rows[1:] + rows[:1]]
    for action_order in orders:
        items, activity = replay(action_order)
        losers = conflict_losers(action_order)
        require(losers == {low}, f"conflict losers were {losers}")
        original = items.get(file_id)
        conflict = items.get(want_conflict_id)
        require(isinstance(original, dict) and original.get("name") == "notes.txt",
                "the original file did not keep its name")
        require(isinstance(conflict, dict) and conflict.get("name") == want_conflict_name,
                f"the conflict copy was missing or misnamed: {conflict}")
        require(conflict.get("conflict_source_id") == file_id
                and conflict.get("conflict_version_id") == low,
                "the conflict copy did not point at the losing version")
        events = {row["action_id"]: row for row in activity}
        require(events.get(high, {}).get("applied") is True
                and events.get(high, {}).get("reason") == "",
                "the winning replace was not applied on the original")
        require(events.get(low, {}).get("reason") == "conflict_copy",
                "the losing replace was not marked as a conflict copy")
        for row_order in row_orders:
            listed = published_versions(row_order, action_order, file_id)
            fingerprint = (
                tuple(
                    (item["version_id"], item["size"], item["sha256"])
                    for item in listed
                ),
                want_conflict_name,
                want_conflict_id,
                conflict.get("name"),
                original.get("name"),
            )
            if baseline is None:
                baseline = fingerprint
                require([item["version_id"] for item in listed] == [base, high],
                        "published versions on the original included the losing replace")
            else:
                require(fingerprint == baseline,
                        "conflict resolution changed for another arrival order")
    for action_order in rename_orders:
        items, activity = replay(action_order)
        conflict = items.get(want_conflict_id)
        require(isinstance(conflict, dict) and conflict.get("name") == "kept-conflict.txt",
                f"renaming a conflict copy left {conflict}")
        events = {row["action_id"]: row for row in activity}
        require(events.get(rename_id, {}).get("applied") is True,
                "renaming a conflict copy was ignored")
    # Legacy replace_contents without expected_version stay last-writer-wins.
    legacy_actions = [
        _action(base, action="add_file", item_id=file_id, item_kind="file",
                parent_id="", name="notes.txt"),
        _action(low, action="replace_contents", item_id=file_id, item_kind="file",
                parent_id="", name=""),
        _action(high, action="replace_contents", item_id=file_id, item_kind="file",
                parent_id="", name=""),
    ]
    require(conflict_losers(legacy_actions) == set(),
            "legacy replaces without expected_version created conflict copies")
    legacy_items, _legacy_activity = replay(legacy_actions)
    require(want_conflict_id not in legacy_items,
            "legacy replaces materialized a conflict copy")
    print(f"conflict copy order independence held across {len(orders) + len(rename_orders)} arrival orders",
          flush=True)


def conflict_marker_ok(name, action_id):
    return " " + conflict_marker(action_id) in name or name.endswith(conflict_marker(action_id))


def prove_file_conflicts(lastdb_env, database, *, second_replace):
    """Two devices replace the same base; both edits exist with deterministic names."""
    import hashlib
    folder = Path(os.environ.get("TMPDIR") or "/tmp") / "lastdrive-conflicts"
    folder.mkdir(parents=True, exist_ok=True)
    base_path = folder / "base.txt"
    left_path = folder / "left.txt"
    right_path = folder / "right.txt"
    base_bytes = b"shared-base\n"
    left_bytes = b"device-a-edit\n"
    right_bytes = b"device-b-edit-longer\n"
    base_path.write_bytes(base_bytes)
    left_path.write_bytes(left_bytes)
    right_path.write_bytes(right_bytes)
    created = app_json(lastdb_env, [
        "file", "add", "--db", database, "--path", str(base_path), "--name", "notes.txt",
    ])
    item = created.get("file") if isinstance(created.get("file"), dict) else {}
    file_id = item.get("id")
    base_version = item.get("version_id")
    require(isinstance(file_id, str) and file_id, "conflict proof file add returned no id")
    require(isinstance(base_version, str) and base_version,
            "conflict proof file add returned no version id")

    def wait_second_sees_base():
        try:
            listed = second_replace(["version", "list", file_id, "--db", database])
        except ProofError:
            return None
        rows = listed.get("items") if isinstance(listed.get("items"), list) else []
        if any(isinstance(row, dict) and row.get("version_id") == base_version for row in rows):
            return listed
        return None

    poll_until(time.monotonic() + 60, wait_second_sees_base,
               "the second device did not see the shared base version")
    left = app_json(lastdb_env, [
        "file", "replace", file_id, "--db", database, "--path", str(left_path),
        "--version", base_version,
    ])
    right = second_replace([
        "file", "replace", file_id, "--db", database, "--path", str(right_path),
        "--version", base_version,
    ])
    left_file = left.get("file") if isinstance(left.get("file"), dict) else {}
    right_file = right.get("file") if isinstance(right.get("file"), dict) else {}
    left_id = left_file.get("version_id") or left.get("action_id")
    right_id = right_file.get("version_id") or right.get("action_id")
    require(isinstance(left_id, str) and isinstance(right_id, str),
            "conflict replaces did not return version ids")
    require(left_file.get("expected_version") == base_version
            and right_file.get("expected_version") == base_version,
            "conflict replaces did not record the shared base version")
    require(left_id != right_id, "both devices reused one replace id")
    winner = max(left_id, right_id)
    loser = min(left_id, right_id)
    winner_bytes = left_bytes if winner == left_id else right_bytes
    loser_bytes = right_bytes if winner == left_id else left_bytes
    want_name = conflict_file_name("notes.txt", loser)
    want_id = conflict_item_id(loser)

    def synced():
        try:
            first = app_json(lastdb_env, ["folder", "list", "--db", database])
            second = second_replace(["folder", "list", "--db", database])
        except ProofError:
            return None
        if first.get("items") != second.get("items"):
            return None
        rows = first.get("items") if isinstance(first.get("items"), list) else []
        by_id = {
            row.get("id"): row for row in rows
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        }
        original = by_id.get(file_id)
        conflict = by_id.get(want_id)
        if not isinstance(original, dict) or original.get("name") != "notes.txt":
            return None
        if not isinstance(conflict, dict) or conflict.get("name") != want_name:
            return None
        return {"notes.txt": original, want_name: conflict}

    listing = poll_until(time.monotonic() + 60, synced,
                         "both devices did not show the same original and conflict copy")
    out_original = folder / "out-original.txt"
    out_conflict = folder / "out-conflict.txt"
    got_original = app_json(lastdb_env, [
        "file", "get", file_id, "--db", database, "--out", str(out_original),
    ])
    got_conflict = app_json(lastdb_env, [
        "file", "get", want_id, "--db", database, "--out", str(out_conflict),
    ])
    require(out_original.read_bytes() == winner_bytes,
            "the original file did not keep the winning edit")
    require(out_conflict.read_bytes() == loser_bytes,
            "the conflict copy did not keep the losing edit")
    require(got_original.get("sha256") == hashlib.sha256(winner_bytes).hexdigest(),
            "original download hash did not match the winning edit")
    require(got_conflict.get("sha256") == hashlib.sha256(loser_bytes).hexdigest(),
            "conflict download hash did not match the losing edit")
    require(got_original.get("version_id") == winner,
            "original current version was not the winning action id")
    require(got_conflict.get("version_id") == loser,
            "conflict copy version was not the losing action id")
    versions = app_json(lastdb_env, ["version", "list", file_id, "--db", database])
    version_ids = [row.get("version_id") for row in versions.get("items") or []
                   if isinstance(row, dict)]
    require(loser not in version_ids,
            "the losing replace stayed published on the original file")
    require(winner in version_ids and base_version in version_ids,
            "the original file lost the base or winning version")
    second_original = folder / "out-original-b.txt"
    second_conflict = folder / "out-conflict-b.txt"
    second_got = second_replace([
        "file", "get", file_id, "--db", database, "--out", str(second_original),
    ])
    second_conflict_got = second_replace([
        "file", "get", want_id, "--db", database, "--out", str(second_conflict),
    ])
    require(second_original.read_bytes() == winner_bytes
            and second_conflict.read_bytes() == loser_bytes,
            "the second device did not open the same original and conflict bytes")
    require(second_got.get("sha256") == got_original.get("sha256")
            and second_conflict_got.get("sha256") == got_conflict.get("sha256"),
            "the second device did not report the same hashes")
    print(
        "two devices kept both offline edits: "
        f"original={listing['notes.txt']['name']} conflict={listing[want_name]['name']}",
        flush=True,
    )
    return file_id, want_id


def prove_replay_order_independence():
    """Same conflicting actions, many arrival orders, one tree."""
    actions = [
        _action("20260101T000000000001Z-a", action="create_folder", item_id="A",
                parent_id="", name="A"),
        _action("20260101T000000000002Z-b", action="create_folder", item_id="B",
                parent_id="", name="B"),
        _action("20260101T000000000003Z-movea", action="move", item_id="A",
                parent_id="", new_parent_id="B"),
        _action("20260101T000000000004Z-moveb", action="move", item_id="B",
                parent_id="", new_parent_id="A"),
        _action("99991231T235959000009Z-early", action="create_folder", item_id="early-child",
                parent_id="late-parent", name="Early"),
        _action("99991231T235959000010Z-lateparent", action="create_folder", item_id="late-parent",
                parent_id="", name="Late"),
        _action("99991231T235959000020Z-stay", action="create_folder", item_id="stay-root",
                parent_id="", name="Stay"),
        _action("99991231T235959000021Z-intobox", action="move", item_id="stay-root",
                parent_id="", new_parent_id="later-box"),
        _action("99991231T235959000022Z-toroot", action="move", item_id="stay-root",
                parent_id="", new_parent_id=""),
        _action("99991231T235959000023Z-box", action="create_folder", item_id="later-box",
                parent_id="", name="Box"),
        _action("99991231T235959000040Z-crossa", action="create_folder", item_id="cross-a",
                parent_id="", name="CrossA"),
        _action("99991231T235959000041Z-aintob", action="move", item_id="cross-a",
                parent_id="", new_parent_id="cross-b"),
        _action("99991231T235959000042Z-crossb", action="create_folder", item_id="cross-b",
                parent_id="", name="CrossB"),
        _action("99991231T235959000043Z-bintoa", action="move", item_id="cross-b",
                parent_id="", new_parent_id="cross-a"),
        _action("99991231T235959000050Z-nameda", action="create_folder", item_id="named-a",
                parent_id="", name="NamedA"),
        _action("99991231T235959000051Z-into-namedb", action="move", item_id="named-a",
                parent_id="", new_parent_id="named-b"),
        _action("99991231T235959000052Z-renamea", action="rename", item_id="named-a",
                name="RenamedA"),
        _action("99991231T235959000053Z-namedb", action="create_folder", item_id="named-b",
                parent_id="", name="NamedB"),
        _action("99991231T235959000060Z-skew0", action="create_folder", item_id="skew-0",
                parent_id="", name="Skew0"),
        _action("99991231T235959000061Z-skew1", action="create_folder", item_id="skew-1",
                parent_id="", name="Skew1"),
        _action("99991231T235959000070Z-loopc", action="create_folder", item_id="loop-c",
                parent_id="", name="LoopC"),
        _action("99991231T235959000071Z-loopa", action="create_folder", item_id="loop-a",
                parent_id="loop-c", name="LoopA"),
        _action("99991231T235959000072Z-aintob", action="move", item_id="loop-a",
                parent_id="loop-c", new_parent_id="loop-b"),
        _action("99991231T235959000073Z-cintoa", action="move", item_id="loop-c",
                parent_id="", new_parent_id="loop-a"),
        _action("99991231T235959000074Z-loopb", action="create_folder", item_id="loop-b",
                parent_id="", name="LoopB"),
        _action("99991231T235959000080Z-nesta", action="move", item_id="nest-a",
                parent_id="", new_parent_id="nest-b"),
        _action("99991231T235959000081Z-nestb", action="create_folder", item_id="nest-b",
                parent_id="nest-c", name="NestB"),
        _action("99991231T235959000082Z-bintoa", action="move", item_id="nest-b",
                parent_id="nest-c", new_parent_id="nest-a"),
        _action("99991231T235959000083Z-createa", action="create_folder", item_id="nest-a",
                parent_id="", name="NestA"),
        _action("99991231T235959000084Z-createc", action="create_folder", item_id="nest-c",
                parent_id="", name="NestC"),
    ]
    expected_items = {
        "A": {"parent_id": "B", "name": "A"},
        "B": {"parent_id": "", "name": "B"},
        "early-child": {"parent_id": "late-parent", "name": "Early"},
        "late-parent": {"parent_id": "", "name": "Late"},
        "stay-root": {"parent_id": "", "name": "Stay"},
        "later-box": {"parent_id": "", "name": "Box"},
        "cross-a": {"parent_id": "cross-b", "name": "CrossA"},
        "cross-b": {"parent_id": "", "name": "CrossB"},
        "named-a": {"parent_id": "named-b", "name": "RenamedA"},
        "named-b": {"parent_id": "", "name": "NamedB"},
        "skew-0": {"parent_id": "", "name": "Skew0"},
        "skew-1": {"parent_id": "", "name": "Skew1"},
        "loop-a": {"parent_id": "loop-b", "name": "LoopA"},
        "loop-b": {"parent_id": "", "name": "LoopB"},
        "loop-c": {"parent_id": "loop-a", "name": "LoopC"},
        "nest-a": {"parent_id": "", "name": "NestA"},
        "nest-b": {"parent_id": "nest-a", "name": "NestB"},
        "nest-c": {"parent_id": "", "name": "NestC"},
    }
    expected_activity = {
        "20260101T000000000003Z-movea": (True, ""),
        "20260101T000000000004Z-moveb": (False, "loop"),
        "99991231T235959000021Z-intobox": (False, "superseded"),
        "99991231T235959000022Z-toroot": (True, ""),
        "99991231T235959000041Z-aintob": (True, ""),
        "99991231T235959000043Z-bintoa": (False, "loop"),
        "99991231T235959000051Z-into-namedb": (True, ""),
        "99991231T235959000052Z-renamea": (True, ""),
        "99991231T235959000072Z-aintob": (True, ""),
        "99991231T235959000073Z-cintoa": (True, ""),
        "99991231T235959000080Z-nesta": (False, "superseded"),
        "99991231T235959000082Z-bintoa": (True, ""),
    }
    baseline = None
    orders = [list(actions)]
    orders.append(list(reversed(actions)))
    # Distinct shuffles of the full set without exploding CI: rotate and interleave.
    rotated = actions[7:] + actions[:7]
    orders.append(rotated)
    odds = actions[1::2]
    evens = actions[::2]
    orders.append(odds + evens)
    orders.append(evens + odds)
    for index, sample in enumerate(itertools.islice(
            itertools.permutations(actions[:6]), 24)):
        orders.append(list(sample) + actions[6:])
        if index >= 11:
            break
    for order in orders:
        items, activity = replay(order)
        fingerprint = _tree_fingerprint(items, activity)
        if baseline is None:
            baseline = fingerprint
            for item_id, want in expected_items.items():
                node = items.get(item_id)
                require(isinstance(node, dict), f"replay dropped {item_id}")
                require(node["parent_id"] == want["parent_id"] and node["name"] == want["name"],
                        f"replay misplaced {item_id}: {node}")
            events = {row["action_id"]: row for row in activity}
            for action_id, (applied, reason) in expected_activity.items():
                row = events.get(action_id) or {}
                require(row.get("applied") is applied and row.get("reason") == reason,
                        f"replay outcome for {action_id} was {row}")
        else:
            require(fingerprint == baseline,
                    "replay produced a different tree for another arrival order")
    minted = {mint_action_id("z") for _ in range(8)}
    require(len(minted) == 8 and all(item > "z" and len(item) <= 128 for item in minted),
            "action ids after a shared high id were not unique and bounded")
    print(f"replay order independence held across {len(orders)} arrival orders", flush=True)


def _listed(items, parent_id=""):
    rows = []
    for node in items.values():
        if shown_parent(node) == parent_id and not node.get("trashed"):
            # Hidden when an ancestor is trashed, matching folder list.
            current = shown_parent(node)
            visible = True
            seen = set()
            while current:
                if current in seen:
                    visible = False
                    break
                seen.add(current)
                ancestor = items.get(current)
                if ancestor is None or ancestor.get("trashed"):
                    visible = False
                    break
                current = shown_parent(ancestor)
            if visible:
                rows.append(node["id"])
    rows.sort()
    return rows


def prove_trash_order_independence():
    """Trash, restore, move, and delete forever replay the same in any arrival order."""
    conflict = [
        _action("20260301T000000000001Z-box", action="create_folder", item_id="box",
                parent_id="", name="Box"),
        _action("20260301T000000000002Z-note", action="add_file", item_id="note",
                parent_id="box", name="note.txt"),
        _action("20260301T000000000003Z-trash", action="trash", item_id="note",
                parent_id="box", name="note.txt"),
        _action("20260301T000000000004Z-restore", action="restore", item_id="note",
                parent_id="box", name="note.txt"),
        _action("20260301T000000000005Z-move", action="move", item_id="note",
                parent_id="box", new_parent_id=""),
        _action("20260301T000000000006Z-purge", action="delete_forever", item_id="note",
                parent_id="", name="note.txt"),
    ]
    root_restore = [
        _action("20260301T000000000011Z-bin", action="create_folder", item_id="bin",
                parent_id="", name="Bin"),
        _action("20260301T000000000012Z-doc", action="add_file", item_id="doc",
                parent_id="bin", name="doc.txt"),
        _action("20260301T000000000013Z-trashdoc", action="trash", item_id="doc",
                parent_id="bin", name="doc.txt"),
        _action("20260301T000000000014Z-trashbin", action="trash", item_id="bin",
                parent_id="", name="Bin"),
        _action("20260301T000000000015Z-restoredoc", action="restore", item_id="doc",
                parent_id="bin", name="doc.txt"),
        _action("20260301T000000000016Z-restorebin", action="restore", item_id="bin",
                parent_id="", name="Bin"),
        _action("20260301T000000000017Z-trashdoc2", action="trash", item_id="doc",
                parent_id="bin", name="doc.txt"),
        _action("20260301T000000000018Z-restoredoc2", action="restore", item_id="doc",
                parent_id="bin", name="doc.txt"),
    ]
    nested_restore = [
        _action("20260301T000000000031Z-outer", action="create_folder", item_id="outer",
                parent_id="", name="Outer"),
        _action("20260301T000000000032Z-inner", action="create_folder", item_id="inner",
                parent_id="outer", name="Inner"),
        _action("20260301T000000000033Z-deep", action="add_file", item_id="deep",
                parent_id="inner", name="deep.txt"),
        _action("20260301T000000000034Z-trashdeep", action="trash", item_id="deep",
                parent_id="inner", name="deep.txt"),
        _action("20260301T000000000035Z-trashouter", action="trash", item_id="outer",
                parent_id="", name="Outer"),
        _action("20260301T000000000036Z-restoredeep", action="restore", item_id="deep",
                parent_id="inner", name="deep.txt"),
    ]
    detached_move = [
        _action("20260301T000000000041Z-outer", action="create_folder", item_id="move-outer",
                parent_id="", name="MoveOuter"),
        _action("20260301T000000000042Z-inner", action="create_folder", item_id="move-inner",
                parent_id="move-outer", name="MoveInner"),
        _action("20260301T000000000043Z-trashouter", action="trash", item_id="move-outer",
                parent_id="", name="MoveOuter"),
        _action("20260301T000000000044Z-restoreinner", action="restore", item_id="move-inner",
                parent_id="move-outer", name="MoveInner"),
        _action("20260301T000000000045Z-restoreouter", action="restore", item_id="move-outer",
                parent_id="", name="MoveOuter"),
        _action("20260301T000000000046Z-moveouter", action="move", item_id="move-outer",
                parent_id="", new_parent_id="move-inner"),
    ]
    folder_purge = [
        _action("20260301T000000000021Z-nest", action="create_folder", item_id="nest",
                parent_id="", name="Nest"),
        _action("20260301T000000000022Z-leaf", action="add_file", item_id="leaf",
                parent_id="nest", name="leaf.txt"),
        _action("20260301T000000000023Z-trashnest", action="trash", item_id="nest",
                parent_id="", name="Nest"),
        _action("20260301T000000000024Z-purgenest", action="delete_forever", item_id="nest",
                parent_id="", name="Nest"),
    ]

    def orders_for(actions):
        found = [list(actions), list(reversed(actions))]
        found.append(actions[1:] + actions[:1])
        found.append(actions[::2] + actions[1::2])
        found.append(actions[1::2] + actions[::2])
        for sample in itertools.islice(itertools.permutations(actions), 12):
            found.append(list(sample))
        return found

    for label, actions, check in (
        ("conflict", conflict, "gone"),
        ("root-restore", root_restore, "root"),
        ("nested-restore", nested_restore, "nested"),
        ("detached-move", detached_move, "move"),
        ("folder-purge", folder_purge, "purged"),
    ):
        baseline = None
        for order in orders_for(actions):
            items, activity = replay(order)
            fingerprint = _tree_fingerprint(items, activity)
            if baseline is None:
                baseline = fingerprint
                if check == "gone":
                    require("note" not in items and "box" in items,
                            "conflicting trash set did not delete the file and keep the folder")
                    require(_listed(items) == ["box"],
                            "conflicting trash set listed the wrong root")
                elif check == "root":
                    doc = items.get("doc") or {}
                    require(doc.get("detached") is True and doc.get("trashed") is False,
                            "restore with a gone parent did not detach the file to the root")
                    require(_listed(items) == ["bin", "doc"],
                            "restored file did not stay at the root after the folder returned")
                    require(_listed(items, "bin") == [],
                            "restoring the folder moved the file back")
                    require(_listed(items) == ["bin", "doc"],
                            "a second trash and restore moved the file back into the folder")
                elif check == "nested":
                    deep = items.get("deep") or {}
                    require(deep.get("detached") is True and deep.get("trashed") is False,
                            "restore under a trashed ancestor did not detach the file to the root")
                    require("deep" in _listed(items),
                            "restore under a trashed ancestor left the file hidden")
                elif check == "move":
                    outer = items.get("move-outer") or {}
                    inner = items.get("move-inner") or {}
                    require(inner.get("detached") is True and outer.get("parent_id") == "move-inner",
                            "move into a folder restored to the root was treated as a loop")
                    events = {row["action_id"]: row for row in activity}
                    moved = events.get("20260301T000000000046Z-moveouter") or {}
                    require(moved.get("applied") is True,
                            "detached folder move was not applied")
                else:
                    require("nest" not in items and "leaf" not in items,
                            "folder delete forever left the folder or its file")
            else:
                require(fingerprint == baseline,
                        f"trash replay changed for another arrival order ({label})")
        print(f"trash {label} order independence held", flush=True)


def measure_attached_files(list_cmd, database):
    """Count live and trashed files and their version bytes for the 16 MiB list note."""
    files = []
    seen = set()

    def walk(current, parent):
        args = ["folder", "list", "--db", current]
        if parent:
            args.extend(["--parent", parent])
        listing = list_cmd(args)
        linked = listing.get("linked_database")
        child_db = linked if isinstance(linked, str) and linked else current
        for row in listing.get("items") or []:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue
            if row.get("kind") == "folder":
                walk(child_db, row["id"])
            elif row.get("kind") == "file" and row["id"] not in seen:
                seen.add(row["id"])
                files.append((child_db, row["id"]))

    walk(database, "")
    trash = list_cmd(["trash", "list", "--db", database])
    for row in trash.get("items") or []:
        if isinstance(row, dict) and row.get("kind") == "file" and isinstance(row.get("id"), str):
            if row["id"] not in seen:
                seen.add(row["id"])
                files.append((database, row["id"]))
    versions = 0
    total = 0
    for file_db, file_id in files:
        listed = list_cmd(["version", "list", file_id, "--db", file_db])
        rows = listed.get("items") if isinstance(listed.get("items"), list) else []
        for row in rows:
            size = row.get("size") if isinstance(row, dict) else None
            if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
                versions += 1
                total += size
    print(
        f"attached files measured: {len(files)} files, {versions} versions, {total} bytes "
        f"(cloud attachment list limit 16777216 bytes)",
        flush=True,
    )
    return len(files), versions, total


def _ids(listing):
    rows = listing.get("items") if isinstance(listing.get("items"), list) else []
    return sorted(
        row.get("id") for row in rows
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    )


def prove_trash(lastdb_env, database, *, second_list):
    """Trash, restore in place or at the root, folder trash, and delete forever."""
    folder = Path(os.environ.get("TMPDIR") or "/tmp") / "lastdrive-trash"
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "trash.txt"
    source.write_bytes(b"trash-proof\n")

    box = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "TrashBox",
    ]).get("folder") or {}
    box_id = box.get("id")
    require(isinstance(box_id, str) and box_id, "trash proof folder create returned no id")
    added = app_json(lastdb_env, [
        "file", "add", "--db", database, "--path", str(source),
        "--parent", box_id, "--name", "inplace.txt",
    ]).get("file") or {}
    file_id = added.get("id")
    require(isinstance(file_id, str) and file_id, "trash proof file add returned no id")

    app_json(lastdb_env, ["trash", "put", "--db", database, "--item", file_id])
    inside = app_json(lastdb_env, ["folder", "list", "--db", database, "--parent", box_id])
    require(file_id not in _ids(inside), "trashed file stayed in the folder listing")
    trashed = app_json(lastdb_env, ["trash", "list", "--db", database])
    require(file_id in _ids(trashed), "trash list did not show the trashed file")
    wait_second(
        second_list, ["trash", "list", "--db", database],
        lambda body: file_id in _ids(body),
        "the second device did not list the trashed file")
    wait_second(
        second_list, ["folder", "list", "--db", database, "--parent", box_id],
        lambda body: file_id not in _ids(body),
        "the second device still listed the trashed file")

    refused = lastdb_env([
        "dev", "exec", "owner", "--", "lastdb", "app", "run", "lastdrive",
        "lastdrive", "--json", "trash", "purge", "--db", database, "--item", box_id,
    ], timeout=60, expect=None)
    require(refused.returncode != 0, "purge of a live folder was not refused")
    require("not in trash" in (refused.stderr or ""),
            "purge of a live item did not say it is not in trash")

    restored = app_json(lastdb_env, [
        "trash", "restore", "--db", database, "--item", file_id,
    ]).get("item") or {}
    require(restored.get("parent_id") == box_id, "restore in place left the original folder")
    inside = app_json(lastdb_env, ["folder", "list", "--db", database, "--parent", box_id])
    require(file_id in _ids(inside), "restored file did not return to its folder")
    wait_second(
        second_list, ["folder", "list", "--db", database, "--parent", box_id],
        lambda body: file_id in _ids(body),
        "the second device did not see the restored file in its folder")

    app_json(lastdb_env, ["trash", "put", "--db", database, "--item", file_id])
    app_json(lastdb_env, ["trash", "put", "--db", database, "--item", box_id])
    root_restore = app_json(lastdb_env, [
        "trash", "restore", "--db", database, "--item", file_id,
    ]).get("item") or {}
    require(root_restore.get("parent_id") == "",
            "restore with a trashed parent did not show the file at the drive root")
    root = app_json(lastdb_env, ["folder", "list", "--db", database])
    require(file_id in _ids(root), "restored file was not listed at the drive root")
    wait_second(
        second_list, ["folder", "list", "--db", database],
        lambda body: file_id in _ids(body),
        "the second device did not list the file restored to the drive root")
    app_json(lastdb_env, ["trash", "restore", "--db", database, "--item", box_id])
    inside = app_json(lastdb_env, ["folder", "list", "--db", database, "--parent", box_id])
    require(file_id not in _ids(inside),
            "restoring the folder moved the file back out of the drive root")
    root = app_json(lastdb_env, ["folder", "list", "--db", database])
    require(file_id in _ids(root) and box_id in _ids(root),
            "folder restore did not leave the file at the drive root")

    nest = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "TrashNest",
    ]).get("folder") or {}
    nest_id = nest.get("id")
    require(isinstance(nest_id, str) and nest_id, "folder trash proof create returned no id")
    leaf = app_json(lastdb_env, [
        "file", "add", "--db", database, "--path", str(source),
        "--parent", nest_id, "--name", "nested.txt",
    ]).get("file") or {}
    leaf_id = leaf.get("id")
    require(isinstance(leaf_id, str) and leaf_id, "folder trash proof file add returned no id")
    app_json(lastdb_env, ["trash", "put", "--db", database, "--item", nest_id])
    root = app_json(lastdb_env, ["folder", "list", "--db", database])
    require(nest_id not in _ids(root), "trashed folder stayed in the root listing")
    app_json(lastdb_env, ["trash", "restore", "--db", database, "--item", nest_id])
    inside = app_json(lastdb_env, ["folder", "list", "--db", database, "--parent", nest_id])
    require(leaf_id in _ids(inside), "folder restore did not bring its file back")
    wait_second(
        second_list, ["folder", "list", "--db", database, "--parent", nest_id],
        lambda body: leaf_id in _ids(body),
        "the second device did not see the file after the folder was restored")

    app_json(lastdb_env, ["trash", "put", "--db", database, "--item", nest_id])
    purged = app_json(lastdb_env, ["trash", "purge", "--db", database, "--item", nest_id])
    removed = purged.get("removed") if isinstance(purged.get("removed"), list) else []
    require(nest_id in removed and leaf_id in removed,
            "folder delete forever did not remove the folder and its file")
    root = app_json(lastdb_env, ["folder", "list", "--db", database])
    require(nest_id not in _ids(root), "purged folder stayed in the owner listing")

    app_json(lastdb_env, ["trash", "put", "--db", database, "--item", file_id])
    app_json(lastdb_env, ["trash", "purge", "--db", database, "--item", file_id])
    root = app_json(lastdb_env, ["folder", "list", "--db", database])
    require(file_id not in _ids(root), "purged file stayed in the owner listing")

    def second_gone():
        try:
            listing = second_list(["folder", "list", "--db", database])
            nested = second_list(["trash", "list", "--db", database])
        except ProofError:
            return None
        if file_id in _ids(listing) or nest_id in _ids(listing):
            return None
        if file_id in _ids(nested) or nest_id in _ids(nested):
            return None
        return listing

    poll_until(time.monotonic() + 60, second_gone,
               "the second device still listed a file after trash and delete forever")
    print("trash, restore, and delete forever matched on both devices", flush=True)


def _synthetic_pdf(label):
    """A small synthetic PDF whose bytes include a unique label."""
    return (
        b"%PDF-1.1\n"
        b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>endobj\n"
        b"trailer<< /Root 1 0 R >>\n"
        b"%%EOF\n%" + label.encode("ascii") + b"\n"
    )


def prove_preview_second_device(lastdb_env, database, *, second_open, second_run):
    """Second device lists first, then opens text, image, and PDF with matching hashes."""
    import hashlib
    folder = Path(os.environ.get("TMPDIR") or "/tmp") / "lastdrive-preview"
    folder.mkdir(parents=True, exist_ok=True)
    created = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "Preview",
    ])
    parent = (created.get("folder") or {}).get("id")
    require(isinstance(parent, str) and parent, "preview folder create did not return an id")
    # Fixtures must outsize the listing JSON (which includes base64 thumbnails),
    # matching prove_folder_thumbnails: a large PNG over 64 KiB is enough.
    text_payload = "hello from LastDrive preview\n" * 3000
    image_payload = _synthetic_png(220, 220, 9, compress=0)
    require(len(image_payload) > 65536, "the preview image is not larger than 64 KiB")
    pdf_payload = _synthetic_pdf("preview-page") + (b"%" + b"P" * 80000)
    binary_payload = b"B" * 70000
    samples = [
        ("hello.txt", text_payload.encode("utf-8"), "text"),
        ("photo.png", image_payload, "image"),
        ("page.pdf", pdf_payload, "pdf"),
        ("blob.bin", binary_payload, "binary"),
    ]
    added = {}
    digests = {}
    for name, payload, kind in samples:
        source = folder / name
        source.write_bytes(payload)
        body = app_json(lastdb_env, [
            "file", "add", "--db", database, "--path", str(source),
            "--parent", parent, "--name", name,
        ])
        item = body.get("file") if isinstance(body.get("file"), dict) else {}
        file_id = item.get("id")
        require(isinstance(file_id, str) and file_id, f"file add did not return an id for {name}")
        digest = hashlib.sha256(payload).hexdigest()
        require(item.get("sha256") == digest and item.get("size") == len(payload),
                f"file add did not store size and SHA-256 for {name}")
        added[name] = {"id": file_id, "kind": kind, "payload": payload}
        digests[name] = digest

    def listed_on_second():
        try:
            body = second_open(["folder", "list", "--db", database, "--parent", parent])
        except ProofError:
            return None
        rows = {row.get("name"): row for row in body.get("items") or [] if isinstance(row, dict)}
        if set(rows) != set(added):
            return None
        return body, rows

    listed, rows = poll_until(
        time.monotonic() + 60, listed_on_second,
        "the second device did not list the preview folder")
    listing_json = json.dumps(listed, sort_keys=True)
    require(len(listing_json) < len(image_payload),
            "the second-device listing was as large as the image it named")
    require(len(listing_json) < len(pdf_payload),
            "the second-device listing was as large as the PDF it named")
    require(len(listing_json) < len(binary_payload),
            "the second-device listing was as large as the binary it named")
    for name in ("hello.txt", "photo.png", "page.pdf", "blob.bin"):
        require(rows[name].get("id") == added[name]["id"],
                f"the second device listed the wrong id for {name}")
        _require_thumbnail(rows[name], f"second-device thumbnail for {name}")
    print("second device listed preview names before downloading files", flush=True)

    text_open = second_open(["file", "open", added["hello.txt"]["id"], "--db", database])
    require(text_open.get("kind") == "text" and text_open.get("text") == text_payload,
            "file open did not return the text contents")
    require(text_open.get("sha256") == digests["hello.txt"],
            "file open text did not match its SHA-256")
    require(text_open.get("media_type", "").startswith("text/"),
            "file open text did not report a text media type")

    image_out = folder / "open-photo.png"
    image_open = second_open([
        "file", "open", added["photo.png"]["id"], "--db", database, "--out", str(image_out),
    ])
    require(image_open.get("kind") == "image" and image_out.read_bytes() == image_payload,
            "file open did not write the image bytes")
    require(image_open.get("sha256") == digests["photo.png"]
            and image_open.get("out") == str(image_out),
            "file open image did not match its SHA-256 or path")

    pdf_out = folder / "open-page.pdf"
    pdf_open = second_open([
        "file", "open", added["page.pdf"]["id"], "--db", database, "--out", str(pdf_out),
    ])
    require(pdf_open.get("kind") == "pdf" and pdf_out.read_bytes() == pdf_payload,
            "file open did not write the PDF bytes")
    require(pdf_open.get("sha256") == digests["page.pdf"]
            and pdf_open.get("media_type") == "application/pdf",
            "file open PDF did not match its SHA-256 or media type")

    missing_out = second_run([
        "app", "run", "lastdrive", "lastdrive", "--json",
        "file", "open", added["photo.png"]["id"], "--db", database,
    ], expect=1)
    require("open an image or PDF with --out" in (missing_out.stderr or ""),
            "file open without --out did not refuse an image")

    refused = second_run([
        "app", "run", "lastdrive", "lastdrive", "--json",
        "file", "open", added["blob.bin"]["id"], "--db", database,
    ], expect=1)
    require("use file get" in (refused.stderr or ""),
            "file open did not refuse a binary with a file get message")
    print("second device opened text, image, and PDF with matching hashes", flush=True)


def _shared_notes_link(items, shared_id):
    require(isinstance(items, list), "folder list did not return items")
    matches = [
        item for item in items
        if isinstance(item, dict) and item.get("name") == "SharedNotes"
    ]
    require(len(matches) == 1, "My Drive did not show exactly one SharedNotes folder")
    link = matches[0]
    require(link.get("kind") == "folder" and link.get("shared") is True,
            "SharedNotes in My Drive is not a shared folder link")
    require(link.get("database_id") == shared_id,
            "SharedNotes FolderLink did not name the shared database")
    require(isinstance(link.get("id"), str) and link.get("id"),
            "SharedNotes FolderLink has no folder id")
    return link


def prove_shared_folder_create(lastdb_env, personal_database, *, second=None):
    """M2-2: shared database plus FolderLink in My Drive on both devices."""
    before = database_snapshot(
        owner_json(lastdb_env, ["db", "list", "--json"]).get("databases"))
    personal = next(
        (row for row in before if row["id"] == personal_database), None)
    require(personal is not None and personal.get("name") == "lastdrive",
            "the personal drive is missing before share create")
    personal_show = app_json(lastdb_env, ["drive", "show"])
    require(personal_show.get("database") == personal_database,
            "drive show did not open the personal drive before share create")
    before_personal_list = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    before_items = before_personal_list.get("items")
    require(isinstance(before_items, list),
            "personal folder list before share create was not a list")
    before_names = sorted(
        item.get("name") for item in before_items if isinstance(item, dict))
    require("SharedNotes" not in before_names,
            "SharedNotes was already in My Drive before share create")

    created_run = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--name", "SharedNotes"],
        timeout=240)
    try:
        created = json.loads(created_run.stdout)
    except ValueError as error:
        raise ProofError("share create did not print JSON") from error
    require(isinstance(created, dict), "share create did not print a JSON object")
    shared_id = created.get("database")
    require(isinstance(shared_id, str) and len(shared_id) == 64,
            "share create did not return a shared database id")
    require(shared_id != personal_database,
            "share create reused the personal drive database")
    require(created.get("drive") == shared_id and created.get("name") == "SharedNotes",
            "share create did not name the shared folder SharedNotes")
    require(created.get("app_id") == "lastdrive",
            "share create did not report the lastdrive app id")
    folder = created.get("folder")
    require(isinstance(folder, dict) and folder.get("kind") == "folder"
            and folder.get("name") == "SharedNotes"
            and folder.get("parent_id") == "",
            "share create did not write a root create_folder named SharedNotes")
    require(isinstance(created.get("action_id"), str) and created.get("action_id"),
            "share create returned no action id")
    link = created.get("link") if isinstance(created.get("link"), dict) else {}
    link_folder = link.get("folder") if isinstance(link.get("folder"), dict) else {}
    require(link_folder.get("kind") == "folder"
            and link_folder.get("name") == "SharedNotes"
            and link_folder.get("parent_id") == "",
            "share create did not place SharedNotes at the personal drive root")
    require(link.get("database_id") == shared_id,
            "share create FolderLink did not name the shared database")
    require(isinstance(link.get("action_id"), str) and link.get("action_id"),
            "share create returned no personal create_folder action id")
    require(created.get("personal", {}).get("database") == personal_database,
            "share create did not leave the personal drive id unchanged")

    after = database_snapshot(
        owner_json(lastdb_env, ["db", "list", "--json"]).get("databases"))
    require(any(row["id"] == shared_id and row.get("name") == "SharedNotes"
                for row in after),
            "People did not create a database named SharedNotes")
    require([row for row in after if row["id"] != shared_id] == before,
            "share create changed a database other than the new shared folder")

    listed = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
    items = listed.get("items")
    require(isinstance(items, list) and len(items) == 1,
            "the shared folder root did not list exactly one item")
    require(items[0].get("id") == folder["id"]
            and items[0].get("name") == "SharedNotes"
            and items[0].get("kind") == "folder",
            "the shared folder root did not show the seeded folder")

    after_personal = app_json(lastdb_env, ["drive", "show"])
    require(after_personal.get("database") == personal_database
            and after_personal.get("name") == "lastdrive",
            "share create changed the personal drive")
    after_personal_list = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    after_items = after_personal_list.get("items")
    owner_link = _shared_notes_link(after_items, shared_id)
    require(owner_link.get("id") == link_folder.get("id"),
            "My Drive FolderLink id did not match share create")
    kept = [
        item for item in after_items
        if isinstance(item, dict) and item.get("name") != "SharedNotes"
    ]
    require(kept == before_items,
            "share create changed an existing personal folder")

    followed = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", owner_link["id"],
    ])
    require(followed.get("linked_database") == shared_id,
            "listing SharedNotes did not follow the FolderLink")
    require(followed.get("items") == items,
            "listing SharedNotes did not show the shared database root")
    mover = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "StayPersonal",
    ]).get("folder") or {}
    mover_id = mover.get("id")
    require(isinstance(mover_id, str) and mover_id,
            "personal folder create returned no id")
    refused_move = lastdb_env([
        "dev", "exec", "owner", "--", "lastdb", "app", "run", "lastdrive",
        "lastdrive", "--json", "action", "write",
        "--db", personal_database, "--drive", personal_database,
        "--action", "move", "--item", mover_id, "--kind", "folder",
        "--parent", "", "--new-parent", owner_link["id"],
    ], timeout=60, expect=None)
    require(refused_move.returncode != 0,
            "a move into the SharedNotes FolderLink was not refused")
    require("write inside a shared folder" in (refused_move.stderr or ""),
            "a move into SharedNotes did not refuse the FolderLink parent")
    refused_create = lastdb_env([
        "dev", "exec", "owner", "--", "lastdb", "app", "run", "lastdrive",
        "lastdrive", "--json", "folder", "create",
        "--db", personal_database, "--name", "InsideLink",
        "--parent", owner_link["id"],
    ], timeout=60, expect=None)
    require(refused_create.returncode != 0,
            "folder create inside the SharedNotes FolderLink was not refused")
    after_refuse = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    require(mover_id in _ids(after_refuse),
            "the refused move removed StayPersonal from My Drive")
    print("People created one shared folder; My Drive shows the FolderLink",
          flush=True)

    if second is None:
        return
    deadline = time.monotonic() + 60

    def second_ready():
        try:
            listed_second = second(["folder", "list", "--db", personal_database])
        except ProofError:
            return None
        try:
            link_second = _shared_notes_link(listed_second.get("items"), shared_id)
        except ProofError:
            return None
        return link_second

    second_link = poll_until(
        deadline, second_ready,
        "the second device did not show SharedNotes in My Drive")
    require(second_link.get("id") == owner_link.get("id"),
            "the second device FolderLink id did not match the owner's")
    print("SharedNotes appeared in My Drive on both devices",
          flush=True)


def _share_me_link(items, shared_id):
    require(isinstance(items, list), "My Drive listing was not a list")
    link = next(
        (item for item in items
         if isinstance(item, dict) and item.get("name") == "ShareMe (shared)"
         and item.get("kind") == "folder" and item.get("shared") is True
         and item.get("database_id") == shared_id),
        None)
    require(link is not None, "My Drive did not show ShareMe (shared) as a FolderLink")
    require(isinstance(link.get("id"), str) and link.get("id"),
            "ShareMe (shared) FolderLink has no folder id")
    return link


def prove_share_existing_folder(lastdb_env, personal_database, *, second=None):
    """M2-3: copy a live personal folder with versions into a shared database."""
    folder = Path(os.environ.get("TMPDIR") or "/tmp") / "lastdrive-share-existing"
    folder.mkdir(parents=True, exist_ok=True)
    first = folder / "note-v1.txt"
    second_bytes = folder / "note-v2.txt"
    third = folder / "note-v3.txt"
    first.write_bytes(b"share-existing-v1\n")
    second_bytes.write_bytes(b"share-existing-v2\n")
    third.write_bytes(b"share-existing-v3\n")
    trash_source = folder / "gone.txt"
    trash_source.write_bytes(b"stay-in-private-trash\n")

    before_personal = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    before_root = before_personal.get("items")
    require(isinstance(before_root, list),
            "personal folder list before share --folder was not a list")
    before_trash = app_json(lastdb_env, ["trash", "list", "--db", personal_database])
    before_trash_ids = _ids(before_trash)

    root = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "ShareMe",
    ]).get("folder") or {}
    root_id = root.get("id")
    require(isinstance(root_id, str) and root_id,
            "share-existing folder create returned no id")
    child = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "Child",
        "--parent", root_id,
    ]).get("folder") or {}
    child_id = child.get("id")
    require(isinstance(child_id, str) and child_id,
            "share-existing child folder create returned no id")
    added = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(first),
        "--parent", child_id, "--name", "note.txt",
    ]).get("file") or {}
    file_id = added.get("id")
    require(isinstance(file_id, str) and file_id,
            "share-existing file add returned no id")
    app_json(lastdb_env, [
        "file", "replace", file_id, "--db", personal_database,
        "--path", str(second_bytes),
    ])
    app_json(lastdb_env, [
        "file", "replace", file_id, "--db", personal_database,
        "--path", str(third),
    ])
    versions = app_json(lastdb_env, ["version", "list", file_id, "--db", personal_database])
    version_items = versions.get("items")
    require(isinstance(version_items, list) and len(version_items) == 3,
            "share-existing file did not keep three published versions")
    require(all(item.get("media_type") == "text/plain" for item in version_items),
            "share-existing note.txt versions were not stored as text/plain")
    app_json(lastdb_env, [
        "action", "write", "--db", personal_database, "--drive", personal_database,
        "--action", "rename", "--item", file_id, "--kind", "file",
        "--parent", child_id, "--name", "note.bin",
    ])
    renamed = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", child_id,
    ])
    require(any(isinstance(item, dict) and item.get("id") == file_id
                and item.get("name") == "note.bin" for item in renamed.get("items") or []),
            "renaming note.txt to note.bin before sharing failed")
    versions = app_json(lastdb_env, ["version", "list", file_id, "--db", personal_database])
    version_items = versions.get("items")
    require(isinstance(version_items, list) and len(version_items) == 3,
            "renaming note.txt dropped published versions")
    require(all(item.get("media_type") == "text/plain" for item in version_items),
            "renaming note.txt to note.bin changed the stored media type")
    trashed = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(trash_source),
        "--parent", root_id, "--name", "gone.txt",
    ]).get("file") or {}
    trash_id = trashed.get("id")
    require(isinstance(trash_id, str) and trash_id,
            "share-existing trash file add returned no id")
    app_json(lastdb_env, ["trash", "put", "--db", personal_database, "--item", trash_id])
    private_before = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database, "--parent", root_id])
    private_before_ids = _ids(private_before)
    require(trash_id not in private_before_ids,
            "trashed file stayed visible under ShareMe before sharing")
    trash_after_put = app_json(lastdb_env, ["trash", "list", "--db", personal_database])
    require(trash_id in _ids(trash_after_put),
            "trash list did not show the file under ShareMe")

    shared_run = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--folder", root_id],
        timeout=240)
    try:
        shared = json.loads(shared_run.stdout)
    except ValueError as error:
        raise ProofError("share create --folder did not print JSON") from error
    require(isinstance(shared, dict), "share create --folder did not print a JSON object")
    shared_id = shared.get("database")
    require(isinstance(shared_id, str) and len(shared_id) == 64,
            "share create --folder did not return a shared database id")
    require(shared_id != personal_database,
            "share create --folder reused the personal drive database")
    require(shared.get("name") == "ShareMe",
            "share create --folder did not keep the ShareMe database name")
    require(shared.get("folder", {}).get("id") == root_id
            and shared.get("folder", {}).get("name") == "ShareMe",
            "share create --folder did not seed the shared root from ShareMe")
    link = shared.get("link") if isinstance(shared.get("link"), dict) else {}
    link_folder = link.get("folder") if isinstance(link.get("folder"), dict) else {}
    require(link_folder.get("name") == "ShareMe (shared)"
            and link_folder.get("parent_id") == "",
            "share create --folder did not name the root link ShareMe (shared)")
    require(link.get("database_id") == shared_id,
            "share create --folder FolderLink did not name the shared database")
    copied = shared.get("copied")
    require(isinstance(copied, list) and len(copied) == 3,
            "share create --folder did not report three copied versions")

    private_root = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database, "--parent", root_id])
    require(_ids(private_root) == private_before_ids,
            "share create --folder changed the private ShareMe listing")
    trash_after = app_json(lastdb_env, ["trash", "list", "--db", personal_database])
    require(trash_id in _ids(trash_after),
            "share create --folder removed the private trashed file")
    require(set(_ids(trash_after)) >= set(before_trash_ids) | {trash_id},
            "share create --folder changed unrelated trash")

    shared_root = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
    shared_root_items = shared_root.get("items")
    require(isinstance(shared_root_items, list) and len(shared_root_items) == 1,
            "the shared ShareMe database root did not list exactly one folder")
    require(shared_root_items[0].get("id") == root_id
            and shared_root_items[0].get("name") == "ShareMe",
            "the shared database root did not show the copied ShareMe folder")
    shared_inside = app_json(lastdb_env, [
        "folder", "list", "--db", shared_id, "--parent", root_id,
    ])
    require(child_id in _ids(shared_inside) and trash_id not in _ids(shared_inside),
            "the shared ShareMe folder did not keep live children only")
    shared_child = app_json(lastdb_env, [
        "folder", "list", "--db", shared_id, "--parent", child_id,
    ])
    require(file_id in _ids(shared_child),
            "the shared Child folder did not contain note.txt")
    shared_versions = app_json(
        lastdb_env, ["version", "list", file_id, "--db", shared_id]).get("items")
    require(isinstance(shared_versions, list) and len(shared_versions) == 3,
            "the shared note.txt did not keep three versions")
    for expected, actual in zip(version_items, shared_versions):
        require(expected.get("version_id") == actual.get("version_id")
                and expected.get("sha256") == actual.get("sha256")
                and expected.get("size") == actual.get("size")
                and expected.get("media_type") == actual.get("media_type")
                and actual.get("media_type") == "text/plain",
                "a shared file version did not match the personal hash or media type")
        out = folder / ("shared-" + actual["version_id"] + ".bin")
        got = app_json(lastdb_env, [
            "version", "get", file_id, actual["version_id"],
            "--db", shared_id, "--out", str(out),
        ])
        require(got.get("sha256") == actual.get("sha256"),
                "downloading a shared version failed the hash check")
        personal_out = folder / ("personal-" + expected["version_id"] + ".bin")
        personal_got = app_json(lastdb_env, [
            "version", "get", file_id, expected["version_id"],
            "--db", personal_database, "--out", str(personal_out),
        ])
        require(personal_got.get("sha256") == expected.get("sha256"),
                "downloading a personal version after share failed the hash check")
    opened = app_json(lastdb_env, ["file", "open", file_id, "--db", shared_id])
    require(opened.get("media_type") == "text/plain",
            "opening a renamed shared note.bin did not keep text/plain")
    search_roots = []
    for key in ("TMPDIR", "XDG_STATE_HOME", "RUNNER_TEMP"):
        value = os.environ.get(key)
        if value:
            search_roots.append(Path(value))
    if not search_roots:
        search_roots.append(Path("/tmp"))
    personal_snap = None
    seen_roots = set()
    versions_roots = []
    for root in search_roots:
        resolved = str(root.resolve()) if root.exists() else str(root)
        if resolved in seen_roots or not root.exists():
            continue
        seen_roots.add(resolved)
        versions_roots.extend(root.rglob("file-versions"))
    for versions_root in versions_roots:
        candidate = versions_root / file_id
        if candidate.is_dir() and (versions_root / shared_id / file_id).is_dir():
            personal_snap = candidate
            break
        if candidate.is_dir() and personal_snap is None:
            personal_snap = candidate
    require(personal_snap is not None and personal_snap.is_dir(),
            "sharing note.bin left no personal snapshot folder")
    pending_id = "pending-personal-replace"
    pending = personal_snap / pending_id
    pending.mkdir()
    (pending / "bytes").write_bytes(b"pending-personal-replace\n")
    app_json(lastdb_env, ["trash", "put", "--db", shared_id, "--item", file_id])
    app_json(lastdb_env, ["trash", "purge", "--db", shared_id, "--item", file_id])
    require(pending.is_dir() and (pending / "bytes").is_file(),
            "purging the shared copy removed a personal replacement snapshot")
    for expected in version_items:
        personal_out = folder / ("personal-after-purge-" + expected["version_id"] + ".txt")
        personal_got = app_json(lastdb_env, [
            "version", "get", file_id, expected["version_id"],
            "--db", personal_database, "--out", str(personal_out),
        ])
        require(personal_got.get("sha256") == expected.get("sha256"),
                "purging the shared copy removed a personal original version")

    after_personal = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    owner_link = _share_me_link(after_personal.get("items"), shared_id)
    require(owner_link.get("id") == link_folder.get("id"),
            "My Drive FolderLink id did not match share create --folder")
    require(any(isinstance(item, dict) and item.get("id") == root_id
                for item in after_personal.get("items") or []),
            "share create --folder removed the private ShareMe folder")
    followed = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", owner_link["id"],
    ])
    require(followed.get("linked_database") == shared_id,
            "listing ShareMe (shared) did not follow the FolderLink")
    require(followed.get("items") == shared_root_items,
            "listing ShareMe (shared) did not show the shared database root")
    print("share create --folder copied ShareMe with matching version hashes",
          flush=True)

    if second is None:
        return
    deadline = time.monotonic() + 60

    def second_ready():
        try:
            listed_second = second(["folder", "list", "--db", personal_database])
        except ProofError:
            return None
        try:
            return _share_me_link(listed_second.get("items"), shared_id)
        except ProofError:
            return None

    second_link = poll_until(
        deadline, second_ready,
        "the second device did not show ShareMe (shared) in My Drive")
    require(second_link.get("id") == owner_link.get("id"),
            "the second device ShareMe FolderLink id did not match the owner's")
    print("ShareMe (shared) appeared in My Drive on both devices",
          flush=True)

    nest = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "Nest",
    ]).get("folder") or {}
    nest_id = nest.get("id")
    require(isinstance(nest_id, str) and nest_id,
            "nested share parent folder create returned no id")
    inner = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "Inner",
        "--parent", nest_id,
    ]).get("folder") or {}
    inner_id = inner.get("id")
    require(isinstance(inner_id, str) and inner_id,
            "nested share folder create returned no id")
    inner_file = folder / "inner.txt"
    inner_file.write_bytes(b"nested-share\n")
    app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(inner_file),
        "--parent", inner_id, "--name", "inner.txt",
    ])
    nested_run = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--folder", inner_id],
        timeout=240)
    try:
        nested = json.loads(nested_run.stdout)
    except ValueError as error:
        raise ProofError("share create --folder for a nested folder did not print JSON") from error
    require(isinstance(nested, dict),
            "share create --folder for a nested folder did not print a JSON object")
    nested_link = nested.get("link") if isinstance(nested.get("link"), dict) else {}
    nested_link_folder = nested_link.get("folder") if isinstance(nested_link.get("folder"), dict) else {}
    require(nested_link_folder.get("name") == "Inner"
            and nested_link_folder.get("parent_id") == "",
            "sharing a nested folder did not place Inner at the personal root")
    nest_after = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database, "--parent", nest_id])
    require(inner_id in _ids(nest_after),
            "sharing a nested folder removed the private Inner folder")
    print("share create --folder copied a nested personal folder", flush=True)

    import hashlib
    kept = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "Kept",
    ]).get("folder") or {}
    kept_id = kept.get("id")
    require(isinstance(kept_id, str) and kept_id,
            "conflict share folder create returned no id")
    base_path = folder / "kept-base.txt"
    left_path = folder / "kept-left.txt"
    right_path = folder / "kept-right.txt"
    base_bytes = b"kept-base\n"
    left_bytes = b"kept-left-edit\n"
    right_bytes = b"kept-right-edit\n"
    base_path.write_bytes(base_bytes)
    left_path.write_bytes(left_bytes)
    right_path.write_bytes(right_bytes)
    added = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(base_path),
        "--parent", kept_id, "--name", "notes.txt",
    ]).get("file") or {}
    notes_id = added.get("id")
    base_version = added.get("version_id")
    require(isinstance(notes_id, str) and notes_id and isinstance(base_version, str) and base_version,
            "conflict share file add returned no id")

    def second_sees_base():
        try:
            listed = second(["version", "list", notes_id, "--db", personal_database])
        except ProofError:
            return None
        rows = listed.get("items") if isinstance(listed.get("items"), list) else []
        if any(isinstance(row, dict) and row.get("version_id") == base_version for row in rows):
            return listed
        return None

    poll_until(time.monotonic() + 60, second_sees_base,
               "the second device did not see the Kept base version")
    left = app_json(lastdb_env, [
        "file", "replace", notes_id, "--db", personal_database,
        "--path", str(left_path), "--version", base_version,
    ])
    right = second([
        "file", "replace", notes_id, "--db", personal_database,
        "--path", str(right_path), "--version", base_version,
    ])
    left_id = (left.get("file") or {}).get("version_id") or left.get("action_id")
    right_id = (right.get("file") or {}).get("version_id") or right.get("action_id")
    require(isinstance(left_id, str) and isinstance(right_id, str) and left_id != right_id,
            "Kept conflict replaces did not return two version ids")
    winner = max(left_id, right_id)
    loser = min(left_id, right_id)
    winner_bytes = left_bytes if winner == left_id else right_bytes
    loser_bytes = right_bytes if winner == left_id else left_bytes
    conflict_id = conflict_item_id(loser)

    def kept_conflict_ready():
        try:
            listed = app_json(lastdb_env, [
                "folder", "list", "--db", personal_database, "--parent", kept_id,
            ])
            other = second(["folder", "list", "--db", personal_database, "--parent", kept_id])
        except ProofError:
            return None
        if listed.get("items") != other.get("items"):
            return None
        ids = _ids(listed)
        if notes_id in ids and conflict_id in ids:
            return listed
        return None

    poll_until(time.monotonic() + 60, kept_conflict_ready,
               "both devices did not show the Kept conflict copy")
    app_json(lastdb_env, [
        "action", "write", "--db", personal_database, "--drive", personal_database,
        "--action", "move", "--item", notes_id, "--kind", "file",
        "--parent", kept_id, "--name", "notes.txt", "--new-parent", "",
    ])
    kept_after_move = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", kept_id,
    ])
    require(conflict_id in _ids(kept_after_move) and notes_id not in _ids(kept_after_move),
            "moving the original out of Kept did not leave the conflict copy")
    kept_run = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--folder", kept_id],
        timeout=240)
    try:
        kept_shared = json.loads(kept_run.stdout)
    except ValueError as error:
        raise ProofError("share create --folder for Kept did not print JSON") from error
    require(isinstance(kept_shared, dict),
            "share create --folder for Kept did not print a JSON object")
    kept_shared_id = kept_shared.get("database")
    require(isinstance(kept_shared_id, str) and len(kept_shared_id) == 64,
            "share create --folder for Kept did not return a shared database id")
    shared_kept = app_json(lastdb_env, [
        "folder", "list", "--db", kept_shared_id, "--parent", kept_id,
    ])
    require(conflict_id in _ids(shared_kept) and notes_id not in _ids(shared_kept),
            "sharing Kept did not keep the conflict copy without the moved original")
    shared_conflict_out = folder / "shared-kept-conflict.txt"
    shared_got = app_json(lastdb_env, [
        "file", "get", conflict_id, "--db", kept_shared_id, "--out", str(shared_conflict_out),
    ])
    require(shared_conflict_out.read_bytes() == loser_bytes
            and shared_got.get("sha256") == hashlib.sha256(loser_bytes).hexdigest(),
            "the shared conflict copy did not keep the losing edit")
    personal_original_out = folder / "personal-kept-original.txt"
    personal_got = app_json(lastdb_env, [
        "file", "get", notes_id, "--db", personal_database, "--out", str(personal_original_out),
    ])
    require(personal_original_out.read_bytes() == winner_bytes
            and personal_got.get("sha256") == hashlib.sha256(winner_bytes).hexdigest(),
            "sharing Kept changed the moved personal original")
    personal_kept_after = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", kept_id,
    ])
    require(conflict_id in _ids(personal_kept_after) and notes_id not in _ids(personal_kept_after),
            "sharing Kept changed the private conflict folder")
    print("share create --folder copied a conflict copy whose original had moved out",
          flush=True)

    named = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "NamedCopy",
    ]).get("folder") or {}
    named_id = named.get("id")
    require(isinstance(named_id, str) and named_id,
            "renamed-conflict share folder create returned no id")
    named_nest = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "Held",
        "--parent", named_id,
    ]).get("folder") or {}
    named_nest_id = named_nest.get("id")
    require(isinstance(named_nest_id, str) and named_nest_id,
            "renamed-conflict nest folder create returned no id")
    named_base = folder / "named-base.txt"
    named_left = folder / "named-left.txt"
    named_right = folder / "named-right.txt"
    named_base.write_bytes(b"named-base\n")
    named_left.write_bytes(b"named-left\n")
    named_right.write_bytes(b"named-right\n")
    named_added = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(named_base),
        "--parent", named_id, "--name", "notes.txt",
    ]).get("file") or {}
    named_notes_id = named_added.get("id")
    named_base_version = named_added.get("version_id")
    require(isinstance(named_notes_id, str) and named_notes_id
            and isinstance(named_base_version, str) and named_base_version,
            "renamed-conflict file add returned no id")

    def named_second_sees_base():
        try:
            listed = second(["version", "list", named_notes_id, "--db", personal_database])
        except ProofError:
            return None
        rows = listed.get("items") if isinstance(listed.get("items"), list) else []
        if any(isinstance(row, dict) and row.get("version_id") == named_base_version for row in rows):
            return listed
        return None

    poll_until(time.monotonic() + 60, named_second_sees_base,
               "the second device did not see the NamedCopy base version")
    named_left_replace = app_json(lastdb_env, [
        "file", "replace", named_notes_id, "--db", personal_database,
        "--path", str(named_left), "--version", named_base_version,
    ])
    named_right_replace = second([
        "file", "replace", named_notes_id, "--db", personal_database,
        "--path", str(named_right), "--version", named_base_version,
    ])
    named_left_vid = (named_left_replace.get("file") or {}).get("version_id") or named_left_replace.get("action_id")
    named_right_vid = (named_right_replace.get("file") or {}).get("version_id") or named_right_replace.get("action_id")
    require(isinstance(named_left_vid, str) and isinstance(named_right_vid, str)
            and named_left_vid != named_right_vid,
            "NamedCopy conflict replaces did not return two version ids")
    named_loser = min(named_left_vid, named_right_vid)
    named_loser_bytes = b"named-right\n" if named_loser == named_right_vid else b"named-left\n"
    named_conflict_id = conflict_item_id(named_loser)

    def named_conflict_ready():
        try:
            listed = app_json(lastdb_env, [
                "folder", "list", "--db", personal_database, "--parent", named_id,
            ])
            other = second(["folder", "list", "--db", personal_database, "--parent", named_id])
        except ProofError:
            return None
        if listed.get("items") != other.get("items"):
            return None
        ids = _ids(listed)
        if named_notes_id in ids and named_conflict_id in ids:
            return listed
        return None

    poll_until(time.monotonic() + 60, named_conflict_ready,
               "both devices did not show the NamedCopy conflict copy")
    app_json(lastdb_env, [
        "action", "write", "--db", personal_database, "--drive", personal_database,
        "--action", "rename", "--item", named_conflict_id, "--kind", "file",
        "--parent", named_id, "--name", "saved-conflict.txt",
    ])
    app_json(lastdb_env, [
        "action", "write", "--db", personal_database, "--drive", personal_database,
        "--action", "move", "--item", named_conflict_id, "--kind", "file",
        "--parent", named_id, "--name", "saved-conflict.txt",
        "--new-parent", named_nest_id,
    ])
    named_held = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", named_nest_id,
    ])
    require(any(isinstance(item, dict) and item.get("id") == named_conflict_id
                and item.get("name") == "saved-conflict.txt"
                for item in named_held.get("items") or []),
            "renaming and moving the NamedCopy conflict copy failed")
    named_run = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--folder", named_id],
        timeout=240)
    try:
        named_shared = json.loads(named_run.stdout)
    except ValueError as error:
        raise ProofError("share create --folder for NamedCopy did not print JSON") from error
    require(isinstance(named_shared, dict),
            "share create --folder for NamedCopy did not print a JSON object")
    named_shared_id = named_shared.get("database")
    require(isinstance(named_shared_id, str) and len(named_shared_id) == 64,
            "share create --folder for NamedCopy did not return a shared database id")
    shared_named_root = app_json(lastdb_env, [
        "folder", "list", "--db", named_shared_id, "--parent", named_id,
    ])
    shared_named_held = app_json(lastdb_env, [
        "folder", "list", "--db", named_shared_id, "--parent", named_nest_id,
    ])
    require(named_notes_id in _ids(shared_named_root)
            and named_conflict_id not in _ids(shared_named_root),
            "sharing NamedCopy left the moved conflict copy at the folder root")
    require(any(isinstance(item, dict) and item.get("id") == named_conflict_id
                and item.get("name") == "saved-conflict.txt"
                for item in shared_named_held.get("items") or []),
            "sharing NamedCopy did not keep the conflict copy's current name and parent")
    named_conflict_out = folder / "shared-named-conflict.txt"
    named_got = app_json(lastdb_env, [
        "file", "get", named_conflict_id, "--db", named_shared_id,
        "--out", str(named_conflict_out),
    ])
    require(named_conflict_out.read_bytes() == named_loser_bytes
            and named_got.get("sha256") == hashlib.sha256(named_loser_bytes).hexdigest(),
            "the shared renamed conflict copy did not keep the losing edit")
    print("share create --folder kept a renamed conflict copy's current name and parent",
          flush=True)

    purged = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "PurgedKeep",
    ]).get("folder") or {}
    purged_id = purged.get("id")
    require(isinstance(purged_id, str) and purged_id,
            "purged-conflict share folder create returned no id")
    purge_base = folder / "purged-base.txt"
    purge_left = folder / "purged-left.txt"
    purge_right = folder / "purged-right.txt"
    purge_base.write_bytes(b"purged-base\n")
    purge_left.write_bytes(b"purged-left\n")
    purge_right.write_bytes(b"purged-right\n")
    purge_added = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(purge_base),
        "--parent", purged_id, "--name", "notes.txt",
    ]).get("file") or {}
    purge_file = purge_added.get("id")
    purge_version = purge_added.get("version_id")
    require(isinstance(purge_file, str) and purge_file
            and isinstance(purge_version, str) and purge_version,
            "purged-conflict file add returned no id")

    def second_sees_purge_base():
        try:
            listed = second(["version", "list", purge_file, "--db", personal_database])
        except ProofError:
            return None
        rows = listed.get("items") if isinstance(listed.get("items"), list) else []
        if any(isinstance(row, dict) and row.get("version_id") == purge_version for row in rows):
            return listed
        return None

    poll_until(time.monotonic() + 60, second_sees_purge_base,
               "the second device did not see the PurgedKeep base version")
    purge_left_run = app_json(lastdb_env, [
        "file", "replace", purge_file, "--db", personal_database,
        "--path", str(purge_left), "--version", purge_version,
    ])
    purge_right_run = second([
        "file", "replace", purge_file, "--db", personal_database,
        "--path", str(purge_right), "--version", purge_version,
    ])
    purge_left_id = (purge_left_run.get("file") or {}).get("version_id") or purge_left_run.get("action_id")
    purge_right_id = (purge_right_run.get("file") or {}).get("version_id") or purge_right_run.get("action_id")
    require(isinstance(purge_left_id, str) and isinstance(purge_right_id, str)
            and purge_left_id != purge_right_id,
            "PurgedKeep conflict replaces did not return two version ids")
    purge_loser = min(purge_left_id, purge_right_id)
    purge_conflict = conflict_item_id(purge_loser)

    def purged_conflict_ready():
        try:
            listed = app_json(lastdb_env, [
                "folder", "list", "--db", personal_database, "--parent", purged_id,
            ])
            other = second(["folder", "list", "--db", personal_database, "--parent", purged_id])
        except ProofError:
            return None
        if listed.get("items") != other.get("items"):
            return None
        ids = _ids(listed)
        if purge_file in ids and purge_conflict in ids:
            return listed
        return None

    poll_until(time.monotonic() + 60, purged_conflict_ready,
               "both devices did not show the PurgedKeep conflict copy")
    app_json(lastdb_env, ["trash", "put", "--db", personal_database, "--item", purge_conflict])
    app_json(lastdb_env, ["trash", "purge", "--db", personal_database, "--item", purge_conflict])
    purged_listing = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", purged_id,
    ])
    require(purge_file in _ids(purged_listing) and purge_conflict not in _ids(purged_listing),
            "purging the conflict copy did not leave the original file")
    purged_run = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--folder", purged_id],
        timeout=240)
    try:
        purged_shared = json.loads(purged_run.stdout)
    except ValueError as error:
        raise ProofError("share create --folder after a purged conflict did not print JSON") from error
    require(isinstance(purged_shared, dict),
            "share create --folder after a purged conflict did not print a JSON object")
    purged_shared_id = purged_shared.get("database")
    require(isinstance(purged_shared_id, str) and len(purged_shared_id) == 64,
            "share create --folder after a purged conflict returned no database id")
    shared_purged = app_json(lastdb_env, [
        "folder", "list", "--db", purged_shared_id, "--parent", purged_id,
    ])
    require(purge_file in _ids(shared_purged) and purge_conflict not in _ids(shared_purged),
            "sharing after a purged conflict recreated the deleted conflict copy")
    print("share create --folder stayed shareable after a purged conflict copy", flush=True)

    held = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "HeldTrash",
    ]).get("folder") or {}
    held_id = held.get("id")
    require(isinstance(held_id, str) and held_id,
            "trashed-conflict share folder create returned no id")
    held_base = folder / "held-base.txt"
    held_left = folder / "held-left.txt"
    held_right = folder / "held-right.txt"
    held_base.write_bytes(b"held-base\n")
    held_left.write_bytes(b"held-left\n")
    held_right.write_bytes(b"held-right\n")
    held_added = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(held_base),
        "--parent", held_id, "--name", "notes.txt",
    ]).get("file") or {}
    held_file = held_added.get("id")
    held_version = held_added.get("version_id")
    require(isinstance(held_file, str) and held_file
            and isinstance(held_version, str) and held_version,
            "trashed-conflict file add returned no id")

    def second_sees_held_base():
        try:
            listed = second(["version", "list", held_file, "--db", personal_database])
        except ProofError:
            return None
        rows = listed.get("items") if isinstance(listed.get("items"), list) else []
        if any(isinstance(row, dict) and row.get("version_id") == held_version for row in rows):
            return listed
        return None

    poll_until(time.monotonic() + 60, second_sees_held_base,
               "the second device did not see the HeldTrash base version")
    held_left_run = app_json(lastdb_env, [
        "file", "replace", held_file, "--db", personal_database,
        "--path", str(held_left), "--version", held_version,
    ])
    held_right_run = second([
        "file", "replace", held_file, "--db", personal_database,
        "--path", str(held_right), "--version", held_version,
    ])
    held_left_id = (held_left_run.get("file") or {}).get("version_id") or held_left_run.get("action_id")
    held_right_id = (held_right_run.get("file") or {}).get("version_id") or held_right_run.get("action_id")
    require(isinstance(held_left_id, str) and isinstance(held_right_id, str)
            and held_left_id != held_right_id,
            "HeldTrash conflict replaces did not return two version ids")
    held_loser = min(held_left_id, held_right_id)
    held_conflict = conflict_item_id(held_loser)

    def held_conflict_ready():
        try:
            listed = app_json(lastdb_env, [
                "folder", "list", "--db", personal_database, "--parent", held_id,
            ])
            other = second(["folder", "list", "--db", personal_database, "--parent", held_id])
        except ProofError:
            return None
        if listed.get("items") != other.get("items"):
            return None
        ids = _ids(listed)
        if held_file in ids and held_conflict in ids:
            return listed
        return None

    poll_until(time.monotonic() + 60, held_conflict_ready,
               "both devices did not show the HeldTrash conflict copy")
    app_json(lastdb_env, ["trash", "put", "--db", personal_database, "--item", held_conflict])
    held_after_trash = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", held_id,
    ])
    require(held_file in _ids(held_after_trash) and held_conflict not in _ids(held_after_trash),
            "trashing the conflict copy did not hide it from HeldTrash")
    held_run = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--folder", held_id],
        timeout=240)
    try:
        held_shared = json.loads(held_run.stdout)
    except ValueError as error:
        raise ProofError("share create --folder with a trashed conflict did not print JSON") from error
    require(isinstance(held_shared, dict),
            "share create --folder with a trashed conflict did not print a JSON object")
    held_shared_id = held_shared.get("database")
    require(isinstance(held_shared_id, str) and len(held_shared_id) == 64,
            "share create --folder with a trashed conflict returned no database id")
    shared_held = app_json(lastdb_env, [
        "folder", "list", "--db", held_shared_id, "--parent", held_id,
    ])
    require(held_file in _ids(shared_held) and held_conflict not in _ids(shared_held),
            "sharing HeldTrash published the trashed conflict copy")
    shared_held_trash = app_json(lastdb_env, ["trash", "list", "--db", held_shared_id])
    require(held_conflict not in _ids(shared_held_trash),
            "sharing HeldTrash placed the private conflict copy in shared trash")
    personal_held_trash = app_json(lastdb_env, ["trash", "list", "--db", personal_database])
    require(held_conflict in _ids(personal_held_trash),
            "sharing HeldTrash removed the private trashed conflict copy")
    print("share create --folder left a trashed conflict copy only in private trash",
          flush=True)

    shared_only = folder / "shared-only.txt"
    shared_only.write_bytes(b"shared-only\n")
    shared_added = app_json(lastdb_env, [
        "file", "add", "--db", held_shared_id, "--path", str(shared_only),
        "--name", "shared-only.txt",
    ]).get("file") or {}
    shared_only_id = shared_added.get("id")
    require(isinstance(shared_only_id, str) and shared_only_id,
            "adding a file directly to the shared database returned no id")
    app_json(lastdb_env, ["trash", "put", "--db", held_shared_id, "--item", shared_only_id])
    app_json(lastdb_env, ["trash", "purge", "--db", held_shared_id, "--item", shared_only_id])
    shared_after_purge = app_json(lastdb_env, ["trash", "list", "--db", held_shared_id])
    require(shared_only_id not in _ids(shared_after_purge),
            "purging a file added in the shared database left it in trash")
    print("a file added in the shared database was purged", flush=True)

    require(second is not None, "retry share proof needs the second device")

    def live_shape(database, parent, tag):
        args = ["folder", "list", "--db", database]
        if parent:
            args.extend(["--parent", parent])
        listed = app_json(lastdb_env, args)
        rows = []
        for item in listed.get("items") or []:
            require(isinstance(item, dict) and isinstance(item.get("id"), str),
                    "folder list returned an item with no id")
            name = item.get("name") if isinstance(item.get("name"), str) else ""
            kind = item.get("kind")
            label = "(conflict)" if "(conflict" in name else name
            if kind == "folder":
                rows.append((label, kind, live_shape(database, item["id"], tag)))
            elif kind == "file":
                out = folder / (tag + "-" + item["id"] + ".bin")
                got = app_json(lastdb_env, [
                    "file", "get", item["id"], "--db", database, "--out", str(out),
                ])
                rows.append((label, kind, got.get("sha256"), out.read_bytes()))
        rows.sort()
        return rows

    def comparable_shape(rows):
        """Conflict copy ids and loser bytes differ across separately made folders."""
        shaped = []
        for row in rows:
            label, kind = row[0], row[1]
            if kind == "folder":
                shaped.append((label, kind, comparable_shape(row[2])))
            elif label == "(conflict)":
                shaped.append((label, kind))
            else:
                shaped.append(row)
        return shaped

    blocker = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "RetryMe (shared)",
    ]).get("folder") or {}
    blocker_id = blocker.get("id")
    require(isinstance(blocker_id, str) and blocker_id,
            "retry blocker folder create returned no id")
    retry_root = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "RetryMe",
    ]).get("folder") or {}
    retry_id = retry_root.get("id")
    require(isinstance(retry_id, str) and retry_id,
            "retry source folder create returned no id")
    keep_path = folder / "retry-keep.txt"
    drop_path = folder / "retry-drop.txt"
    stay_path = folder / "retry-stay.txt"
    keep_bytes = b"retry-keep\n"
    drop_bytes = b"retry-drop-secret\n"
    stay_bytes = b"retry-stay\n"
    keep_path.write_bytes(keep_bytes)
    drop_path.write_bytes(drop_bytes)
    stay_path.write_bytes(stay_bytes)
    nest = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "OldNest",
        "--parent", retry_id,
    ]).get("folder") or {}
    nest_id = nest.get("id")
    require(isinstance(nest_id, str) and nest_id,
            "retry nest folder create returned no id")
    keep_file = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(keep_path),
        "--parent", retry_id, "--name", "keep.txt",
    ]).get("file") or {}
    drop_file = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(drop_path),
        "--parent", retry_id, "--name", "drop.txt",
    ]).get("file") or {}
    stay_file = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(stay_path),
        "--parent", nest_id, "--name", "stay.txt",
    ]).get("file") or {}
    keep_id = keep_file.get("id")
    drop_id = drop_file.get("id")
    stay_id = stay_file.get("id")
    drop_version = drop_file.get("version_id")
    require(isinstance(keep_id, str) and keep_id and isinstance(drop_id, str) and drop_id
            and isinstance(stay_id, str) and stay_id,
            "retry keep/drop/stay file add returned no id")
    require(isinstance(drop_version, str) and drop_version,
            "retry drop file add returned no version id")

    retry_base = folder / "retry-base.txt"
    retry_left = folder / "retry-left.txt"
    retry_right = folder / "retry-right.txt"
    retry_base.write_bytes(b"retry-base\n")
    retry_left.write_bytes(b"retry-left\n")
    retry_right.write_bytes(b"retry-right\n")
    retry_notes = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(retry_base),
        "--parent", retry_id, "--name", "notes.txt",
    ]).get("file") or {}
    retry_notes_id = retry_notes.get("id")
    retry_base_version = retry_notes.get("version_id")
    require(isinstance(retry_notes_id, str) and retry_notes_id
            and isinstance(retry_base_version, str) and retry_base_version,
            "retry notes file add returned no id")

    # Second-device visibility of a folder shared from existing content is already
    # proven on ShareMe above. The retry section only needs a real conflict copy
    # for the owner-side clear-and-recopy check, so wait on the second replace
    # itself and on the owner's listing, not on a second-device re-list.
    retry_left_replace = app_json(lastdb_env, [
        "file", "replace", retry_notes_id, "--db", personal_database,
        "--path", str(retry_left), "--version", retry_base_version,
    ])

    def retry_second_replace():
        try:
            return second([
                "file", "replace", retry_notes_id, "--db", personal_database,
                "--path", str(retry_right), "--version", retry_base_version,
            ])
        except ProofError:
            return None

    retry_right_replace = poll_until(
        time.monotonic() + 60, retry_second_replace,
        "the second device did not replace the RetryMe base version")
    retry_left_vid = (retry_left_replace.get("file") or {}).get("version_id") or retry_left_replace.get("action_id")
    retry_right_vid = (retry_right_replace.get("file") or {}).get("version_id") or retry_right_replace.get("action_id")
    require(isinstance(retry_left_vid, str) and isinstance(retry_right_vid, str)
            and retry_left_vid != retry_right_vid,
            "RetryMe conflict replaces did not return two version ids")
    retry_loser = min(retry_left_vid, retry_right_vid)
    retry_loser_bytes = b"retry-right\n" if retry_loser == retry_right_vid else b"retry-left\n"
    retry_conflict_id = conflict_item_id(retry_loser)

    def retry_owner_conflict_ready():
        try:
            listed = app_json(lastdb_env, [
                "folder", "list", "--db", personal_database, "--parent", retry_id,
            ])
        except ProofError:
            return None
        ids = _ids(listed)
        if retry_notes_id in ids and retry_conflict_id in ids:
            return listed
        return None

    poll_until(time.monotonic() + 60, retry_owner_conflict_ready,
               "the owner did not show the RetryMe conflict copy")
    interrupted = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--folder", retry_id],
        timeout=240, expect=1)
    require("shared link name are already at the personal drive root" in (interrupted.stderr or ""),
            "share create --folder did not stop before the FolderLink when the link name was taken")
    people_dbs = owner_json(lastdb_env, ["db", "list", "--json"]).get("databases")
    require(isinstance(people_dbs, list), "db list after interrupted share was not a list")
    retry_shared_id = None
    for row in people_dbs:
        if isinstance(row, dict) and row.get("name") == "RetryMe" and row.get("id") != personal_database:
            retry_shared_id = row.get("id")
            break
    require(isinstance(retry_shared_id, str) and len(retry_shared_id) == 64,
            "interrupted share create --folder did not leave a RetryMe shared database")
    interrupted_listing = app_json(lastdb_env, [
        "folder", "list", "--db", retry_shared_id, "--parent", retry_id,
    ])
    require(keep_id in _ids(interrupted_listing) and drop_id in _ids(interrupted_listing)
            and nest_id in _ids(interrupted_listing) and retry_notes_id in _ids(interrupted_listing)
            and retry_conflict_id in _ids(interrupted_listing),
            "interrupted share create --folder did not copy the RetryMe files")
    drop_out = folder / "retry-drop-before.txt"
    drop_before = app_json(lastdb_env, [
        "version", "get", drop_id, drop_version, "--db", retry_shared_id,
        "--out", str(drop_out),
    ])
    require(drop_out.read_bytes() == drop_bytes
            and drop_before.get("sha256") == drop_file.get("sha256"),
            "interrupted share create --folder did not copy the drop file bytes")

    app_json(lastdb_env, ["trash", "put", "--db", personal_database, "--item", drop_id])
    app_json(lastdb_env, [
        "action", "write", "--db", personal_database, "--drive", personal_database,
        "--action", "move", "--item", stay_id, "--kind", "file",
        "--parent", nest_id, "--new-parent", retry_id,
    ])
    app_json(lastdb_env, ["trash", "put", "--db", personal_database, "--item", nest_id])
    app_json(lastdb_env, [
        "action", "write", "--db", personal_database, "--drive", personal_database,
        "--action", "move", "--item", retry_notes_id, "--kind", "file",
        "--parent", retry_id, "--name", "notes.txt", "--new-parent", "",
    ])
    app_json(lastdb_env, ["trash", "put", "--db", personal_database, "--item", blocker_id])
    app_json(lastdb_env, ["trash", "purge", "--db", personal_database, "--item", blocker_id])

    clean_root = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "CleanMe",
    ]).get("folder") or {}
    clean_id = clean_root.get("id")
    require(isinstance(clean_id, str) and clean_id,
            "clean source folder create returned no id")
    clean_keep_path = folder / "clean-keep.txt"
    clean_stay_path = folder / "clean-stay.txt"
    clean_keep_path.write_bytes(keep_bytes)
    clean_stay_path.write_bytes(stay_bytes)
    app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(clean_keep_path),
        "--parent", clean_id, "--name", "keep.txt",
    ])
    app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(clean_stay_path),
        "--parent", clean_id, "--name", "stay.txt",
    ])
    clean_base = folder / "clean-base.txt"
    clean_left = folder / "clean-left.txt"
    clean_right = folder / "clean-right.txt"
    clean_base.write_bytes(b"retry-base\n")
    clean_left.write_bytes(b"retry-left\n")
    clean_right.write_bytes(b"retry-right\n")
    clean_notes = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(clean_base),
        "--parent", clean_id, "--name", "notes.txt",
    ]).get("file") or {}
    clean_notes_id = clean_notes.get("id")
    clean_base_version = clean_notes.get("version_id")
    require(isinstance(clean_notes_id, str) and clean_notes_id
            and isinstance(clean_base_version, str) and clean_base_version,
            "clean notes file add returned no id")

    clean_left_replace = app_json(lastdb_env, [
        "file", "replace", clean_notes_id, "--db", personal_database,
        "--path", str(clean_left), "--version", clean_base_version,
    ])

    def clean_second_replace():
        try:
            return second([
                "file", "replace", clean_notes_id, "--db", personal_database,
                "--path", str(clean_right), "--version", clean_base_version,
            ])
        except ProofError:
            return None

    clean_right_replace = poll_until(
        time.monotonic() + 60, clean_second_replace,
        "the second device did not replace the CleanMe base version")
    clean_left_vid = (clean_left_replace.get("file") or {}).get("version_id") or clean_left_replace.get("action_id")
    clean_right_vid = (clean_right_replace.get("file") or {}).get("version_id") or clean_right_replace.get("action_id")
    require(isinstance(clean_left_vid, str) and isinstance(clean_right_vid, str)
            and clean_left_vid != clean_right_vid,
            "CleanMe conflict replaces did not return two version ids")
    clean_loser = min(clean_left_vid, clean_right_vid)
    clean_loser_bytes = b"retry-right\n" if clean_loser == clean_right_vid else b"retry-left\n"
    clean_conflict_id = conflict_item_id(clean_loser)

    def clean_owner_conflict_ready():
        try:
            listed = app_json(lastdb_env, [
                "folder", "list", "--db", personal_database, "--parent", clean_id,
            ])
        except ProofError:
            return None
        ids = _ids(listed)
        if clean_notes_id in ids and clean_conflict_id in ids:
            return listed
        return None

    poll_until(time.monotonic() + 60, clean_owner_conflict_ready,
               "the owner did not show the CleanMe conflict copy")
    app_json(lastdb_env, [
        "action", "write", "--db", personal_database, "--drive", personal_database,
        "--action", "move", "--item", clean_notes_id, "--kind", "file",
        "--parent", clean_id, "--name", "notes.txt", "--new-parent", "",
    ])
    clean_run = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--folder", clean_id],
        timeout=240)
    try:
        clean_body = json.loads(clean_run.stdout)
    except ValueError as error:
        raise ProofError("clean share create --folder did not print JSON") from error
    require(isinstance(clean_body, dict),
            "clean share create --folder did not print a JSON object")
    clean_shared_id = clean_body.get("database")
    require(isinstance(clean_shared_id, str) and len(clean_shared_id) == 64,
            "clean share create --folder did not return a shared database id")

    resumed = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "share", "create", "--folder", retry_id],
        timeout=240)
    try:
        resumed_body = json.loads(resumed.stdout)
    except ValueError as error:
        raise ProofError("retried share create --folder did not print JSON") from error
    require(isinstance(resumed_body, dict),
            "retried share create --folder did not print a JSON object")
    require(resumed_body.get("database") == retry_shared_id,
            "retried share create --folder did not reuse the unfinished shared database")
    retry_live = live_shape(personal_database, retry_id, "retry-live")
    retry_shared = live_shape(retry_shared_id, retry_id, "retry-shared")
    clean_live = live_shape(personal_database, clean_id, "clean-live")
    clean_shared = live_shape(clean_shared_id, clean_id, "clean-shared")
    require(retry_shared == retry_live,
            "retried share create --folder did not match the live private source")
    require(clean_shared == clean_live,
            "clean share create --folder did not match the live private source")
    require(comparable_shape(retry_shared) == comparable_shape(clean_shared),
            "retried share create --folder did not match a clean share of the live source")
    retry_listing = app_json(lastdb_env, [
        "folder", "list", "--db", retry_shared_id, "--parent", retry_id,
    ])
    require(keep_id in _ids(retry_listing) and stay_id in _ids(retry_listing)
            and retry_conflict_id in _ids(retry_listing)
            and drop_id not in _ids(retry_listing) and nest_id not in _ids(retry_listing)
            and retry_notes_id not in _ids(retry_listing),
            "retried share create --folder left an excluded private item visible")
    retry_trash = app_json(lastdb_env, ["trash", "list", "--db", retry_shared_id])
    require(drop_id not in _ids(retry_trash) and nest_id not in _ids(retry_trash)
            and retry_notes_id not in _ids(retry_trash),
            "retried share create --folder left an excluded item in shared trash")
    restore_refused = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "trash", "restore", "--db", retry_shared_id,
         "--item", drop_id],
        timeout=60, expect=1)
    require("no item" in (restore_refused.stderr or "")
            or "not in trash" in (restore_refused.stderr or ""),
            "retried share create --folder left the excluded file restorable")
    version_refused = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "version", "list", drop_id, "--db", retry_shared_id],
        timeout=60, expect=1)
    require("no file" in (version_refused.stderr or ""),
            "retried share create --folder left excluded FileVersions listed")
    get_refused = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "version", "get", drop_id, drop_version,
         "--db", retry_shared_id, "--out", str(folder / "retry-drop-after.txt")],
        timeout=60, expect=1)
    require("no file" in (get_refused.stderr or ""),
            "retried share create --folder left excluded FileVersions downloadable")
    conflict_out = folder / "retry-conflict-shared.txt"
    conflict_got = app_json(lastdb_env, [
        "file", "get", retry_conflict_id, "--db", retry_shared_id, "--out", str(conflict_out),
    ])
    require(conflict_out.read_bytes() == retry_loser_bytes and conflict_got.get("sha256"),
            "retried share create --folder lost the conflict copy bytes")
    clean_conflict_out = folder / "clean-conflict-shared.txt"
    clean_conflict_got = app_json(lastdb_env, [
        "file", "get", clean_conflict_id, "--db", clean_shared_id, "--out", str(clean_conflict_out),
    ])
    require(clean_conflict_out.read_bytes() == clean_loser_bytes
            and clean_conflict_got.get("sha256"),
            "clean share create --folder lost the conflict copy bytes")
    private_drop = app_json(lastdb_env, ["trash", "list", "--db", personal_database])
    require(drop_id in _ids(private_drop),
            "retried share create --folder changed the private trashed file")
    print("retried share create --folder cleared the unfinished database and matched a clean share",
          flush=True)


def prove_file_move_across(lastdb_env, personal_database, *, second=None,
                          shared_id=None, movebox_link=None,
                          notes_id=None, conflict_id=None):
    """Move one file both ways between personal and shared; retry after interrupt."""
    require(second is not None, "cross-database file move proof needs the second device")
    import hashlib

    require(isinstance(shared_id, str) and len(shared_id) == 64,
            "file move proof needs the MoveBox database created before pairing")
    require(isinstance(movebox_link, str) and movebox_link,
            "file move proof needs the MoveBox FolderLink created before pairing")
    require(isinstance(notes_id, str) and notes_id
            and isinstance(conflict_id, str) and conflict_id,
            "file move proof needs the original notes file and its conflict copy")

    def second_movebox():
        try:
            listed = second(["folder", "list", "--db", personal_database])
            link = next(
                (item for item in listed.get("items") or []
                 if isinstance(item, dict) and item.get("id") == movebox_link
                 and item.get("database_id") == shared_id),
                None)
            if link is None:
                return None
            return second([
                "folder", "list", "--db", personal_database, "--parent", movebox_link,
            ])
        except ProofError:
            return None

    folder = Path(os.environ.get("TMPDIR") or "/tmp") / "lastdrive-file-move"
    folder.mkdir(parents=True, exist_ok=True)
    first = folder / "move-v1.txt"
    second_bytes = folder / "move-v2.txt"
    third = folder / "move-v3.txt"
    first.write_bytes(b"move-one\n")
    second_bytes.write_bytes(b"move-two\n")
    third.write_bytes(b"move-three\n")
    added = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(first),
        "--name", "carry.txt",
    ]).get("file") or {}
    file_id = added.get("id")
    require(isinstance(file_id, str) and file_id, "file move source add returned no id")
    app_json(lastdb_env, [
        "file", "replace", file_id, "--db", personal_database, "--path", str(second_bytes),
    ])
    app_json(lastdb_env, [
        "file", "replace", file_id, "--db", personal_database, "--path", str(third),
    ])
    versions_before = app_json(lastdb_env, [
        "version", "list", file_id, "--db", personal_database,
    ]).get("items")
    require(isinstance(versions_before, list) and len(versions_before) == 3,
            "file move source did not keep three published versions")
    require(all(item.get("media_type") == "text/plain" for item in versions_before),
            "file move source versions were not stored as text/plain")

    same_db = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "file", "move", file_id,
         "--db", personal_database, "--to-db", personal_database],
        timeout=60, expect=1)
    require("action write --action move" in (same_db.stderr or ""),
            "file move did not refuse a same-database move")

    moved = app_json(lastdb_env, [
        "file", "move", file_id, "--db", personal_database, "--to-db", shared_id,
    ])
    require(moved.get("dest_database") == shared_id
            and (moved.get("file") or {}).get("id") == file_id
            and (moved.get("file") or {}).get("parent_id") == "",
            "file move into MoveBox did not place the file at the shared root")
    require(isinstance(moved.get("copied"), list) and len(moved.get("copied")) == 3,
            "file move into MoveBox did not report three copied versions")
    personal_root = app_json(lastdb_env, ["folder", "list", "--db", personal_database])
    require(file_id not in _ids(personal_root),
            "file move into MoveBox left the source live in My Drive")
    personal_trash = app_json(lastdb_env, ["trash", "list", "--db", personal_database])
    require(file_id in _ids(personal_trash),
            "file move into MoveBox did not trash the personal original")
    shared_root = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
    require(file_id in _ids(shared_root),
            "file move into MoveBox did not list the file in the shared database")
    versions_shared = app_json(lastdb_env, [
        "version", "list", file_id, "--db", shared_id,
    ]).get("items")
    require(isinstance(versions_shared, list) and len(versions_shared) == 3,
            "file move into MoveBox lost published versions")
    require(
        [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
         for row in versions_shared]
        == [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
            for row in versions_before],
        "file move into MoveBox changed version ids, hashes, or media types")
    out = folder / "shared-carry.txt"
    got = app_json(lastdb_env, [
        "file", "get", file_id, "--db", shared_id, "--out", str(out),
    ])
    require(out.read_bytes() == b"move-three\n"
            and got.get("sha256") == hashlib.sha256(b"move-three\n").hexdigest(),
            "file move into MoveBox did not keep the current bytes")

    def second_sees_shared():
        listed = second_movebox()
        if listed is None:
            return None
        try:
            personal = second(["folder", "list", "--db", personal_database])
        except ProofError:
            return None
        if file_id in _ids(listed) and file_id not in _ids(personal):
            return listed
        return None

    poll_until(time.monotonic() + 60, second_sees_shared,
               "the second device did not see the file moved into MoveBox")
    print("file move copied carry.txt into MoveBox and trashed the personal original",
          flush=True)

    back_parent = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "Returned",
    ]).get("folder") or {}
    back_parent_id = back_parent.get("id")
    require(isinstance(back_parent_id, str) and back_parent_id,
            "Returned folder create returned no id")
    blocked_back = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "file", "move", file_id,
         "--db", shared_id, "--to-db", personal_database, "--parent", back_parent_id],
        timeout=60, expect=1)
    require("destination trash" in (blocked_back.stderr or ""),
            "file move back did not refuse a trashed destination file id")
    app_json(lastdb_env, [
        "trash", "purge", "--db", personal_database, "--item", file_id,
    ])
    returned = app_json(lastdb_env, [
        "file", "move", file_id, "--db", shared_id, "--to-db", personal_database,
        "--parent", back_parent_id,
    ])
    require((returned.get("file") or {}).get("parent_id") == back_parent_id,
            "file move back to personal did not place the file under Returned")
    shared_after = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
    require(file_id not in _ids(shared_after),
            "file move back to personal left the source live in MoveBox")
    shared_trash = app_json(lastdb_env, ["trash", "list", "--db", shared_id])
    require(file_id in _ids(shared_trash),
            "file move back to personal did not trash the shared original")
    personal_back = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", back_parent_id,
    ])
    require(file_id in _ids(personal_back),
            "file move back to personal did not list the file under Returned")
    versions_back = app_json(lastdb_env, [
        "version", "list", file_id, "--db", personal_database,
    ]).get("items")
    require(
        [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
         for row in versions_back]
        == [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
            for row in versions_before],
        "file move back to personal changed version ids, hashes, or media types")
    back_out = folder / "returned-carry.txt"
    back_got = app_json(lastdb_env, [
        "file", "get", file_id, "--db", personal_database, "--out", str(back_out),
    ])
    require(back_out.read_bytes() == b"move-three\n"
            and back_got.get("sha256") == hashlib.sha256(b"move-three\n").hexdigest(),
            "file move back to personal did not keep the current bytes")

    def second_sees_returned():
        try:
            listed = second([
                "folder", "list", "--db", personal_database, "--parent", back_parent_id,
            ])
            missing = second_movebox()
            if missing is None:
                return None
        except ProofError:
            return None
        if file_id in _ids(listed) and file_id not in _ids(missing):
            return listed
        return None

    poll_until(time.monotonic() + 60, second_sees_returned,
               "the second device did not see the file returned under Returned")
    print("file move returned carry.txt to personal under Returned", flush=True)

    app_json(lastdb_env, [
        "trash", "purge", "--db", shared_id, "--item", file_id,
    ])
    moved_again = app_json(lastdb_env, [
        "file", "move", file_id, "--db", personal_database, "--to-db", shared_id,
    ])
    require((moved_again.get("file") or {}).get("id") == file_id
            and isinstance(moved_again.get("copied"), list)
            and len(moved_again.get("copied")) == 3,
            "file move after the return did not copy all three versions again")
    versions_again = app_json(lastdb_env, [
        "version", "list", file_id, "--db", shared_id,
    ]).get("items")
    require(
        [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
         for row in versions_again or []]
        == [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
            for row in versions_before],
        "file move after the return changed version ids, hashes, or media types")
    again_out = folder / "shared-carry-again.txt"
    again_got = app_json(lastdb_env, [
        "file", "get", file_id, "--db", shared_id, "--out", str(again_out),
    ])
    require(again_out.read_bytes() == b"move-three\n"
            and again_got.get("sha256") == hashlib.sha256(b"move-three\n").hexdigest(),
            "file move after the return lost the current bytes")
    print("file move copied the returned carry.txt into MoveBox again", flush=True)

    retry_path = folder / "retry-move.txt"
    retry_path.write_bytes(b"retry-move-bytes\n")
    retry_file = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(retry_path),
        "--name", "retry.txt",
    ]).get("file") or {}
    retry_id = retry_file.get("id")
    require(isinstance(retry_id, str) and retry_id,
            "interrupted file move source add returned no id")
    collider_path = folder / "collider.txt"
    collider_path.write_bytes(b"collider\n")
    collider = app_json(lastdb_env, [
        "file", "add", "--db", shared_id, "--path", str(collider_path),
        "--name", "retry.txt",
    ]).get("file") or {}
    collider_id = collider.get("id")
    require(isinstance(collider_id, str) and collider_id and collider_id != retry_id,
            "interrupted file move collider add returned no id")
    interrupted = lastdb_env(
        ["dev", "exec", "owner", "--", "lastdb", "app", "run",
         "lastdrive", "lastdrive", "--json", "file", "move", retry_id,
         "--db", personal_database, "--to-db", shared_id],
        timeout=240, expect=1)
    require("rename one of the files first" in (interrupted.stderr or ""),
            "file move did not refuse a destination name clash after copying")
    personal_after_interrupt = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    require(retry_id in _ids(personal_after_interrupt),
            "interrupted file move removed the live personal original")
    personal_trash_after = app_json(lastdb_env, ["trash", "list", "--db", personal_database])
    require(retry_id not in _ids(personal_trash_after),
            "interrupted file move trashed the personal original")
    shared_interrupt = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
    require(retry_id in _ids(shared_interrupt) and collider_id in _ids(shared_interrupt),
            "interrupted file move did not leave an unfinished destination copy")
    app_json(lastdb_env, [
        "action", "write", "--db", personal_database, "--drive", personal_database,
        "--action", "rename", "--item", retry_id, "--kind", "file",
        "--parent", "", "--name", "retry-renamed.txt",
    ])
    app_json(lastdb_env, [
        "action", "write", "--db", shared_id, "--drive", shared_id,
        "--action", "rename", "--item", collider_id, "--kind", "file",
        "--parent", "", "--name", "collider.txt",
    ])
    resumed = app_json(lastdb_env, [
        "file", "move", retry_id, "--db", personal_database, "--to-db", shared_id,
    ])
    require((resumed.get("file") or {}).get("id") == retry_id
            and (resumed.get("file") or {}).get("name") == "retry-renamed.txt"
            and resumed.get("dest_database") == shared_id,
            "retried file move did not place the renamed source in MoveBox")
    personal_after_retry = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    require(retry_id not in _ids(personal_after_retry),
            "retried file move left the personal original live")
    shared_after_retry = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
    require(any(isinstance(item, dict) and item.get("id") == retry_id
                and item.get("name") == "retry-renamed.txt"
                for item in shared_after_retry.get("items") or [])
            and collider_id in _ids(shared_after_retry),
            "retried file move did not keep the renamed source and the renamed collider")
    retry_out = folder / "retry-shared.txt"
    retry_got = app_json(lastdb_env, [
        "file", "get", retry_id, "--db", shared_id, "--out", str(retry_out),
    ])
    require(retry_out.read_bytes() == b"retry-move-bytes\n"
            and retry_got.get("sha256") == hashlib.sha256(b"retry-move-bytes\n").hexdigest(),
            "retried file move lost the source bytes")
    print("retried file move cleared the unfinished destination copy and finished",
          flush=True)

    personal_root = app_json(lastdb_env, ["folder", "list", "--db", personal_database])
    conflict = next(
        (item for item in personal_root.get("items") or []
         if isinstance(item, dict) and item.get("id") == conflict_id),
        None)
    require(isinstance(conflict, dict) and conflict.get("kind") == "file"
            and notes_id in _ids(personal_root),
            "file move proof found no live notes conflict copy")
    conflict_name = conflict.get("name")
    require(isinstance(conflict_name, str) and conflict_name,
            "the notes conflict copy had no name")
    conflict_versions = app_json(lastdb_env, [
        "version", "list", conflict_id, "--db", personal_database,
    ]).get("items")
    require(isinstance(conflict_versions, list) and conflict_versions,
            "the notes conflict copy had no published version")
    conflict_before = folder / "conflict-before.txt"
    conflict_got = app_json(lastdb_env, [
        "file", "get", conflict_id, "--db", personal_database, "--out", str(conflict_before),
    ])
    conflict_bytes = conflict_before.read_bytes()
    notes_versions = app_json(lastdb_env, [
        "version", "list", notes_id, "--db", personal_database,
    ]).get("items")
    require(isinstance(notes_versions, list) and notes_versions,
            "the original notes file had no published version")
    moved_notes = app_json(lastdb_env, [
        "file", "move", notes_id, "--db", personal_database, "--to-db", shared_id,
    ])
    require((moved_notes.get("file") or {}).get("id") == notes_id,
            "file move did not place the original notes file in MoveBox")
    app_json(lastdb_env, [
        "trash", "purge", "--db", personal_database, "--item", notes_id,
    ])
    personal_after_notes_purge = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    require(conflict_id in _ids(personal_after_notes_purge)
            and notes_id not in _ids(personal_after_notes_purge),
            "purging the moved notes file removed its live conflict copy")
    notes_conflict_after_purge = folder / "conflict-after-notes-purge.txt"
    notes_conflict_purge_got = app_json(lastdb_env, [
        "file", "get", conflict_id, "--db", personal_database,
        "--out", str(notes_conflict_after_purge),
    ])
    require(notes_conflict_after_purge.read_bytes() == conflict_bytes
            and notes_conflict_purge_got.get("sha256") == conflict_got.get("sha256"),
            "purging the moved notes file lost the conflict copy bytes")
    # Share proofs leave other files named notes.txt at the personal root.
    # Returning into an empty folder keeps the approved name-clash refusal.
    notes_back = app_json(lastdb_env, [
        "folder", "create", "--db", personal_database, "--name", "NotesBack",
    ]).get("folder") or {}
    notes_back_id = notes_back.get("id")
    require(isinstance(notes_back_id, str) and notes_back_id,
            "NotesBack folder create returned no id")
    returned_notes = app_json(lastdb_env, [
        "file", "move", notes_id, "--db", shared_id, "--to-db", personal_database,
        "--parent", notes_back_id,
    ])
    require((returned_notes.get("file") or {}).get("id") == notes_id
            and (returned_notes.get("file") or {}).get("parent_id") == notes_back_id,
            "file move back did not return the original notes file")
    personal_after_notes_return = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    notes_back_list = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", notes_back_id,
    ])
    require(notes_id in _ids(notes_back_list)
            and conflict_id in _ids(personal_after_notes_return),
            "returning the notes file removed its conflict copy")
    notes_versions_back = app_json(lastdb_env, [
        "version", "list", notes_id, "--db", personal_database,
    ]).get("items")
    require(
        [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
         for row in notes_versions_back or []]
        == [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
            for row in notes_versions],
        "returning the notes file changed version ids, hashes, or media types")
    conflict_after_notes_return = folder / "conflict-after-notes-return.txt"
    conflict_return_got = app_json(lastdb_env, [
        "file", "get", conflict_id, "--db", personal_database,
        "--out", str(conflict_after_notes_return),
    ])
    require(conflict_after_notes_return.read_bytes() == conflict_bytes
            and conflict_return_got.get("sha256") == conflict_got.get("sha256"),
            "returning the notes file lost the conflict copy bytes")
    print("file move returned the original notes file and kept its conflict copy",
          flush=True)
    moved_conflict = app_json(lastdb_env, [
        "file", "move", conflict_id, "--db", personal_database, "--to-db", shared_id,
    ])
    require((moved_conflict.get("file") or {}).get("id") == conflict_id
            and (moved_conflict.get("file") or {}).get("name") == conflict_name,
            "file move did not place the notes conflict copy in MoveBox")
    personal_after_conflict = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    notes_after_conflict = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", notes_back_id,
    ])
    require(conflict_id not in _ids(personal_after_conflict)
            and notes_id in _ids(notes_after_conflict),
            "file move of the conflict copy removed the original notes file or left the copy live")
    shared_conflict = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
    require(any(isinstance(item, dict) and item.get("id") == conflict_id
                and item.get("name") == conflict_name
                for item in shared_conflict.get("items") or []),
            "file move did not list the notes conflict copy in MoveBox")
    shared_conflict_versions = app_json(lastdb_env, [
        "version", "list", conflict_id, "--db", shared_id,
    ]).get("items")
    require(
        [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
         for row in shared_conflict_versions or []]
        == [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
            for row in conflict_versions],
        "file move of the conflict copy changed version ids, hashes, or media types")
    conflict_shared_out = folder / "conflict-shared.txt"
    conflict_shared_got = app_json(lastdb_env, [
        "file", "get", conflict_id, "--db", shared_id, "--out", str(conflict_shared_out),
    ])
    require(conflict_shared_out.read_bytes() == conflict_bytes
            and conflict_shared_got.get("sha256") == conflict_got.get("sha256"),
            "file move of the conflict copy lost the losing edit")

    def second_sees_conflict():
        listed = second_movebox()
        if listed is not None and conflict_id in _ids(listed):
            return listed
        return None

    poll_until(time.monotonic() + 60, second_sees_conflict,
               "the second device did not see the conflict copy moved into MoveBox")
    app_json(lastdb_env, [
        "trash", "purge", "--db", personal_database, "--item", conflict_id,
    ])
    returned_conflict = app_json(lastdb_env, [
        "file", "move", conflict_id, "--db", shared_id, "--to-db", personal_database,
    ])
    require((returned_conflict.get("file") or {}).get("id") == conflict_id
            and (returned_conflict.get("file") or {}).get("name") == conflict_name,
            "file move back did not return the notes conflict copy")
    personal_conflict_back = app_json(
        lastdb_env, ["folder", "list", "--db", personal_database])
    notes_conflict_back = app_json(lastdb_env, [
        "folder", "list", "--db", personal_database, "--parent", notes_back_id,
    ])
    require(conflict_id in _ids(personal_conflict_back) and notes_id in _ids(notes_conflict_back),
            "file move back did not list the conflict copy while the original notes file stayed")
    back_conflict_versions = app_json(lastdb_env, [
        "version", "list", conflict_id, "--db", personal_database,
    ]).get("items")
    require(
        [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
         for row in back_conflict_versions or []]
        == [(row.get("version_id"), row.get("sha256"), row.get("media_type"))
            for row in conflict_versions],
        "file move back of the conflict copy changed version ids, hashes, or media types")
    conflict_back_out = folder / "conflict-back.txt"
    conflict_back_got = app_json(lastdb_env, [
        "file", "get", conflict_id, "--db", personal_database, "--out", str(conflict_back_out),
    ])
    require(conflict_back_out.read_bytes() == conflict_bytes
            and conflict_back_got.get("sha256") == conflict_got.get("sha256"),
            "file move back of the conflict copy lost the losing edit")
    print("file move copied the notes conflict copy both ways and kept its bytes",
          flush=True)


def _init_person_home(binary, home):
    home = Path(home)
    if home.exists():
        raise ProofError(f"person home already exists: {home}")
    home.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    phrase = home / "recovery-phrase.txt"
    argv = [
        binary, "admin", "backup", "init", "--into", str(home),
        "--recovery-phrase-out", str(phrase), "--json",
    ]
    shown = " ".join(shlex.quote(part) for part in argv)
    print("+ " + shown, flush=True)
    result = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        show(result.stdout)
        show(result.stderr)
        raise ProofError(f"admin backup init failed for {home.name}")
    show(result.stdout)
    try:
        body = json.loads(result.stdout)
    except ValueError as error:
        raise ProofError("admin backup init did not print JSON") from error
    require(isinstance(body, dict) and isinstance(body.get("account_id"), str),
            "admin backup init did not return an account id")
    return body


def _start_person(daemon, binary, home, relay, apps_root, log_path):
    home = Path(home)
    apps_root = Path(apps_root)
    apps_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    log = open(log_path, "w", encoding="utf-8")
    env = device_env(home, relay)
    env["LASTDB_APPS_ROOT"] = str(apps_root)
    proc = subprocess.Popen(
        [daemon, "--data-dir", str(home)],
        stdout=log, stderr=log, env=env)
    try:
        deadline = time.monotonic() + 30

        def ready():
            result = subprocess.run(
                [binary, "--data-dir", str(home), "status", "--json", "--timeout", "2"],
                capture_output=True, text=True, timeout=10, env=env)
            if result.returncode == 0:
                return True
            return None

        poll_until(deadline, ready, f"{home.name} did not become ready")
    except Exception:
        stop_node(proc)
        log.close()
        raise
    return proc, log, env


def _person_run(binary, home, relay, apps_root, args, *, timeout, expect=0):
    env = device_env(home, relay)
    env["LASTDB_APPS_ROOT"] = str(apps_root)
    argv = [binary, "--data-dir", str(home), *args]
    shown = " ".join(shlex.quote(part) for part in argv)
    print("+ " + shown, flush=True)
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as error:
        raise ProofError(f"command exceeded {timeout}s: {args[0]}") from error
    if expect is not None and result.returncode != expect:
        show(result.stdout)
        show(result.stderr)
        raise ProofError(f"command failed ({result.returncode}): lastdb {' '.join(args)}")
    show(result.stdout)
    return result


def _person_json(binary, home, relay, apps_root, args, *, timeout=60):
    result = _person_run(binary, home, relay, apps_root, args, timeout=timeout)
    try:
        body = json.loads(result.stdout)
    except ValueError as error:
        raise ProofError("person command did not print JSON") from error
    require(isinstance(body, dict), "person command did not print a JSON object")
    return body


def _person_app(binary, home, relay, apps_root, args, *, timeout=60, expect=0):
    result = _person_run(
        binary, home, relay, apps_root,
        ["app", "run", "lastdrive", "lastdrive", "--json", *args],
        timeout=timeout, expect=expect)
    if expect != 0:
        return result
    try:
        body = json.loads(result.stdout)
    except ValueError as error:
        raise ProofError("lastdrive on a person home did not print JSON") from error
    require(isinstance(body, dict), "lastdrive on a person home did not print a JSON object")
    return body


def _person_people(binary, home, relay, apps_root, args, *, timeout=120):
    return _person_json(
        binary, home, relay, apps_root,
        ["app", "run", "people", "people", "--json", *args],
        timeout=timeout)


_ROLE_PEOPLE = (("read", "Reader"), ("submit", "Submitter"), ("write", "Writer"))
_ROLE_MAY = {
    "read": ("read",),
    "submit": ("read", "propose"),
    # LastDB's write role attaches files and writes directly; propose is a
    # submit flag and stays false on a write grant.
    "write": ("read", "write", "attach_files"),
}


def _prepare_role_person(binary, daemon, relay, people_checkout, roles_root, role, label, holder,
                       key=None):
    home = roles_root / label.lower()
    apps = roles_root / (label.lower() + "-apps")
    _init_person_home(binary, home)
    proc, log, _env = _start_person(
        daemon, binary, home, relay, apps, roles_root / (label.lower() + ".log"))
    row = {
        "home": home, "apps": apps, "proc": proc, "log": log, "label": label, "role": role,
    }
    with holder["lock"]:
        holder["people"][key or role] = row
    _person_run(
        binary, home, relay, apps,
        ["app", "install", "--from-checkout", str(people_checkout), "--accept-install"],
        timeout=240)
    _person_run(
        binary, home, relay, apps,
        ["app", "install", "--from-checkout", str(ROOT), "--accept-install"],
        timeout=120)
    turned = _person_app(binary, home, relay, apps, ["setting", "on"])
    require(turned.get("enabled") is True,
            f"{label} setting on did not enable LastDrive")
    contact = roles_root / (label.lower() + ".contact")
    made = _person_people(
        binary, home, relay, apps,
        ["contact", "--out", str(contact)])
    key = made.get("nodeKey")
    require(isinstance(key, str) and len(key) == 64,
            f"{label} contact did not return a node key")
    row["key"] = key
    row["contact"] = contact
    return row


def _stop_role_people(holder):
    if not holder:
        return
    holder["stop"] = True
    with holder["lock"]:
        rows = list(holder["people"].values())
    for row in rows:
        stop_node(row.get("proc"))
        row["proc"] = None
        log = row.get("log")
        if log is not None:
            log.close()
            row["log"] = None
    thread = holder.get("thread")
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        thread.join()
        with holder["lock"]:
            rows = list(holder["people"].values())
        for row in rows:
            stop_node(row.get("proc"))
            row["proc"] = None
            log = row.get("log")
            if log is not None:
                log.close()
                row["log"] = None


def _start_role_people_prep(binary, daemon, relay, people_checkout, work):
    """Install the three person homes on one background thread.

    People prepare rebuilds the shared checkout, so the installs stay
    sequential. They overlap the rest of the proof instead of the roles
    section.
    """
    roles_root = Path(work) / "roles"
    roles_root.mkdir(parents=True, exist_ok=True)
    holder = {"people": {}, "error": None, "lock": threading.Lock(), "thread": None}

    def worker():
        try:
            for role, label in _ROLE_PEOPLE:
                if holder.get("stop"):
                    return
                _prepare_role_person(
                    binary, daemon, relay, people_checkout, roles_root, role, label, holder)
            print("three role people are ready on the local relay", flush=True)
        except Exception as error:  # noqa: BLE001 - proof thread boundary
            holder["error"] = error

    thread = threading.Thread(target=worker, daemon=True)
    holder["thread"] = thread
    thread.start()
    print("preparing three role people on the local relay", flush=True)
    return holder


def _await_role_people_prep(holder):
    thread = holder.get("thread")
    if thread is not None:
        thread.join()
    if holder.get("error") is not None:
        raise holder["error"]
    people = holder.get("people") or {}
    require(set(people) == {role for role, _label in _ROLE_PEOPLE},
            "role person setup did not finish for read, submit, and write")
    for role, label in _ROLE_PEOPLE:
        row = people[role]
        require(isinstance(row.get("key"), str) and len(row["key"]) == 64,
                f"{label} was not ready before share grant")
    return people


def prove_shared_roles(lastdb_env, personal_database, *, binary, daemon, relay,
                       owner_home, people_checkout, work, prepared=None):
    """M2-5: three synthetic people, one shared folder and file, role refusals."""
    import hashlib
    import threading

    roles_root = Path(work) / "roles"
    roles_root.mkdir(parents=True, exist_ok=True)
    sample = roles_root / "roles-note.txt"
    sample.write_bytes(b"roles-shared-v1\n")
    digest = hashlib.sha256(sample.read_bytes()).hexdigest()

    created = app_json(lastdb_env, ["share", "create", "--name", "RolesBox"])
    shared_id = created.get("database")
    link_folder = ((created.get("link") or {}).get("folder") or {})
    link_id = link_folder.get("id")
    require(isinstance(shared_id, str) and len(shared_id) == 64,
            "share create for RolesBox did not return a shared database id")
    require(isinstance(link_id, str) and link_id,
            "share create for RolesBox did not return a FolderLink id")
    members_before = app_json(lastdb_env, ["share", "members", "RolesBox"])
    require(isinstance(members_before.get("members"), list),
            "share members before grants did not return a members list")
    require(
        all(isinstance(row, dict) and row.get("role") == "write"
            for row in members_before["members"])
        or members_before["members"] == []
        or all(row.get("node_key") == app_json(lastdb_env, ["check"]).get("signer")
               for row in members_before["members"]),
        "an existing shared folder granted access before share grant")
    print("RolesBox stayed owner-only before any grant", flush=True)

    added = app_json(lastdb_env, [
        "file", "add", "--db", shared_id, "--path", str(sample), "--name", "roles-note.txt",
    ])
    file_item = added.get("file") if isinstance(added.get("file"), dict) else {}
    file_id = file_item.get("id")
    require(isinstance(file_id, str) and file_id,
            "owner did not add roles-note.txt to RolesBox")
    require(file_item.get("sha256") == digest,
            "owner add of roles-note.txt lost its hash")

    owner_key = app_json(lastdb_env, ["check"]).get("signer")
    require(isinstance(owner_key, str) and len(owner_key) == 64,
            "lastdrive check did not return the owner node key")

    if prepared is None:
        prepared = _start_role_people_prep(
            binary, daemon, relay, people_checkout, work)
    people = {}
    try:
        people = _await_role_people_prep(prepared)
        for role, label in _ROLE_PEOPLE:
            home = people[role]["home"]
            apps = people[role]["apps"]
            key = people[role]["key"]
            contact = people[role]["contact"]
            saved = lastdb_env([
                "dev", "exec", "owner", "--", "lastdb", "app", "run", "people", "people",
                "--json", "person", "add", label, "--node-key", key,
                "--contact", str(contact),
            ], timeout=60)
            try:
                body = json.loads(saved.stdout)
            except ValueError as error:
                raise ProofError(f"person add for {label} did not print JSON") from error
            require(body.get("name") == label and body.get("nodeKey") == key,
                    f"owner did not save contact {label}")

            consent = roles_root / (label.lower() + ".consent")
            granted = app_json(lastdb_env, [
                "share", "grant", "RolesBox", "--person", label, "--role", role,
                "--out", str(consent),
            ])
            require(granted.get("database") == shared_id and granted.get("role") == role,
                    f"share grant did not give {label} the {role} role")
            require(consent.is_file() and consent.read_text(encoding="utf-8").startswith(
                "people-consent-v1."),
                f"share grant did not write a consent file for {label}")
            accepted = _person_app(
                binary, home, relay, apps,
                ["share", "accept", str(consent), "--from", owner_key])
            require(accepted.get("database") == shared_id,
                    f"{label} share accept did not join RolesBox")

            needed = _ROLE_MAY[role]

            def role_ready():
                body = _person_json(
                    binary, home, relay, apps, ["db", "list", "--json"], timeout=30)
                rows = body.get("databases") if isinstance(body, dict) else None
                if not isinstance(rows, list):
                    return None
                for row in rows:
                    if not isinstance(row, dict) or row.get("id") != shared_id:
                        continue
                    may = row.get("may") if isinstance(row.get("may"), dict) else {}
                    if row.get("role") == role and all(
                            may.get(flag) is True for flag in needed):
                        return row
                return None

            poll_until(time.monotonic() + 60, role_ready,
                       f"{label} did not receive the {role} role on RolesBox")
            print(f"{label} accepted the {role} grant on RolesBox", flush=True)

        reader = people["read"]
        submitter = people["submit"]
        writer = people["write"]

        def reader_lists_file():
            try:
                body = _person_app(
                    binary, reader["home"], relay, reader["apps"],
                    ["folder", "list", "--db", shared_id], timeout=30)
            except ProofError:
                return None
            if any(isinstance(row, dict) and row.get("id") == file_id
                   for row in (body.get("items") or [])):
                return body
            return None

        listed = poll_until(time.monotonic() + 60, reader_lists_file,
                            "read member did not list roles-note.txt")
        require(any(isinstance(row, dict) and row.get("id") == file_id
                    for row in (listed.get("items") or [])),
                "read member did not list roles-note.txt")
        out = roles_root / "reader-out.txt"
        got = _person_app(
            binary, reader["home"], relay, reader["apps"],
            ["file", "get", file_id, "--db", shared_id, "--out", str(out)])
        require(out.read_bytes() == sample.read_bytes() and got.get("sha256") == digest,
                "read member download did not match the owner file")
        refused_add = _person_app(
            binary, reader["home"], relay, reader["apps"],
            ["file", "add", "--db", shared_id, "--path", str(sample), "--name", "nope.txt"],
            expect=1)
        require("a write role is needed to attach files" in (refused_add.stderr or ""),
                "read member add did not ask for a write role to attach files")
        refused_rename = _person_app(
            binary, reader["home"], relay, reader["apps"],
            ["action", "write", "--db", shared_id, "--drive", shared_id,
             "--action", "rename", "--item", file_id, "--kind", "file",
             "--parent", "", "--name", "nope.txt"],
            expect=1)
        require("a submit role is needed to rename" in (refused_rename.stderr or ""),
                "read member rename did not ask for a submit role")

        refused_submit_add = _person_app(
            binary, submitter["home"], relay, submitter["apps"],
            ["file", "add", "--db", shared_id, "--path", str(sample), "--name", "submit.txt"],
            expect=1)
        require("a write role is needed to attach files" in (refused_submit_add.stderr or ""),
                "submit member add did not ask for a write role to attach files")

        lastdb_env(["dev", "stop", "owner"], timeout=60)
        pending_box = {"done": False, "error": None, "result": None}

        def submit_rename():
            try:
                pending_box["result"] = _person_app(
                    binary, submitter["home"], relay, submitter["apps"],
                    ["action", "write", "--db", shared_id, "--drive", shared_id,
                     "--action", "rename", "--item", file_id, "--kind", "file",
                     "--parent", "", "--name", "roles-renamed.txt"],
                    timeout=180)
            except Exception as error:  # noqa: BLE001 - proof thread boundary
                pending_box["error"] = error
            pending_box["done"] = True

        thread = threading.Thread(target=submit_rename, daemon=True)
        thread.start()

        def submitter_waiting():
            if pending_box["done"] and pending_box["error"] is not None:
                raise pending_box["error"]
            try:
                body = _person_app(
                    binary, submitter["home"], relay, submitter["apps"],
                    ["share", "members", shared_id], timeout=30)
            except ProofError:
                return None
            for row in body.get("members") or []:
                if (isinstance(row, dict) and row.get("node_key") == submitter["key"]
                        and row.get("proposals_waiting", 0) > 0):
                    return body
            return None

        waiting = poll_until(
            time.monotonic() + 60, submitter_waiting,
            "share members did not show the submitter's proposal waiting on the owner")
        require(any(row.get("proposals_waiting", 0) > 0 for row in waiting.get("members") or []),
                "share members returned no waiting proposal count")
        print("share members showed a submit proposal waiting on the owner", flush=True)

        lastdb_env(["dev", "start", "owner"], timeout=60)
        require_ready_owner(lastdb_env(["dev", "status", "--json"], timeout=30))
        thread.join(timeout=180)
        require(pending_box["done"], "submit rename did not finish after the owner returned")
        if pending_box["error"] is not None:
            raise pending_box["error"]
        require(isinstance(pending_box["result"], dict),
                "submit rename did not return JSON after publish")

        def renamed():
            try:
                body = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
            except ProofError:
                return None
            names = [row.get("name") for row in body.get("items") or [] if isinstance(row, dict)]
            if "roles-renamed.txt" in names:
                return body
            return None

        poll_until(time.monotonic() + 60, renamed,
                   "the owner did not see the submitter's published rename")
        # Submit trash/restore await publish the same way as rename; keep the
        # person-app timeout at least as long as _await_published (120s).
        trashed = _person_app(
            binary, submitter["home"], relay, submitter["apps"],
            ["trash", "put", "--db", shared_id, "--item", file_id],
            timeout=180)
        require(trashed.get("item", {}).get("id") == file_id,
                "submit member could not trash the renamed file")
        restored = _person_app(
            binary, submitter["home"], relay, submitter["apps"],
            ["trash", "restore", "--db", shared_id, "--item", file_id],
            timeout=180)
        require(restored.get("item", {}).get("id") == file_id,
                "submit member could not restore the trashed file")

        writer_add = roles_root / "writer-note.txt"
        writer_add.write_bytes(b"roles-writer-v1\n")
        writer_digest = hashlib.sha256(writer_add.read_bytes()).hexdigest()
        written = _person_app(
            binary, writer["home"], relay, writer["apps"],
            ["file", "add", "--db", shared_id, "--path", str(writer_add),
             "--name", "writer-note.txt"])
        writer_file = written.get("file") if isinstance(written.get("file"), dict) else {}
        writer_id = writer_file.get("id")
        require(isinstance(writer_id, str) and writer_file.get("sha256") == writer_digest,
                "write member did not add writer-note.txt")
        replaced = roles_root / "writer-note-v2.txt"
        replaced.write_bytes(b"roles-writer-v2\n")
        replace_digest = hashlib.sha256(replaced.read_bytes()).hexdigest()
        replaced_body = _person_app(
            binary, writer["home"], relay, writer["apps"],
            ["file", "replace", writer_id, "--db", shared_id, "--path", str(replaced)])
        require((replaced_body.get("file") or {}).get("sha256") == replace_digest,
                "write member replace did not keep the new hash")
        # Confirm the replaced bytes on the owner without a second-device re-list.
        owner_out = roles_root / "owner-writer-out.txt"

        def writer_replaced():
            try:
                body = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
            except ProofError:
                return None
            ids = {row.get("id") for row in body.get("items") or [] if isinstance(row, dict)}
            if writer_id not in ids:
                return None
            try:
                got = app_json(lastdb_env, [
                    "file", "get", writer_id, "--db", shared_id, "--out", str(owner_out),
                ])
            except ProofError:
                return None
            if owner_out.read_bytes() == replaced.read_bytes() and got.get("sha256") == replace_digest:
                return got
            return None

        poll_until(time.monotonic() + 60, writer_replaced,
                   "the owner did not see the write member's replaced file")

        roster = app_json(lastdb_env, ["share", "members", "RolesBox"])
        roles_by_person = {
            row.get("person"): row.get("role")
            for row in roster.get("members") or [] if isinstance(row, dict)
        }
        for label, role in (("Reader", "read"), ("Submitter", "submit"), ("Writer", "write")):
            require(roles_by_person.get(label) == role,
                    f"share members did not list {label} as {role}")
        print("three roles on RolesBox: allowed actions worked and refusals named the role needed",
              flush=True)
    finally:
        _stop_role_people(prepared)


# Proof-only short People grant length. People accepts 1s minimum; 15s keeps the
# remove shard under ~5 minutes while leaving margin for CI clock skew after
# remove stops renewal. Production grants keep People's 24h default.
_REMOVE_PROOF_GRANT_LENGTH = "15s"
_REMOVE_PEOPLE = (("read", "RemoveReader"),)


def _start_remove_people_prep(binary, daemon, relay, people_checkout, work):
    """Install one reader home while the owner creates RemoveBox."""
    remove_root = Path(work) / "remove"
    remove_root.mkdir(parents=True, exist_ok=True)
    holder = {"people": {}, "error": None, "lock": threading.Lock(), "thread": None, "stop": False}

    def worker():
        try:
            for role, label in _REMOVE_PEOPLE:
                if holder.get("stop"):
                    return
                _prepare_role_person(
                    binary, daemon, relay, people_checkout, remove_root, role, label, holder)
            print("remove reader is ready on the local relay", flush=True)
        except Exception as error:  # noqa: BLE001 - proof thread boundary
            holder["error"] = error

    thread = threading.Thread(target=worker, daemon=True)
    holder["thread"] = thread
    thread.start()
    print("preparing remove reader on the local relay", flush=True)
    return holder


def _await_remove_people_prep(holder):
    thread = holder.get("thread")
    if thread is not None:
        thread.join()
    if holder.get("error") is not None:
        raise holder["error"]
    people = holder.get("people") or {}
    require(set(people) == {role for role, _label in _REMOVE_PEOPLE},
            "remove person setup did not finish for the reader")
    for role, label in _REMOVE_PEOPLE:
        row = people[role]
        require(isinstance(row.get("key"), str) and len(row["key"]) == 64,
                f"{label} was not ready before share grant")
    return people


def prove_grant_removal(lastdb_env, personal_database, *, binary, daemon, relay,
                        owner_home, people_checkout, work, prepared=None):
    """M2-8: share remove stays readable until the grant end, then refuses."""
    import hashlib
    import os

    remove_root = Path(work) / "remove"
    remove_root.mkdir(parents=True, exist_ok=True)
    sample = remove_root / "remove-note.txt"
    sample.write_bytes(b"remove-shared-v1\n")
    digest = hashlib.sha256(sample.read_bytes()).hexdigest()
    later = remove_root / "after-end.txt"
    later.write_bytes(b"after-grant-end\n")

    if prepared is None:
        prepared = _start_remove_people_prep(
            binary, daemon, relay, people_checkout, work)

    created = app_json(lastdb_env, ["share", "create", "--name", "RemoveBox"])
    shared_id = created.get("database")
    link_folder = ((created.get("link") or {}).get("folder") or {})
    link_id = link_folder.get("id")
    require(isinstance(shared_id, str) and len(shared_id) == 64,
            "share create for RemoveBox did not return a shared database id")
    require(isinstance(link_id, str) and link_id,
            "share create for RemoveBox did not return a FolderLink id")

    added = app_json(lastdb_env, [
        "file", "add", "--db", shared_id, "--path", str(sample), "--name", "remove-note.txt",
    ])
    file_item = added.get("file") if isinstance(added.get("file"), dict) else {}
    file_id = file_item.get("id")
    require(isinstance(file_id, str) and file_id,
            "owner did not add remove-note.txt to RemoveBox")
    require(file_item.get("sha256") == digest,
            "owner add of remove-note.txt lost its hash")

    owner_key = app_json(lastdb_env, ["check"]).get("signer")
    require(isinstance(owner_key, str) and len(owner_key) == 64,
            "lastdrive check did not return the owner node key")

    previous_length = os.environ.get("LASTDRIVE_PROOF_GRANT_LENGTH")
    try:
        people = _await_remove_people_prep(prepared)
        reader = people["read"]
        label = "RemoveReader"
        home = reader["home"]
        apps = reader["apps"]
        key = reader["key"]
        contact = reader["contact"]
        saved = lastdb_env([
            "dev", "exec", "owner", "--", "lastdb", "app", "run", "people", "people",
            "--json", "person", "add", label, "--node-key", key,
            "--contact", str(contact),
        ], timeout=60)
        try:
            body = json.loads(saved.stdout)
        except ValueError as error:
            raise ProofError(f"person add for {label} did not print JSON") from error
        require(body.get("name") == label and body.get("nodeKey") == key,
                f"owner did not save contact {label}")

        os.environ["LASTDRIVE_PROOF_GRANT_LENGTH"] = _REMOVE_PROOF_GRANT_LENGTH
        proof_length_file = Path(owner_home) / "lastdrive-proof-grant-length"
        proof_length_file.write_text(_REMOVE_PROOF_GRANT_LENGTH + "\n", encoding="utf-8")
        try:
            consent = remove_root / "removereader.consent"
            granted = app_json(lastdb_env, [
                "share", "grant", "RemoveBox", "--person", label, "--role", "read",
                "--out", str(consent),
            ])
        finally:
            try:
                proof_length_file.unlink()
            except OSError:
                pass
            if previous_length is None:
                os.environ.pop("LASTDRIVE_PROOF_GRANT_LENGTH", None)
            else:
                os.environ["LASTDRIVE_PROOF_GRANT_LENGTH"] = previous_length
        require(granted.get("database") == shared_id and granted.get("role") == "read",
                "share grant did not give RemoveReader the read role")
        roster_after_grant = app_json(lastdb_env, ["share", "members", "RemoveBox"])
        grant_until = None
        for row in roster_after_grant.get("members") or []:
            if isinstance(row, dict) and (
                    row.get("person") == label or row.get("node_key") == key):
                grant_until = row.get("access_until_ms")
                break
        require(type(grant_until) is int,
                "share members did not report access_until_ms after the proof grant")
        remaining_ms = grant_until - int(time.time() * 1000)
        require(0 < remaining_ms <= 60_000,
                "proof grant length did not stay at or under 60s; check --grant-length 15s")

        accepted = _person_app(
            binary, home, relay, apps,
            ["share", "accept", str(consent), "--from", owner_key, "--name", "RemoveBox"])
        require(accepted.get("database") == shared_id,
                "RemoveReader share accept did not join RemoveBox")
        member_link = (accepted.get("link") or {})
        member_link_folder = member_link.get("folder") if isinstance(member_link.get("folder"), dict) else {}
        member_link_id = member_link_folder.get("id")
        require(isinstance(member_link_id, str) and member_link_id,
                "RemoveReader share accept did not place a FolderLink")
        member_shown = _person_app(
            binary, home, relay, apps, ["setting", "show"])
        member_personal = member_shown.get("drive") or member_shown.get("database")
        require(isinstance(member_personal, str) and member_personal,
                "RemoveReader setting show did not name the personal drive")

        def role_ready():
            body = _person_json(
                binary, home, relay, apps, ["db", "list", "--json"], timeout=30)
            rows = body.get("databases") if isinstance(body, dict) else None
            if not isinstance(rows, list):
                return None
            for row in rows:
                if not isinstance(row, dict) or row.get("id") != shared_id:
                    continue
                may = row.get("may") if isinstance(row.get("may"), dict) else {}
                if row.get("role") == "read" and may.get("read") is True:
                    return row
            return None

        poll_until(time.monotonic() + 60, role_ready,
                   "RemoveReader did not receive the read role on RemoveBox")

        def reader_lists_file():
            try:
                body = _person_app(
                    binary, home, relay, apps,
                    ["folder", "list", "--db", shared_id], timeout=30)
            except ProofError:
                return None
            if any(isinstance(row, dict) and row.get("id") == file_id
                   for row in (body.get("items") or [])):
                return body
            return None

        listed = poll_until(time.monotonic() + 60, reader_lists_file,
                            "RemoveReader did not list remove-note.txt")
        require(any(isinstance(row, dict) and row.get("id") == file_id
                    for row in (listed.get("items") or [])),
                "RemoveReader did not list remove-note.txt")
        out = remove_root / "reader-out.txt"
        got = _person_app(
            binary, home, relay, apps,
            ["file", "get", file_id, "--db", shared_id, "--out", str(out)])
        require(out.read_bytes() == sample.read_bytes() and got.get("sha256") == digest,
                "RemoveReader download did not match the owner file")
        print("RemoveReader listed and downloaded before share remove", flush=True)

        removed = app_json(lastdb_env, [
            "share", "remove", "RemoveBox", "--person", label,
        ])
        require(removed.get("database") == shared_id,
                "share remove did not name RemoveBox")
        require(removed.get("renewal_stopped") is True,
                "share remove did not say renewal has stopped")
        until_ms = removed.get("access_until_ms")
        until_date = removed.get("access_until")
        ends_at = removed.get("access_ends_at")
        require(type(until_ms) is int and until_ms > int(time.time() * 1000),
                "share remove did not report a future access_until_ms")
        require(isinstance(until_date, str) and len(until_date) == 10,
                "share remove did not report access_until as YYYY-MM-DD")
        require(isinstance(ends_at, str) and "T" in ends_at,
                "share remove did not print access_ends_at")
        require(isinstance(removed.get("message"), str)
                and "access ends at" in removed["message"]
                and "renewal has stopped" in removed["message"]
                and "downloaded" in removed["message"].lower(),
                "share remove message must name the end, stopped renewal, and downloaded files")
        print(f"share remove: access ends at {ends_at}; proof grant length {_REMOVE_PROOF_GRANT_LENGTH}",
              flush=True)

        roster = app_json(lastdb_env, ["share", "members", "RemoveBox"])
        reader_rows = [
            row for row in (roster.get("members") or [])
            if isinstance(row, dict) and (
                row.get("person") == label or row.get("node_key") == key)
        ]
        require(len(reader_rows) >= 1, "share members did not list RemoveReader after remove")
        require(any(row.get("pending_end") is True for row in reader_rows),
                "share members did not mark pending_end after remove")
        require(any(row.get("access_until") == until_date for row in reader_rows),
                "share members did not show access_until after remove")

        # Still before the grant end: member keeps read and syncs the end date.
        def still_lists_via_link():
            try:
                body = _person_app(
                    binary, home, relay, apps,
                    ["folder", "list", "--db", member_personal, "--parent", member_link_id],
                    timeout=30)
            except ProofError:
                return None
            if any(isinstance(row, dict) and row.get("id") == file_id
                   for row in (body.get("items") or [])):
                return body
            return None

        before_end = still_lists_via_link()
        require(before_end is not None,
                "RemoveReader lost read before the grant end")
        # Listing My Drive copies the pending end date onto the FolderLink.
        _person_app(
            binary, home, relay, apps,
            ["folder", "list", "--db", member_personal], timeout=30)
        print("RemoveReader still listed RemoveBox after remove and before the grant end",
              flush=True)

        expected = f"access to RemoveBox ended on {until_date}"

        def _person_probe(args, *, timeout=30):
            return _person_run(
                binary, home, relay, apps,
                ["app", "run", "lastdrive", "lastdrive", "--json", *args],
                timeout=timeout, expect=None)

        def refused_after_end():
            # Each probe waits on the node. No sleeping helpers: wall clock
            # advances while the short proof grant period ends.
            if int(time.time() * 1000) < until_ms:
                _person_json(
                    binary, home, relay, apps, ["db", "list", "--json"], timeout=30)
                return None
            link_refused = _person_probe(
                ["folder", "list", "--db", member_personal, "--parent", member_link_id])
            db_refused = _person_probe(["folder", "list", "--db", shared_id])
            open_refused = _person_probe(
                ["file", "get", file_id, "--db", shared_id,
                 "--out", str(remove_root / "after-end-out.txt")])
            if (link_refused.returncode == 0 or db_refused.returncode == 0
                    or open_refused.returncode == 0):
                return None
            link_err = (link_refused.stderr or "").strip()
            db_err = (db_refused.stderr or "").strip()
            open_err = (open_refused.stderr or "").strip()
            if expected in link_err and expected in db_err and expected in open_err:
                return {"link": link_err, "db": db_err, "open": open_err}
            return None

        wait_s = max(5.0, (until_ms / 1000.0) - time.time() + 45.0)
        refused = poll_until(
            time.monotonic() + wait_s, refused_after_end,
            "RemoveReader was not refused after the grant end")
        require(expected in refused["link"] and expected in refused["db"]
                and expected in refused["open"],
                "ended-access error did not name RemoveBox and the end date")
        print("RemoveReader was refused after the grant end with the FolderLink error",
              flush=True)

        after = app_json(lastdb_env, [
            "file", "add", "--db", shared_id, "--path", str(later), "--name", "after-end.txt",
        ])
        after_id = ((after.get("file") or {}).get("id"))
        require(isinstance(after_id, str) and after_id,
                "owner did not add after-end.txt after the grant end")

        # Member must not see the newer file: list stays refused.
        still_refused = _person_run(
            binary, home, relay, apps,
            ["app", "run", "lastdrive", "lastdrive", "--json",
             "folder", "list", "--db", shared_id],
            timeout=30, expect=1)
        require(expected in (still_refused.stderr or ""),
                "RemoveReader listed RemoveBox after the grant end")
        require(after_id.encode() not in (still_refused.stdout or "").encode(),
                "owner's newer file reached RemoveReader after the grant end")

        root = _person_app(
            binary, home, relay, apps,
            ["folder", "list", "--db", member_personal], timeout=30)
        require(any(isinstance(row, dict) and row.get("id") == member_link_id
                    for row in (root.get("items") or [])),
                "RemoveReader FolderLink left My Drive after access ended")
        print("RemoveBox grant ending: readable before end, refused after, FolderLink stayed",
              flush=True)
    finally:
        if previous_length is None:
            os.environ.pop("LASTDRIVE_PROOF_GRANT_LENGTH", None)
        else:
            os.environ["LASTDRIVE_PROOF_GRANT_LENGTH"] = previous_length
        _stop_role_people(prepared)


_LINK_PEOPLE = (("read", "LinkReader"),)


def _start_link_people_prep(binary, daemon, relay, people_checkout, work):
    """Install one accountless reader home while the owner creates LinkBox."""
    link_root = Path(work) / "link"
    link_root.mkdir(parents=True, exist_ok=True)
    holder = {"people": {}, "error": None, "lock": threading.Lock(), "thread": None, "stop": False}

    def worker():
        try:
            for role, label in _LINK_PEOPLE:
                if holder.get("stop"):
                    return
                _prepare_role_person(
                    binary, daemon, relay, people_checkout, link_root, role, label, holder)
            print("link reader is ready on the local relay", flush=True)
        except Exception as error:  # noqa: BLE001 - proof thread boundary
            holder["error"] = error

    thread = threading.Thread(target=worker, daemon=True)
    holder["thread"] = thread
    thread.start()
    print("preparing link reader on the local relay", flush=True)
    return holder


def _await_link_people_prep(holder):
    thread = holder.get("thread")
    if thread is not None:
        thread.join()
    if holder.get("error") is not None:
        raise holder["error"]
    people = holder.get("people") or {}
    require(set(people) == {role for role, _label in _LINK_PEOPLE},
            "link person setup did not finish for the reader")
    for role, label in _LINK_PEOPLE:
        row = people[role]
        require(isinstance(row.get("key"), str) and len(row["key"]) == 64,
                f"{label} was not ready before share link")
    return people


def prove_readonly_link(lastdb_env, personal_database, *, binary, daemon, relay,
                        owner_home, people_checkout, work, prepared=None):
    """M2-7: owner Deliver link; accountless reader lists and downloads; writes refused."""
    import hashlib

    manifest = json.loads((Path(people_checkout) / "lastdb-app.json").read_text(encoding="utf-8"))
    version = manifest.get("version") or ""
    parts = version.split(".")
    require(len(parts) >= 3 and tuple(int(part) for part in parts[:3]) >= (5, 7, 1),
            "the link shard needs People 5.7.1 or newer")

    link_root = Path(work) / "link"
    link_root.mkdir(parents=True, exist_ok=True)
    sample = link_root / "link-note.txt"
    sample.write_bytes(b"link-shared-v1\n")
    digest = hashlib.sha256(sample.read_bytes()).hexdigest()
    replaced = link_root / "link-note-v2.txt"
    replaced.write_bytes(b"link-shared-v2\n")
    replace_digest = hashlib.sha256(replaced.read_bytes()).hexdigest()

    if prepared is None:
        prepared = _start_link_people_prep(
            binary, daemon, relay, people_checkout, work)

    created = app_json(lastdb_env, ["share", "create", "--name", "LinkBox"])
    shared_id = created.get("database")
    link_folder = ((created.get("link") or {}).get("folder") or {})
    link_id = link_folder.get("id")
    require(isinstance(shared_id, str) and len(shared_id) == 64,
            "share create for LinkBox did not return a shared database id")
    require(isinstance(link_id, str) and link_id,
            "share create for LinkBox did not return a FolderLink id")

    added = app_json(lastdb_env, [
        "file", "add", "--db", shared_id, "--path", str(sample), "--name", "link-note.txt",
    ])
    file_item = added.get("file") if isinstance(added.get("file"), dict) else {}
    file_id = file_item.get("id")
    require(isinstance(file_id, str) and file_id,
            "owner did not add link-note.txt to LinkBox")
    require(file_item.get("sha256") == digest,
            "owner add of link-note.txt lost its hash")

    owner_key = app_json(lastdb_env, ["check"]).get("signer")
    require(isinstance(owner_key, str) and len(owner_key) == 64,
            "lastdrive check did not return the owner node key")

    try:
        people = _await_link_people_prep(prepared)
        reader = people["read"]
        home = reader["home"]
        apps = reader["apps"]
        key = reader["key"]
        require(not (Path(home) / "cloud-credentials.json").exists(),
                "the link reader must have no LastDB Cloud account")

        consent = link_root / "linkbox.consent"
        linked = app_json(lastdb_env, [
            "share", "link", "LinkBox", "--out", str(consent),
        ])
        require(linked.get("database") == shared_id and linked.get("public_read") is True,
                "share link did not grant public read on LinkBox")
        require(consent.is_file() and consent.read_text(encoding="utf-8").startswith(
            "people-consent-v1."),
                "share link did not write a People consent file")
        roster = app_json(lastdb_env, ["share", "members", "LinkBox"])
        public_rows = [
            row for row in (roster.get("members") or [])
            if isinstance(row, dict) and (
                row.get("public_read") is True or row.get("person") == "any"
                or row.get("node_key") == "any")
        ]
        require(len(public_rows) >= 1, "share members did not show the public read entry")
        require(any(row.get("role") == "read" for row in public_rows),
                "share members public read entry is not the read role")
        print("owner wrote a Deliver link for LinkBox", flush=True)

        accepted = _person_app(
            binary, home, relay, apps,
            ["share", "accept", str(consent), "--from", owner_key, "--name", "LinkBox"])
        require(accepted.get("database") == shared_id,
                "LinkReader share accept did not join LinkBox")
        member_link = (accepted.get("link") or {})
        member_link_folder = member_link.get("folder") if isinstance(member_link.get("folder"), dict) else {}
        require(isinstance(member_link_folder.get("id"), str) and member_link_folder.get("id"),
                "LinkReader share accept did not place a FolderLink")

        def role_ready():
            body = _person_json(
                binary, home, relay, apps, ["db", "list", "--json"], timeout=30)
            rows = body.get("databases") if isinstance(body, dict) else None
            if not isinstance(rows, list):
                return None
            for row in rows:
                if not isinstance(row, dict) or row.get("id") != shared_id:
                    continue
                may = row.get("may") if isinstance(row.get("may"), dict) else {}
                if row.get("role") == "read" and may.get("read") is True:
                    return row
            return None

        poll_until(time.monotonic() + 60, role_ready,
                   "LinkReader did not receive public read on LinkBox")

        def reader_lists_file():
            try:
                body = _person_app(
                    binary, home, relay, apps,
                    ["folder", "list", "--db", shared_id], timeout=30)
            except ProofError:
                return None
            if any(isinstance(row, dict) and row.get("id") == file_id
                   for row in (body.get("items") or [])):
                return body
            return None

        listed = poll_until(time.monotonic() + 60, reader_lists_file,
                            "LinkReader did not list link-note.txt")
        require(any(isinstance(row, dict) and row.get("id") == file_id
                    for row in (listed.get("items") or [])),
                "LinkReader did not list link-note.txt")
        out = link_root / "reader-out.txt"
        got = _person_app(
            binary, home, relay, apps,
            ["file", "get", file_id, "--db", shared_id, "--out", str(out)])
        require(out.read_bytes() == sample.read_bytes() and got.get("sha256") == digest,
                "LinkReader download did not match the owner file")
        print("LinkReader accepted the link, listed, and downloaded", flush=True)

        refused_add = _person_app(
            binary, home, relay, apps,
            ["file", "add", "--db", shared_id, "--path", str(sample), "--name", "nope.txt"],
            expect=1)
        require("a write role is needed to attach files" in (refused_add.stderr or ""),
                "LinkReader add did not ask for a write role to attach files")
        print("LinkReader write was refused", flush=True)

        replaced_body = app_json(lastdb_env, [
            "file", "replace", file_id, "--db", shared_id, "--path", str(replaced),
        ])
        require((replaced_body.get("file") or {}).get("sha256") == replace_digest,
                "owner replace of link-note.txt lost its hash")

        def reader_sees_replace():
            try:
                got_new = _person_app(
                    binary, home, relay, apps,
                    ["file", "get", file_id, "--db", shared_id,
                     "--out", str(link_root / "reader-v2.txt")],
                    timeout=30)
            except ProofError:
                return None
            path = link_root / "reader-v2.txt"
            if path.is_file() and path.read_bytes() == replaced.read_bytes() and (
                    got_new.get("sha256") == replace_digest):
                return got_new
            return None

        poll_until(time.monotonic() + 60, reader_sees_replace,
                   "LinkReader did not see the owner's replaced bytes")
        print("LinkReader saw the owner's replaced file", flush=True)

        ended = app_json(lastdb_env, ["share", "link-end", "LinkBox"])
        require(ended.get("database") == shared_id,
                "share link-end did not name LinkBox")
        require(ended.get("renewal_stopped") is True,
                "share link-end did not say renewal has stopped")
        until_ms = ended.get("access_until_ms")
        until_date = ended.get("access_until")
        ends_at = ended.get("access_ends_at")
        require(type(until_ms) is int and until_ms > int(time.time() * 1000),
                "share link-end did not report a future access_until_ms")
        require(isinstance(until_date, str) and len(until_date) == 10,
                "share link-end did not report access_until as YYYY-MM-DD")
        require(isinstance(ends_at, str) and "T" in ends_at,
                "share link-end did not print access_ends_at")
        require(isinstance(ended.get("message"), str)
                and "access ends at" in ended["message"]
                and "renewal has stopped" in ended["message"],
                "share link-end message must name the end and stopped renewal")
        print(f"share link-end: access ends at {ends_at}; renewal has stopped", flush=True)
        print("LinkBox Deliver link: reader listed and downloaded, write refused, replace visible, link-end reported",
              flush=True)
    finally:
        _stop_role_people(prepared)


_TEAM_PEOPLE = (("write", "TeamWriter"), ("submit", "TeamSubmitter"))


def _start_team_people_prep(binary, daemon, relay, people_checkout, work):
    """Install writer and submitter homes while the owner creates the team drive."""
    team_root = Path(work) / "team"
    team_root.mkdir(parents=True, exist_ok=True)
    holder = {"people": {}, "error": None, "lock": threading.Lock(), "thread": None, "stop": False}

    def worker():
        try:
            for role, label in _TEAM_PEOPLE:
                if holder.get("stop"):
                    return
                _prepare_role_person(
                    binary, daemon, relay, people_checkout, team_root, role, label, holder)
            print("team writer and submitter are ready on the local relay", flush=True)
        except Exception as error:  # noqa: BLE001 - proof thread boundary
            holder["error"] = error

    thread = threading.Thread(target=worker, daemon=True)
    holder["thread"] = thread
    thread.start()
    print("preparing team people on the local relay", flush=True)
    return holder


def _await_team_people_prep(holder):
    thread = holder.get("thread")
    if thread is not None:
        thread.join()
    if holder.get("error") is not None:
        raise holder["error"]
    people = holder.get("people") or {}
    require(set(people) == {role for role, _label in _TEAM_PEOPLE},
            "team person setup did not finish for write and submit")
    for role, label in _TEAM_PEOPLE:
        row = people[role]
        require(isinstance(row.get("key"), str) and len(row["key"]) == 64,
                f"{label} was not ready before team grant")
    return people


def prove_team_drive(lastdb_env, personal_database, *, binary, daemon, relay,
                     owner_home, people_checkout, work, prepared=None):
    """M2-6: Org team drive listed; writer accepts, gets a FolderLink, and adds a file."""
    import hashlib

    team_root = Path(work) / "team"
    team_root.mkdir(parents=True, exist_ok=True)
    sample = team_root / "team-note.txt"
    sample.write_bytes(b"team-drive-v1\n")
    digest = hashlib.sha256(sample.read_bytes()).hexdigest()

    if prepared is None:
        prepared = _start_team_people_prep(
            binary, daemon, relay, people_checkout, work)

    created = app_json(lastdb_env, ["team", "create", "--name", "TeamDrive"])
    team_id = created.get("database")
    link_folder = ((created.get("link") or {}).get("folder") or {})
    link_id = link_folder.get("id")
    require(isinstance(team_id, str) and len(team_id) == 64,
            "team create did not return a team database id")
    require(isinstance(link_id, str) and link_id,
            "team create did not return a FolderLink id")
    require(created.get("kind") == "team"
            or (created.get("link") or {}).get("kind") == "team",
            "team create FolderLink did not set kind=team")
    owner_list = app_json(lastdb_env, ["folder", "list", "--db", personal_database])
    matches = [
        row for row in (owner_list.get("items") or [])
        if isinstance(row, dict) and row.get("id") == link_id
    ]
    require(len(matches) == 1, "My Drive did not show the TeamDrive FolderLink")
    require(matches[0].get("shared") is True and matches[0].get("database_id") == team_id,
            "TeamDrive FolderLink did not name the team database")
    require(matches[0].get("team") is True or matches[0].get("kind_link") == "team",
            "TeamDrive FolderLink was not marked as a team drive")
    listed_teams = app_json(lastdb_env, ["team", "list"])
    require(any(isinstance(row, dict) and row.get("database_id") == team_id
                for row in (listed_teams.get("items") or [])),
            "team list did not include TeamDrive")
    print("TeamDrive appeared in My Drive with kind=team", flush=True)

    people = {}
    try:
        people = _await_team_people_prep(prepared)
        writer = people["write"]
        submitter = people["submit"]
        owner_key = app_json(lastdb_env, ["check"]).get("signer")
        require(isinstance(owner_key, str) and len(owner_key) == 64,
                "lastdrive check did not return the owner node key")

        for role, label in _TEAM_PEOPLE:
            home = people[role]["home"]
            apps = people[role]["apps"]
            key = people[role]["key"]
            contact = people[role]["contact"]
            saved = lastdb_env([
                "dev", "exec", "owner", "--", "lastdb", "app", "run", "people", "people",
                "--json", "person", "add", label, "--node-key", key,
                "--contact", str(contact),
            ], timeout=60)
            try:
                body = json.loads(saved.stdout)
            except ValueError as error:
                raise ProofError(f"person add for {label} did not print JSON") from error
            require(body.get("name") == label and body.get("nodeKey") == key,
                    f"owner did not save contact {label}")

            consent = team_root / (label.lower() + ".consent")
            granted = app_json(lastdb_env, [
                "share", "grant", "TeamDrive", "--person", label, "--role", role,
                "--out", str(consent),
            ])
            require(granted.get("database") == team_id and granted.get("role") == role,
                    f"share grant did not give {label} the {role} role on TeamDrive")
            accepted = _person_app(
                binary, home, relay, apps,
                ["share", "accept", str(consent), "--from", owner_key, "--name", "TeamDrive"])
            require(accepted.get("database") == team_id,
                    f"{label} share accept did not join TeamDrive")
            require((accepted.get("link") or {}).get("database_id") == team_id,
                    f"{label} share accept did not place a FolderLink")
            if role == "write":
                require(accepted.get("kind") == "team"
                        or (accepted.get("link") or {}).get("kind") == "team",
                        "writer FolderLink did not set kind=team")

            needed = _ROLE_MAY[role]

            def role_ready(home=home, apps=apps, role=role, label=label):
                body = _person_json(
                    binary, home, relay, apps, ["db", "list", "--json"], timeout=30)
                rows = body.get("databases") if isinstance(body, dict) else None
                if not isinstance(rows, list):
                    return None
                for row in rows:
                    if not isinstance(row, dict) or row.get("id") != team_id:
                        continue
                    may = row.get("may") if isinstance(row.get("may"), dict) else {}
                    if row.get("role") == role and all(
                            may.get(flag) is True for flag in needed):
                        return row
                return None

            poll_until(time.monotonic() + 60, role_ready,
                       f"{label} did not receive the {role} role on TeamDrive")
            print(f"{label} accepted the {role} grant on TeamDrive with a FolderLink",
                  flush=True)

        shown = _person_app(
            binary, writer["home"], relay, writer["apps"], ["drive", "show"])
        personal = shown.get("database")
        require(isinstance(personal, str) and personal,
                "writer drive show did not return a personal database")

        def writer_sees_link():
            try:
                body = _person_app(
                    binary, writer["home"], relay, writer["apps"],
                    ["folder", "list", "--db", personal], timeout=30)
            except ProofError:
                return None
            links = [
                row for row in (body.get("items") or [])
                if isinstance(row, dict) and row.get("database_id") == team_id
            ]
            if len(links) != 1:
                return None
            if links[0].get("team") is True or links[0].get("kind_link") == "team":
                return links[0]
            return None

        poll_until(time.monotonic() + 60, writer_sees_link,
                   "writer My Drive did not show the TeamDrive FolderLink")

        written = _person_app(
            binary, writer["home"], relay, writer["apps"],
            ["file", "add", "--db", team_id, "--path", str(sample),
             "--name", "team-note.txt"])
        file_item = written.get("file") if isinstance(written.get("file"), dict) else {}
        file_id = file_item.get("id")
        require(isinstance(file_id, str) and file_item.get("sha256") == digest,
                "writer did not add team-note.txt to TeamDrive")

        owner_out = team_root / "owner-team-out.txt"

        def owner_sees_file():
            try:
                body = app_json(lastdb_env, ["folder", "list", "--db", team_id])
            except ProofError:
                return None
            if not any(isinstance(row, dict) and row.get("id") == file_id
                       for row in (body.get("items") or [])):
                return None
            try:
                got = app_json(lastdb_env, [
                    "file", "get", file_id, "--db", team_id, "--out", str(owner_out),
                ])
            except ProofError:
                return None
            if owner_out.read_bytes() == sample.read_bytes() and got.get("sha256") == digest:
                return got
            return None

        poll_until(time.monotonic() + 60, owner_sees_file,
                   "the owner did not list team-note.txt with a matching hash")
        print("Org writer added a file to TeamDrive; owner listed it with a hash match",
              flush=True)

        refused = _person_app(
            binary, submitter["home"], relay, submitter["apps"],
            ["file", "add", "--db", team_id, "--path", str(sample),
             "--name", "submit-nope.txt"],
            expect=1)
        require("a write role is needed to attach files" in (refused.stderr or ""),
                "submit member add on TeamDrive did not ask for a write role")
        print("submit member was refused when attaching a file on TeamDrive", flush=True)
    finally:
        _stop_role_people(prepared)


# M2-9 short story. Person homes are keyed by label because the reader and
# the link reader both use the read role. The reader grant uses the same
# proof-only short length as the remove shard, and only around that grant.
_M2_PEOPLE = (
    ("write", "Writer"),
    ("submit", "Submitter"),
    ("read", "Reader"),
    ("read", "LinkReader"),
)


def _start_m2_people_prep(binary, daemon, relay, people_checkout, work):
    """Install the four story people while the owner creates the shared folder."""
    m2_root = Path(work) / "m2"
    m2_root.mkdir(parents=True, exist_ok=True)
    holder = {"people": {}, "error": None, "lock": threading.Lock(), "thread": None, "stop": False}

    def worker():
        try:
            for role, label in _M2_PEOPLE:
                if holder.get("stop"):
                    return
                _prepare_role_person(
                    binary, daemon, relay, people_checkout, m2_root, role, label, holder,
                    key=label)
            print("m2 writer, submitter, reader, and link reader are ready on the local relay",
                  flush=True)
        except Exception as error:  # noqa: BLE001 - proof thread boundary
            holder["error"] = error

    thread = threading.Thread(target=worker, daemon=True)
    holder["thread"] = thread
    thread.start()
    print("preparing m2 people on the local relay", flush=True)
    return holder


def _await_m2_people_prep(holder):
    thread = holder.get("thread")
    if thread is not None:
        thread.join()
    if holder.get("error") is not None:
        raise holder["error"]
    people = holder.get("people") or {}
    require(set(people) == {label for _role, label in _M2_PEOPLE},
            "m2 person setup did not finish for Writer, Submitter, Reader, and LinkReader")
    for _role, label in _M2_PEOPLE:
        row = people[label]
        require(isinstance(row.get("key"), str) and len(row["key"]) == 64,
                f"{label} was not ready before the m2 grants")
    return people


def _m2_add_contact(lastdb_env, label, key, contact):
    saved = lastdb_env([
        "dev", "exec", "owner", "--", "lastdb", "app", "run", "people", "people",
        "--json", "person", "add", label, "--node-key", key,
        "--contact", str(contact),
    ], timeout=60)
    try:
        body = json.loads(saved.stdout)
    except ValueError as error:
        raise ProofError(f"person add for {label} did not print JSON") from error
    require(body.get("name") == label and body.get("nodeKey") == key,
            f"owner did not save contact {label}")


def _m2_wait_role(binary, home, relay, apps, database, role, label):
    needed = _ROLE_MAY[role]

    def ready():
        body = _person_json(
            binary, home, relay, apps, ["db", "list", "--json"], timeout=30)
        rows = body.get("databases") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            return None
        for row in rows:
            if not isinstance(row, dict) or row.get("id") != database:
                continue
            may = row.get("may") if isinstance(row.get("may"), dict) else {}
            if row.get("role") == role and all(may.get(flag) is True for flag in needed):
                return row
        return None

    poll_until(time.monotonic() + 60, ready,
               f"{label} did not receive the {role} role")


def prove_m2_story(lastdb_env, personal_database, *, binary, daemon, relay,
                   owner_home, people_checkout, work, prepared=None):
    """M2-9: one short story across sharing, roles, move, link, team, and removal."""
    import hashlib

    manifest = json.loads((Path(people_checkout) / "lastdb-app.json").read_text(encoding="utf-8"))
    version = manifest.get("version") or ""
    parts = version.split(".")
    require(len(parts) >= 3 and tuple(int(part) for part in parts[:3]) >= (5, 7, 1),
            "the m2 shard needs People 5.7.1 or newer")

    m2_root = Path(work) / "m2"
    m2_root.mkdir(parents=True, exist_ok=True)
    note = m2_root / "story-note.txt"
    note.write_bytes(b"m2-story-v1\n")
    note_digest = hashlib.sha256(note.read_bytes()).hexdigest()
    writer_note = m2_root / "writer-note.txt"
    writer_note.write_bytes(b"m2-writer-v1\n")
    writer_digest = hashlib.sha256(writer_note.read_bytes()).hexdigest()
    carried = m2_root / "carry.txt"
    carried.write_bytes(b"m2-carry-v1\n")
    carry_digest = hashlib.sha256(carried.read_bytes()).hexdigest()
    team_note = m2_root / "team-note.txt"
    team_note.write_bytes(b"m2-team-v1\n")
    team_digest = hashlib.sha256(team_note.read_bytes()).hexdigest()

    if prepared is None:
        prepared = _start_m2_people_prep(
            binary, daemon, relay, people_checkout, work)

    created = app_json(lastdb_env, ["share", "create", "--name", "StoryBox"])
    shared_id = created.get("database")
    require(isinstance(shared_id, str) and len(shared_id) == 64,
            "share create for StoryBox did not return a shared database id")
    added = app_json(lastdb_env, [
        "file", "add", "--db", shared_id, "--path", str(note), "--name", "story-note.txt",
    ])
    note_id = ((added.get("file") or {}).get("id"))
    require(isinstance(note_id, str) and note_id
            and (added.get("file") or {}).get("sha256") == note_digest,
            "owner did not add story-note.txt to StoryBox")

    team = app_json(lastdb_env, ["team", "create", "--name", "StoryTeam"])
    team_id = team.get("database")
    require(isinstance(team_id, str) and len(team_id) == 64,
            "team create did not return a team database id")
    opened = app_json(lastdb_env, ["team", "open", "--name", "StoryTeam"])
    require(opened.get("database") == team_id,
            "team open did not name the StoryTeam database")
    listed_teams = app_json(lastdb_env, ["team", "list"])
    require(any(isinstance(row, dict) and row.get("database_id") == team_id
                for row in (listed_teams.get("items") or [])),
            "team list did not include StoryTeam")

    carried_add = app_json(lastdb_env, [
        "file", "add", "--db", personal_database, "--path", str(carried),
        "--name", "carry.txt",
    ])
    carry_id = ((carried_add.get("file") or {}).get("id"))
    require(isinstance(carry_id, str) and carry_id,
            "owner did not add carry.txt to the personal drive")
    moved = app_json(lastdb_env, [
        "file", "move", carry_id, "--db", personal_database, "--to-db", shared_id,
    ])
    require(moved.get("dest_database") == shared_id
            and (moved.get("file") or {}).get("id") == carry_id,
            "file move did not place carry.txt in StoryBox")
    print("owner created StoryBox and StoryTeam, and moved carry.txt across databases",
          flush=True)

    owner_key = app_json(lastdb_env, ["check"]).get("signer")
    require(isinstance(owner_key, str) and len(owner_key) == 64,
            "lastdrive check did not return the owner node key")

    try:
        people = _await_m2_people_prep(prepared)
        writer = people["Writer"]
        submitter = people["Submitter"]
        reader = people["Reader"]
        link_reader = people["LinkReader"]
        require(not (Path(link_reader["home"]) / "cloud-credentials.json").exists(),
                "the link reader must have no LastDB Cloud account")

        for label, role, person in (
                ("Writer", "write", writer),
                ("Submitter", "submit", submitter)):
            _m2_add_contact(lastdb_env, label, person["key"], person["contact"])
            consent = m2_root / (label.lower() + ".consent")
            granted = app_json(lastdb_env, [
                "share", "grant", "StoryBox", "--person", label, "--role", role,
                "--out", str(consent),
            ])
            require(granted.get("database") == shared_id and granted.get("role") == role,
                    f"share grant did not give {label} the {role} role")
            accepted = _person_app(
                binary, person["home"], relay, person["apps"],
                ["share", "accept", str(consent), "--from", owner_key, "--name", "StoryBox"])
            require(accepted.get("database") == shared_id,
                    f"{label} share accept did not join StoryBox")
            _m2_wait_role(
                binary, person["home"], relay, person["apps"], shared_id, role, label)
            print(f"{label} accepted the {role} grant on StoryBox", flush=True)

        roster = app_json(lastdb_env, ["share", "members", "StoryBox"])
        roles_by_person = {
            row.get("person"): row.get("role")
            for row in roster.get("members") or [] if isinstance(row, dict)
        }
        require(roles_by_person.get("Writer") == "write"
                and roles_by_person.get("Submitter") == "submit",
                "share members did not list Writer and Submitter")

        written = _person_app(
            binary, writer["home"], relay, writer["apps"],
            ["file", "add", "--db", shared_id, "--path", str(writer_note),
             "--name", "writer-note.txt"])
        writer_id = ((written.get("file") or {}).get("id"))
        require(isinstance(writer_id, str)
                and (written.get("file") or {}).get("sha256") == writer_digest,
                "Writer did not add writer-note.txt")
        owner_writer = m2_root / "owner-writer.txt"

        def owner_sees_writer():
            try:
                body = app_json(lastdb_env, ["folder", "list", "--db", shared_id])
            except ProofError:
                return None
            if not any(isinstance(row, dict) and row.get("id") == writer_id
                       for row in (body.get("items") or [])):
                return None
            try:
                got = app_json(lastdb_env, [
                    "file", "get", writer_id, "--db", shared_id, "--out", str(owner_writer),
                ])
            except ProofError:
                return None
            if owner_writer.read_bytes() == writer_note.read_bytes() and (
                    got.get("sha256") == writer_digest):
                return got
            return None

        poll_until(time.monotonic() + 60, owner_sees_writer,
                   "the owner did not see Writer's file with a matching hash")
        refused_submit = _person_app(
            binary, submitter["home"], relay, submitter["apps"],
            ["file", "add", "--db", shared_id, "--path", str(note), "--name", "submit-nope.txt"],
            expect=1)
        require("a write role is needed to attach files" in (refused_submit.stderr or ""),
                "Submitter add did not ask for a write role")
        print("Writer attached a file; Submitter attach was refused", flush=True)

        team_consent = m2_root / "writer-team.consent"
        team_grant = app_json(lastdb_env, [
            "share", "grant", "StoryTeam", "--person", "Writer", "--role", "write",
            "--out", str(team_consent),
        ])
        require(team_grant.get("database") == team_id and team_grant.get("role") == "write",
                "share grant did not give Writer the write role on StoryTeam")
        team_accept = _person_app(
            binary, writer["home"], relay, writer["apps"],
            ["share", "accept", str(team_consent), "--from", owner_key, "--name", "StoryTeam"])
        require(team_accept.get("database") == team_id,
                "Writer share accept did not join StoryTeam")
        _m2_wait_role(
            binary, writer["home"], relay, writer["apps"], team_id, "write", "Writer")
        team_written = _person_app(
            binary, writer["home"], relay, writer["apps"],
            ["file", "add", "--db", team_id, "--path", str(team_note),
             "--name", "team-note.txt"])
        team_file = ((team_written.get("file") or {}).get("id"))
        require(isinstance(team_file, str)
                and (team_written.get("file") or {}).get("sha256") == team_digest,
                "Writer did not add team-note.txt to StoryTeam")
        owner_team = m2_root / "owner-team.txt"

        def owner_sees_team():
            try:
                got = app_json(lastdb_env, [
                    "file", "get", team_file, "--db", team_id, "--out", str(owner_team),
                ])
            except ProofError:
                return None
            if owner_team.read_bytes() == team_note.read_bytes() and (
                    got.get("sha256") == team_digest):
                return got
            return None

        poll_until(time.monotonic() + 60, owner_sees_team,
                   "the owner did not list Writer's StoryTeam file with a matching hash")
        print("Writer added a file on StoryTeam; owner hash matched", flush=True)

        # Removal runs before the public link. An open read grant would still
        # let this reader list the folder after their own grant ends.
        previous_length = os.environ.get("LASTDRIVE_PROOF_GRANT_LENGTH")
        _m2_add_contact(lastdb_env, "Reader", reader["key"], reader["contact"])
        os.environ["LASTDRIVE_PROOF_GRANT_LENGTH"] = _REMOVE_PROOF_GRANT_LENGTH
        proof_length_file = Path(owner_home) / "lastdrive-proof-grant-length"
        proof_length_file.write_text(_REMOVE_PROOF_GRANT_LENGTH + "\n", encoding="utf-8")
        reader_consent = m2_root / "reader.consent"
        try:
            reader_grant = app_json(lastdb_env, [
                "share", "grant", "StoryBox", "--person", "Reader", "--role", "read",
                "--out", str(reader_consent),
            ])
        finally:
            try:
                proof_length_file.unlink()
            except OSError:
                pass
            if previous_length is None:
                os.environ.pop("LASTDRIVE_PROOF_GRANT_LENGTH", None)
            else:
                os.environ["LASTDRIVE_PROOF_GRANT_LENGTH"] = previous_length
        require(reader_grant.get("database") == shared_id
                and reader_grant.get("role") == "read",
                "share grant did not give Reader the read role")
        reader_until = None
        for row in app_json(lastdb_env, ["share", "members", "StoryBox"]).get("members") or []:
            if isinstance(row, dict) and (
                    row.get("person") == "Reader" or row.get("node_key") == reader["key"]):
                reader_until = row.get("access_until_ms")
                break
        require(type(reader_until) is int,
                "share members did not report access_until_ms for the proof grant")
        remaining_ms = reader_until - int(time.time() * 1000)
        require(0 < remaining_ms <= 60_000,
                "proof grant length did not stay at or under 60s")
        reader_accept = _person_app(
            binary, reader["home"], relay, reader["apps"],
            ["share", "accept", str(reader_consent), "--from", owner_key, "--name", "StoryBox"])
        require(reader_accept.get("database") == shared_id,
                "Reader share accept did not join StoryBox")
        _m2_wait_role(
            binary, reader["home"], relay, reader["apps"], shared_id, "read", "Reader")

        def reader_lists():
            try:
                body = _person_app(
                    binary, reader["home"], relay, reader["apps"],
                    ["folder", "list", "--db", shared_id], timeout=30)
            except ProofError:
                return None
            ids = {row.get("id") for row in body.get("items") or [] if isinstance(row, dict)}
            if note_id in ids and carry_id in ids:
                return body
            return None

        poll_until(time.monotonic() + 60, reader_lists,
                   "Reader did not list story-note.txt and the moved carry.txt")
        reader_note = m2_root / "reader-note.txt"
        reader_carry = m2_root / "reader-carry.txt"
        note_got = _person_app(
            binary, reader["home"], relay, reader["apps"],
            ["file", "get", note_id, "--db", shared_id, "--out", str(reader_note)])
        carry_got = _person_app(
            binary, reader["home"], relay, reader["apps"],
            ["file", "get", carry_id, "--db", shared_id, "--out", str(reader_carry)])
        require(reader_note.read_bytes() == note.read_bytes()
                and note_got.get("sha256") == note_digest,
                "Reader download of story-note.txt did not match")
        require(reader_carry.read_bytes() == carried.read_bytes()
                and carry_got.get("sha256") == carry_digest,
                "Reader download of the moved file did not match")
        refused_reader = _person_app(
            binary, reader["home"], relay, reader["apps"],
            ["file", "add", "--db", shared_id, "--path", str(note), "--name", "reader-nope.txt"],
            expect=1)
        require("a write role is needed to attach files" in (refused_reader.stderr or ""),
                "Reader add did not ask for a write role")
        print("Reader listed, downloaded the moved file, and attach was refused", flush=True)

        removed = app_json(lastdb_env, [
            "share", "remove", "StoryBox", "--person", "Reader",
        ])
        until_ms = removed.get("access_until_ms")
        until_date = removed.get("access_until")
        require(removed.get("renewal_stopped") is True
                and type(until_ms) is int
                and isinstance(until_date, str) and len(until_date) == 10
                and isinstance(removed.get("message"), str)
                and "access ends at" in removed["message"]
                and "renewal has stopped" in removed["message"],
                "share remove must name the end and stopped renewal")
        expected = f"access to StoryBox ended on {until_date}"

        def refused_after_end():
            # Each probe waits on the node. The short proof grant period ends
            # while those node calls run.
            if int(time.time() * 1000) < until_ms:
                _person_json(
                    binary, reader["home"], relay, reader["apps"],
                    ["db", "list", "--json"], timeout=30)
                return None
            refused = _person_run(
                binary, reader["home"], relay, reader["apps"],
                ["app", "run", "lastdrive", "lastdrive", "--json",
                 "folder", "list", "--db", shared_id],
                timeout=30, expect=None)
            if refused.returncode == 0:
                return None
            if expected in (refused.stderr or ""):
                return refused.stderr
            return None

        wait_s = max(5.0, (until_ms / 1000.0) - time.time() + 45.0)
        poll_until(time.monotonic() + wait_s, refused_after_end,
                   "Reader was not refused after the grant end")
        print("Reader access ended after share remove", flush=True)

        link_consent = m2_root / "storybox.consent"
        linked = app_json(lastdb_env, [
            "share", "link", "StoryBox", "--out", str(link_consent),
        ])
        require(linked.get("database") == shared_id and linked.get("public_read") is True,
                "share link did not grant public read on StoryBox")
        link_roster = app_json(lastdb_env, ["share", "members", "StoryBox"])
        require(any(isinstance(row, dict) and row.get("role") == "read" and (
            row.get("public_read") is True or row.get("person") == "any"
            or row.get("node_key") == "any")
                    for row in (link_roster.get("members") or [])),
                "share members did not show the public read entry")
        link_accept = _person_app(
            binary, link_reader["home"], relay, link_reader["apps"],
            ["share", "accept", str(link_consent), "--from", owner_key, "--name", "StoryBox"])
        require(link_accept.get("database") == shared_id,
                "LinkReader share accept did not join StoryBox")
        _m2_wait_role(
            binary, link_reader["home"], relay, link_reader["apps"],
            shared_id, "read", "LinkReader")

        def link_lists_note():
            try:
                body = _person_app(
                    binary, link_reader["home"], relay, link_reader["apps"],
                    ["folder", "list", "--db", shared_id], timeout=30)
            except ProofError:
                return None
            if any(isinstance(row, dict) and row.get("id") == note_id
                   for row in (body.get("items") or [])):
                return body
            return None

        poll_until(time.monotonic() + 60, link_lists_note,
                   "LinkReader did not list story-note.txt")
        link_out = m2_root / "link-out.txt"
        link_got = _person_app(
            binary, link_reader["home"], relay, link_reader["apps"],
            ["file", "get", note_id, "--db", shared_id, "--out", str(link_out)])
        require(link_out.read_bytes() == note.read_bytes()
                and link_got.get("sha256") == note_digest,
                "LinkReader download did not match the owner file")
        refused_link = _person_app(
            binary, link_reader["home"], relay, link_reader["apps"],
            ["file", "add", "--db", shared_id, "--path", str(note), "--name", "link-nope.txt"],
            expect=1)
        require("a write role is needed to attach files" in (refused_link.stderr or ""),
                "LinkReader add did not ask for a write role")
        ended_link = app_json(lastdb_env, ["share", "link-end", "StoryBox"])
        require(ended_link.get("renewal_stopped") is True
                and isinstance(ended_link.get("message"), str)
                and "access ends at" in ended_link["message"]
                and "renewal has stopped" in ended_link["message"],
                "share link-end must name the end and stopped renewal")
        print("LinkReader listed and downloaded StoryBox; write refused; link-end reported",
              flush=True)
        print("m2 story: shared folder, team drive, roles, move, link, and removal",
              flush=True)
    finally:
        _stop_role_people(prepared)


def folder_tree(list_folder, database):
    def walk(current, parent):
        args = ["folder", "list", "--db", current]
        if parent:
            args.extend(["--parent", parent])
        body = list_folder(args)
        items = body.get("items")
        require(isinstance(items, list), "folder list did not return items")
        linked = body.get("linked_database")
        child_db = linked if isinstance(linked, str) and linked else current
        rows = []
        for item in items:
            require(isinstance(item, dict) and isinstance(item.get("id"), str),
                    "folder list returned an item with no id")
            row = {
                "id": item["id"],
                "kind": item.get("kind"),
                "name": item.get("name"),
                "parent_id": item.get("parent_id"),
            }
            if item.get("kind") == "folder":
                row["children"] = walk(child_db, item["id"])
            rows.append(row)
        return rows
    return walk(database, "")


def _owner_session(lastdb_env):
    """Owner home and loopback relay from the disposable lastdb dev session."""
    session = json.loads(lastdb_env(["dev", "status", "--json"], timeout=30).stdout)
    nodes = session.get("nodes") if isinstance(session, dict) else None
    relay = (session.get("relay") or {}).get("url") if isinstance(session, dict) else None
    require(isinstance(nodes, list) and nodes and isinstance(nodes[0].get("home"), str),
            "lastdb dev status did not name the owner home")
    require(isinstance(relay, str) and relay.startswith("http://127.0.0.1:"),
            "lastdb dev status did not name the loopback relay")
    return nodes[0]["home"], relay


def _pair_second_device(lastdb_env, *, binary, daemon, work, database, drive):
    """Pair a second local device onto the owner's personal drive. Returns helpers."""
    owner_home, relay = _owner_session(lastdb_env)
    second = {}
    second_home = work / "b"
    mailbox, mailbox_url = start_mailbox()
    second["mailbox"] = mailbox
    second["proc"], second["log"] = start_node(
        daemon, binary, second_home, relay, work / "device-b.log")
    fingerprint, code = pair_device(binary, owner_home, second_home, relay, mailbox_url)
    stop_node(second["proc"])
    second["proc"] = None
    if second.get("log") is not None:
        second["log"].close()
        second["log"] = None
    run_device(
        binary, second_home, relay,
        ["pair", "import", "--commit", code, "--confirm", fingerprint, "--json"],
        timeout=60, pairing=True, mailbox=mailbox_url)
    people = people_source()
    second["proc"], second["log"] = start_node(
        daemon, binary, second_home, relay, work / "device-b.log")
    run_device(binary, second_home, relay, [
        "app", "install", "--from-checkout", str(people), "--accept-install"], timeout=240)
    run_device(binary, second_home, relay, [
        "app", "install", "--from-checkout", str(ROOT), "--accept-install"], timeout=120)

    def second_has_drive():
        body = device_json(binary, second_home, relay, ["db", "list", "--json"], timeout=30)
        rows = body.get("databases") if isinstance(body, dict) else None
        if isinstance(rows, list) and any(
                isinstance(row, dict) and row.get("id") == database for row in rows):
            return True
        return None

    poll_until(time.monotonic() + 60, second_has_drive,
               "the second device did not receive the personal drive")
    turned_b = app_on(binary, second_home, relay, ["setting", "on"])
    require(turned_b.get("database") == database and turned_b.get("drive") == drive,
            "the second device did not open the same personal drive")
    print("second device opened the same personal drive", flush=True)
    second_app = lambda args, timeout=60: app_on(
        binary, second_home, relay, args, timeout=timeout)
    return {
        "second": second,
        "second_home": second_home,
        "second_app": second_app,
        "owner_home": owner_home,
        "relay": relay,
        "daemon": daemon,
        "people": people,
    }


OLD_LASTDRIVE = "5753033ad667cfd5e3b307c0619b6e4e29142eed"


def _old_lastdrive_checkout(work):
    """Extract LastDrive main at 5753033a. Fetch that commit when the checkout is shallow."""
    present = subprocess.run(
        ["git", "cat-file", "-e", OLD_LASTDRIVE + "^{commit}"],
        cwd=ROOT, capture_output=True, text=True)
    if present.returncode != 0:
        fetched = subprocess.run(
            ["git", "fetch", "--depth", "1", "origin", OLD_LASTDRIVE],
            cwd=ROOT, capture_output=True, text=True, timeout=60)
        require(fetched.returncode == 0,
                "could not fetch LastDrive main at 5753033a: "
                + " ".join((fetched.stderr or fetched.stdout or "").split()))
    dest = Path(work) / "old-lastdrive"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    archive = subprocess.run(
        ["git", "archive", OLD_LASTDRIVE],
        cwd=ROOT, capture_output=True, timeout=30)
    require(archive.returncode == 0, "could not archive LastDrive main at 5753033a")
    extracted = subprocess.run(
        ["tar", "-x", "-C", str(dest)], input=archive.stdout, capture_output=True, timeout=30)
    require(extracted.returncode == 0, "could not extract LastDrive main at 5753033a")
    manifest = json.loads((dest / "lastdb-app.json").read_text(encoding="utf-8"))
    require(manifest.get("version") == "0.0.24",
            "LastDrive at 5753033a is not version 0.0.24")
    return dest


def _prove_upgrade_names_refused_database(owner_home, database):
    """A needs_upgrade refusal names the database that refused, not --db."""
    from types import SimpleNamespace
    from client import LastDBError
    from lastdb_app_python import ApiError
    from main import _error_line

    previous = os.environ.get("LASTDB_SOCKET_PATH")
    os.environ["LASTDB_SOCKET_PATH"] = str(Path(owner_home) / "owner.sock")
    try:
        refusal = ApiError(
            "read", 409,
            {"error": {"code": "needs_upgrade", "message": "needs upgrade"}},
            None)
        error = LastDBError(refusal, {"reads": [{"database": database}]})
        line = _error_line(error, SimpleNamespace(db="other-folder"))
    finally:
        if previous is None:
            os.environ.pop("LASTDB_SOCKET_PATH", None)
        else:
            os.environ["LASTDB_SOCKET_PATH"] = previous
    require(line == "lastdrive has changes that need a newer LastDB on this device; "
            "update LastDB to keep syncing it",
            "the needs-upgrade line named --db instead of the refused database")
    require("409" not in line and "HTTP" not in line and "other-folder" not in line,
            "the needs-upgrade line still names an HTTP status or the wrong folder")


def prove_compat(lastdb_env, database, *, binary, work, owner_chunks):
    """Chunking-off refusal, then LastDrive 0.0.24 on a drive that holds a chunked file.

    Pins stay on this device and add no schema. Usage writes no record. The
    needs-upgrade line is the message LastDrive prints for a needs_upgrade
    refusal. A format-44 LastDB cannot sync with this local relay: it still
    calls retired log/streams, which answers 404, so the stall itself is not
    reproduced here.
    """
    import hashlib
    from errors import needs_upgrade_message

    folder = Path(work) / "compat-files"
    folder.mkdir(parents=True, exist_ok=True)
    over = folder / "over-limit.bin"
    with over.open("wb") as handle:
        handle.truncate(FILE_LIMIT + 1)
    refused = lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "run",
                          "lastdrive", "lastdrive", "file", "add", "--db", database,
                          "--path", str(over)], timeout=60, expect=1)
    lines = [line for line in (refused.stderr or "").splitlines() if line.strip()]
    require(len(lines) == 1 and CHUNKING_OFF_MESSAGE in lines[0],
            "a file one byte over 33554403 was not refused with one plain line")
    require("HTTP" not in lines[0], "the chunking-off refusal printed an HTTP status")
    print("chunking off kept the 33554403-byte limit", flush=True)

    owner_home, relay = _owner_session(lastdb_env)
    daemon = daemon_bin(binary)
    lastdb_env(["dev", "stop", "owner"], timeout=60)
    owner_chunks["proc"], owner_chunks["log"] = start_node(
        daemon, binary, Path(owner_home), relay, work / "compat-owner.log", file_chunks=True)
    claim_session_process(owner_home, owner_chunks["proc"])
    print("owner restarted with LASTDB_FILE_CHUNKS=1", flush=True)
    big = folder / "big.bin"
    payload_mark = b"compat-chunked"
    with big.open("wb") as handle:
        handle.write(payload_mark)
        handle.truncate(40 * 1024 * 1024)
    digest = hashlib.sha256()
    with big.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    added = app_json(lastdb_env, [
        "file", "add", "--db", database, "--path", str(big), "--name", "big.bin",
    ])
    item = added.get("file") if isinstance(added.get("file"), dict) else {}
    require(item.get("size") == 40 * 1024 * 1024 and item.get("sha256") == digest.hexdigest(),
            "the chunked file was not stored with its full size and hash")
    created = app_json(lastdb_env, [
        "folder", "create", "--db", database, "--name", "Pinned",
    ])
    folder_id = (created.get("folder") or {}).get("id")
    require(isinstance(folder_id, str) and folder_id, "folder create did not return an id")
    pinned = app_json(lastdb_env, ["pin", folder_id, "--db", database])
    require(pinned.get("folder_id") == folder_id or pinned.get("folder") == folder_id
            or folder_id in json.dumps(pinned),
            "pin did not record the folder")
    shown = app_json(lastdb_env, ["setting", "show"])
    schemas = []
    for row in shown.get("databases") or []:
        if isinstance(row, dict) and row.get("id") == database:
            schemas = row.get("schemas") or []
    require(set(schemas) == {"lastdrive/DriveAction", "lastdrive/FileVersion", "lastdrive/FolderLink"},
            "pin or the chunked file added a schema")
    app_json(lastdb_env, ["usage", "--db", database])
    shown = app_json(lastdb_env, ["setting", "show"])
    schemas = []
    for row in shown.get("databases") or []:
        if isinstance(row, dict) and row.get("id") == database:
            schemas = row.get("schemas") or []
    require(set(schemas) == {"lastdrive/DriveAction", "lastdrive/FileVersion", "lastdrive/FolderLink"},
            "usage added a schema")
    line = needs_upgrade_message("Pinned")
    require(line == "Pinned has changes that need a newer LastDB on this device; "
            "update LastDB to keep syncing it",
            "the needs-upgrade line does not name the folder")
    require("409" not in line and "HTTP" not in line,
            "the needs-upgrade line still names an HTTP status")
    _prove_upgrade_names_refused_database(owner_home, database)

    old = _old_lastdrive_checkout(work)
    lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "install",
                "--from-checkout", str(old), "--accept-install"], timeout=120)
    listed = app_json(lastdb_env, ["file", "list", "--db", database])
    names = [row.get("name") for row in listed.get("items") or [] if isinstance(row, dict)]
    require("big.bin" in names, "LastDrive 0.0.24 did not list the chunked file")
    folders = app_json(lastdb_env, ["folder", "list", "--db", database])
    folder_names = [row.get("name") for row in folders.get("items") or [] if isinstance(row, dict)]
    require("Pinned" in folder_names and "big.bin" in folder_names,
            "LastDrive 0.0.24 folder list missed the new drive contents")
    out = folder / "old-big.bin"
    got = app_json(lastdb_env, [
        "file", "get", item["id"], "--db", database, "--out", str(out),
    ])
    require(out.stat().st_size == 40 * 1024 * 1024 and got.get("sha256") == digest.hexdigest(),
            "LastDrive 0.0.24 did not download the chunked file")
    opened = lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "run",
                         "lastdrive", "lastdrive", "file", "open", item["id"],
                         "--db", database], timeout=60, expect=1)
    open_lines = [line for line in (opened.stderr or "").splitlines() if line.strip()]
    require(len(open_lines) == 1 and "use file get" in open_lines[0],
            "LastDrive 0.0.24 open of the chunked binary was not one clear line")
    require("Traceback" not in (opened.stderr or ""),
            "LastDrive 0.0.24 crashed while opening the chunked file")
    print("LastDrive 0.0.24 listed the drive and downloaded the chunked file", flush=True)

    lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "install",
                "--from-checkout", str(ROOT), "--accept-install"], timeout=120)
    again = app_json(lastdb_env, ["file", "list", "--db", database])
    again_names = [row.get("name") for row in again.get("items") or [] if isinstance(row, dict)]
    require("big.bin" in again_names, "current LastDrive did not list the chunked file")
    current_out = folder / "new-big.bin"
    current = app_json(lastdb_env, [
        "file", "get", item["id"], "--db", database, "--out", str(current_out),
    ])
    require(current.get("sha256") == digest.hexdigest(),
            "current LastDrive did not download the same chunked file")
    print("current LastDrive opened the same drive after LastDrive 0.0.24", flush=True)

def check_manifest(*, stop=True, exercise=False, shard=None):
    """Acceptance for M1-1: create once, find the same personal drive after restart."""
    if shard not in (None, "m1", "share", "move", "roles", "team", "remove", "link", "m2",
                     "large", "pin", "usage", "compat"):
        raise ProofError(
            "shard must be m1, share, move, roles, team, remove, link, m2, large, pin, usage, compat, or omitted")
    binary = lastdb_bin()
    people = people_source()
    work = Path(os.environ.get("TMPDIR") or os.environ.get("RUNNER_TEMP") or "/tmp").resolve()
    state = Path(os.environ.get("XDG_STATE_HOME") or (work / "lastdb-state"))
    state.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["XDG_STATE_HOME"] = str(state)
    env["TMPDIR"] = str(work)
    launcher = ensure_launcher(binary)
    env["PATH"] = str(launcher.parent) + os.pathsep + env.get("PATH", os.defpath)

    def lastdb_env(args, timeout, *, expect=0):
        shown = " ".join(shlex.quote(part) for part in [binary, *args])
        print("+ " + shown, flush=True)
        current = os.environ.copy()
        current["XDG_STATE_HOME"] = str(state)
        current["TMPDIR"] = str(work)
        current["PATH"] = str(launcher.parent) + os.pathsep + current.get("PATH", os.defpath)
        try:
            result = subprocess.run(
                [binary, *args], capture_output=True, text=True,
                timeout=timeout, cwd=ROOT, env=current)
        except subprocess.TimeoutExpired as error:
            raise ProofError(f"command exceeded {timeout}s: {args[0]}") from error
        if expect is not None and result.returncode != expect:
            show(result.stdout)
            show(result.stderr)
            raise ProofError(f"command failed ({result.returncode}): lastdb {' '.join(args)}")
        show(result.stdout)
        return result

    started = False
    second = {}
    owner_chunks = {}
    role_prep = None
    team_prep = None
    try:
        checked = lastdb_env(["dev", "check", "--json"], timeout=180)
        payload = json.loads(checked.stdout)
        require(isinstance(payload, dict), "lastdb dev check --json did not print an object")
        require(payload.get("ok") is True, "lastdb dev check did not accept the manifest")
        require(payload.get("app") == "lastdrive", "lastdb dev check did not name lastdrive")
        stages = {row.get("stage"): row.get("status") for row in payload.get("checks") or []
                  if isinstance(row, dict)}
        for stage in ("prepare", "install", "probe"):
            require(stages.get(stage) == "passed", f"lastdb dev check did not pass {stage}")
        up = lastdb_env(["dev", "up", "--json"], timeout=120)
        started = True
        require_ready_owner(up)
        lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "install",
                    "--from-checkout", str(people), "--accept-install"], timeout=240)
        if exercise:
            lastdb_env(["dev", "exec", "owner", "--", "lastdb", "db", "create", "notes", "--json"],
                       timeout=60)
        before_install = None
        if exercise:
            before_install = database_snapshot(
                owner_json(lastdb_env, ["db", "list", "--json"]).get("databases"))
            require(any(row.get("name") == "personal" for row in before_install),
                    "the disposable node has no personal database")
            require(any(row.get("name") == "notes" for row in before_install),
                    "the proof did not create the notes database")
        lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "install",
                    "--from-checkout", str(ROOT), "--accept-install"], timeout=120)
        ready = app_json(lastdb_env, ["check"])
        require(ready.get("ready") is True and ready.get("app") == "lastdrive",
                "installed lastdrive check did not report ready")
        if exercise and shard == "share":
            # Own relay/devices for empty shared-folder create and share-existing.
            # M0/M1, file move, and roles live on the other shards.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            paired = _pair_second_device(
                lastdb_env, binary=binary, daemon=daemon_bin(binary), work=work,
                database=database, drive=drive)
            second = paired["second"]
            second_app = paired["second_app"]
            prove_shared_folder_create(lastdb_env, database, second=second_app)
            prove_share_existing_folder(lastdb_env, database, second=second_app)
        elif exercise and shard == "move":
            # Own relay/devices for file move both ways. M0/M1, share, and
            # roles live on the other shards.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            movebox = app_json(lastdb_env, ["share", "create", "--name", "MoveBox"])
            movebox_id = movebox.get("database")
            movebox_link = ((movebox.get("link") or {}).get("folder") or {}).get("id")
            require(isinstance(movebox_id, str) and len(movebox_id) == 64,
                    "share create for MoveBox did not return a shared database id")
            require(isinstance(movebox_link, str) and movebox_link,
                    "share create for MoveBox did not return a FolderLink id")
            print("MoveBox created before the second device is paired", flush=True)
            daemon = daemon_bin(binary)
            paired = _pair_second_device(
                lastdb_env, binary=binary, daemon=daemon, work=work,
                database=database, drive=drive)
            second = paired["second"]
            second_app = paired["second_app"]
            notes_id, conflict_id = prove_file_conflicts(
                lastdb_env, database, second_replace=second_app)
            prove_file_move_across(
                lastdb_env, database, second=second_app,
                shared_id=movebox_id, movebox_link=movebox_link,
                notes_id=notes_id, conflict_id=conflict_id)
        elif exercise and shard == "roles":
            # Own relay for RolesBox grants. Roles do not need a paired
            # second device. Person homes install while RolesBox is created.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            owner_home, relay = _owner_session(lastdb_env)
            daemon = daemon_bin(binary)
            role_prep = _start_role_people_prep(
                binary, daemon, relay, people, work)
            prove_shared_roles(
                lastdb_env, database,
                binary=binary, daemon=daemon, relay=relay,
                owner_home=owner_home, people_checkout=people, work=work,
                prepared=role_prep)
        elif exercise and shard == "team":
            # Own relay for TeamDrive. No paired second device. Person homes
            # install while the owner creates the team drive.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            owner_home, relay = _owner_session(lastdb_env)
            daemon = daemon_bin(binary)
            team_prep = _start_team_people_prep(
                binary, daemon, relay, people, work)
            prove_team_drive(
                lastdb_env, database,
                binary=binary, daemon=daemon, relay=relay,
                owner_home=owner_home, people_checkout=people, work=work,
                prepared=team_prep)
        elif exercise and shard == "remove":
            # Own relay for RemoveBox grant ending. One reader person home.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            owner_home, relay = _owner_session(lastdb_env)
            daemon = daemon_bin(binary)
            remove_prep = _start_remove_people_prep(
                binary, daemon, relay, people, work)
            prove_grant_removal(
                lastdb_env, database,
                binary=binary, daemon=daemon, relay=relay,
                owner_home=owner_home, people_checkout=people, work=work,
                prepared=remove_prep)
        elif exercise and shard == "m2":
            # Own relay for the short M2 story. Four person homes install
            # while the owner creates the shared folder and team drive.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            owner_home, relay = _owner_session(lastdb_env)
            daemon = daemon_bin(binary)
            m2_prep = _start_m2_people_prep(
                binary, daemon, relay, people, work)
            prove_m2_story(
                lastdb_env, database,
                binary=binary, daemon=daemon, relay=relay,
                owner_home=owner_home, people_checkout=people, work=work,
                prepared=m2_prep)
        elif exercise and shard == "link":
            # Own relay for LinkBox Deliver links. One accountless reader home.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            owner_home, relay = _owner_session(lastdb_env)
            daemon = daemon_bin(binary)
            link_prep = _start_link_people_prep(
                binary, daemon, relay, people, work)
            prove_readonly_link(
                lastdb_env, database,
                binary=binary, daemon=daemon, relay=relay,
                owner_home=owner_home, people_checkout=people, work=work,
                prepared=link_prep)
        elif exercise and shard == "large":
            # Writer-only LASTDB_FILE_CHUNKS=1. lastdb dev strips that env, so
            # stop the owner and restart lastdbd with the flag, then pair B
            # without it. Do not dev up again or the flag is lost.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            owner_home, relay = _owner_session(lastdb_env)
            daemon = daemon_bin(binary)
            lastdb_env(["dev", "stop", "owner"], timeout=60)
            owner_chunks["proc"], owner_chunks["log"] = start_node(
                daemon, binary, Path(owner_home), relay,
                work / "owner-chunks.log", file_chunks=True)
            claim_session_process(owner_home, owner_chunks["proc"])
            print("owner restarted with LASTDB_FILE_CHUNKS=1", flush=True)
            paired = _pair_second_device(
                lastdb_env, binary=binary, daemon=daemon, work=work,
                database=database, drive=drive)
            second = paired["second"]
            prove_large_file(
                lastdb_env, database,
                second=paired["second_app"],
                second_holder=second,
                owner_home=paired["owner_home"],
                binary=binary,
                daemon=daemon,
                relay=paired["relay"],
                work=work)
        elif exercise and shard == "pin":
            # Writer-only LASTDB_FILE_CHUNKS=1. Same restart path as large.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            owner_home, relay = _owner_session(lastdb_env)
            daemon = daemon_bin(binary)
            lastdb_env(["dev", "stop", "owner"], timeout=60)
            owner_chunks["proc"], owner_chunks["log"] = start_node(
                daemon, binary, Path(owner_home), relay,
                work / "owner-chunks.log", file_chunks=True)
            claim_session_process(owner_home, owner_chunks["proc"])
            print("owner restarted with LASTDB_FILE_CHUNKS=1", flush=True)
            nested = prepare_nested_pin_share(lastdb_env, database, work)
            paired = _pair_second_device(
                lastdb_env, binary=binary, daemon=daemon, work=work,
                database=database, drive=drive)
            second = paired["second"]
            prove_pin_offline(
                lastdb_env, database,
                second=paired["second_app"],
                second_holder=second,
                owner_home=paired["owner_home"],
                binary=binary,
                daemon=daemon,
                relay=paired["relay"],
                work=work,
                nested_share=nested)
        elif exercise and shard == "usage":
            # Writer LASTDB_FILE_CHUNKS=1 so the chunked file can be added.
            # No second device: usage is read on the owner.
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            owner_home, relay = _owner_session(lastdb_env)
            daemon = daemon_bin(binary)
            lastdb_env(["dev", "stop", "owner"], timeout=60)
            owner_chunks["proc"], owner_chunks["log"] = start_node(
                daemon, binary, Path(owner_home), relay,
                work / "owner-chunks.log", file_chunks=True)
            claim_session_process(owner_home, owner_chunks["proc"])
            print("owner restarted with LASTDB_FILE_CHUNKS=1", flush=True)
            prove_storage_usage(
                lastdb_env, database, binary=binary, owner_home=owner_home, work=work)
        elif exercise and shard == "compat":
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            prove_compat(
                lastdb_env, database, binary=binary, work=work, owner_chunks=owner_chunks)
        elif exercise:
            before = before_install
            shown = app_json(lastdb_env, ["setting", "show"])
            require(shown.get("enabled") is False, "LastDrive is not off after install")
            require(shown.get("drive") in (None, ""), "LastDrive named a drive while off")
            after_install = database_snapshot(
                owner_json(lastdb_env, ["db", "list", "--json"]).get("databases"))
            require(after_install == before, "installing LastDrive changed the database list")
            require(not any(row.get("name") == "lastdrive" for row in after_install),
                    "installing LastDrive created a drive database")
            installed_schemas = schemas_by_id(shown.get("databases"))
            require(set(installed_schemas) == {row["id"] for row in before},
                    "setting show did not list the databases that already existed")
            notes = next(row["id"] for row in before if row.get("name") == "notes")
            require(installed_schemas.get(notes) == [],
                    "installing LastDrive placed schemas on the notes database")
            refused = lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "run",
                                  "lastdrive", "lastdrive", "drive", "create", "--name", "proof-drive"],
                                 timeout=60, expect=1)
            require("LastDrive is off" in (refused.stderr or ""),
                    "drive create while off did not say LastDrive is off")
            share_refused = lastdb_env(
                ["dev", "exec", "owner", "--", "lastdb", "app", "run",
                 "lastdrive", "lastdrive", "share", "create", "--name", "SharedNotes"],
                timeout=60, expect=1)
            require("LastDrive is off" in (share_refused.stderr or ""),
                    "share create while off did not say LastDrive is off")
            still_off = database_snapshot(
                owner_json(lastdb_env, ["db", "list", "--json"]).get("databases"))
            require(still_off == before,
                    "a refused drive or share create changed the database list")
            turned = app_json(lastdb_env, ["setting", "on"])
            database = turned.get("database")
            drive = turned.get("drive")
            require(turned.get("enabled") is True, "setting on did not turn LastDrive on")
            require(isinstance(database, str) and database and drive == database,
                    "setting on did not return the new database id")
            require(turned.get("name") == "lastdrive", "setting on did not name the drive database lastdrive")
            require(turned.get("schemas") == [
                "lastdrive/DriveAction", "lastdrive/FileVersion", "lastdrive/FolderLink"],
                    "setting on did not place the three LastDrive schemas")
            after_on = database_snapshot(
                owner_json(lastdb_env, ["db", "list", "--json"]).get("databases"))
            require(database not in {row["id"] for row in before},
                    "setting on reused an existing database")
            require([row for row in after_on if row["id"] != database] == before,
                    "turning LastDrive on changed another database")
            require(any(row["id"] == database and row.get("name") == "lastdrive" for row in after_on),
                    "turning LastDrive on did not create the drive database")
            on_show = app_json(lastdb_env, ["setting", "show"])
            require(on_show.get("enabled") is True and on_show.get("drive") == database,
                    "setting show did not report the drive created by setting on")
            on_schemas = schemas_by_id(on_show.get("databases"))
            for row in before:
                require(on_schemas.get(row["id"]) == installed_schemas.get(row["id"]),
                        f"turning LastDrive on changed schemas on {row.get('name') or row['id']}")
            require(on_schemas.get(database) == [
                "lastdrive/DriveAction", "lastdrive/FileVersion", "lastdrive/FolderLink"],
                    "the drive database does not hold the three LastDrive schemas")
            opened = app_json(lastdb_env, ["drive", "show"])
            require(opened.get("database") == database and opened.get("drive") == drive,
                    "drive show did not open the personal drive created by setting on")
            require(opened.get("name") == "lastdrive", "drive show did not name the personal drive lastdrive")
            require(opened.get("schemas") == [
                "lastdrive/DriveAction", "lastdrive/FileVersion", "lastdrive/FolderLink"],
                    "drive show did not list the three LastDrive schemas")
            item = "proof-folder"
            written = app_json(lastdb_env, [
                "action", "write", "--db", database, "--drive", drive,
                "--action", "create_folder", "--item", item, "--kind", "folder",
                "--parent", "", "--name", "Proof",
            ])
            action_key = written.get("action_id")
            record = written.get("record")
            require(isinstance(action_key, str) and action_key, "action write returned no action id")
            require(isinstance(record, dict) and record.get("action") == "create_folder"
                    and record.get("item_id") == item and record.get("name") == "Proof",
                    "action write did not store the create_folder action")
            shown = app_json(lastdb_env, [
                "action", "show", "--db", database, "--drive", drive, "--id", action_key,
            ])
            require(shown.get("record") == record, "action show did not read back the written action")
            require(shown.get("revision") == written.get("revision"),
                    "action show returned a different revision")
            print("LastDrive stayed off, then on created one drive database", flush=True)
            print("one action written and read back", flush=True)
            # Keep the session. Restart must find the same personal drive.
            lastdb_env(["dev", "down"], timeout=60)
            restarted = lastdb_env(["dev", "up", "--json"], timeout=120)
            require_ready_owner(restarted)
            after_restart = database_snapshot(
                owner_json(lastdb_env, ["db", "list", "--json"]).get("databases"))
            require(after_restart == after_on,
                    "restarting the node changed the database list")
            require(any(row["id"] == database and row.get("name") == "lastdrive" for row in after_restart),
                    "the personal drive was missing after restart")
            setting_after = app_json(lastdb_env, ["setting", "show"])
            require(setting_after.get("enabled") is True and setting_after.get("drive") == database,
                    "setting show did not find the personal drive after restart")
            opened_again = app_json(lastdb_env, ["drive", "show"])
            require(opened_again.get("database") == database and opened_again.get("drive") == drive,
                    "drive show did not open the same personal drive after restart")
            require(opened_again.get("schemas") == [
                "lastdrive/DriveAction", "lastdrive/FileVersion", "lastdrive/FolderLink"],
                    "drive show lost LastDrive schemas after restart")
            again = app_json(lastdb_env, ["setting", "on"])
            require(again.get("database") == database and again.get("drive") == drive,
                    "setting on after restart created a different drive database")
            after_again = database_snapshot(
                owner_json(lastdb_env, ["db", "list", "--json"]).get("databases"))
            require(after_again == after_on,
                    "setting on after restart changed the database list")
            shown_again = app_json(lastdb_env, [
                "action", "show", "--db", database, "--drive", drive, "--id", action_key,
            ])
            require(shown_again.get("record") == record,
                    "action show after restart did not read back the written action")
            require(shown_again.get("revision") == written.get("revision"),
                    "action show after restart returned a different revision")
            print("personal drive found again after restart", flush=True)
            alpha = app_json(lastdb_env, ["folder", "create", "--db", database, "--name", "Alpha"])
            beta = app_json(lastdb_env, ["folder", "create", "--db", database, "--name", "Beta"])
            alpha_id = (alpha.get("folder") or {}).get("id")
            beta_id = (beta.get("folder") or {}).get("id")
            require(isinstance(alpha_id, str) and alpha_id and isinstance(beta_id, str) and beta_id,
                    "folder create did not return folder ids")
            listed = app_json(lastdb_env, ["folder", "list", "--db", database])
            names = sorted(item.get("name") for item in listed.get("items") or [] if isinstance(item, dict))
            require(names == ["Alpha", "Beta", "Proof"],
                    "folder list did not rebuild the root folders from the actions")
            lastdb_env(["dev", "down"], timeout=60)
            rebuilt = lastdb_env(["dev", "up", "--json"], timeout=120)
            require_ready_owner(rebuilt)
            listed_again = app_json(lastdb_env, ["folder", "list", "--db", database])
            require(listed_again.get("items") == listed.get("items"),
                    "folder list after restart did not rebuild the same tree")
            print("folder tree rebuilt from actions after restart", flush=True)

            # File-move and roles live on their own shards. The full local
            # proof still creates MoveBox before pairing so that path stays covered.
            with_movebox = shard is None
            movebox_id = None
            movebox_link = None
            if with_movebox:
                movebox = app_json(lastdb_env, ["share", "create", "--name", "MoveBox"])
                movebox_id = movebox.get("database")
                movebox_link = ((movebox.get("link") or {}).get("folder") or {}).get("id")
                require(isinstance(movebox_id, str) and len(movebox_id) == 64,
                        "share create for MoveBox did not return a shared database id")
                require(isinstance(movebox_link, str) and movebox_link,
                        "share create for MoveBox did not return a FolderLink id")
                owner_movebox = app_json(lastdb_env, [
                    "folder", "list", "--db", database, "--parent", movebox_link,
                ])
                require(owner_movebox.get("linked_database") == movebox_id,
                        "listing MoveBox did not follow the FolderLink before pairing")
                print("MoveBox created before the second device is paired", flush=True)

            daemon = daemon_bin(binary)
            paired = _pair_second_device(
                lastdb_env, binary=binary, daemon=daemon, work=work,
                database=database, drive=drive)
            second = paired["second"]
            second_home = paired["second_home"]
            second_app = paired["second_app"]
            owner_home = paired["owner_home"]
            relay = paired["relay"]
            if shard is None:
                role_prep = _start_role_people_prep(
                    binary, daemon, relay, people, work)
            from_b = second_app([
                "folder", "create", "--db", database, "--name", "FromB",
            ])
            from_b_id = (from_b.get("folder") or {}).get("id")
            require(isinstance(from_b_id, str) and from_b_id,
                    "the second device did not create a folder")

            def trees():
                try:
                    left = folder_tree(lambda args: app_json(lastdb_env, args), database)
                    right = folder_tree(second_app, database)
                except ProofError:
                    return None
                if left == right:
                    return left
                return None

            before = poll_until(time.monotonic() + 60, trees,
                                "the two devices did not show the same tree before the crossed moves")
            expected_before = ["Alpha", "Beta", "FromB", "Proof"]
            if with_movebox:
                expected_before = ["Alpha", "Beta", "FromB", "MoveBox", "Proof"]
            require(sorted(row["name"] for row in before) == expected_before,
                    "the shared tree did not list the expected root folders before crossed moves")

            move_a = "99991231T235959000001Z-movea"
            move_b = "99991231T235959000002Z-moveb"
            app_json(lastdb_env, [
                "action", "write", "--db", database, "--drive", drive,
                "--action", "move", "--item", alpha_id, "--kind", "folder",
                "--parent", "", "--new-parent", beta_id, "--id", move_a,
            ])
            second_app([
                "action", "write", "--db", database, "--drive", drive,
                "--action", "move", "--item", beta_id, "--kind", "folder",
                "--parent", "", "--new-parent", alpha_id, "--id", move_b,
            ])

            expected_after = {"Beta", "FromB", "Proof"}
            if with_movebox:
                expected_after.add("MoveBox")

            def crossed():
                try:
                    left = folder_tree(lambda args: app_json(lastdb_env, args), database)
                    right = folder_tree(second_app, database)
                except ProofError:
                    return None
                if left != right:
                    return None
                roots = {row["name"]: row for row in left}
                beta_row = roots.get("Beta")
                if set(roots) != expected_after or not isinstance(beta_row, dict):
                    return None
                children = beta_row.get("children") or []
                if [row.get("name") for row in children] != ["Alpha"]:
                    return None
                if children[0].get("children"):
                    return None
                return left

            def crossed_activity(activity):
                events = {row.get("action_id"): row for row in activity.get("activity") or []
                          if isinstance(row, dict)}
                kept = events.get(move_a) or {}
                undone = events.get(move_b) or {}
                return (kept.get("applied") is True and undone.get("applied") is False
                        and undone.get("reason") == "loop")

            def crossed_ready():
                tree = crossed()
                if tree is None:
                    return None
                try:
                    first = app_json(lastdb_env, ["activity", "list", "--db", database])
                    second_activity = second_app(["activity", "list", "--db", database])
                except ProofError:
                    return None
                if crossed_activity(first) and crossed_activity(second_activity):
                    return tree
                return None

            shared = poll_until(time.monotonic() + 60, crossed_ready,
                                "crossed moves did not leave both devices with the same tree")
            print("two devices replayed crossed moves and showed the same tree", flush=True)
            print("shared tree: " + json.dumps(shared, sort_keys=True), flush=True)
            skewed = []
            for index in range(12):
                created = app_json(lastdb_env, [
                    "folder", "create", "--db", database, "--name", f"Skew{index}",
                ])
                action_key = created.get("action_id")
                require(isinstance(action_key, str) and 0 < len(action_key) <= 128,
                        "a folder create after a future action id wrote an unbounded action id")
                skewed.append(action_key)
            require(skewed == sorted(skewed) and len(set(skewed)) == len(skewed),
                    "folder creates after a future action id did not stay ordered")
            print("folder creates stayed writable after a future action id", flush=True)
            prove_file_round_trip(lastdb_env, database, second=second_app)
            prove_folder_thumbnails(lastdb_env, database, second=second_app)
            prove_file_versions(lastdb_env, database, second=second_app)
            notes_id, conflict_id = prove_file_conflicts(
                lastdb_env, database,
                second_replace=second_app)
            prove_trash(
                lastdb_env, database,
                second_list=second_app)
            prove_preview_second_device(
                lastdb_env, database,
                second_open=second_app,
                second_run=lambda args, expect=0: run_device(
                    binary, second_home, relay, args, timeout=60, expect=expect))
            owner_tree = folder_tree(lambda args: app_json(lastdb_env, args), database)
            second_tree = folder_tree(second_app, database)
            require(owner_tree == second_tree,
                    "the two devices did not end the M1 story on the same tree")
            measure_attached_files(lambda args: app_json(lastdb_env, args), database)
            measure_attached_files(second_app, database)
            print("full M1 story passed on two devices", flush=True)
            if shard is None:
                prove_shared_folder_create(lastdb_env, database, second=second_app)
                prove_share_existing_folder(lastdb_env, database, second=second_app)
                prove_file_move_across(
                    lastdb_env, database, second=second_app,
                    shared_id=movebox_id, movebox_link=movebox_link,
                    notes_id=notes_id, conflict_id=conflict_id)
                prove_shared_roles(
                    lastdb_env, database,
                    binary=binary, daemon=daemon, relay=relay,
                    owner_home=owner_home, people_checkout=people, work=work,
                    prepared=role_prep)
                team_prep = _start_team_people_prep(
                    binary, daemon, relay, people, work)
                prove_team_drive(
                    lastdb_env, database,
                    binary=binary, daemon=daemon, relay=relay,
                    owner_home=owner_home, people_checkout=people, work=work,
                    prepared=team_prep)
    finally:
        _stop_role_people(role_prep)
        _stop_role_people(team_prep)
        stop_node(second.get("proc"))
        log = second.get("log")
        if log is not None:
            log.close()
        mailbox = second.get("mailbox")
        if mailbox is not None:
            mailbox.shutdown()
        stop_node(owner_chunks.get("proc"))
        owner_log = owner_chunks.get("log")
        if owner_log is not None:
            owner_log.close()
        if started and stop:
            lastdb_env(["dev", "down", "--delete"], timeout=60)
            status = lastdb_env(["dev", "status", "--json"], timeout=30, expect=None)
            require(status.returncode != 0, "lastdb dev status still found the deleted session")
            print("disposable node stopped and deleted", flush=True)
    if exercise:
        if shard is None:
            print("drive proof passed", flush=True)
        else:
            print(f"drive proof shard {shard} passed", flush=True)
    else:
        print("manifest check and checkout install passed", flush=True)


def main():
    args = sys.argv[1:]
    shard = None
    leftover = []
    for arg in args:
        if arg.startswith("--shard="):
            shard = arg.split("=", 1)[1]
        else:
            leftover.append(arg)
    if "--static" in leftover:
        compile_sources()
        return 0
    if "--manifest" in leftover:
        compile_sources()
        check_manifest()
        return 0
    if leftover:
        raise ProofError(
            "run --static, --manifest, --shard=NAME, or no flag for the drive proof")
    if shard not in (None, "m1", "share", "move", "roles", "team", "remove", "link", "m2",
                     "large", "pin", "usage", "compat"):
        raise ProofError(
            "shard must be m1, share, move, roles, team, remove, link, m2, large, pin, usage, compat, or omitted")
    compile_sources()
    if shard in (None, "m1"):
        prove_replay_order_independence()
        prove_version_order_independence()
        prove_conflict_order_independence()
        prove_trash_order_independence()
    check_manifest(exercise=True, shard=shard)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ProofError, OSError, subprocess.SubprocessError, json.JSONDecodeError, KeyError) as error:
        print(f"proof: {' '.join(str(error).split())}", file=sys.stderr)
        raise SystemExit(1)
