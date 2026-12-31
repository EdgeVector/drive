"""Schemas LastDrive declares in lastdb-app.json.

Bare names are declared under app_id, so the live catalog names are
lastdrive/DriveAction, lastdrive/FileVersion and lastdrive/FolderLink.
"""

DRIVE_ACTION = "DriveAction"
FILE_VERSION = "FileVersion"
FOLDER_LINK = "FolderLink"

SCHEMAS = (
    DRIVE_ACTION,
    FILE_VERSION,
    FOLDER_LINK,
)
QUALIFIED = tuple(f"lastdrive/{name}" for name in SCHEMAS)
HASH_RANGE = frozenset({DRIVE_ACTION, FILE_VERSION})
NAMESPACE = "lastdrive/"
ACTIONS = (
    "create_folder",
    "add_file",
    "rename",
    "move",
    "replace_contents",
    "trash",
    "restore",
    "delete_forever",
)
