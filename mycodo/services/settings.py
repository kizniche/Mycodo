"""Mycodo's own settings: a value under a key. A row exists only for one that was changed."""

from typing import Any

from mycodo.db import Database, Setting

# Whether Mycodo looks for a newer version by itself, once a day
LOOK_FOR_UPDATES = "updates.look"
DEFAULTS: dict[str, Any] = {LOOK_FOR_UPDATES: True}


class SettingsService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def get(self, key: str) -> Any:
        """The value of a setting, or its default. One that isn't of the default's kind counts as not there."""
        default = DEFAULTS[key]
        with self._database.read() as session:
            row = session.get(Setting, key)
            return default if row is None or type(row.value) is not type(default) else row.value

    def set(self, key: str, value: Any) -> None:
        default = DEFAULTS[key]
        if type(value) is not type(default):
            raise TypeError(f"{key} is {type(default).__name__}, not {type(value).__name__}")
        with self._database.write() as session:
            row = session.get(Setting, key)
            if value == default:
                if row is not None:
                    session.delete(row)
            elif row is None:
                session.add(Setting(key=key, value=value))
            else:
                row.value = value
