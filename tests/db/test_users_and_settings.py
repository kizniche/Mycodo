"""Users, roles, API keys, password reset codes and settings."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError

from mycodo.db import (
    BUILT_IN_ROLES,
    ApiKey,
    PasswordReset,
    Permission,
    Role,
    RolePermission,
    Setting,
    User,
    upgrade,
)


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def built_in(session, name):
    return session.scalars(select(Role).where(Role.name == name)).one()


def add_user(session, role, name="kyle", email="kyle@example.com"):
    user = User(name=name, email=email, password_hash="$argon2id$not-a-real-hash", role=role)
    session.add(user)
    session.flush()
    return user


@pytest.fixture
def admin(database):
    with database.write() as session:
        role = built_in(session, "Admin")
        user = add_user(session, role)
        user.api_keys.append(ApiKey(name="Home Assistant", key_hash="a" * 64))
        user.password_reset = PasswordReset(code_hash="b" * 64, expires_at=datetime.now(UTC) + timedelta(minutes=30))
        return {"role": role.id, "user": user.id}


def test_a_new_database_has_the_built_in_roles(database):
    with database.read() as session:
        roles = {role.key: role for role in session.scalars(select(Role))}
        assert {key: role.name for key, role in roles.items()} == {
            "admin": "Admin",
            "editor": "Editor",
            "monitor": "Monitor",
            "guest": "Guest",
            "kiosk": "Kiosk",
        }
        assert all(role.built_in for role in roles.values())
        for key, permissions in BUILT_IN_ROLES.items():
            assert {row.permission for row in roles[key].permissions} == set(permissions)
        assert {row.permission for row in roles["admin"].permissions} == set(Permission)
        # Only Admin edits users and code; Guest has nothing
        for key in ("editor", "monitor", "guest", "kiosk"):
            assert not {"edit_users", "edit_code"} & {row.permission for row in roles[key].permissions}
        assert roles["guest"].permissions == []


def test_an_upgrade_restores_the_built_in_roles_and_leaves_the_users_own(database):
    with database.write() as session:
        editor = built_in(session, "Editor")
        editor.permissions = [RolePermission(permission="edit_users"), RolePermission(permission="view_logs")]
        editor.name = "Staff"
        editor_id = editor.id
        session.delete(built_in(session, "Kiosk"))
        session.add(Role(name="Night shift", permissions=[RolePermission(permission="view_camera")]))
    upgrade(database)
    with database.read() as session:
        roles = {role.name: role for role in session.scalars(select(Role))}
        # No second Editor: the renamed one is still the built-in role, so its users keep it
        assert set(roles) == {"Admin", "Staff", "Monitor", "Guest", "Kiosk", "Night shift"}
        assert (roles["Staff"].id, roles["Staff"].key) == (editor_id, "editor")
        assert {row.permission for row in roles["Staff"].permissions} == set(BUILT_IN_ROLES["editor"])
        assert {row.permission for row in roles["Kiosk"].permissions} == set(BUILT_IN_ROLES["kiosk"])
        assert [row.permission for row in roles["Night shift"].permissions] == ["view_camera"]
        assert (roles["Night shift"].built_in, roles["Night shift"].key) == (False, None)


def test_a_missing_built_in_role_comes_back_beside_a_users_role_of_that_name(database):
    with database.write() as session:
        session.delete(built_in(session, "Kiosk"))
        session.flush()
        session.add(Role(name="Kiosk", permissions=[RolePermission(permission="view_logs")]))
    upgrade(database)
    with database.read() as session:
        roles = {role.name: role for role in session.scalars(select(Role))}
        assert roles["Kiosk"].key is None
        assert [row.permission for row in roles["Kiosk"].permissions] == ["view_logs"]
        assert roles["Kiosk (built-in)"].key == "kiosk"


def test_a_built_in_key_is_used_once(database):
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(Role(name="Second admin", key="admin"))


def test_a_new_user_gets_defaults(database, admin):
    with database.read() as session:
        user = session.get(User, admin["user"])
        assert (user.language, user.theme, user.landing_page) == (None, None, None)
        assert user.unit_preferences == {}
        assert user.created_at.tzinfo is UTC
        assert user.role.name == "Admin"
        assert user.api_keys[0].last_used_at is None


def test_a_role_that_users_have_cant_be_deleted(database, admin):
    for remove in (
        lambda session: session.execute(delete(Role).where(Role.id == admin["role"])),
        lambda session: session.delete(session.get(Role, admin["role"])),
    ):
        with pytest.raises(IntegrityError, match="FOREIGN KEY"), database.write() as session:
            remove(session)
    with database.read() as session:
        assert session.get(User, admin["user"]).role.name == "Admin"
        assert len(session.get(Role, admin["role"]).permissions) == len(Permission)


def test_deleting_a_role_takes_its_permissions(database):
    with database.write() as session:
        role = Role(name="Night shift", permissions=[RolePermission(permission="view_camera")])
        session.add(role)
        session.flush()
        role_id = role.id
    with database.write() as session:
        session.execute(delete(Role).where(Role.id == role_id))
    with database.read() as session:
        assert session.get(Role, role_id) is None
        assert session.scalars(select(RolePermission).where(RolePermission.role_id == role_id)).all() == []


def test_a_role_has_a_permission_once_and_a_name_of_its_own(database, admin):
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(RolePermission(role_id=admin["role"], permission="edit_users"))
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(Role(name="Admin"))


def test_deleting_a_user_takes_their_keys_and_reset_code(database, admin):
    with database.write() as session:
        session.execute(delete(User).where(User.id == admin["user"]))
    with database.read() as session:
        assert (count(session, User), count(session, ApiKey), count(session, PasswordReset)) == (0, 0, 0)
        assert count(session, Role) == 5


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"name": "kyle"}, "UNIQUE"),
        ({"email": "kyle@example.com"}, "UNIQUE"),
        ({"name": "Kyle2"}, "ck_user_name_lowercase"),
        ({"email": "Second@Example.com"}, "ck_user_email_lowercase"),
        ({"role_id": "no such role"}, "FOREIGN KEY"),
    ],
)
def test_the_database_refuses_a_user_that_makes_no_sense(database, admin, changes, error):
    values = {"name": "second", "email": "second@example.com", "role_id": admin["role"]} | changes
    with pytest.raises(IntegrityError, match=error), database.write() as session:
        session.add(User(password_hash="$argon2id$not-a-real-hash", **values))


def test_users_dont_need_an_email_address(database, admin):
    with database.write() as session:
        role = session.get(Role, admin["role"])
        add_user(session, role, name="second", email=None)
        add_user(session, role, name="third", email=None)
    with database.read() as session:
        assert count(session, User) == 3


def test_a_users_keys_have_different_names_and_every_key_is_different(database, admin):
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(ApiKey(user_id=admin["user"], name="Home Assistant", key_hash="c" * 64))
    with database.write() as session:
        second = add_user(session, session.get(Role, admin["role"]), name="second", email=None)
        second.api_keys.append(ApiKey(name="Home Assistant", key_hash="c" * 64))
        second_id = second.id
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(ApiKey(user_id=second_id, name="Grafana", key_hash="a" * 64))


def test_a_key_is_found_by_its_hash(database, admin):
    with database.read() as session:
        key = session.scalars(select(ApiKey).where(ApiKey.key_hash == "a" * 64)).one()
        assert (key.user.name, key.name) == ("kyle", "Home Assistant")


def test_a_new_reset_code_replaces_the_old_one(database, admin):
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    with database.write() as session:
        session.get(User, admin["user"]).password_reset = PasswordReset(code_hash="d" * 64, expires_at=expires_at)
    with database.read() as session:
        assert count(session, PasswordReset) == 1
        reset = session.get(User, admin["user"]).password_reset
        assert (reset.code_hash, reset.expires_at) == ("d" * 64, expires_at)
    with database.write() as session:
        session.get(User, admin["user"]).password_reset = None
    with database.read() as session:
        assert count(session, PasswordReset) == 0


@pytest.mark.parametrize(
    "value", [True, False, 0, 8080, 2.5, "", "smtp.example.com", ["a", 1], {"temperature": "F"}, None]
)
def test_a_setting_holds_any_json_value(database, value):
    with database.write() as session:
        session.add(Setting(key="some.setting", value=value))
    with database.read() as session:
        stored = session.get(Setting, "some.setting").value
        assert stored == value and type(stored) is type(value)


def test_a_setting_has_one_value(database):
    with database.write() as session:
        session.add(Setting(key="ui.force_https", value=True))
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(Setting(key="ui.force_https", value=False))
    with database.write() as session:
        session.get(Setting, "ui.force_https").value = False
    with database.read() as session:
        assert session.execute(text("SELECT value FROM setting")).scalar() == "false"
