"""
Write the manual's reference pages from Mycodo itself: every device with its options, the units, the
boards, the mycodo-admin command, the settings file and the API.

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
from mycodo.registry.commands import commands
from mycodo.registry.loader import LoadedModule
from mycodo.registry.options import TYPED_IN
from mycodo.units import Units
from mycodo.web.api import create_api, describe

OUT = Path(__file__).resolve().parent.parent / "docs" / "reference"

KINDS = {
    "input": ("Inputs", "An Input reads something and records it: a sensor, a pin, a value from another program."),
    "output": ("Outputs", "An Output switches something: a relay, a fan, a pump, a smart plug."),
    "function": ("Functions", "A Function makes things happen by itself."),
    "action": ("Actions", "An Action is one thing a Function does when its time comes, or an Input at each reading."),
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


def options_table(options: Sequence[Mapping[str, Any]]) -> str:
    """The options in the order and under the headings they have on the page."""
    parts: list[str] = []
    section, rows = "", []
    for option in options:
        if option.get("section", section) != section and option.get("section"):
            if rows:
                parts.append(table(["Setting", "Takes", "What it's for"], rows))
            section, rows = option["section"], []
            parts.append(f"### {text(section)}")
        rows += option_rows(option, options)
    if rows:
        parts.append(table(["Setting", "Takes", "What it's for"], rows))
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
    parts = [f"# {text(module.name)}"]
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
            "see [Who decides about an output](../../understand/outputs.md).",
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
        parts += ["## Its Actions", "It runs the [Actions](../actions/index.md) you add to it, in their order."]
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
        f"[Blueprint](../../understand/blueprint-file.md), that's `{module.id}`.",
    ]
    rows = [*id_rows(module.options), *id_rows(said.get("channel_options", ()), "Each channel › ")]
    if rows:
        parts += ["Its settings by their IDs:", table(["Setting", "ID", "Values"], rows)]
    return "\n\n".join(parts) + "\n"


def device_index(kind: str, modules: Sequence[LoadedModule], units: Units) -> str:
    title, about = KINDS[kind]
    rows = []
    for module in modules:
        row = [f"[{text(module.name)}]({module.id}.md)", text(module.declaration.get("description", ""))]
        if kind == "input":
            found = {units.kind(one["kind"]).name for one in module.declaration.get("measurements", ())}
            row.append(text(", ".join(sorted(found)) or "What you choose"))
        rows.append(row)
    head = [title[:-1], "What it does", *(["Measures"] if kind == "input" else [])]
    parts = [f"# {title}", f"{about} These come with Mycodo.", table(head, rows)]
    if kind == "input":
        parts += [
            "## Settings that every Input has",
            "An Input that measures by itself, every so often, has these beside its own. One that listens hasn't.",
            options_table(pre_output.OPTIONS),
        ]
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
            "# Units and measurements",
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
        pages[f"{title.lower()}/index.md"] = device_index(kind, modules, units)
        for module in modules:
            pages[f"{title.lower()}/{module.id}.md"] = device_page(module, units)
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
