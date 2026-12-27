"""Options as a module's own process gets them: checked by Mycodo already, and ready to use.

Nothing but Python's own library is used here. A module's process has the libraries the module asks
for, in the versions it asks for, and none of Mycodo's.
"""

from collections.abc import Iterator, Mapping
from typing import Any


class Values:
    """A module's options, or a small object in one of them, such as an I2C address: ``options.period``."""

    def __init__(self, fields: Mapping[str, Any]) -> None:
        self.__dict__.update(fields)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"{name} can't be changed here: options are the user's. Use self.state to keep a value")

    def __delattr__(self, name: str) -> None:
        self.__setattr__(name, None)

    def __iter__(self) -> Iterator[tuple[str, Any]]:
        return iter(tuple(self.__dict__.items()))

    def __eq__(self, other: object) -> bool:
        return self.__dict__ == other.__dict__ if isinstance(other, Values) else NotImplemented

    def __hash__(self) -> int:
        return hash(tuple(self))

    def __repr__(self) -> str:
        return " ".join(f"{name}={value!r}" for name, value in self)
