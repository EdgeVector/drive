"""The `lastdrive` command grammar."""

import argparse


def parser():
    command = argparse.ArgumentParser(
        prog="lastdrive",
        description="Folders, files, versions and trash on a LastDB drive database.")
    command.add_argument("--json", action="store_true", help="Print JSON. This is the default when piped")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    nouns = command.add_subparsers(dest="noun", required=True, metavar="COMMAND")

    nouns.add_parser("check", parents=[shared],
                     help="Check that this app socket offers the databases and changes extensions")

    setting = nouns.add_parser("setting", help="LastDrive stays off until it is turned on").add_subparsers(
        dest="verb", required=True, metavar="VERB")
    setting.add_parser("show", parents=[shared], help="Show whether LastDrive is on")
    setting.add_parser("on", parents=[shared], help="Turn LastDrive on and create one drive database")
    setting.add_parser("off", parents=[shared], help="Turn LastDrive off and leave the drive database")

    drive = nouns.add_parser("drive", help="Drive databases").add_subparsers(
        dest="verb", required=True, metavar="VERB")
    drive.add_parser("show", parents=[shared],
                     help="Open the personal drive created by setting on")
    drive_create = drive.add_parser("create", parents=[shared], help="Create a drive database")
    drive_create.add_argument("--name", required=True, help="Drive database name")

    action = nouns.add_parser("action", help="Drive actions").add_subparsers(
        dest="verb", required=True, metavar="VERB")
    action_write = action.add_parser("write", parents=[shared], help="Write one DriveAction")
    action_write.add_argument("--db", required=True, help="Drive database name or id")
    action_write.add_argument("--drive", required=True, help="Drive id. The hash coordinate")
    action_write.add_argument("--id", help="Time-ordered action id. Default: a new id")
    action_write.add_argument("--action", required=True, dest="drive_action",
                              help="create_folder, add_file, rename, move, replace_contents, trash, restore, or delete_forever")
    action_write.add_argument("--item", required=True, help="Folder or file id")
    action_write.add_argument("--kind", required=True, choices=("folder", "file"), help="Item kind")
    action_write.add_argument("--parent", default="", help="Parent folder id. Empty for the drive root")
    action_write.add_argument("--name", default="", help="Item name after create, add, or rename")
    action_write.add_argument("--new-parent", default="", help="Destination parent after a move")
    action_show = action.add_parser("show", parents=[shared], help="Read one DriveAction")
    action_show.add_argument("--db", required=True, help="Drive database name or id")
    action_show.add_argument("--drive", required=True, help="Drive id. The hash coordinate")
    action_show.add_argument("--id", required=True, help="Action id. The range coordinate")

    folder = nouns.add_parser("folder", help="Folders").add_subparsers(
        dest="verb", required=True, metavar="VERB")
    folder_create = folder.add_parser("create", parents=[shared], help="Create a folder")
    folder_create.add_argument("--db", required=True, help="Drive database name or id")
    folder_create.add_argument("--name", required=True, help="Folder name")
    folder_create.add_argument("--parent", help="Parent folder id. Omit for the drive root")
    folder_list = folder.add_parser("list", parents=[shared], help="List a folder, with file thumbnails")
    folder_list.add_argument("--db", required=True, help="Drive database name or id")
    folder_list.add_argument("--parent", help="Parent folder id. Omit for the drive root")

    activity = nouns.add_parser("activity", help="Drive activity").add_subparsers(
        dest="verb", required=True, metavar="VERB")
    activity_list = activity.add_parser("list", parents=[shared], help="List replayed actions, including undone moves")
    activity_list.add_argument("--db", required=True, help="Drive database name or id")

    file_cmd = nouns.add_parser("file", help="Files").add_subparsers(
        dest="verb", required=True, metavar="VERB")
    file_add = file_cmd.add_parser("add", parents=[shared], help="Add a file from a local path")
    file_add.add_argument("--db", required=True, help="Drive database name or id")
    file_add.add_argument("--path", required=True, help="Local file to add")
    file_add.add_argument("--parent", help="Parent folder id. Omit for the drive root")
    file_add.add_argument("--name", help="Name in the drive. Default: the local basename")
    file_add.add_argument(
        "--wait", action="store_true",
        help="After the local write, follow upload progress on stderr until it finishes")
    file_get = file_cmd.add_parser("get", parents=[shared], help="Copy a file's current version out")
    file_get.add_argument("file_id", help="File id")
    file_get.add_argument("--db", required=True, help="Drive database name or id")
    file_get.add_argument("--out", required=True, help="Where to write the bytes")
    file_open = file_cmd.add_parser(
        "open", parents=[shared],
        help="Open text, an image, or a PDF after checking its hash")
    file_open.add_argument("file_id", help="File id")
    file_open.add_argument("--db", required=True, help="Drive database name or id")
    file_open.add_argument(
        "--out",
        help="Where to write an image or PDF. Optional for text")
    file_replace = file_cmd.add_parser(
        "replace", parents=[shared], help="Replace a file's contents with a new version")
    file_replace.add_argument("file_id", help="File id")
    file_replace.add_argument("--db", required=True, help="Drive database name or id")
    file_replace.add_argument("--path", required=True, help="Local file with the new contents")
    file_replace.add_argument(
        "--version",
        help="Expected base version id. Default: the current published version on this device")
    file_list = file_cmd.add_parser("list", parents=[shared], help="List files in a parent, with thumbnails")
    file_list.add_argument("--db", required=True, help="Drive database name or id")
    file_list.add_argument("--parent", help="Parent folder id. Omit for the drive root")
    file_move = file_cmd.add_parser(
        "move", parents=[shared],
        help="Copy a file into another drive database, then trash the original")
    file_move.add_argument("file_id", help="File id")
    file_move.add_argument("--db", required=True, help="Source drive database name or id")
    file_move.add_argument("--to-db", required=True, dest="to_db",
                           help="Destination drive database name or id")
    file_move.add_argument("--parent", help="Destination parent folder id. Omit for that drive root")

    version = nouns.add_parser("version", help="File versions").add_subparsers(
        dest="verb", required=True, metavar="VERB")
    version_list = version.add_parser("list", parents=[shared], help="List versions of one file")
    version_list.add_argument("file_id", help="File id")
    version_list.add_argument("--db", required=True, help="Drive database name or id")
    version_get = version.add_parser("get", parents=[shared], help="Copy one saved version out")
    version_get.add_argument("file_id", help="File id")
    version_get.add_argument("version_id", help="Version id")
    version_get.add_argument("--db", required=True, help="Drive database name or id")
    version_get.add_argument("--out", required=True, help="Where to write the bytes")

    trash = nouns.add_parser("trash", help="Trash").add_subparsers(
        dest="verb", required=True, metavar="VERB")
    trash_put = trash.add_parser("put", parents=[shared], help="Move a folder or file to trash")
    trash_put.add_argument("--db", required=True, help="Drive database name or id")
    trash_put.add_argument("--item", required=True, help="Folder or file id")
    trash_restore = trash.add_parser("restore", parents=[shared], help="Restore one trashed item")
    trash_restore.add_argument("--db", required=True, help="Drive database name or id")
    trash_restore.add_argument("--item", required=True, help="Folder or file id")
    trash_list = trash.add_parser("list", parents=[shared], help="List trashed items")
    trash_list.add_argument("--db", required=True, help="Drive database name or id")
    trash_purge = trash.add_parser("purge", parents=[shared], help="Delete a trashed item forever")
    trash_purge.add_argument("--db", required=True, help="Drive database name or id")
    trash_purge.add_argument("--item", required=True, help="Folder or file id")

    pin_cmd = nouns.add_parser(
        "pin", parents=[shared],
        help="Pin a folder so its files stay on this device offline")
    pin_cmd.add_argument("folder_id", help="Folder id to keep on this device")
    pin_cmd.add_argument("--db", required=True, help="Drive database name or id")

    unpin_cmd = nouns.add_parser(
        "unpin", parents=[shared],
        help="Stop pinning a folder on this device; left exports stay as a cache")
    unpin_cmd.add_argument("folder_id", help="Folder id to stop pinning")
    unpin_cmd.add_argument("--db", required=True, help="Drive database name or id")

    pinned_cmd = nouns.add_parser(
        "pinned", parents=[shared],
        help="List folders pinned on this device")
    pinned_cmd.add_argument("--db", help="Limit the list to one drive database")

    nouns.add_parser(
        "transfers", parents=[shared],
        help="Show active file uploads and downloads when LastDB advertises transfer progress")

    share = nouns.add_parser("share", help="Shared folders through People").add_subparsers(
        dest="verb", required=True, metavar="VERB")
    share_create = share.add_parser(
        "create", parents=[shared],
        help="Create a shared folder, or share an existing personal folder")
    share_create.add_argument(
        "--name",
        help="Create an empty shared folder and database with this name")
    share_create.add_argument(
        "--folder",
        help="Copy this live personal folder into a new shared database")
    share_grant = share.add_parser(
        "grant", parents=[shared],
        help=(
            "Grant one person a role on a shared folder or team drive and write "
            "a consent file. Writers need write to attach files"
        ))
    share_grant.add_argument(
        "folder",
        help="Shared folder or team drive name, FolderLink id, or database id")
    share_grant.add_argument(
        "--person", required=True,
        help="Saved People contact name")
    share_grant.add_argument(
        "--role", required=True, choices=("read", "submit", "write"),
        help="People role: read, submit, or write. Writers need write to attach files")
    share_grant.add_argument(
        "--out", required=True,
        help="Where to write the consent file")
    share_link = share.add_parser(
        "link", parents=[shared],
        help=(
            "Write a Deliver consent file for public read on a shared folder. "
            "The link is the live folder. Only the owner can create a link. "
            "Needs People 5.7.1 or newer"
        ),
        description=(
            "Write a Deliver consent file for public read on a shared folder. "
            "The link is the live folder. Only the owner can create a link. "
            "Needs People 5.7.1 or newer."
        ))
    share_link.add_argument(
        "folder",
        help="Shared folder name, FolderLink id, or database id")
    share_link.add_argument(
        "--out", required=True,
        help="Where to write the consent file")
    share_link_end = share.add_parser(
        "link-end", parents=[shared],
        help=(
            "Stop renewing public read on a shared folder. Access ends at the "
            "current grant end. Prints when access ends and that renewal has "
            "stopped. Only the owner can end a link. Needs People 5.7.1 or newer"
        ),
        description=(
            "Stop renewing public read on a shared folder. Access ends at the "
            "current grant end; there is no revoke. Prints when access ends and "
            "that renewal has stopped. Files already downloaded stay on the "
            "reader's device. Only the owner can end a link."
        ))
    share_link_end.add_argument(
        "folder",
        help="Shared folder name, FolderLink id, or database id")
    share_accept = share.add_parser(
        "accept", parents=[shared],
        help="Accept a consent file from share grant or share link and place a FolderLink in My Drive")
    share_accept.add_argument(
        "consent",
        help="Consent file from share grant or share link")
    share_accept.add_argument(
        "--from", required=True, dest="owner_key",
        help="Owner node key, verified independently of the consent file")
    share_accept.add_argument(
        "--name",
        help="Local database name")
    share_remove = share.add_parser(
        "remove", parents=[shared],
        help=(
            "Stop renewing one person's grant. Access ends at the current grant "
            "end; there is no revoke. Files already downloaded stay on their "
            "device. Only the owner can remove"
        ),
        description=(
            "Stop renewing one person's grant. Access ends at the current grant "
            "end; there is no revoke. Files already downloaded stay on their "
            "device. Only the owner can remove."
        ))
    share_remove.add_argument(
        "folder",
        help="Shared folder or team drive name, FolderLink id, or database id")
    share_remove.add_argument(
        "--person", required=True,
        help="Saved People contact name")
    share_members = share.add_parser(
        "members", parents=[shared],
        help=(
            "List who has access, the public read entry when a link is present, "
            "each access_until date, and whether a remove is pending until that end"
        ))
    share_members.add_argument(
        "folder",
        help="Shared folder or team drive name, FolderLink id, or database id")

    team = nouns.add_parser(
        "team",
        help=(
            "Org team drives through People. Writers need the write role to "
            "attach files"
        )).add_subparsers(dest="verb", required=True, metavar="VERB")
    team_create = team.add_parser(
        "create", parents=[shared],
        help=(
            "Create an Org team drive, attach LastDrive, and link it in My Drive. "
            "Writers need write to attach files"
        ))
    team_create.add_argument(
        "--name", required=True,
        help="Organization / team drive name")
    team_open = team.add_parser(
        "open", parents=[shared],
        help=(
            "Link an Org database this node publishes as a team drive. "
            "Writers need write to attach files"
        ))
    team_open.add_argument(
        "--name", required=True,
        help="Organization database name or id")
    team.add_parser(
        "list", parents=[shared],
        help="List team-drive FolderLinks in My Drive")

    usage = nouns.add_parser(
        "usage", parents=[shared],
        help="Show logical size of current files, and bytes LastDB reports on this device")
    usage.add_argument(
        "--db",
        help="One drive database. Omit to include the personal drive and each shared folder or team drive")

    return command
