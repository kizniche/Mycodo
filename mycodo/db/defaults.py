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

# As in Mycodo 8, plus edit_code, which only Admin has
BUILT_IN_ROLES: dict[str, frozenset[Permission]] = {
    "Admin": frozenset(Permission),
    "Editor": frozenset(
        {Permission.EDIT_SETTINGS, Permission.EDIT_CONTROLLERS, Permission.RESET_PASSWORD} | _VIEW
    ),
    "Monitor": frozenset({Permission.RESET_PASSWORD} | _VIEW),
    "Guest": frozenset(),
    "Kiosk": frozenset({Permission.VIEW_CAMERA, Permission.VIEW_STATS}),
}


def ensure_defaults(session: Session) -> None:
    """Add the built-in roles that are missing, and give each one the permissions listed here.

    Run after every upgrade, so a permission added in a later version reaches the built-in
    roles without a migration. Roles a user added aren't touched.
    """
    roles = {role.name: role for role in session.scalars(select(Role))}
    for name, permissions in BUILT_IN_ROLES.items():
        role = roles.get(name)
        if role is None:
            role = Role(name=name)
            session.add(role)
        role.built_in = True
        wanted = {str(permission) for permission in permissions}
        current = {row.permission for row in role.permissions}
        if current != wanted:
            role.permissions = [row for row in role.permissions if row.permission in wanted] + [
                RolePermission(permission=permission) for permission in sorted(wanted - current)
            ]
