"""
Write the manual's reference pages from Mycodo itself: every device with its options, the units, the
boards, the mycodo-admin command, the settings file and the API. And the lists that written pages take in,
with a line such as --8<-- "inputs.md": of the devices, and of what each Blueprint asks and adds.

    python tools/manual_reference.py

They go to docs/reference/, which isn't in the repository: what a module, a command or a setting says of
itself is said in one place, and the manual can't be behind it. Run it before building the manual, from an
environment with Mycodo in it (uv sync). The Deploy docs workflow and CI do.
"""

import argparse
import re
import shutil
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from mycodo.admin.cli import build_parser
from mycodo.boards import boards
from mycodo.config import DEFAULT_FILE, SETTINGS, Config
from mycodo.registry import Registry, pre_output
from mycodo.registry.blueprints import Blueprint, Blueprints
from mycodo.registry.commands import commands
from mycodo.registry.loader import LoadedModule
from mycodo.registry.options import TYPED_IN
from mycodo.units import Units
from mycodo.web.api import create_api, describe

OUT = Path(__file__).resolve().parent.parent / "docs" / "reference"
# What written pages take in, which are no pages of their own (see mkdocs.yml)
LISTS = "_lists"

# The name of each kind, and the written page about it that has the list
KINDS = {
    "input": ("Inputs", "inputs/index.md"),
    "output": ("Outputs", "outputs/index.md"),
    "function": ("Functions", "functions/index.md"),
    "action": ("Actions", "functions/actions.md"),
}
# The written page of each Blueprint
BLUEPRINT_PAGES = {
    "all_grain_brewing": "all-grain-brewing.md",
    "keep_temperature": "keep-temperature.md",
    "system_measurements": "system-measurements.md",
}
# What a field takes, where the option's type doesn't say it to someone who doesn't write modules
TAKES = {
    "text": "Text",
    "multiline_text": "Text of several lines",
    "secret": "Text that isn't shown again",
    "integer": "A whole number",
    "number": "A number",
    "boolean": "Yes or no",
    "duration": "Seconds",
    "time_of_day": "A time of day",
    "date": "A date",
    "measurement": "A measurement of another device",
    "measurements": "Measurements of other devices",
    "measurement_value": "A value of the measurement, in its unit",
    "channel": "A channel of an Output",
    "device": "Another device",
    "method": "A method",
    "gpio_pin": "A pin",
    "i2c": "An I2C bus and address",
    "spi": "An SPI bus",
    "uart": "A serial port",
    "bluetooth": "A Bluetooth address",
    "code": "Code",
    "color": "A color",
    "kind": "A kind of measurement",
    "unit": "A unit",
}
CHANNEL_TYPES = {"on_off": "On and off", "pwm": "Duty cycle", "amount": "An amount"}
LABELS = {"i2c": "I2C bus and address"}


def text(said: Any) -> str:
    """What Mycodo says on a page, as Markdown that shows the same: nothing in it is markup."""
    escaped = str(said).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_{}\[\]#|~^=+])", r"\\\1", escaped).replace("\n", " ")


def table(head: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    return "\n".join([*lines, *("| " + " | ".join(row) + " |" for row in rows)])


def number(value: Any) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


def choices(option: Mapping[str, Any]) -> dict[Any, str]:
    return {
        (one["value"] if isinstance(one, Mapping) else one): str(one["label"] if isinstance(one, Mapping) else one)
        for one in option.get("choices", ())
    }


def label(option: Mapping[str, Any]) -> str:
    return str(option.get("label") or LABELS.get(option["type"], option["id"]))


def takes(option: Mapping[str, Any]) -> str:
    """What can be given for an option, and what it is when nothing is. In Markdown."""
    default = option.get("default")
    if option["type"] in ("select", "multi_select"):
        # One on each line
        return "<br>".join(
            f"• {text(shown)}" + (" *(at first)*" if value == default else "")
            for value, shown in choices(option).items()
        )
    said = []
    if option["type"] == "group_list":
        said.append("A list")
    elif option["type"] == "method" and option.get("kinds"):
        said.append("A " + " or a ".join(option["kinds"]))
    elif option.get("value_of"):
        said.append("One of the program's values")
    elif option["type"] == "measurement_value" and option.get("per"):
        said.append("A number")
    elif option["type"] == "measurement_value" and option.get("difference"):
        said.append("A difference, in the measurement's unit")
    else:
        said.append({"min": "Minutes", "h": "Hours"}.get(option.get("typed_in", ""), TAKES[option["type"]]))
    # A time is declared in seconds, whatever it's typed in
    parts = TYPED_IN.get(option.get("typed_in", ""), 1)
    unit = str(option.get("unit") or "")
    if unit:
        said[0] += f" ({unit.replace('{unit}', 'unit')})"
    least, most = option.get("min"), option.get("max")
    if parts != 1:
        least, most, default = (None if one is None else one / parts for one in (least, most, default))
    if least is not None and most is not None:
        said.append(f"from {number(least)} to {number(most)}")
    elif least is not None:
        said.append(f"at least {number(least)}")
    elif most is not None:
        said.append(f"at most {number(most)}")
    if option["type"] == "boolean":
        said.append(f"at first {'yes' if default else 'no'}")
    elif isinstance(default, Mapping):
        said += [f"at first {name} {value}" for name, value in default.items()]
    elif default not in (None, "", []):
        said.append(f"at first {number(default)}")
    return text(". ".join(one[:1].upper() + one[1:] for one in said))


def shown_when(show_if: Mapping[str, Any] | None, options: Sequence[Mapping[str, Any]]) -> str:
    """When a field is there, in the words of the page."""
    if not show_if:
        return ""
    other = next(one for one in options if one["id"] == show_if["option"])
    if "types" in show_if:
        kinds = " or ".join(CHANNEL_TYPES[one].lower() for one in show_if["types"])
        return f'Shown when the channel under "{label(other)}" is one for: {kinds}.'
    if "given" in show_if:
        return f'Shown when something is chosen under "{label(other)}".'
    values = [show_if["equals"]] if "equals" in show_if else show_if["in"]
    if other["type"] == "boolean":
        return f'Shown when "{label(other)}" is {"on" if values[0] else "off"}.'
    shown = " or ".join(f'"{choices(other).get(one, one)}"' for one in values)
    return f'Shown when "{label(other)}" is {shown}.'


def option_rows(option: Mapping[str, Any], options: Sequence[Mapping[str, Any]], inside: str = "") -> list[list[str]]:
    """A row for an option, and for a list one for each field of its items.

    :param options: the ones it's declared among, for the one that says when it's shown
    """
    about = [text(option["help"])] if option.get("help") else []
    when = shown_when(option.get("show_if"), options)
    if when:
        about.append(f"*{text(when)}*")
    if option.get("advanced"):
        about.append("*Under Advanced.*")
    needed = " (needed)" if option.get("required") else ""
    rows = [[f"{inside}**{text(label(option))}**{needed}", takes(option), " ".join(about)]]
    if option["type"] == "group_list":
        for field in option["options"]:
            rows += option_rows(field, option["options"], f"{text(label(option))} › ")
    return rows


def id_rows(options: Sequence[Mapping[str, Any]], inside: str = "") -> list[list[str]]:
    """The ID of each option, with those of the values it can be."""
    rows = []
    for option in options:
        listed = option["type"] in ("select", "multi_select")
        values = ", ".join(f"`{one}`" for one in choices(option)) if listed else ""
        rows.append([f"{inside}{text(label(option))}", f"`{option['id']}`", values])
        rows += id_rows(option.get("options", ()), f"{inside}{text(label(option))} › ")
    return rows


def options_table(options: Sequence[Mapping[str, Any]], head: str = "Setting") -> str:
    """The options in the order and under the headings they have on the page."""
    parts: list[str] = []
    section, rows = "", []
    for option in options:
        if option.get("section", section) != section and option.get("section"):
            if rows:
                parts.append(table([head, "Takes", "What it's for"], rows))
            section, rows = option["section"], []
            parts.append(f"### {text(section)}")
        rows += option_rows(option, options)
    if rows:
        parts.append(table([head, "Takes", "What it's for"], rows))
    return "\n\n".join(parts)


def measures(module: LoadedModule, units: Units) -> str:
    rows = []
    for one in module.declaration.get("measurements", ()):
        kind, unit = units.kind(one["kind"]), units.unit(one["unit"])
        about = [text(one["help"])] if one.get("help") else []
        if one.get("enabled") is False:
            about.append("*Not recorded until you turn it on.*")
        if one.get("on_change"):
            about.append("*Stored when it changes.*")
        name = one.get("name") or kind.name
        rows.append([text(name), text(kind.name), text(unit.symbol or unit.name), " ".join(about)])
    if rows:
        return table(["Measurement", "Kind", "Given in", "What it is"], rows)
    if module.declaration.get("measurements_from"):
        return "You choose what it measures: each item of its list is a measurement."
    return ""


def period(seconds: float) -> str:
    whole, one = (int(seconds // 60), "minute") if seconds >= 60 and seconds % 60 == 0 else (seconds, "second")
    return f"{number(whole)} {one}{'' if whole == 1 else 's'}"


def device_page(module: LoadedModule, units: Units) -> str:
    said = module.declaration
    title, page = KINDS[module.kind]
    # On a phone the menu is closed: the way back to the others
    parts = [f"# {text(module.name)}", f"[← All {title}](../../{page}#all-{title.lower()})"]
    if said.get("description"):
        parts.append(text(said["description"]))
    parts += [text(paragraph) for paragraph in said.get("guide", ())]
    facts = []
    if said.get("manufacturer") not in (None, "", "Mycodo"):
        facts.append(["Made by", text(said["manufacturer"])])
    if said.get("applies_to"):
        facts.append(["For", " and ".join(text(KINDS[one][0]) for one in said["applies_to"])])
    for name, links in said.get("links", {}).items():
        for link in [links] if isinstance(links, str) else links:
            facts.append([text(name.replace("_", " ").capitalize()), f"<{link}>"])
    if facts:
        parts.append("\n".join(f"- {name}: {said_of_it}" for name, said_of_it in facts))
    if said.get("period"):
        about = f" {text(said['period_help'])}" if said.get("period_help") else ""
        parts += ["## How often it runs", f"Every {period(said['period'])}, unless you change its period.{about}"]
    recorded = measures(module, units)
    if recorded:
        parts += ["## What it records", recorded]
    if said.get("channels"):
        rows = [
            [str(one["channel"]), text(one.get("name", "")), CHANNEL_TYPES[one["type"]]] for one in said["channels"]
        ]
        parts += [
            "## Its channels",
            table(["Channel", "Name", "Takes"], rows),
            "Each channel also has the settings every Output has, such as its default state and its shortest times: "
            "see [Who decides about an output](../../outputs/control.md).",
        ]
    # Those that every Input has are on the page before
    own = [option for option in module.options if option not in pre_output.OPTIONS]
    if own:
        parts += ["## Settings", options_table(own)]
    if said.get("channel_options"):
        parts += ["## Settings of each channel", options_table(said["channel_options"])]
    lists = said.get("actions")
    if isinstance(lists, list):
        rows = [[f"**{text(one['label'])}**", text(one.get("help", ""))] for one in lists]
        parts += ["## Its Actions", table(["List", "When they run"], rows)]
    elif lists:
        parts += ["## Its Actions", "It runs the [Actions](../../functions/actions.md) you add to it, in their order."]
    offered = commands(module)
    if offered:
        parts.append("## Commands")
        parts.append("They're on its page while it's active.")
        for command in offered:
            about = [text(command["help"])] if command.get("help") else []
            when = shown_when(command.get("show_if"), module.options)
            if when:
                about.append(f"*{text(when)}*")
            parts.append(f"### {text(command['label'])}")
            parts += [" ".join(about)] if about else []
            if command.get("fields"):
                parts.append(options_table(command["fields"]))
    parts += [
        "## In the API and in files",
        f"Where it's named by its ID, such as in the API, a module or a "
        f"[Blueprint](../../blueprints/writing.md), that's `{module.id}`.",
    ]
    rows = [*id_rows(module.options), *id_rows(said.get("channel_options", ()), "Each channel › ")]
    if rows:
        parts += ["Its settings by their IDs:", table(["Setting", "ID", "Values"], rows)]
    return "\n\n".join(parts) + "\n"


def _measured(measurement: Mapping[str, Any], units: Units) -> str:
    """What it measures, to look for it by. Something that's so or not is only said by its own name."""
    name = units.kind(measurement["kind"]).name
    return str(measurement.get("name") or name) if measurement["kind"] == "boolean" else name


def device_list(kind: str, modules: Sequence[LoadedModule], units: Units) -> str:
    """Every device of a kind, for the written page about it. Inputs also by what they measure."""
    title, page = KINDS[kind]
    up = "../" * page.count("/") + f"reference/{title.lower()}"
    rows = [
        [f"[{text(module.name)}]({up}/{module.id}.md)", text(module.declaration.get("description", ""))]
        for module in modules
    ]
    parts = [f"## All {title}", table([title[:-1], "What it does"], rows)]
    if kind == "input":
        measured: dict[str, list[str]] = {}
        for module, row in zip(modules, rows, strict=True):
            for name in {_measured(one, units) for one in module.declaration.get("measurements", ())}:
                measured.setdefault(name, []).append(row[0])
            if module.declaration.get("measurements_from"):
                measured.setdefault("", []).append(row[0])
        anything = measured.pop("", [])
        by_kind = [[text(name), ", ".join(measured[name])] for name in sorted(measured, key=str.casefold)]
        parts += [
            "## By what they measure",
            table(["Measurement", "Inputs"], [*by_kind, ["Anything a message has a value for", ", ".join(anything)]]),
            "## Settings that most Inputs have",
            "An Input that measures by itself, every so often, has these beside its own, and one that listens hasn't. "
            "They switch an output before it measures, such as a pump that brings the sample.",
            options_table(
                [{key: value for key, value in one.items() if key != "section"} for one in pre_output.OPTIONS]
            ),
        ]
    return "\n\n".join(parts) + "\n"


def blueprint_list(blueprints: Sequence[Blueprint]) -> str:
    rows = [[f"[{text(one.name)}]({BLUEPRINT_PAGES[one.id]})", text(one.description)] for one in blueprints]
    return table(["Blueprint", "What it sets up"], rows) + "\n"


def questions_table(questions: Sequence[Mapping[str, Any]]) -> str:
    """As the settings of a device. A sensor is one there is, or one that's added with the Blueprint."""
    said = options_table(questions, "Question")
    return said.replace(f"| {TAKES['measurement']} |", "| A measurement you have, or a new Input |").replace(
        f"| {TAKES['channel']} |", "| A channel you have, or a new Output |"
    )


def when_added(part: str, optional: bool, only_if: Any = None) -> str:
    """When a Blueprint adds something.

    :param part: the part it's of, which the user chooses: "" for what's there for all
    """
    if only_if:
        return "Depends on your answers"
    return "Unless you leave it out" if part or optional else "Always"


def blueprint_parts(blueprint: Blueprint, registry: Registry) -> str:
    """What a Blueprint asks and adds, for the written page about it, which says what it's for and what it needs."""
    every = [part.id for part in blueprint.parts]
    parts = ["## What it asks"]
    if blueprint.questions:
        parts.append(questions_table(blueprint.questions))
    for part in blueprint.parts:
        if part.questions:
            if blueprint.has_parts:
                parts.append(f'For the part "{text(part.name)}":')
            parts.append(questions_table(part.questions))
    parts.append("## What it adds")
    parts.append("You see all of it before anything is added, as it is with your answers.")
    rows = []
    for part_id, one in blueprint.items_of(every):
        module = registry.get(one.kind, one.module)
        title, folder = module.name, KINDS[one.kind][0]
        link = f"[{text(title)}](../reference/{folder.lower()}/{one.module}.md)"
        when = when_added(part_id, one.optional, one.only_if)
        rows.append([text(one.title or title), f"{folder[:-1]}: {link}", text(one.about), when])
    for part_id, method in blueprint.methods_of(every):
        kind = f"[{method.type.capitalize()}](../methods/{method.type}s.md)"
        rows.append(
            [text(method.title), kind, text(method.about), when_added(part_id, method.optional, method.only_if)]
        )
    for part in blueprint.parts:
        if part.widgets:
            about = f"A dashboard with {len(part.widgets)} widgets" if not part.description else text(part.description)
            when = when_added(part.id, False)
            rows.append([text(part.dashboard or part.name), "[Dashboard](../dashboards/index.md)", about, when])
    parts.append(table(["Name", "What it is", "What it's for", "Added"], rows))
    return "\n\n".join(parts) + "\n"


def units_page(units: Units) -> str:
    by_dimension: dict[str, list[str]] = {}
    rows = []
    for kind in sorted(units.kinds.values(), key=lambda one: one.name.casefold()):
        found = units.dimensions.get(kind.dimension) if kind.dimension else None
        names = found.units if found else kind.units
        shown = [units.unit(one) for one in names]
        stored = units.unit(found.storage_unit) if found else None
        rows.append(
            [
                text(kind.name),
                text(", ".join(one.symbol or one.name for one in shown)),
                text(stored.symbol or stored.name) if stored else "As it's given",
                f"`{kind.key}`",
            ]
        )
        by_dimension.setdefault(kind.dimension or "", []).append(kind.name)
    unit_rows = [
        [text(one.name), text(one.symbol), f"`{one.key}`"]
        for one in sorted(units.units.values(), key=lambda one: one.name.casefold())
    ]
    return "\n\n".join(
        [
            "# Kinds of measurement and units",
            "Every measurement is of a kind, and is stored in one unit whatever it's shown in, so changing the unit "
            "you see changes nothing that's stored. The keys are for modules and the API.",
            "## Kinds of measurement",
            table(["Kind", "Shown in", "Stored in", "Key"], rows),
            "## Units",
            table(["Unit", "Symbol", "Key"], unit_rows),
            "",
        ]
    )


def boards_page() -> str:
    parts = [
        "# Boards and their pins",
        "Mycodo names a pin as the board's maker does, GPIO17, and not by its place on the header. A board that isn't "
        "here works too: its pins are then offered as the system names them.",
    ]
    known = boards()
    parts.append(
        table(
            ["Board", "ID, for the settings file", "Tried"],
            [[text(one.name), f"`{key}`", "Yes" if one.tested else "Not yet"] for key, one in known.items()],
        )
    )
    # The pins are the same for boards with the same header: one table for each
    headers: dict[tuple[tuple[Any, ...], ...], list[str]] = {}
    for board in known.values():
        pins = tuple((pin.name, pin.header, pin.also, pin.reserved) for pin in board.pins)
        headers.setdefault(pins, []).append(board.name)
    for pins, names in headers.items():
        parts.append(f"## {text(', '.join(names))}")
        rows = [
            [name, str(header or ""), text(also) + (" *Not offered: the system needs it.*" if reserved else "")]
            for name, header, also, reserved in pins
        ]
        parts.append(table(["Pin", "On the header", "Also for"], rows))
    for board in known.values():
        with_pwm = [f"{pin.name} (channel {pin.pwm_channel})" for pin in board.pins if pin.pwm_channel is not None]
        if with_pwm:
            parts.append(f"On the {text(board.name)}, the hardware PWM can come out of {', '.join(with_pwm)}.")
        else:
            parts.append(f"Which pins of the {text(board.name)} have hardware PWM isn't described yet.")
    return "\n\n".join(parts) + "\n"


def _subcommands(parser: argparse.ArgumentParser) -> dict[str, tuple[argparse.ArgumentParser, str]]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {one.dest: one.help or "" for one in action._choices_actions}
            return {name: (sub, helps.get(name, "")) for name, sub in action.choices.items()}
    return {}


def _arguments(parser: argparse.ArgumentParser) -> list[list[str]]:
    rows = []
    for action in parser._actions:
        if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction, argparse._VersionAction)):
            continue
        value = action.metavar or ("|".join(action.choices) if action.choices else "")
        if action.option_strings:
            takes_one = action.nargs != 0 and value
            name = ", ".join(f"`{one} {value}`" if takes_one else f"`{one}`" for one in action.option_strings)
        else:
            name = f"`{value or action.dest}`"
        rows.append([name.replace("|", "\\|"), text((action.help or "")[:1].upper() + (action.help or "")[1:])])
    return rows


def admin_page() -> str:
    parser = build_parser()
    parts = [
        "# The mycodo-admin command",
        "Installing Mycodo and looking after it, from a terminal. What changes something needs "
        "`sudo`, and so does `status`.",
    ]

    def add(found: argparse.ArgumentParser, name: str, about: str) -> None:
        inside = _subcommands(found)
        if inside:
            for one, (sub, said) in inside.items():
                add(sub, f"{name} {one}", said)
            return
        parts.append(f"## {name}")
        said = found.description or about
        parts.append(text(said[:1].upper() + said[1:] + ("" if said.endswith(".") else ".")))
        rows = _arguments(found)
        if rows:
            parts.append(table(["Option", "What it's for"], rows))

    for name, (sub, about) in _subcommands(parser).items():
        add(sub, f"mycodo-admin {name}", about)
    return "\n\n".join(parts) + "\n"


def settings_page() -> str:
    default = Config()
    parts = [
        "# The settings file",
        f"`{DEFAULT_FILE.as_posix()}` says where Mycodo keeps things. The installer writes it, and there's seldom a "
        "reason to change it: what you set up in Mycodo is in its database and not here. It holds the token that opens "
        "InfluxDB, so only root and Mycodo can read it.",
        "What's left out is as shown under \"When it's left out\". After a change: `sudo mycodo-admin service "
        "restart`. The ports are nginx's too, so change those with `mycodo-admin install`.",
    ]
    for section, settings in SETTINGS.items():
        rows = []
        for key, setting in settings.items():
            value = getattr(default, setting.field)
            if isinstance(value, Path):
                value = value.as_posix()
            shown = "" if value in (None, "") else str(value).lower() if isinstance(value, bool) else str(value)
            rows.append([f"`{key}`", setting.about, f"`{shown}`" if shown else ""])
        parts += [f"## [{section}]", table(["Setting", "What it is", "When it's left out"], rows)]
    return "\n\n".join(parts) + "\n"


def api_page() -> str:
    # Only its description is wanted, which takes nothing of a running Mycodo
    nothing: Any = None
    schema = create_api(nothing, nothing, nothing, nothing, nothing, nothing, nothing, "9", nothing, nothing).openapi()
    parts = [
        "# The API",
        "Everything the pages do, for scripts and other programs. It takes and gives JSON, at `/api/v1` of Mycodo's "
        "own address.",
        "Every request carries a key, and may do what the user who made it may do. Make one on **Your account**: it's "
        "shown once.",
        '```bash\ncurl --insecure -H "Authorization: Bearer mycodo_..." https://raspberrypi.local/api/v1/devices\n```',
        "`--insecure` is for the certificate Mycodo makes for itself, which `curl` doesn't know. What goes wrong is "
        "answered with a sentence under `error`. The same description, for programs, is at `/api/v1/openapi.json`, "
        "and your Mycodo shows it on the page **The API** of your account.",
    ]
    groups: dict[str, list[dict[str, Any]]] = {}
    for one in describe(schema):
        groups.setdefault(one["group"], []).append(one)

    def fields(found: Iterable[Mapping[str, Any]]) -> str:
        rows = [
            [f"`{one['name']}`{' (needed)' if one['needed'] else ''}", text(one["type"]), text(one["about"] or "")]
            for one in found
        ]
        return table(["Name", "Type", "What it is"], rows)

    for group, listed in groups.items():
        parts.append(f"## {text(group)}")
        for one in listed:
            parts.append(f"### {one['method']} {text(one['path'])}")
            parts.append(text(one["summary"]) + ("." if not one["summary"].endswith(".") else ""))
            if one["about"]:
                parts.append(text(one["about"]))
            if one["parameters"]:
                parts += ["In the address:", fields(one["parameters"])]
            if one["takes"]:
                parts.append(f"Takes: {text(one['takes']['type'])}")
                parts += [fields(one["takes"]["fields"])] if one["takes"]["fields"] else []
            if one["gives"]:
                parts.append(f"Gives: {text(one['gives']['type'])}")
                parts += [fields(one["gives"]["fields"])] if one["gives"]["fields"] else []
    return "\n\n".join(parts) + "\n"


def write(out: Path = OUT) -> list[Path]:
    """Write every page anew, and give their paths."""
    units = Units()
    registry = Registry.with_builtin(units)
    if registry.problems:
        raise SystemExit(f"Modules that can't be used: {', '.join(registry.problems)}")
    pages = {
        "units.md": units_page(units),
        "boards.md": boards_page(),
        "mycodo-admin.md": admin_page(),
        "settings-file.md": settings_page(),
        "api.md": api_page(),
    }
    for kind, (title, _) in KINDS.items():
        modules = sorted(registry.all(kind), key=lambda one: one.name.casefold())
        pages[f"{LISTS}/{title.lower()}.md"] = device_list(kind, modules, units)
        for module in modules:
            pages[f"{title.lower()}/{module.id}.md"] = device_page(module, units)
    blueprints = Blueprints.with_builtin().all()
    pages[f"{LISTS}/blueprints.md"] = blueprint_list(blueprints)
    for blueprint in blueprints:
        pages[f"{LISTS}/blueprint_{blueprint.id}.md"] = blueprint_parts(blueprint, registry)
    if out.exists():
        shutil.rmtree(out)
    written = []
    for name, page in pages.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(page, encoding="utf-8", newline="\n")
        written.append(path)
    return written


if __name__ == "__main__":
    print(f"{len(write())} pages in {OUT}")
    sys.exit(0)
