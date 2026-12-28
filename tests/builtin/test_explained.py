"""What comes with Mycodo says what it is: someone who doesn't know it reads that on its page."""

import pytest

from mycodo.registry import Registry

MODULES = [module for kind in ("input", "output", "function", "action") for module in Registry.with_builtin().all(kind)]


@pytest.mark.parametrize("module", MODULES, ids=lambda module: module.id)
def test_it_says_what_it_does_and_what_its_commands_and_values_are(module):
    declared = module.declaration
    assert declared.get("description")
    assert [one["id"] for one in declared.get("commands", []) if not one.get("help")] == []
    if module.kind == "function":
        # Its use doesn't show from what it measures or switches
        assert declared.get("guide")
        # Nor does what a number without a unit is
        unsaid = [one for one in declared.get("measurements", []) if one["unit"] == "none" and not one.get("help")]
        assert unsaid == []
