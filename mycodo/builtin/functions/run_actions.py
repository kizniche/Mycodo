"""Runs its Actions when it's asked to."""

from mycodo.module import Function, FunctionModule

MODULE: FunctionModule = {
    "kind": "function",
    "id": "run_actions",
    "name": "Run Actions",
    "manufacturer": "Mycodo",
    "description": "Runs its Actions when it's asked to: with its button, from the API, or from another "
    "device's Action that runs its command.",
    "guide": [
        "For a list of things to do that you want to start by hand or from elsewhere: a feeding, a cleaning, all "
        "lights off. Add the Actions below, activate each of them and this Function, and press Run.",
    ],
    "period": None,
    "actions": True,
    "commands": [{"id": "run_now", "label": "Run", "help": "Runs its Actions now, in their order."}],
}


class RunActions(Function):
    def run(self) -> None:
        # Nothing by itself
        pass

    def run_now(self) -> str:
        if self.run_actions():
            return "Its Actions were started"
        return "Its Actions still run: they weren't started again"
