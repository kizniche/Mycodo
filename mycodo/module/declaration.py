"""The shape of a module's declaration: the ``MODULE`` dict in a module file.

These are for editors and type checkers (``MODULE: InputModule = {...}``). Mycodo checks a
declaration when it loads the module, whatever type the file gives it.
"""

from typing import Any, Literal, Required, TypedDict


class Measurement(TypedDict, total=False):
    """What a device records on one channel."""

    channel: Required[int]
    # A kind of measurement and the unit the module reports it in: keys from mycodo.units
    kind: Required[str]
    unit: Required[str]
    name: str
    # What it is, where its name doesn't say it all
    help: str
    # False for a measurement that isn't recorded unless the user turns it on
    enabled: bool
    # True for one stored only when it changes (a switch): it holds until the next value, so it's read
    # from its last point, however old, rather than taken as missing. For a state in bool or percent:
    # a negative value says it isn't known from then.
    on_change: bool
    # The lowest and highest value the sensor can give, in its unit, from its datasheet: [-40, 125],
    # with None for no limit. One outside isn't a measurement: it's a failed read, and isn't stored.
    range: list[float | None]
    # The ID of an option of type method: the kind and the unit are those of the method that's picked there,
    # and the ones above count while none is
    values_of: str


class Channel(TypedDict, total=False):
    """Something an Output switches: one relay, one PWM line, one pump."""

    channel: Required[int]
    type: Required[Literal["on_off", "pwm", "amount"]]
    name: str
    # For an amount: whether it's a level (a voltage, a position) rather than a dose (a volume). A dose is
    # given once. A level is set again when the Output is started again, after its settings changed or its
    # process ended: one that isn't declared is lost then, until something sets it. The id of a boolean
    # option where only the user knows.
    level: bool | str


class Option(TypedDict, total=False):
    """A setting of the module. Which of the last fields apply depends on the type."""

    id: Required[str]
    type: Required[str]
    label: str
    # One sentence, shown under the field
    help: str
    default: Any
    # A device can't be activated without a value
    required: bool
    # Groups fields on the page
    section: str
    # Folded away on the page
    advanced: bool
    # Somebody's own, such as an address, an account or the ID of a device of theirs: it stays out of a Blueprint
    # that's made from the device
    private: bool
    # Shown only when another option has a value: {"option": id, "equals": value} or {"option": id, "in": [values]}
    # {"option": "mode", "equals": "exact"}, {"option": "mode", "in": [...]}, {"option": "value", "given": True} for
    # when it has any, or for the type of the channel that's chosen in an option {"option": "fan", "types": ["pwm"]}
    show_if: dict[str, Any]
    min: float
    max: float
    step: float
    unit: str
    min_length: int
    max_length: int
    pattern: str
    # For a duration: it's typed in minutes ("min") or hours ("h") on the pages. The module gets seconds either way, and
    # default, min and max are in seconds, too
    typed_in: str
    # For text: the module's find() says what's there to choose from, such as the fans of the computer
    finds: bool
    choices: list[Any]
    kinds: list[str]
    device_kinds: list[str]
    modules: list[str]
    types: list[str]
    of: str
    # For a measurement_value: it's a difference ("2 above"), not a value of its own
    difference: bool
    # For a measurement_value: it's something per unit of the measurement, such as a gain in percent per
    # degree. ``unit`` then says what, with {unit} for the measurement's: "% per {unit}".
    per: bool
    # For a measurement_value that's a difference, of a controller: the ID of the option of type method with its
    # setpoint. Within this distance of that it does nothing, so a program's step that waits for the measurement
    # to be close enough has to allow more: it's refused otherwise. A step that waits until the setpoint is
    # reached or passed can't have any such distance on the side it comes from, unless what the module does goes on
    # past the setpoint once it has begun: ``goes_past`` says when that's so, as a show_if does. ``side`` is the side
    # it's a distance on, "below" or "above". Without it it's both.
    holds_within: str
    goes_past: dict[str, Any]
    side: str
    # For a method: the ID of the option of type measurement that its values are for. One whose values can't
    # be converted to that measurement's unit isn't accepted. ``kinds`` can hold "schedule" and "program".
    values_of: str
    # For a method: the unit its values have to be in, or one that converts to it, such as "percent". One that
    # gives on and off is accepted too.
    values_in: str
    # For a method, for its program: the ID of the option of type time_of_day with the time a new day begins
    # at, and of the one of type date with the date it begins on. Without them it begins when the device is
    # activated, and a day at the time of day it began.
    day_begins: str
    starts_on: str
    # For a method: another program that's picked goes on at the step and the day the one before was at
    keeps_place: bool
    # For a method: the ID of the option of type device with the Run a Program Function that runs it. Mycodo fills it in
    # with the program of that, and asks for it only where that has others in step with it. In a Run a Program itself,
    # ``in_step`` marks those others.
    by: str
    in_step: bool
    # For a method, for a program with steps that wait for the measurement ("66 °C, and then 60 minutes"): the ID
    # of the option of type measurement with the one they wait for. Without this, such a program isn't accepted:
    # nobody would measure. The module tells its program what's measured with program().look(). And the ID of the
    # option of type duration that says how long Mycodo can have been off for it to go on by itself.
    measured_by: str
    goes_on_within: str
    # For a method, for a program that waits for one of the values it has beside its own: the ID of the option of type
    # group_list with their measurements. Each of its items has a text option whose ``value_of`` is this option, and a
    # measurement option called ``measurement``. The module gives them to look() too.
    others_by: str
    # For a device: it's only read from, and neither activated nor given commands. For a channel, in a Function: it
    # only looks at its state. Another Function isn't told then that they share it.
    reads: bool
    # For a measurement: the ID of the option with another one, which it has to convert to
    converts_to: str
    # For a text: it's the ID of a command of the device chosen in this option of type device. Pages
    # offer that device's commands, and it's checked to be one of them when it's saved.
    command_of: str
    # For a text: it's the ID of one of the values that the program in this option of type method has beside its own.
    # Pages offer those, and nothing for its own. ``self.method("plan").other(value)`` is what the program gives for
    # it. In a group_list it can also name an option that the list is beside. With ``values_in`` it has to be one
    # in that unit, or on and off.
    value_of: str
    # For a text with ``value_of``, in percent: it's how much the outputs in these options of type channel give, and
    # that option isn't held in a step that has one. Below 0 is for the one in ``below_0``. A step with a value they
    # can't give is refused: more than 100, below 0 without such an output, and with ``only_on_off`` anything between
    # for an output that's only on or off.
    drives: list[str]
    below_0: str
    only_on_off: bool
    addresses: list[str]
    # For a gpio_pin: "pwm" to offer the pins PWM is set up for first
    can: str
    # For a channel, in a Function: it controls the one that's chosen for as long as it's active. It's off
    # while the Function doesn't ask for it.
    controls: bool
    # For a channel, in a Function: it asks for the one that's chosen for as long as something is so, and wants no
    # say over it otherwise. Another Function or a user can have switched it, and that counts again afterwards.
    holds: bool
    # For a channel, in a Function: it can keep the one that's chosen off, where another option says so, as a show_if
    # does: {"option": "how", "equals": "keep_off"}. It's kept off from when the Function is activated or Mycodo
    # starts, until a run knows that it needn't be.
    keeps_off: dict[str, Any]
    # In a Function: a new value is taken up as it runs, without starting it again (a setpoint). Not
    # for a channel.
    live: bool
    options: list["Option"]
    min_items: int
    # What one item of a group_list is called, for the button that adds one: "Add output"
    item_label: str
    max_items: int


class Command(TypedDict, total=False):
    """Something a user can run on the device, such as a calibration. Calls the method named by ``id``."""

    id: Required[str]
    label: Required[str]
    # What it does, read above its button
    help: str
    # Asked before it runs
    confirm: str
    fields: list[Option]
    # As an option's: {"option": "source", "equals": "number"}. Its button is only shown while that's saved. It can
    # still be run, by an Action for example, so the method has to look too.
    show_if: dict[str, Any]
    # Folded away below the others: for one that's seldom needed
    advanced: bool


class Dependency(TypedDict, total=False):
    pip: str
    version: str
    imports: str
    apt: str


class _Module(TypedDict, total=False):
    kind: Required[str]
    # The module's unique name: lowercase letters, digits and _
    id: Required[str]
    name: Required[str]
    manufacturer: str
    # What it does, in a sentence or two: read where it's added and at the top of its page
    description: str
    # What it's for and how to set it up, a text for each paragraph, for one that isn't plain from its
    # description. Read in the same places.
    guide: list[str]
    links: dict[str, str | list[str]]
    interfaces: list[str]
    dependencies: list[Dependency]
    options: list[Option]
    channel_options: list[Option]
    commands: list[Command]
    # Raise it when the options change, with upgrade_options() to convert saved ones
    options_version: int
    # The versions of this API the module works with
    requires_api: list[int]
    # Seconds between runs of a new device, for modules that run periodically. None, for a Function: it
    # isn't run every period, and says itself when it's run again
    period: float | None
    # What its period is to this module, where that's more than how long there is between two runs
    period_help: str
    # "own": its libraries are installed for it alone, and not beside those of other modules
    environment: str


class InputModule(_Module, total=False):
    measurements: Required[list[Measurement]]
    # True for an Input that waits for events in listen() and isn't asked to measure()
    listens: bool
    # The id of a group_list option whose items are measurements the user chooses, besides those in
    # ``measurements``: each item has a kind (type kind), a unit (type unit) and optionally a name. Its
    # measurement has the item's ID, and a channel number of its own:
    # ``{number for number, m in self.measurements.items() if m.id == item.id}``
    measurements_from: str


class OutputModule(_Module, total=False):
    channels: Required[list[Channel]]
    measurements: list[Measurement]
    # For a module with get(): the id of a duration option that says how often it's asked what the hardware is at. 0
    # is only after each switch. Without one it's every 30 seconds.
    look_every: str


class ActionList(TypedDict, total=False):
    """One of a Function's lists of Actions."""

    id: Required[str]
    label: Required[str]
    # What a user should know about it, read under its label
    help: str
    # For lists that run_actions_in_order() runs: the id of the list this one follows, for the same thing. "When a
    # step ends" undoes "When a step begins". When the time of both is over before the first had its turn,
    # neither is run.
    undoes: str


class FunctionModule(_Module, total=False):
    measurements: list[Measurement]
    # True for a Function that runs Actions. One with several lists of them names each: [{"id": "begins",
    # "label": "When it begins"}, ...], and runs one with run_actions("begins").
    actions: bool | list[ActionList]
    # True to run it whenever a measurement or a channel in its options has a new value, and not every
    # period unless one is declared. Not for the channels it controls itself.
    on_change: bool
    # For a Function that goes by the time of day: the id of its boolean option "wait until the clock is
    # right". While that's true it isn't run before then. It's run again when the clock is set. With several
    # such options, a list of them: it waits while any that's shown is true.
    clock: str | list[str]


class ActionModule(_Module, total=False):
    # The kinds of device it can be added to: function, input
    applies_to: Required[list[str]]
    # Seconds one run can take: 60 when nothing is said. Or, for one that takes as long as a user says (a
    # wait): the id of its duration option, which is its time then, and a little more.
    time_limit: float
    takes: str
