"""The module API: everything a module file imports from Mycodo.

A module is one file with a declaration (``MODULE``, a dict) and a class::

    from mycodo.module import Input, InputModule

    MODULE: InputModule = {
        "kind": "input",
        "id": "example",
        "name": "Example",
        "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
    }

    class Example(Input):
        def measure(self):
            return {0: 21.5}
"""

from mycodo.methods import Answer as MethodAnswer
from mycodo.methods import Is, Passed
from mycodo.module import tracking, uptime
from mycodo.module.base import (
    API_VERSION,
    About,
    Action,
    Answer,
    Change,
    Context,
    Function,
    Input,
    Module,
    ModuleError,
    Output,
    Outputs,
    Reading,
    SetupError,
)
from mycodo.module.declaration import (
    ActionModule,
    Channel,
    Command,
    Dependency,
    FunctionModule,
    InputModule,
    Measurement,
    Option,
    OutputModule,
)
from mycodo.module.hardware import (
    I2C,
    Bus,
    I2CError,
    InputPin,
    NoAnswer,
    NoSuchPin,
    OutputPin,
    PinError,
    PinInUse,
    Pwm,
    PwmNotSetUp,
    Uart,
    UartError,
)
from mycodo.module.program import Run
from mycodo.sun import SunDay

__all__ = [
    "API_VERSION",
    "About",
    "Action",
    "ActionModule",
    "Answer",
    "Bus",
    "Change",
    "Channel",
    "Command",
    "Context",
    "Dependency",
    "Function",
    "FunctionModule",
    "I2C",
    "I2CError",
    "Input",
    "InputModule",
    "InputPin",
    "Is",
    "Measurement",
    "MethodAnswer",
    "Module",
    "ModuleError",
    "NoAnswer",
    "NoSuchPin",
    "Option",
    "Output",
    "OutputModule",
    "OutputPin",
    "Outputs",
    "Passed",
    "PinError",
    "PinInUse",
    "Pwm",
    "PwmNotSetUp",
    "Reading",
    "Run",
    "SetupError",
    "SunDay",
    "Uart",
    "UartError",
    "tracking",
    "uptime",
]
