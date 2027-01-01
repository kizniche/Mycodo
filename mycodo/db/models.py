"""The settings database's tables.

Only settings live here. Measurement values are stored in InfluxDB, and runtime state (an
output's current state, last values, errors) lives in the daemon.

Options are JSON: assign a new value to change one (``device.options = {...}``). A change made
inside the stored dict or list isn't noticed and isn't saved.

The migrations (migrations/versions) create these tables. A change here needs a new one: the ones
that are there have made databases already. tests/db/test_migration.py checks they match.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Table,
    UniqueConstraint,
)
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


class DeviceGroup(Base):
    """A named group of devices, so a user can keep together what belongs together.

    It holds Inputs, Outputs and Functions alike: there's one arrangement, which every list shows its part of.
    """

    __tablename__ = "device_group"
    __table_args__ = (Index(None, "position"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    name: Mapped[str]
    # Order of the groups
    position: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    devices: Mapped[list["Device"]] = relationship(
        back_populates="group", passive_deletes=True, order_by="Device.position"
    )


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
        CheckConstraint("actions_again IN ('skip', 'start_over')", name="actions_again"),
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
    # The group it's listed under, if any. A group that's deleted leaves its devices ungrouped.
    group_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), ForeignKey("device_group.id", ondelete="SET NULL"))
    # Order in lists (among the devices of its kind in its group), and of Actions under their parent
    position: Mapped[int] = mapped_column(default=0)
    # Seconds between runs and before the first one, for devices that run periodically
    period: Mapped[float | None]
    start_offset: Mapped[float | None]
    log_level: Mapped[str] = mapped_column(default=LogLevel.INFO)
    # Everything only the module uses, checked against the options the module declares
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    # For an Action: which of its parent's lists it's in ("" where there's one), and whether the next one
    # begins without waiting for it
    action_list: Mapped[str] = mapped_column(default="")
    action_no_wait: Mapped[bool] = mapped_column(default=False)
    # For a Function or an Input: what happens when its Actions are asked for while they still run
    actions_again: Mapped[str] = mapped_column(default="skip")

    parent: Mapped["Device | None"] = relationship(back_populates="actions", remote_side=[id])
    group: Mapped["DeviceGroup | None"] = relationship(back_populates="devices")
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


class Interlock(Base):
    """Two output channels that are never on together.

    Each pair is one row, with the lower ID first: it holds for both, whichever it was set on. It
    goes with either of its channels.
    """

    __tablename__ = "interlock"
    __table_args__ = (
        CheckConstraint("channel_id < other_id", name="each_pair_once"),
        CheckConstraint("wait >= 0", name="wait_not_negative"),
        Index(None, "other_id"),
    )

    channel_id: Mapped[str] = mapped_column(
        String(ID_LENGTH), ForeignKey("channel.id", ondelete="CASCADE"), primary_key=True
    )
    other_id: Mapped[str] = mapped_column(
        String(ID_LENGTH), ForeignKey("channel.id", ondelete="CASCADE"), primary_key=True
    )
    # Seconds one has to be off before the other goes on
    wait: Mapped[float] = mapped_column(default=0.0)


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
    # The key of a built-in kind (temperature, humidity, co2) or of one the user added
    kind: Mapped[str]
    # The key of the unit the module reports (or the transform returns). Values are converted
    # from it to the storage unit of the kind's dimension when they're written.
    source_unit: Mapped[str]
    # The key of the unit it's shown in, instead of the unit preference
    display_unit: Mapped[str | None]
    # Shown on graphs
    name: Mapped[str] = mapped_column(default="")
    # Record it or not
    enabled: Mapped[bool] = mapped_column(default=True)
    # A change applied to each value before it's stored (see mycodo.services.rescale): {"type": "linear", ...} or
    # {"type": "equation", ...}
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


# A key is used in options and stored with measurements, so it's plain: a-z, 0-9 and _
_PLAIN_KEY = "key != '' AND key NOT GLOB '*[^a-z0-9_]*'"


class MeasurementKind(Base):
    """A kind of measurement a user added. The built-in kinds (temperature, humidity) are in the code."""

    __tablename__ = "measurement_kind"
    __table_args__ = (CheckConstraint(_PLAIN_KEY, name="key_plain"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    # What a measurement's kind holds. It doesn't change once the kind is in use, the name can.
    key: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    # The dimension its units belong to, which decides the unit its values are stored in
    dimension: Mapped[str]


class Unit(Base):
    """A unit a user added. The built-in units are in the code."""

    __tablename__ = "unit"
    __table_args__ = (CheckConstraint(_PLAIN_KEY, name="key_plain"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    # What a measurement's units and a conversion hold
    key: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    # Shown next to values
    symbol: Mapped[str] = mapped_column(default="")
    dimension: Mapped[str]


class Conversion(Base):
    """A conversion between two units that a user added, as an expression of x.

    The units are keys of built-in units or of the user's own, so they aren't foreign keys.
    """

    __tablename__ = "conversion"
    __table_args__ = (
        CheckConstraint("from_unit != to_unit", name="between_two_units"),
        UniqueConstraint("from_unit", "to_unit"),
    )

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    from_unit: Mapped[str]
    to_unit: Mapped[str]
    # Such as x * 1.8 + 32
    expression: Mapped[str]


class Dashboard(Base):
    __tablename__ = "dashboard"

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    name: Mapped[str]
    position: Mapped[int] = mapped_column(default=0)
    # What the pages need to know of it: see mycodo.services.dashboards
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    widgets: Mapped[list["Widget"]] = relationship(
        back_populates="dashboard", cascade="all, delete-orphan", passive_deletes=True
    )


class Widget(Base):
    """A widget on a dashboard: shown by the pages, not run by the daemon.

    ``module`` is its kind (see ``mycodo.widgets``).
    """

    __tablename__ = "widget"
    __table_args__ = (
        CheckConstraint("x >= 0 AND y >= 0", name="position_not_negative"),
        CheckConstraint("width > 0 AND height > 0", name="size_above_zero"),
        Index(None, "dashboard_id"),
    )

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    dashboard_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("dashboard.id", ondelete="CASCADE"))
    module: Mapped[str]
    module_options_version: Mapped[int] = mapped_column(default=1)
    name: Mapped[str] = mapped_column(default="")
    # Place and size on the dashboard's grid
    x: Mapped[int] = mapped_column(default=0)
    y: Mapped[int] = mapped_column(default=0)
    width: Mapped[int]
    height: Mapped[int]
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # What's its own on a phone: see mycodo.services.dashboards. NULL: all of it is automatic
    phone: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))

    dashboard: Mapped[Dashboard] = relationship(back_populates="widgets")
    references: Mapped[list["Reference"]] = relationship(
        back_populates="from_widget", cascade="all, delete-orphan", passive_deletes=True
    )


class MethodType(StrEnum):
    # Points that repeat by the clock
    SCHEDULE = "schedule"
    # Steps that run in order once it's started
    PROGRAM = "program"


class Method(Base):
    """A value that changes over time, for a setpoint or an output to follow: see ``mycodo.methods``.

    Its settings are in ``options``, with what's laid over it. Its points (a schedule) or steps (a
    program) are its ``steps`` rows. ``mycodo.services.methods`` checks and writes all of it.
    """

    __tablename__ = "method"
    __table_args__ = (CheckConstraint("type IN ('schedule', 'program')", name="type"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    type: Mapped[str]
    name: Mapped[str]
    position: Mapped[int] = mapped_column(default=0)
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    steps: Mapped[list["MethodStep"]] = relationship(
        back_populates="method", cascade="all, delete-orphan", passive_deletes=True, order_by="MethodStep.position"
    )
    # The methods it holds: laid over it, or a schedule that one of its steps follows
    references: Mapped[list["Reference"]] = relationship(
        back_populates="from_method",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="Reference.from_method_id",
    )


class MethodStep(Base):
    """One point of a schedule or one step of a program."""

    __tablename__ = "method_step"
    __table_args__ = (Index(None, "method_id", "position"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    method_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("method.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(default=0)
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    method: Mapped[Method] = relationship(back_populates="steps")


def _target(column: str) -> ForeignKey:
    """A foreign key to something a reference points at: see Reference for the rule."""
    return ForeignKey(column, ondelete="NO ACTION", deferrable=True, initially="DEFERRED")


class Reference(Base):
    """One use of a device, channel, measurement or method by the options of a device, widget or method.

    An option that selects something stores it in the options, as {"measurement": "<id>"},
    {"channel": "<id>"}, {"device": "<id>"} or {"method": "<id>"}. Each one is also a row here,
    rewritten whenever the owner is saved. That gives "used by" in one query, and the database
    refuses to delete anything that something else still uses.

    The targets have no delete rule, and are checked when the transaction is saved (deferred).
    So a device that uses its own measurements, or whose Actions do, can be deleted: its rows
    here are gone by then, whatever order the rows were deleted in. ON DELETE RESTRICT would
    refuse it, since SQLite applies that rule to each row as it's deleted.
    """

    __tablename__ = "reference"
    __table_args__ = (
        CheckConstraint(
            "(from_device_id IS NOT NULL) + (from_widget_id IS NOT NULL) + (from_method_id IS NOT NULL) = 1",
            name="one_owner",
        ),
        CheckConstraint(
            "(to_device_id IS NOT NULL) + (to_channel_id IS NOT NULL) + (to_measurement_id IS NOT NULL)"
            " + (to_method_id IS NOT NULL) = 1",
            name="one_target",
        ),
        UniqueConstraint("from_device_id", "option"),
        UniqueConstraint("from_widget_id", "option"),
        UniqueConstraint("from_method_id", "option"),
        Index(None, "to_device_id"),
        Index(None, "to_channel_id"),
        Index(None, "to_measurement_id"),
        Index(None, "to_method_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # The owner: exactly one of these
    from_device_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), ForeignKey("device.id", ondelete="CASCADE"))
    from_widget_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), ForeignKey("widget.id", ondelete="CASCADE"))
    from_method_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), ForeignKey("method.id", ondelete="CASCADE"))
    # The option's path in the owner's options, such as measurement or conditions.2.measurement
    option: Mapped[str]
    # What it uses: exactly one of these
    to_device_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), _target("device.id"))
    to_channel_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), _target("channel.id"))
    to_measurement_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), _target("measurement.id"))
    to_method_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), _target("method.id"))

    from_device: Mapped[Device | None] = relationship(back_populates="references", foreign_keys=[from_device_id])
    from_widget: Mapped[Widget | None] = relationship(back_populates="references")
    from_method: Mapped[Method | None] = relationship(back_populates="references", foreign_keys=[from_method_id])
    to_device: Mapped[Device | None] = relationship(foreign_keys=[to_device_id])
    to_channel: Mapped[Channel | None] = relationship()
    to_measurement: Mapped[Measurement | None] = relationship()
    to_method: Mapped[Method | None] = relationship(foreign_keys=[to_method_id])


class Setup(Base):
    """What was set up with a Blueprint: its answers, and what of Mycodo belongs to it (its parts). See
    ``mycodo.services.setups``."""

    __tablename__ = "setup"

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    name: Mapped[str]
    # The Blueprint's id and the version of its file that was used last
    blueprint: Mapped[str]
    blueprint_version: Mapped[str] = mapped_column(default="")
    # The group its devices were put in. They can be moved, and the group can be deleted.
    group_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), ForeignKey("device_group.id", ondelete="SET NULL"))
    # What was answered and chosen when it was added
    answers: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # What's being answered now and isn't added yet: all of a new one, or more parts of one that's there
    draft: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # When it was added. NULL: it's a draft, and nothing of it is there
    added_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    pieces: Mapped[list["SetupPiece"]] = relationship(
        back_populates="setup", cascade="all, delete-orphan", passive_deletes=True, order_by="SetupPiece.position"
    )
    files: Mapped[list["SetupFile"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="SetupFile.position"
    )


class SetupPiece(Base):
    """A device, a dashboard or a method that belongs to a setup, or a device that was there before and that it uses."""

    __tablename__ = "setup_piece"
    __table_args__ = (
        CheckConstraint(
            "(device_id IS NOT NULL) + (dashboard_id IS NOT NULL) + (method_id IS NOT NULL) = 1", name="one_thing"
        ),
        Index(None, "setup_id"),
        Index(None, "device_id"),
        Index(None, "dashboard_id"),
        Index(None, "method_id"),
    )

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    setup_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("setup.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(default=0)
    # The part of the Blueprint it's of ("": of all of them), and what its file calls it
    part: Mapped[str] = mapped_column(default="")
    name: Mapped[str]
    device_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), ForeignKey("device.id", ondelete="CASCADE"))
    dashboard_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), ForeignKey("dashboard.id", ondelete="CASCADE"))
    method_id: Mapped[str | None] = mapped_column(String(ID_LENGTH), ForeignKey("method.id", ondelete="CASCADE"))
    # Whether the setup added it. What was there before isn't deleted with it.
    added: Mapped[bool] = mapped_column(default=True)

    setup: Mapped[Setup] = relationship(back_populates="pieces")


class SetupFile(Base):
    """A Blueprint's file as it was when pieces of a setup were made with it. Only with this can what a newer file has
    changed be told from what the user changed. A setup has several when parts were added after the file had changed,
    and none when it was made before these were kept."""

    __tablename__ = "setup_file"
    __table_args__ = (Index(None, "setup_id"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    setup_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("setup.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(default=0)
    # What the file declares
    file: Mapped[dict[str, Any]] = mapped_column(JSON)
    # The IDs of the pieces that were made with it. One that was removed since can be among them.
    pieces: Mapped[list[str]] = mapped_column(JSON, default=list)


class ProgramRun(Base):
    """A run of a program by a Function, kept as a log also once it's over. See ``mycodo.services.runs``."""

    __tablename__ = "program_run"
    __table_args__ = (Index(None, "device_id", "began"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("device.id", ondelete="CASCADE"))
    # The program as it was called, its settings, which say what its values are, and its ID. It can be deleted since.
    method_id: Mapped[str]
    program: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    began: Mapped[datetime] = mapped_column(UTCDateTime)
    # NULL: it still runs. And how it was over: see mycodo.services.runs.Over
    ended: Mapped[datetime | None] = mapped_column(UTCDateTime)
    how: Mapped[str] = mapped_column(default="")
    # The IDs of the measurements its values went by
    measured: Mapped[list[str]] = mapped_column(JSON, default=list)
    # How many entries it ever had: the number of the last one
    entries: Mapped[int] = mapped_column(default=0)
    # What a user wrote about it
    note: Mapped[str] = mapped_column(default="")


class RunEntry(Base):
    """Something that happened in a run of a program."""

    __tablename__ = "run_entry"

    run_id: Mapped[str] = mapped_column(
        String(ID_LENGTH), ForeignKey("program_run.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    at: Mapped[datetime] = mapped_column(UTCDateTime)
    what: Mapped[str]
    # The step's ID, its number and the round, both from 1, and what it was called
    step_id: Mapped[str] = mapped_column(default="")
    step: Mapped[int] = mapped_column(default=0)
    round: Mapped[int] = mapped_column(default=0)
    name: Mapped[str] = mapped_column(default="")
    more: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


note_tag = Table(
    "note_tag",
    Base.metadata,
    Column("note_id", String(ID_LENGTH), ForeignKey("note.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", String(ID_LENGTH), ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True),
    Index(None, "tag_id"),
)


class Note(Base):
    """A note about something that happened, shown on graphs at its time."""

    __tablename__ = "note"
    __table_args__ = (Index(None, "time"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    # When it happened: now, unless the user gives another time
    time: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    name: Mapped[str]
    text: Mapped[str] = mapped_column(default="")

    files: Mapped[list["NoteFile"]] = relationship(
        back_populates="note", cascade="all, delete-orphan", passive_deletes=True
    )
    tags: Mapped[list["Tag"]] = relationship(secondary=note_tag, back_populates="notes", passive_deletes=True)


class NoteFile(Base):
    """A file attached to a note."""

    __tablename__ = "note_file"
    __table_args__ = (Index(None, "note_id"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    note_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("note.id", ondelete="CASCADE"))
    # The name it was uploaded with, and the name it's stored under
    file_name: Mapped[str]
    stored_name: Mapped[str] = mapped_column(unique=True)

    note: Mapped[Note] = relationship(back_populates="files")


class Tag(Base):
    __tablename__ = "tag"

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(unique=True)

    notes: Mapped[list[Note]] = relationship(secondary=note_tag, back_populates="tags", passive_deletes=True)


class Role(Base):
    """What a user may do. The built-in roles (Admin, Editor, Monitor, Guest, Kiosk) can't be deleted."""

    __tablename__ = "role"

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(unique=True)
    # Set for a built-in role (admin, editor, monitor, guest, kiosk). Mycodo finds the built-in
    # roles by it, not by their name.
    key: Mapped[str | None] = mapped_column(unique=True)

    permissions: Mapped[list["RolePermission"]] = relationship(
        back_populates="role", cascade="all, delete-orphan", passive_deletes=True
    )
    # Deleting a role leaves its users to the database, which refuses while there are any
    users: Mapped[list["User"]] = relationship(back_populates="role", passive_deletes="all")

    @property
    def built_in(self) -> bool:
        return self.key is not None


class RolePermission(Base):
    """One permission of a role, such as edit_settings. A new permission needs no new column."""

    __tablename__ = "role_permission"

    role_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("role.id", ondelete="CASCADE"), primary_key=True)
    permission: Mapped[str] = mapped_column(primary_key=True)

    role: Mapped[Role] = relationship(back_populates="permissions")


class User(Base):
    __tablename__ = "user"
    __table_args__ = (
        # Stored in lowercase, so a name or an address is found however it's typed
        CheckConstraint("name = lower(name)", name="name_lowercase"),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        Index(None, "role_id"),
    )

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(unique=True)
    email: Mapped[str | None] = mapped_column(unique=True)
    password_hash: Mapped[str]
    # A role that a user has can't be deleted
    role_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("role.id", ondelete="RESTRICT"))
    # Each follows the site's setting when not set
    language: Mapped[str | None]
    theme: Mapped[str | None]
    # compact or comfortable: how much room the pages give each thing
    density: Mapped[str | None]
    # side or top: where the pages have the menu on a wide screen
    menu_place: Mapped[str | None]
    # The page that opens after a login: the ID of a dashboard, "overview", or the first dashboard when not set
    landing_page: Mapped[str | None]
    # The user's display units where they differ from the site's, by dimension
    unit_preferences: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    role: Mapped[Role] = relationship(back_populates="users")
    api_keys: Mapped[list["ApiKey"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    password_reset: Mapped["PasswordReset | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    logins: Mapped[list["Login"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    known_browsers: Mapped[list["KnownBrowser"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )


class Login(Base):
    """A browser that is logged in, from the login until it logs out or the login runs out.

    The browser's cookie holds a random token. Only the token's SHA-256 hash is stored, so
    reading the database doesn't give anyone a login. Deleting the row ends the login.
    """

    __tablename__ = "login"
    __table_args__ = (Index(None, "user_id"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("user.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # Sent with every form of this login, so another site can't submit one in the user's name
    csrf_token: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    # For the list of a user's logins: which browser, from where
    user_agent: Mapped[str | None]
    address: Mapped[str | None]

    user: Mapped[User] = relationship(back_populates="logins")


class KnownBrowser(Base):
    """A browser a user has logged in from with the right password.

    The browser keeps a random token in a cookie of its own, which stays when the user logs out.
    Only the token's SHA-256 hash is stored. Wrong passwords from a browser that isn't known stop
    more tries from browsers that aren't known. They don't keep a user out of a browser that is,
    so nobody else can lock a user out.
    """

    __tablename__ = "known_browser"

    user_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_login_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="known_browsers")


class ApiKey(Base):
    """A key for the API. A user can have several, each named, so one can be removed alone.

    Only the key's SHA-256 hash is stored: the key itself is shown once, when it's made.
    """

    __tablename__ = "api_key"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("user.id", ondelete="CASCADE"))
    name: Mapped[str]
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    user: Mapped[User] = relationship(back_populates="api_keys")


class PasswordReset(Base):
    """A user's password reset code, until it's used or runs out. Only its hash is stored."""

    __tablename__ = "password_reset"

    user_id: Mapped[str] = mapped_column(String(ID_LENGTH), ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    code_hash: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)

    user: Mapped[User] = relationship(back_populates="password_reset")


class Environment(Base):
    """Libraries for users' modules, each in one exact version, that the service for modules builds an
    environment of (see ``mycodo.isolation.libraries``).

    One is never changed: a change is another one beside it, and this one goes when no module uses it any
    more. The versions are kept here and not only in what was built, so an upgrade of Mycodo, of the system's
    Python or a new installation with this database gets the same ones again.
    """

    __tablename__ = "environment"

    name: Mapped[str] = mapped_column(primary_key=True)
    # The one that modules share, as long as what they need fits together
    shared: Mapped[bool]
    # Each as name==version
    pins: Mapped[list[str]] = mapped_column(JSON)
    # The Python it was last built for, as 3.11. Empty: it isn't built yet.
    python: Mapped[str] = mapped_column(default="")
    # The versions its modules had before a user asked for newer ones, to go back to. None: nothing to go back to.
    before: Mapped[list[str] | None] = mapped_column(JSON, default=None)


class ModuleLibraries(Base):
    """The environment a user's module runs with, and how it came to it.

    A module is known by its kind and id, as in the registry. The Python code that's typed into Mycodo
    counts as one module (kind ``code``, id ``typed``), whose libraries an Admin sets.
    """

    __tablename__ = "module_libraries"

    kind: Mapped[str] = mapped_column(primary_key=True)
    module_id: Mapped[str] = mapped_column(primary_key=True)
    # What it needed when its environment was decided: names with the versions that will do
    needs: Mapped[list[str]] = mapped_column(JSON, default=list)
    # "own": a user chose that it has one of its own
    choice: Mapped[str | None]
    # None: it needs no library, or has none yet
    environment: Mapped[str | None] = mapped_column(ForeignKey("environment.name", ondelete="SET NULL"))
    # It has one of its own only because what it needs didn't fit the shared one
    conflict: Mapped[bool] = mapped_column(default=False)
    # And why that is, for its page: what didn't fit, or what couldn't be installed again
    own_because: Mapped[str] = mapped_column(default="")
    # Why it has none that it can use, for its page
    problem: Mapped[str] = mapped_column(default="")
    # The system's packages for Python that it names (apt dependencies such as python3-picamera2): what's
    # installed for it goes with the versions the system has of what those are and need
    system: Mapped[list[str]] = mapped_column(JSON, default=list)


class Setting(Base):
    """One of Mycodo's own settings, by its key (ui.force_https, smtp.host).

    Defaults are in the code: a row exists only for a setting that was changed.
    """

    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
