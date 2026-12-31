#!/usr/bin/env python3
"""Prove LastDrive on disposable local nodes.

`--static` checks the manifest shape, dual-gate workflow pins, generated
client pin, and that the command grammar compiles. `--manifest` runs
`lastdb dev check` and installs the app from this checkout on a disposable
local node. The proof that creates a drive database and writes one action
lands in M0-3. Nothing in this file sleeps. A command runs once.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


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
    require(f"app-lastdb-gates.yml@{pin_sha}" in gates,
            "product-gates must pin EdgeVector/.github app-lastdb-gates to the reviewed revision")
    require("pull_request_target" not in gates and "pull_request_target" not in required,
            "CI must not use pull_request_target")
    require("secrets." not in gates, "product-gates must not read repository secrets")
    require(re.search(r"(?m)^\s*(sleep|wait)\b", gates) is None, "product-gates waits")
    require("lastdrive-lastdb-gates-required" in gates, "the aggregate required job name is missing")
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
    prepare = (ROOT / "ci" / "gates_prepare.sh").read_text(encoding="utf-8")
    command = (ROOT / "ci" / "gates_command.sh").read_text(encoding="utf-8")
    require("fetch_people.sh" in prepare, "gates_prepare must fetch People")
    require("PEOPLE_SOURCE" in command, "gates_command must require PEOPLE_SOURCE")
    require("ci/proof.py --manifest" in command, "gates_command must run the manifest proof")

    proof = Path(__file__).read_text(encoding="utf-8")
    require(("time" + ".sleep") not in proof and ("asyncio" + ".sleep") not in proof, "the proof waits")
    require(not (ROOT / "tests").exists(), "this milestone has no unit tests")

    client = (ROOT / "src" / "client.py").read_text(encoding="utf-8")
    require("lastdb_api 3.0.0" not in client, "the client still names lastdb_api 3.0.0")
    # app-ci-rules-ok: Reject obsolete routes in client source. This loop sends no requests.
    for old in ("/v1/version", "/v1/read", "/v1/write", "/v1/x/changes"):
        require(old not in client, f"the client still names {old}")
    require("check_version()" in client and "'appVersion'" in generated,
            "the client does not use the generated appVersion operation")

    grammar = run([sys.executable, "-B", str(ROOT / "src" / "lastdrive"), "--help"], timeout=15)
    for noun in ("check", "folder", "file", "version", "trash"):
        require(noun in grammar.stdout, f"lastdrive --help does not list {noun}")
    for noun in ("folder", "file", "version", "trash"):
        run([sys.executable, "-B", str(ROOT / "src" / "lastdrive"), noun, "--help"], timeout=15)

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


def check_manifest():
    """Acceptance for M0-2: lastdb dev check, then install from this checkout."""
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

    def lastdb_env(args, timeout):
        shown = " ".join(shlex.quote(part) for part in [binary, *args])
        print("+ " + shown, flush=True)
        try:
            result = subprocess.run(
                [binary, *args], capture_output=True, text=True,
                timeout=timeout, cwd=ROOT, env=env)
        except subprocess.TimeoutExpired as error:
            raise ProofError(f"command exceeded {timeout}s: {args[0]}") from error
        if result.returncode != 0:
            show(result.stdout)
            show(result.stderr)
            raise ProofError(f"command failed ({result.returncode}): lastdb {' '.join(args)}")
        show(result.stdout)
        return result

    started = False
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
        lastdb_env(["dev", "up", "--json"], timeout=120)
        started = True
        lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "install",
                    "--from-checkout", str(people), "--accept-install"], timeout=240)
        lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "install",
                    "--from-checkout", str(ROOT), "--accept-install"], timeout=120)
        probe = lastdb_env(["dev", "exec", "owner", "--", "lastdb", "app", "run",
                            "lastdrive", "lastdrive", "check", "--json"], timeout=60)
        ready = json.loads(probe.stdout)
        require(ready.get("ready") is True and ready.get("app") == "lastdrive",
                "installed lastdrive check did not report ready")
    finally:
        if started:
            subprocess.run(
                [binary, "dev", "down", "--delete"],
                capture_output=True, text=True, timeout=60, cwd=ROOT, env=env)
    print("manifest check and checkout install passed", flush=True)


def main():
    args = sys.argv[1:]
    if "--static" in args:
        compile_sources()
        return 0
    if "--manifest" in args:
        compile_sources()
        check_manifest()
        return 0
    raise ProofError("drive database proof lands in M0-3; run --static or --manifest")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ProofError, OSError, subprocess.SubprocessError, json.JSONDecodeError, KeyError) as error:
        print(f"proof: {' '.join(str(error).split())}", file=sys.stderr)
        raise SystemExit(1)
