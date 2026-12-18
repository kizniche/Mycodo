"""What a settings database needs besides its tables: the built-in roles."""

from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from mycodo.db.models import Role, RolePermission


class Permission(StrEnum):
    EDIT_SETTINGS = "edit_settings"
    EDIT_CONTROLLERS = "edit_controllers"
    EDIT_USERS = "edit_users"
    # Python code that Mycodo runs, and uploading modules
    EDIT_CODE = "edit_code"
    VIEW_SETTINGS = "view_settings"
    VIEW_CAMERA = "view_camera"
    VIEW_STATS = "view_stats"
    VIEW_LOGS = "view_logs"
    RESET_PASSWORD = "reset_password"


_VIEW = {Permission.VIEW_SETTINGS, Permission.VIEW_CAMERA, Permission.VIEW_STATS, Permission.VIEW_LOGS}

# By key. As in Mycodo 8, plus edit_code, which only Admin has.
BUILT_IN_ROLES: dict[str, frozenset[Permission]] = {
    "admin": frozenset(Permission),
    "editor": frozenset(
        {Permission.EDIT_SETTINGS, Permission.EDIT_CONTROLLERS, Permission.RESET_PASSWORD} | _VIEW
    ),
    "monitor": frozenset({Permission.RESET_PASSWORD} | _VIEW),
    "guest": frozenset(),
    "kiosk": frozenset({Permission.VIEW_CAMERA, Permission.VIEW_STATS}),
}


def ensure_defaults(session: Session) -> None:
    """Add the built-in roles that are missing, and give each one the permissions listed here.

    Run with every upgrade, so a permission added in a later version reaches the built-in
    roles without a migration. A built-in role is found by its key, so it stays the same
    role under another name. Roles a user added aren't touched.
    """
    roles = list(session.scalars(select(Role)))
    built_in = {role.key: role for role in roles if role.key is not None}
    names = {role.name for role in roles}
    for key, permissions in BUILT_IN_ROLES.items():
        role = built_in.get(key)
        if role is None:
            name = key.capitalize()
            # A user's own role can have taken the name
            role = Role(key=key, name=name if name not in names else f"{name} (built-in)")
            session.add(role)
        wanted = {str(permission) for permission in permissions}
        current = {row.permission for row in role.permissions}
        if current != wanted:
            role.permissions = [row for row in role.permissions if row.permission in wanted] + [
                RolePermission(permission=permission) for permission in sorted(wanted - current)
            ]
