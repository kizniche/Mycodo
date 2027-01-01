"""Creating the database and bringing it up to date."""

import json

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from mycodo.db import Database, Role, current_revision, head_revision, migrate, upgrade
from mycodo.db.base import Base
from mycodo.db.migrate import MigrationError, copy_to


def schema(database):
    """Every table and index as SQLite recorded it, by name."""
    with database.read() as session:
        rows = session.execute(
            text(
                "SELECT name, sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' AND name NOT LIKE '%alembic_version%'"
            )
        )
        return {name: sql for name, sql in rows}


def test_a_new_database_gets_its_tables(new_database):
    assert current_revision(new_database) is None
    upgrade(new_database)
    assert current_revision(new_database) == head_revision()
    assert set(inspect(new_database.engine).get_table_names()) == {*Base.metadata.tables, "alembic_version"}


def test_the_migrations_create_exactly_what_the_models_declare(database, tmp_path):
    from_models = Database(tmp_path / "from_models.db")
    try:
        Base.metadata.create_all(from_models.write_engine)
        assert schema(database) == schema(from_models)
    finally:
        from_models.close()


def test_channels_never_on_together_move_to_their_table(new_database):
    upgrade(new_database, "0001")
    mine = {"startup": "on", "interlock_wait": 5}
    channels = {
        # Set on both, with two waits
        "heat": {"gain": 2, "mycodo": mine | {"interlock": ["cool", "deleted"]}},
        "cool": {"mycodo": {"interlock": ["heat"], "interlock_wait": 30.0}},
        # On one of the two only, and with none
        "fan": {"mycodo": {"interlock": ["heat"], "interlock_wait": 0.0}},
        "pump": {"mycodo": {"startup": "off", "interlock": [], "interlock_wait": 0.0}},
        "untouched": {"gain": 1},
    }
    with new_database.write() as session:
        session.execute(
            text(
                "INSERT INTO device (id, kind, module, module_options_version, name, enabled, position, log_level, "
                "options, created_at, updated_at) VALUES ('d', 'output', 'm', 1, 'Relays', 1, 0, 'info', '{}', "
                "'2026-12-01 00:00:00', '2026-12-01 00:00:00')"
            )
        )
        for number, (channel_id, options) in enumerate(channels.items()):
            session.execute(
                text("INSERT INTO channel (id, device_id, number, name, options) VALUES (:id, 'd', :number, '', :o)"),
                {"id": channel_id, "number": number, "o": json.dumps(options)},
            )
    upgrade(new_database, "0002")
    with new_database.read() as session:
        rows = session.execute(text("SELECT channel_id, other_id, wait FROM interlock ORDER BY channel_id, other_id"))
        # The longer wait counted before, and the channel that's gone was one nobody could be on with
        assert [tuple(row) for row in rows] == [("cool", "heat", 30.0), ("fan", "heat", 0.0)]
        left = {row.id: json.loads(row.options) for row in session.execute(text("SELECT id, options FROM channel"))}
    assert left == {
        "heat": {"gain": 2, "mycodo": {"startup": "on"}},
        "cool": {"mycodo": {}},
        "fan": {"mycodo": {}},
        "pump": {"mycodo": {"startup": "off"}},
        "untouched": {"gain": 1},
    }


def test_the_startup_state_becomes_the_default_state(new_database):
    upgrade(new_database, "0002")
    channels = {
        "heat": {"gain": 2, "mycodo": {"startup": "on", "max_on": 60.0}},
        "fan": {"mycodo": {"startup": 40.0, "max_on": 0.0}},
        "pump": {"mycodo": {"shutdown": "keep"}},
        "untouched": {"startup": "a module's own"},
    }
    with new_database.write() as session:
        session.execute(
            text(
                "INSERT INTO device (id, kind, module, module_options_version, name, enabled, position, log_level, "
                "options, created_at, updated_at) VALUES ('d', 'output', 'm', 1, 'Relays', 1, 0, 'info', '{}', "
                "'2026-12-01 00:00:00', '2026-12-01 00:00:00')"
            )
        )
        for number, (channel_id, options) in enumerate(channels.items()):
            session.execute(
                text("INSERT INTO channel (id, device_id, number, name, options) VALUES (:id, 'd', :number, '', :o)"),
                {"id": channel_id, "number": number, "o": json.dumps(options)},
            )
    upgrade(new_database)
    with new_database.read() as session:
        left = {row.id: json.loads(row.options) for row in session.execute(text("SELECT id, options FROM channel"))}
    assert left == {
        "heat": {"gain": 2, "mycodo": {"default": "on", "max_on": 60.0, "after_max_on": "stay_off"}},
        "fan": {"mycodo": {"default": 40.0, "max_on": 0.0}},
        "pump": {"mycodo": {"shutdown": "keep"}},
        "untouched": {"startup": "a module's own"},
    }


def test_the_copy_of_a_database_is_whole(database, tmp_path):
    # Its last changes are in a second file while something has it open
    with database.write() as session:
        session.execute(text("INSERT INTO setting (key, value) VALUES ('last', '\"change\"')"))
    copy = tmp_path / "a copy.db"
    copy_to(database, copy)
    assert sorted(file.name for file in tmp_path.glob("a copy*")) == ["a copy.db"]
    copied = Database(copy)
    try:
        with copied.read() as session:
            assert session.execute(text("SELECT value FROM setting WHERE key = 'last'")).scalar() == '"change"'
        assert schema(copied) == schema(database)
    finally:
        copied.close()
    with pytest.raises(MigrationError, match="is there already"):
        copy_to(database, copy)


def test_upgrading_an_up_to_date_database_changes_nothing(database):
    before = schema(database)
    upgrade(database)
    assert schema(database) == before
    assert current_revision(database) == head_revision()


def test_foreign_keys_are_enforced_again_after_an_upgrade(database):
    with database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_a_migration_that_fails_changes_nothing(new_database, monkeypatch):
    run_the_migrations = migrate.command.upgrade

    def failing_upgrade(config, revision):
        run_the_migrations(config, revision)
        assert "device" in inspect(config.attributes["connection"]).get_table_names()
        raise RuntimeError("the migration failed after creating the tables")

    monkeypatch.setattr(migrate.command, "upgrade", failing_upgrade)
    with pytest.raises(RuntimeError):
        upgrade(new_database)
    assert inspect(new_database.engine).get_table_names() == []
    assert current_revision(new_database) is None
    with new_database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1
    monkeypatch.undo()
    upgrade(new_database)
    assert current_revision(new_database) == head_revision()


def test_the_built_in_roles_are_saved_with_the_tables_or_not_at_all(new_database, monkeypatch):
    def failing_defaults(session):
        session.add(Role(name="Admin", key="admin"))
        session.flush()
        raise RuntimeError("adding the built-in roles failed")

    monkeypatch.setattr(migrate, "ensure_defaults", failing_defaults)
    with pytest.raises(RuntimeError):
        upgrade(new_database)
    assert inspect(new_database.engine).get_table_names() == []
    monkeypatch.undo()
    upgrade(new_database)
    with new_database.read() as session:
        assert session.execute(text("SELECT count(*) FROM role")).scalar() == 5
        assert session.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_a_database_in_a_folder_with_an_odd_name_opens(tmp_path):
    folder = tmp_path / "my data #1 (50%)"
    folder.mkdir()
    database = Database(folder / "mycodo.db")
    try:
        upgrade(database)
        assert (folder / "mycodo.db").exists()
    finally:
        database.close()


def test_a_migration_that_leaves_broken_links_is_refused(database, monkeypatch):
    def breaking_upgrade(config, revision):
        # Foreign keys are off during a migration, so this goes through until the check at the end
        config.attributes["connection"].execute(
            text("INSERT INTO channel (id, device_id, number, name, options) VALUES ('c', 'no device', 0, '', '{}')")
        )

    monkeypatch.setattr(migrate.command, "upgrade", breaking_upgrade)
    with pytest.raises(MigrationError, match="channel"):
        upgrade(database)
    with database.read() as session:
        assert session.execute(text("SELECT count(*) FROM channel")).scalar() == 0


def test_a_database_from_a_newer_mycodo_is_refused(database):
    with database.write() as session:
        session.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    with pytest.raises(MigrationError, match="newer version of Mycodo"):
        upgrade(database)


def test_a_mycodo_8_database_is_refused_and_named(new_database):
    # What a Mycodo 8 database has: its own revision and tables
    with new_database.write() as session:
        session.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        session.execute(text("INSERT INTO alembic_version VALUES ('1976043ed2e5')"))
        session.execute(text("CREATE TABLE input (id INTEGER PRIMARY KEY, unique_id VARCHAR)"))
    with pytest.raises(MigrationError, match="Mycodo 8 database"):
        upgrade(new_database)
    assert set(inspect(new_database.engine).get_table_names()) == {"alembic_version", "input"}


def test_the_groups_of_every_list_become_one_arrangement(new_database):
    upgrade(new_database, "0004")
    groups = [
        # id, kind, name, position
        ("in-tent", "input", "Tent", 0),
        ("in-room", "input", "Room", 1),
        ("in-tent-2", "input", "Tent", 2),
        ("out-shed", "output", "Shed", 0),
        ("out-tent", "output", "Tent", 1),
        ("out-tent-2", "output", "Tent", 2),
        ("out-tent-3", "output", "Tent", 3),
        ("fn-room", "function", "Room", 0),
    ]
    listed = [
        # id, kind, group, position
        ("i1", "input", "in-tent", 0),
        ("i2", "input", "in-tent-2", 0),
        ("i3", "input", None, 0),
        ("o1", "output", "out-tent", 1),
        ("o2", "output", "out-tent", 0),
        ("o3", "output", "out-tent-2", 0),
        ("o4", "output", "out-tent-3", 0),
        ("o5", "output", "out-shed", 0),
        ("f1", "function", "fn-room", 0),
    ]
    with new_database.write() as session:
        for group_id, kind, name, position in groups:
            session.execute(
                text(
                    "INSERT INTO device_group (id, kind, name, position, created_at) "
                    "VALUES (:id, :kind, :name, :position, '2026-12-01 00:00:00')"
                ),
                {"id": group_id, "kind": kind, "name": name, "position": position},
            )
        for device_id, kind, group_id, position in listed:
            session.execute(
                text(
                    "INSERT INTO device (id, kind, module, module_options_version, name, enabled, position, "
                    "log_level, options, group_id, created_at, updated_at) VALUES (:id, :kind, 'm', 1, :id, 0, "
                    ":position, 'info', '{}', :group, '2026-12-01 00:00:00', '2026-12-02 00:00:00')"
                ),
                {"id": device_id, "kind": kind, "group": group_id, "position": position},
            )
    upgrade(new_database)
    with new_database.read() as session:
        left = session.execute(text("SELECT id, name, position FROM device_group ORDER BY position")).all()
        where = dict(session.execute(text("SELECT id, group_id FROM device")).all())
        order = [row.id for row in session.execute(text("SELECT id FROM device ORDER BY group_id, kind, position"))]
        changed = session.execute(text("SELECT DISTINCT updated_at FROM device")).scalars().all()
        columns = [row[1] for row in session.execute(text("PRAGMA table_info(device_group)"))]
    # Groups of the same name on two lists are one now, in the order of the Inputs' list, then what only
    # the Outputs had. Two of one list that were called the same stay two: each takes one of the other
    # list's in turn, and a third stays alone.
    assert [tuple(row) for row in left] == [
        ("in-tent", "Tent", 0),
        ("in-room", "Room", 1),
        ("in-tent-2", "Tent", 2),
        ("out-shed", "Shed", 3),
        ("out-tent-3", "Tent", 4),
    ]
    assert where == {
        "i1": "in-tent",
        "i2": "in-tent-2",
        "i3": None,
        "o1": "in-tent",
        "o2": "in-tent",
        "o3": "in-tent-2",
        "o4": "out-tent-3",
        "o5": "out-shed",
        "f1": "in-room",
    }
    # Each kind's order in a group is as it was, and no device counts as changed
    assert order.index("o2") < order.index("o1")
    assert len(changed) == 1 and str(changed[0]).startswith("2026-12-02")
    assert "kind" not in columns


def test_devices_keep_what_they_have_when_how_actions_run_is_added(new_database):
    upgrade(new_database, "0005")
    with new_database.write() as session:
        session.execute(
            text(
                "INSERT INTO device_group (id, name, position, created_at) "
                "VALUES ('g', 'Tent', 0, '2026-12-01 00:00:00')"
            )
        )
        for device_id, kind, parent, group, period in (
            ("f", "function", None, "g", 60.0),
            ("a", "action", "f", None, None),
            ("o", "output", None, None, None),
        ):
            session.execute(
                text(
                    "INSERT INTO device (id, kind, module, module_options_version, name, enabled, parent_id, "
                    "group_id, position, period, start_offset, log_level, options, created_at, updated_at) "
                    "VALUES (:id, :kind, 'm', 3, :id, 1, :parent, :group, 2, :period, 1.5, 'debug', :options, "
                    "'2026-12-01 00:00:00', '2026-12-02 00:00:00')"
                ),
                {
                    "id": device_id,
                    "kind": kind,
                    "parent": parent,
                    "group": group,
                    "period": period,
                    "options": json.dumps({"level": 4}),
                },
            )
        session.execute(
            text("INSERT INTO channel (id, device_id, number, name, options) VALUES ('c', 'o', 0, '', '{}')")
        )
    upgrade(new_database)
    with new_database.read() as session:
        rows = {row.id: row for row in session.execute(text("SELECT * FROM device"))}
        assert sorted(rows) == ["a", "f", "o"]
        function, action = rows["f"], rows["a"]
        assert (function.kind, function.module, function.module_options_version, function.enabled) == (
            "function",
            "m",
            3,
            1,
        )
        assert (function.group_id, function.position, function.period, function.start_offset) == ("g", 2, 60.0, 1.5)
        assert (function.log_level, json.loads(function.options)) == ("debug", {"level": 4})
        assert (function.created_at[:10], function.updated_at[:10]) == ("2026-12-01", "2026-12-02")
        assert (action.parent_id, action.period) == ("f", None)
        # An Action is in its parent's one list and waited for, and Actions that still run aren't started again
        for row in rows.values():
            assert (row.action_list, row.action_no_wait, row.actions_again) == ("", 0, "skip")
        # What points at a device still does
        assert session.execute(text("SELECT device_id FROM channel WHERE id = 'c'")).scalar() == "o"
        assert session.execute(text("PRAGMA foreign_key_check")).all() == []
    indexes = {index["name"] for index in inspect(new_database.engine).get_indexes("device")}
    assert indexes == {"ix_device_kind_position", "ix_device_module", "ix_device_parent_id_position"}
    with pytest.raises(Exception, match="ck_device_actions_again"), new_database.write() as session:
        session.execute(text("UPDATE device SET actions_again = 'twice' WHERE id = 'f'"))
    # Deleting a device still takes its Actions with it
    with new_database.write() as session:
        session.execute(text("DELETE FROM device WHERE id = 'f'"))
    with new_database.read() as session:
        assert session.execute(text("SELECT id FROM device ORDER BY id")).scalars().all() == ["o"]


def test_a_method_becomes_a_schedule_or_a_program(new_database):
    upgrade(new_database, "0006")
    with new_database.write() as session:
        # Nothing could make one of the six old types; one that's there all the same goes, with what's its
        session.execute(
            text("INSERT INTO method (id, type, name, position, options) VALUES ('m', 'daily', 'Day', 0, '{}')")
        )
        session.execute(text("INSERT INTO method_step (id, method_id, position, options) VALUES ('s', 'm', 0, '{}')"))
        session.execute(
            text("INSERT INTO reference (from_method_id, option, to_method_id) VALUES ('m', 'laid.x', 'm')")
        )
    upgrade(new_database)
    with new_database.write() as session:
        for table in ("method", "method_step", "reference"):
            assert session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
        session.execute(
            text("INSERT INTO method (id, type, name, position, options) VALUES ('p', 'program', 'P', 0, '{}')")
        )
        session.execute(
            text("INSERT INTO method (id, type, name, position, options) VALUES ('s', 'schedule', 'S', 1, '{}')")
        )
        with pytest.raises(IntegrityError, match="ck_method_type"):
            session.execute(
                text("INSERT INTO method (id, type, name, position, options) VALUES ('d', 'daily', 'D', 2, '{}')")
            )


def test_users_keep_what_they_have_when_the_place_of_the_menu_is_added(new_database):
    upgrade(new_database, "0007")
    with new_database.write() as session:
        role = "r"
        session.execute(text("INSERT INTO role (id, key, name) VALUES ('r', 'admin', 'Admin')"))
        session.execute(
            text(
                "INSERT INTO user (id, name, email, password_hash, role_id, language, theme, density, landing_page, "
                "unit_preferences, created_at) VALUES ('u', 'kyle', 'k@example.com', 'hash', :role, 'de', 'dark', "
                "'comfortable', '/inputs', :units, '2026-12-01 00:00:00')"
            ),
            {"role": role, "units": json.dumps({"temperature": "fahrenheit"})},
        )
        session.execute(
            text(
                "INSERT INTO login (id, user_id, token_hash, csrf_token, created_at, last_seen_at, expires_at) VALUES "
                "('l', 'u', 'x', 'y', '2026-12-01 00:00:00', '2026-12-01 00:00:00', '2027-12-01 00:00:00')"
            )
        )
    upgrade(new_database)
    with new_database.read() as session:
        user = session.execute(text("SELECT * FROM user")).one()
        assert (user.id, user.name, user.email, user.password_hash, user.role_id) == (
            "u",
            "kyle",
            "k@example.com",
            "hash",
            role,
        )
        assert (user.language, user.theme, user.density, user.landing_page) == ("de", "dark", "comfortable", "/inputs")
        assert json.loads(user.unit_preferences) == {"temperature": "fahrenheit"} and user.created_at[:4] == "2026"
        # The menu stays where it was, and the user stays logged in
        assert user.menu_place is None
        assert session.execute(text("SELECT user_id FROM login")).scalar_one() == "u"
        assert session.execute(text("PRAGMA foreign_key_check")).all() == []


def test_on_off_control_becomes_bang_bang_control(new_database):
    upgrade(new_database, "0009")
    with new_database.write() as session:
        for number, module in enumerate(("on_off_control", "pid", "on_off_control")):
            session.execute(
                text(
                    "INSERT INTO device (id, kind, module, module_options_version, name, enabled, position, log_level, "
                    "options, created_at, updated_at, action_list, action_no_wait, actions_again) VALUES (:id, "
                    "'function', :module, 1, 'n', 1, :number, 'info', '{\"below\": 1}', '2026-12-01 00:00:00', "
                    "'2026-12-01 00:00:00', '', 0, 'skip')"
                ),
                {"id": str(number), "module": module, "number": number},
            )
    upgrade(new_database)
    with new_database.read() as session:
        found = session.execute(text("SELECT module, options FROM device ORDER BY position")).all()
    assert [tuple(row) for row in found] == [(one, '{"below": 1}') for one in ("bang_bang", "pid", "bang_bang")]


@pytest.mark.parametrize(
    "location",
    [{"latitude": 51.48, "longitude": -0.25}, None, {"latitude": "north", "longitude": 0}, {"latitude": 1}, [1, 2]],
)
def test_the_one_location_goes_into_each_time_that_uses_the_sun(new_database, location):
    upgrade(new_database, "0008")
    own = {"latitude": 1.5, "longitude": 2.5}
    sunset, six = {"id": "a", "at": "sunset", "minutes": -30}, {"id": "b", "at": "time", "time": "18:00"}
    saved = {
        "lights": ("at_time", {"times": [sunset, six, {"at": "sunrise"} | own], "days": ["monday"]}),
        "feed": ("at_time", {"times": [six]}),
        "new": ("at_time", {}),
        "other": ("mine", {"times": [sunset]}),
    }
    with new_database.write() as session:
        for number, (device_id, (module, options)) in enumerate(saved.items()):
            session.execute(
                text(
                    "INSERT INTO device (id, kind, module, module_options_version, name, enabled, position, log_level, "
                    "options, created_at, updated_at, action_list, action_no_wait, actions_again) VALUES (:id, "
                    "'function', :module, 1, :id, 1, :number, 'info', :options, '2026-12-01 00:00:00', "
                    "'2026-12-01 00:00:00', '', 0, 'skip')"
                ),
                {"id": device_id, "module": module, "number": number, "options": json.dumps(options)},
            )
        session.execute(text("INSERT INTO setting (key, value) VALUES ('stats.opt_out', 'true')"))
        if location is not None:
            session.execute(
                text("INSERT INTO setting (key, value) VALUES ('location', :value)"), {"value": json.dumps(location)}
            )
    upgrade(new_database)
    with new_database.read() as session:
        left = {row.id: json.loads(row.options) for row in session.execute(text("SELECT id, options FROM device"))}
        keys = list(session.execute(text("SELECT key FROM setting")).scalars())
    expected = {device_id: options for device_id, (_, options) in saved.items()}
    # Something that isn't a place, which only a change by hand can bring, isn't taken
    is_one = location == {"latitude": 51.48, "longitude": -0.25}
    expected["lights"]["times"][0] = sunset | (location if is_one else {})
    assert left == expected
    # It's kept nowhere else
    assert keys == ["stats.opt_out"]


def test_a_dashboard_keeps_its_widgets_when_it_isnt_locked_any_more(new_database):
    upgrade(new_database, "0010")
    with new_database.write() as session:
        session.execute(
            text("INSERT INTO dashboard (id, name, position, locked, options) VALUES ('d', 'Tent', 0, 1, '{}')")
        )
        session.execute(
            text(
                "INSERT INTO widget (id, dashboard_id, module, module_options_version, name, x, y, width, height, "
                "options) VALUES ('w', 'd', 'graph', 1, 'Climate', 0, 0, 4, 4, '{}')"
            )
        )
    upgrade(new_database)
    with new_database.read() as session:
        assert [tuple(row) for row in session.execute(text("SELECT * FROM dashboard"))] == [("d", "Tent", 0, "{}")]
        assert session.execute(text("SELECT dashboard_id FROM widget")).scalar() == "d"


def test_widgets_and_what_they_show_stay_when_a_phone_gets_an_order(new_database):
    upgrade(new_database, "0011")
    with new_database.write() as session:
        session.execute(text("INSERT INTO dashboard (id, name, position, options) VALUES ('d', 'Tent', 0, '{}')"))
        session.execute(
            text(
                "INSERT INTO widget (id, dashboard_id, module, module_options_version, name, x, y, width, height, "
                "options) VALUES ('w', 'd', 'graph', 1, 'Climate', 3, 4, 9, 5, '{\"lines\": []}')"
            )
        )
        session.execute(
            text("INSERT INTO method (id, type, name, position, options) VALUES ('m', 'schedule', 'Day', 0, '{}')")
        )
        session.execute(
            text("INSERT INTO reference (id, from_widget_id, option, to_method_id) VALUES (1, 'w', 'lines.0', 'm')")
        )
        before = tuple(session.execute(text("SELECT * FROM widget")).one())
    upgrade(new_database)
    with new_database.read() as session:
        assert tuple(session.execute(text("SELECT * FROM widget")).one()) == (*before, None)
        assert session.execute(text("SELECT from_widget_id, to_method_id FROM reference")).one() == ("w", "m")
        # And the reference still is to the widget: it goes with it
    with new_database.write() as session:
        session.execute(text("DELETE FROM widget"))
    with new_database.read() as session:
        assert session.execute(text("SELECT count(*) FROM reference")).scalar() == 0


def test_what_belongs_to_a_setup_stays_when_a_method_can_too(new_database):
    upgrade(new_database, "0015")
    with new_database.write() as session:
        session.execute(text("INSERT INTO dashboard (id, name, position, options) VALUES ('d', 'Tent', 0, '{}')"))
        session.execute(
            text(
                "INSERT INTO setup (id, name, blueprint, blueprint_version, answers, created_at) "
                "VALUES ('s', 'Tent', 'tent', '1.0', '{}', '2026-12-31')"
            )
        )
        session.execute(
            text(
                "INSERT INTO setup_piece (id, setup_id, position, part, name, dashboard_id, added) "
                "VALUES ('p', 's', 3, 'grow', 'dashboard', 'd', 1)"
            )
        )
    upgrade(new_database)
    with new_database.read() as session:
        row = session.execute(text("SELECT * FROM setup_piece")).mappings().one()
        assert (row["id"], row["position"], row["part"], row["dashboard_id"]) == ("p", 3, "grow", "d")
        assert row["method_id"] is None
    with new_database.write() as session:
        session.execute(
            text("INSERT INTO method (id, type, name, position, options) VALUES ('m', 'program', 'Grow', 0, '{}')")
        )
        session.execute(
            text(
                "INSERT INTO setup_piece (id, setup_id, position, part, name, method_id, added) "
                "VALUES ('q', 's', 4, 'grow', 'weeks', 'm', 1)"
            )
        )
    # It goes with its method, and the setup's other pieces don't
    with new_database.write() as session:
        session.execute(text("DELETE FROM method"))
    with new_database.read() as session:
        assert session.execute(text("SELECT id FROM setup_piece")).scalars().all() == ["p"]
