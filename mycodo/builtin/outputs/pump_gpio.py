"""One pin of the board that runs a peristaltic pump, dosed by volume: a relay or a transistor, a pump that adds
acid, nutrient or water."""

import threading

from mycodo.module import Output, OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "pump_gpio",
    "name": "Peristaltic pump: GPIO pin",
    "manufacturer": "Mycodo",
    "description": "A peristaltic pump on a relay or a transistor on one pin of the board, given volumes to pump: it "
    "runs for as long as the calibrated rate takes to give what's asked, and records how much it gave.",
    "guide": [
        "Calibrate it first: turn the pump on for a minute and measure what it gave, then enter that as Fastest rate. "
        "Every dose is timed from it.",
        "A dose is given once, such as 5 ml, by an Action or by a PID, a Bang-Bang Control or a Follow that drives "
        "this output: those ask for a part of Most per run, which is set on the Function's page.",
        "The pin is switched through the kernel's GPIO (libgpiod), so it works on any board Mycodo knows, including "
        "the Raspberry Pi 5.",
        "The pump is off when Mycodo starts and when it stops, and a dose still under way is ended then; it isn't "
        "given again.",
    ],
    "interfaces": ["gpio"],
    "channels": [{"channel": 0, "type": "amount"}],
    "measurements": [{"channel": 0, "kind": "volume", "unit": "milliliter", "name": "Dispensed"}],
    "options": [
        {"id": "pin", "type": "gpio_pin", "label": "Pin", "required": True},
        {
            "id": "on_level",
            "type": "select",
            "label": "On is",
            "choices": ["high", "low"],
            "default": "high",
            "help": "The level of the pin that switches the pump on. Many relay boards switch on at low.",
        },
        {
            "id": "rate",
            "type": "number",
            "label": "Fastest rate",
            "unit": "ml/min",
            "default": 150.0,
            "min": 0.1,
            "required": True,
            "help": "How much it pumps in a minute: run it for a minute and measure what came out. A dose is timed "
            "from this.",
        },
    ],
}


class PumpGpio(Output):
    """A pump that gives an amount in its own time: set() returns at once, and a thread ends the dose."""

    def setup(self) -> None:
        self.pin = self.bus.output_pin(active_low=self.options.on_level == "low")
        self._stop = threading.Event()
        self._dosing: threading.Thread | None = None

    def teardown(self) -> None:
        self._stop.set()
        if self._dosing is not None:
            self._dosing.join(timeout=1.0)
        self.pin.set(False)

    def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        if state == "off" or (amount is not None and amount <= 0):
            self._stop.set()
            self.pin.set(False)
            return
        if amount is not None:
            self._dose(amount)
            return
        self._stop.set()
        self.pin.set(state == "on")

    def _dose(self, amount: float) -> None:
        # A dose takes as long as the rate needs, which can be longer than the daemon waits for a switch: it runs
        # on a thread of its own. The event stops a dose that another replaces or that is switched off meanwhile.
        self._stop.set()
        stop = self._stop = threading.Event()
        self.pin.set(True)
        self._dosing = threading.Thread(target=self._give, args=(amount, stop), name="mycodo-pump", daemon=True)
        self._dosing.start()

    def _give(self, amount: float, stop: threading.Event) -> None:
        seconds = amount / float(self.options.rate) * 60
        if stop.wait(seconds) or stop.is_set():
            # Switched off or replaced: the pin was switched then, and nothing was given
            return
        self.pin.set(False)
        self.store({0: amount})
