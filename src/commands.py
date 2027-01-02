"""Run one LastDrive command."""

from drive import create_drive, show_action, write_action
from errors import AppError
from files import add_file, get_file, get_version, list_files, list_versions, open_file, replace_file
from move import move_file
from pin import list_pins, pin_folder, unpin_folder
from setting import require_on, show_drive, show_setting, turn_off, turn_on
from transfer_progress import list_transfers
from share import (
    accept_share,
    create_link,
    create_shared_folder,
    end_link,
    grant_access,
    list_members,
    remove_access,
    share_existing_folder,
)
from team import create_team_drive, list_team_drives, open_team_drive
from trash import list_trash, purge_item, restore_item, trash_item
from tree import create_folder, list_activity, list_folder
from usage import show_usage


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
    raise AppError(f"{feature} is not implemented yet")


def dispatch(client, args):
    if args.noun == "check":
        return check(client)
    if args.noun == "setting":
        if args.verb == "show":
            return show_setting(client)
        if args.verb == "on":
            return turn_on(client)
        if args.verb == "off":
            return turn_off(client)
        raise AppError("unknown command")
    if args.noun == "drive":
        require_on(client)
        if args.verb == "show":
            return show_drive(client)
        if args.verb == "create":
            return create_drive(client, args.name)
        raise AppError("unknown command")
    if args.noun == "action":
        require_on(client)
        if args.verb == "write":
            return write_action(
                client, args.db, drive=args.drive, action=args.drive_action,
                item_id=args.item, item_kind=args.kind, parent_id=args.parent,
                name=args.name, new_parent_id=args.new_parent, action_key=args.id)
        if args.verb == "show":
            return show_action(client, args.db, drive=args.drive, action_key=args.id)
        raise AppError("unknown command")
    if args.noun == "share":
        require_on(client)
        if args.verb == "create":
            name = getattr(args, "name", None)
            folder = getattr(args, "folder", None)
            if name and folder:
                raise AppError("use --name or --folder, not both")
            if folder:
                return share_existing_folder(client, folder)
            if name:
                return create_shared_folder(client, name)
            raise AppError("name the shared folder with --name or share one with --folder")
        if args.verb == "grant":
            return grant_access(
                client, args.folder, person=args.person, role=args.role, out=args.out)
        if args.verb == "accept":
            return accept_share(
                client, args.consent, owner_key=args.owner_key,
                name=getattr(args, "name", None))
        if args.verb == "remove":
            return remove_access(client, args.folder, person=args.person)
        if args.verb == "link":
            return create_link(client, args.folder, out=args.out)
        if args.verb == "link-end":
            return end_link(client, args.folder)
        if args.verb == "members":
            return list_members(client, args.folder)
        return not_built("share " + args.verb)
    if args.noun == "team":
        require_on(client)
        if args.verb == "create":
            return create_team_drive(client, args.name)
        if args.verb == "open":
            return open_team_drive(client, args.name)
        if args.verb == "list":
            return list_team_drives(client)
        raise AppError("unknown command")
    if args.noun == "pinned":
        require_on(client)
        database = getattr(args, "db", None)
        if database:
            database_name(database)
        return list_pins(client, database)
    if args.noun == "pin":
        require_on(client)
        database_name(args.db)
        return pin_folder(client, args.db, args.folder_id)
    if args.noun == "unpin":
        require_on(client)
        database_name(args.db)
        return unpin_folder(client, args.db, args.folder_id)
    if args.noun == "usage":
        require_on(client)
        database = getattr(args, "db", None)
        if database:
            database_name(database)
        return show_usage(client, database)
    if args.noun == "transfers":
        require_on(client)
        return list_transfers(client)
    require_on(client)
    if args.noun == "activity":
        database_name(args.db)
        if args.verb == "list":
            return list_activity(client, args.db)
        raise AppError("unknown command")
    database_name(args.db)
    if args.noun == "folder":
        if args.verb == "create":
            return create_folder(client, args.db, name=args.name, parent_id=args.parent or "")
        if args.verb == "list":
            return list_folder(client, args.db, parent_id=args.parent or "")
        return not_built("folder " + args.verb)
    if args.noun == "file":
        if args.verb == "add":
            return add_file(
                client, args.db, path=args.path, parent_id=args.parent or "",
                name=args.name, wait=bool(getattr(args, "wait", False)))
        if args.verb == "get":
            return get_file(client, args.db, file_id=args.file_id, out=args.out)
        if args.verb == "open":
            return open_file(client, args.db, file_id=args.file_id, out=getattr(args, "out", None))
        if args.verb == "replace":
            return replace_file(
                client, args.db, file_id=args.file_id, path=args.path,
                version=getattr(args, "version", None))
        if args.verb == "list":
            return list_files(client, args.db, parent_id=args.parent or "")
        if args.verb == "move":
            return move_file(
                client, args.file_id, source_database=args.db,
                dest_database=args.to_db, parent_id=args.parent or "")
        return not_built("file " + args.verb)
    if args.noun == "version":
        if args.verb == "list":
            return list_versions(client, args.db, file_id=args.file_id)
        if args.verb == "get":
            return get_version(
                client, args.db, file_id=args.file_id, version_id=args.version_id, out=args.out)
        return not_built("version " + args.verb)
    if args.noun == "trash":
        if args.verb == "put":
            return trash_item(client, args.db, item_id=args.item)
        if args.verb == "restore":
            return restore_item(client, args.db, item_id=args.item)
        if args.verb == "list":
            return list_trash(client, args.db)
        if args.verb == "purge":
            return purge_item(client, args.db, item_id=args.item)
        return not_built("trash " + args.verb)
    raise AppError("unknown command")
