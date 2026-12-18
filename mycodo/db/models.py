"""The settings database's tables.

Only settings live here. Measurement values are stored in InfluxDB, and runtime state (an
output's current state, last values, errors) lives in the daemon.

Options are JSON: assign a new value to change one (``device.options = {...}``). A change made
inside the stored dict or list isn't noticed and isn't saved.

The first migration (migrations/versions) creates these tables: until Mycodo 9.0.0 is released,
change it together with this file. tests/db/test_migration.py checks they match.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from mycodo.db.base import ID_LENGTH, Base, UTCDateTime, new_id, utcnow


class DeviceKind(StrEnum):
    INPUT = "input"
    OUTPUT = "output"
    FUNCTION = "function"
    ACTION = "action"


class LogLevel(StrEnum):
    INFO = "info"
    DEBUG = "debug"


class Device(Base):
    """Everything that is a module and is run or controlled by the daemon.

    Inputs, Outputs, Functions (PID, Conditional, Trigger and Camera are Functions) and Actions.
    An Action is a device under its parent, the Function or Input it belongs to.
    """

    __tablename__ = "device"
    __table_args__ = (
        CheckConstraint("kind IN ('input', 'output', 'function', 'action')", name="kind"),
        CheckConstraint("log_level IN ('info', 'debug')", name="log_level"),
        CheckConstraint("(kind = 'action') = (parent_id IS NOT NULL)", name="only_actions_have_a_parent"),
        CheckConstraint("period IS NULL OR period > 0", name="period_above_zero"),
        CheckConstraint("start_offset IS NULL OR start_offset >= 0", name="start_offset_not_negative"),
        Index(None, "kind", "position"),
        Index(None, "parent_id", "position"),
        Index(None, "module"),
    )

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    kind: Mapped[str]
    # The module's unique name, such as BME280 or pid
    module: Mapped[str]
    # The module's options version when the options were last saved, so the module can upgrade older ones
    module_options_version: Mapped[int] = mapped_column(default=1)
    name: Mapped[str]
    # The user's activate switch
    enabled: Mapped[bool] = mapped_column(default=False)
    parent_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), ForeignKey("device.id", ondelete="CASCADE"))
    # Order in lists, and of Actions under their parent
    position: Mapped[int] = mapped_column(default=0)
    # Seconds between runs and before the first one, for devices that run periodically
    period: Mapped[float | None]
    start_offset: Mapped[float | None]
    log_level: Mapped[str] = mapped_column(default=LogLevel.INFO)
    # Everything only the module uses, checked against the options the module declares
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    parent: Mapped["Device | None"] = relationship(back_populates="actions", remote_side=[id])
    actions: Mapped[list["Device"]] = relationship(
        back_populates="parent", cascade="all, delete-orphan", passive_deletes=True, order_by="Device.position"
    )
    channels: Mapped[list["Channel"]] = relationship(
        back_populates="device", cascade="all, delete-orphan", passive_deletes=True, order_by="Channel.number"
    )
    measurements: Mapped[list["Measurement"]] = relationship(
        back_populates="device", cascade="all, delete-orphan", passive_deletes=True, order_by="Measurement.position"
    )
    state: Mapped[list["DeviceState"]] = relationship(
        back_populates="device", cascade="all, delete-orphan", passive_deletes=True
    )
    # What this device's options refer to (the index of them, see Reference)
    references: Mapped[list["Reference"]] = relationship(
        back_populates="from_device",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="Reference.from_device_id",
    )


class Channel(Base):
    """A channel of a device.

    An Input's channels hold its measurements, an Output's channels are what can be switched
    (one relay, one PWM line), and a Function's channels hold the measurements it produces.
    """

    __tablename__ = "channel"
    __table_args__ = (
        UniqueConstraint("device_id", "number"),
        # What a measurement's foreign key points at, so its channel is one of its own device's
        UniqueConstraint("id", "device_id"),
    )

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("device.id", ondelete="CASCADE"))
    # The module's channel number
    number: Mapped[int]
    name: Mapped[str] = mapped_column(default="")
    # The options the module declares for each channel (an output channel's startup state)
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    device: Mapped[Device] = relationship(back_populates="channels")
    measurements: Mapped[list["Measurement"]] = relationship(
        back_populates="channel",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Measurement.position",
        primaryjoin="Measurement.channel_id == Channel.id",
        foreign_keys="Measurement.channel_id",
    )


class Measurement(Base):
    """One stored series: what a device records on one channel.

    The ID is the series' key in InfluxDB, so a series keeps its history when it's renamed.
    """

    __tablename__ = "measurement"
    __table_args__ = (
        # The channel and the device together: a measurement's channel is one of its own device's
        ForeignKeyConstraint(["channel_id", "device_id"], ["channel.id", "channel.device_id"], ondelete="CASCADE"),
        Index(None, "device_id", "position"),
        Index(None, "channel_id"),
    )

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("device.id", ondelete="CASCADE"))
    channel_id: Mapped[str | None] = mapped_column(String(ID_LENGTH))
    # temperature, humidity, co2 or a custom kind
    kind: Mapped[str]
    # The unit the module reports (or the transform returns). Values are converted from it to the
    # storage unit of the kind's dimension when they're written.
    source_unit: Mapped[str]
    # Shown in this unit instead of the unit preference
    display_unit: Mapped[str | None]
    # Shown on graphs
    name: Mapped[str] = mapped_column(default="")
    # Record it or not
    enabled: Mapped[bool] = mapped_column(default=True)
    # A change applied to each value before it's stored: {"type": "linear", ...},
    # {"type": "equation", ...} or {"type": "conversion", ...}
    transform: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    position: Mapped[int] = mapped_column(default=0)

    device: Mapped[Device] = relationship(back_populates="measurements")
    channel: Mapped[Channel | None] = relationship(
        back_populates="measurements", primaryjoin=channel_id == Channel.id, foreign_keys=[channel_id]
    )


class DeviceState(Base):
    """What a module saves for itself (calibration points, counters, totals), apart from the user's settings."""

    __tablename__ = "device_state"

    device_id: Mapped[str] = mapped_column(
        String(ID_LENGTH), ForeignKey("device.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    device: Mapped[Device] = relationship(back_populates="state")


def _target(column: str) -> ForeignKey:
    """A foreign key to something a reference points at: see Reference for the rule."""
    return ForeignKey(column, ondelete="NO ACTION", deferrable=True, initially="DEFERRED")


class Reference(Base):
    """One use of a device, channel or measurement by a device's options.

    An option that selects something stores it in the options, as {"measurement": "<id>"},
    {"channel": "<id>"} or {"device": "<id>"}. Each one is also a row here, rewritten whenever the
    owner is saved. That gives "used by" in one query, and the database refuses to delete
    anything another device still uses.

    The targets have no delete rule, and are checked when the transaction is saved (deferred).
    So a device that uses its own measurements, or whose Actions do, can be deleted: its rows
    here are gone by then, whatever order the rows were deleted in. ON DELETE RESTRICT would
    refuse it, since SQLite applies that rule to each row as it's deleted.
    """

    __tablename__ = "reference"
    __table_args__ = (
        CheckConstraint(
            "(to_device_id IS NOT NULL) + (to_channel_id IS NOT NULL) + (to_measurement_id IS NOT NULL) = 1",
            name="one_target",
        ),
        UniqueConstraint("from_device_id", "option"),
        Index(None, "to_device_id"),
        Index(None, "to_channel_id"),
        Index(None, "to_measurement_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    from_device_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("device.id", ondelete="CASCADE"))
    # The option's path in the owner's options, such as measurement or conditions.2.measurement
    option: Mapped[str]
    to_device_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), _target("device.id"))
    to_channel_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), _target("channel.id"))
    to_measurement_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), _target("measurement.id"))

    from_device: Mapped[Device] = relationship(back_populates="references", foreign_keys=[from_device_id])
    to_device: Mapped[Device | None] = relationship(foreign_keys=[to_device_id])
    to_channel: Mapped[Channel | None] = relationship()
    to_measurement: Mapped[Measurement | None] = relationship()
