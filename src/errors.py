"""Failures a command can explain in one line."""


class AppError(Exception):
    pass


def needs_upgrade_message(folder):
    """Plain line when LastDB refuses a folder until this device upgrades."""
    name = folder.strip() if isinstance(folder, str) and folder.strip() else "This folder"
    return (
        f"{name} has changes that need a newer LastDB on this device; "
        "update LastDB to keep syncing it"
    )
