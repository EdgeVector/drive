"""Print a command result as JSON, or as plain text on a terminal."""

import json
import sys

from cli import parser
from client import Client, LastDBError
from errors import AppError, needs_upgrade_message


def emit(result, as_json, stream):
    if as_json or not stream.isatty():
        print(json.dumps(result, sort_keys=True), file=stream)
        return
    if (isinstance(result, dict) and result.get("kind") == "text"
            and isinstance(result.get("text"), str)):
        stream.write(result["text"])
        if result["text"] and not result["text"].endswith("\n"):
            stream.write("\n")
        return
    if isinstance(result, dict):
        for key, value in result.items():
            if isinstance(value, (dict, list)):
                print(f"{key}: {json.dumps(value, sort_keys=True)}")
            else:
                print(f"{key}: {value}")
        return
    print(result, file=stream)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    # `lastdb app run lastdrive lastdrive ...` passes the command name again.
    if argv[:1] == ["lastdrive"]:
        argv = argv[1:]
    args = parser().parse_args(argv)
    try:
        result = dispatch_args(args)
    except AppError as error:
        print(f"lastdrive: {' '.join(_error_line(error, args).split())}", file=sys.stderr)
        return 1
    emit(result, args.json, sys.stdout)
    return 0


def _error_line(error, args):
    """Replace a needs_upgrade refusal with the folder line. Never print HTTP 409."""
    if isinstance(error, LastDBError) and error.code == "needs_upgrade":
        return needs_upgrade_message(_folder_label(args, error.database))
    return str(error)


def _folder_label(args, database=None):
    selector = database if isinstance(database, str) and database.strip() else getattr(args, "db", None)
    if not isinstance(selector, str) or not selector.strip():
        return "This folder"
    selector = selector.strip()
    if len(selector) == 64 and all(char in "0123456789abcdef" for char in selector):
        try:
            row = Client().database_row(selector)
        except AppError:
            return "This folder"
        name = row.get("name") if isinstance(row, dict) else None
        if isinstance(name, str) and name.strip():
            return name.strip()
        return "This folder"
    return selector


def dispatch_args(args):
    from commands import dispatch
    return dispatch(Client(), args)
