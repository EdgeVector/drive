"""Print a command result as JSON, or as plain text on a terminal."""

import json
import sys

from cli import parser
from client import Client
from errors import AppError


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
        print(f"lastdrive: {' '.join(str(error).split())}", file=sys.stderr)
        return 1
    emit(result, args.json, sys.stdout)
    return 0


def dispatch_args(args):
    from commands import dispatch
    return dispatch(Client(), args)
