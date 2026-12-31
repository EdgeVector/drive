"""Run one LastDrive command."""

from errors import AppError


REQUIRED_EXTENSIONS = ("databases", "changes")


def database_name(value):
    if not isinstance(value, str) or not value or len(value) > 128:
        raise AppError("name the database with --db")
    return value


def check(client):
    features = client.call("appFeatures")
    operations = features.get("operations")
    if not isinstance(operations, list):
        raise AppError("LastDB did not list its app operations")
    missing = [name for name in REQUIRED_EXTENSIONS if name not in operations]
    if missing:
        raise AppError("this LastDB is missing the app operation " + ", ".join(missing))
    return {
        "ready": True,
        "app": "lastdrive",
        "operations": list(REQUIRED_EXTENSIONS),
        "signer": client.node_public_key(),
    }


def not_built(feature):
    raise AppError(f"{feature} is not implemented in this milestone (M0-1 skeleton)")


def dispatch(client, args):
    if args.noun == "check":
        return check(client)
    database_name(args.db)
    if args.noun == "folder":
        return not_built("folder " + args.verb)
    if args.noun == "file":
        return not_built("file " + args.verb)
    if args.noun == "version":
        return not_built("version " + args.verb)
    if args.noun == "trash":
        return not_built("trash " + args.verb)
    raise AppError("unknown command")
