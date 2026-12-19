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

from mycodo.module.base import (
    API_VERSION,
    Action,
    Context,
    Function,
    Input,
    Module,
    ModuleError,
    Output,
    Outputs,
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

__all__ = [
    "API_VERSION",
    "Action",
    "ActionModule",
    "Channel",
    "Command",
    "Context",
    "Dependency",
    "Function",
    "FunctionModule",
    "Input",
    "InputModule",
    "Measurement",
    "Module",
    "ModuleError",
    "Option",
    "Output",
    "OutputModule",
    "Outputs",
    "SetupError",
]
