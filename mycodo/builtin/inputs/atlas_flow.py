"""Atlas Scientific EZO FLO: the board between a flow meter and the computer."""

from typing import ClassVar

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule, SetupError

# The time bases of a flow rate, and how many of each are in a minute
TIME_BASES = [
    {"value": "s", "label": "Liters per Second"},
    {"value": "m", "label": "Liters per Minute"},
    {"value": "h", "label": "Liters per Hour"},
]
PER_MINUTE = {"s": 60, "m": 1, "h": 1 / 60}
OF_ATLAS = ["3/8", "1/4", "1/2", "3/4"]
# The pairs a board keeps at most
PAIRS = 16

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_flow",
    "name": "Atlas Flow Meter",
    "manufacturer": "Atlas Scientific",
    "description": "The flow and the total volume of a liquid, from a flow meter on an EZO FLO board: one of Atlas "
    "Scientific's, or another that gives pulses.",
    "guide": [
        _atlas.GUIDE,
        "The board counts the total volume by itself, also while Mycodo isn't running. It begins again at 0 with Clear "
        "Total Volume, and when it was without power.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/flow_EZO_Datasheet.pdf",
        "manufacturer": "https://www.atlas-scientific.com/flow/",
    },
    "interfaces": _atlas.INTERFACES,
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "volume", "unit": "liter"},
        {"channel": 1, "kind": "rate_volume", "unit": "liter_per_minute"},
    ],
    "options": [
        *_atlas.connection("0x68"),
        {
            "id": "flow_meter_type",
            "type": "select",
            "label": "Flow Meter Type",
            "choices": [
                *({"value": size, "label": f'Atlas Scientific {size}" Flow Meter'} for size in OF_ATLAS),
                {"value": "non-atlas", "label": "Non-Atlas Scientific Flow Meter"},
            ],
            "default": "3/8",
            "required": True,
        },
        {
            "id": "flow_rate_unit",
            "type": "select",
            "label": "Atlas Meter Time Base",
            "choices": TIME_BASES,
            "default": "m",
            "required": True,
            "show_if": {"option": "flow_meter_type", "in": OF_ATLAS},
            "help": "What the board calculates the flow in. It's recorded in liters per minute with each of them.",
        },
        {
            "id": "custom_k_values",
            "type": "text",
            "label": "Custom K Value(s)",
            "required": True,
            "show_if": {"option": "flow_meter_type", "equals": "non-atlas"},
            "help": "What a pulse of the flow meter stands for, from its datasheet. With one K value: the volume in "
            "liters, a comma, and the number of pulses for it, such as 0.5,225. With several, up to 16: the flow, a "
            "comma, and the frequency in Hz at that flow, with a semicolon between, such as 0.1,13;0.25,41;0.5,90.",
        },
        {
            "id": "custom_k_value_time_base",
            "type": "select",
            "label": "K Value Time Base",
            "choices": TIME_BASES,
            "default": "m",
            "required": True,
            "show_if": {"option": "flow_meter_type", "equals": "non-atlas"},
            "help": "What the flows in the K values are in. It's recorded in liters per minute with each of them.",
        },
        {
            "id": "internal_resistor",
            "type": "select",
            "label": "Internal Resistor",
            "choices": [
                {"value": "atlas", "label": "Use Atlas Scientific Flow Meter"},
                {"value": "0", "label": "Disable Internal Resistor"},
                *(
                    {"value": f"{sign}{size}", "label": f"{size} kΩ Pull-{way}"}
                    for size in (1, 10, 100)
                    for sign, way in (("", "Up"), ("-", "Down"))
                ),
            ],
            "default": "atlas",
            "required": True,
            "help": "The resistor on the board for the flow meter's signal. The first choice leaves it as the board "
            "has it, which is right for Atlas Scientific's own.",
        },
    ],
    "commands": [
        {
            "id": "clear_total_volume",
            "label": "Clear Total Volume",
            "help": "The board counts from 0 again.",
            "confirm": "Set the total volume to 0?",
        },
        _atlas.set_address("0x68"),
    ],
}


class AtlasFlow(_atlas.AtlasInput):
    kind = "FLO"
    gives: ClassVar = {"TV": 0, "FR": 1}

    def setup(self) -> None:
        super().setup()
        if self.options.flow_meter_type == "non-atlas":
            pairs = _pairs(self.options.custom_k_values)
            self.base = self.options.custom_k_value_time_base
            self.board.ask("K,clear")
            for pair in pairs:
                self.board.ask(f"K,{pair}")
            self.board.ask(f"Vp,{self.base}")
        else:
            self.base = self.options.flow_rate_unit
            self.board.ask(f"Set,{self.options.flow_meter_type}")
        self.board.ask(f"Frp,{self.base}")
        # It can be set to gallons, for example, and keeps that
        self.board.ask("CF,1")
        if self.options.internal_resistor != "atlas":
            self.board.ask(f"P,{self.options.internal_resistor}")

    def measure(self) -> dict[int, float]:
        found = super().measure()
        if 1 in found:
            found[1] *= PER_MINUTE[self.base]
        return found

    def clear_total_volume(self) -> str:
        self.board.ask("Clear")
        return "The total volume is 0"


def _pairs(typed: str) -> list[str]:
    """The K values, each as the board takes it."""
    pairs = []
    for pair in filter(None, (part.strip() for part in typed.split(";"))):
        try:
            volume, pulses = (float(number) for number in pair.split(","))
        except ValueError:
            raise SetupError(f"{pair!r} isn't a K value: that's two numbers with a comma between them") from None
        if volume <= 0 or pulses <= 0:
            raise SetupError(f"{pair!r} isn't a K value: both numbers are above 0")
        pairs.append(f"{volume:.10g},{pulses:.10g}")
    if not 1 <= len(pairs) <= PAIRS:
        raise SetupError(f"The board takes 1 to {PAIRS} K values")
    return pairs
