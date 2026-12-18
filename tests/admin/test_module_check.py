"""mycodo-admin module check."""

from mycodo.admin.cli import main

from ..conftest import SENSOR


def test_a_module_that_can_be_used(write_module, capsys):
    path = write_module(SENSOR)
    assert main(["module", "check", str(path)]) == 0
    assert capsys.readouterr().out.strip() == f"{path}: OK (input test_sensor: Test sensor)"


def test_modules_that_cant_be_used_are_listed_with_what_to_change(write_module, capsys):
    good = write_module(SENSOR, "good.py")
    old = write_module("OUTPUT_INFORMATION = {}\n", "old.py")
    broken = write_module(SENSOR.replace('"unit": "fahrenheit"', '"unit": "F"').replace('"id": "city"', '"id": "City"'))
    assert main(["module", "check", str(good), str(old), str(broken)]) == 1
    out = capsys.readouterr().out
    assert f"{good}: OK" in out
    assert f"{old}: can't be used\n  file: This is a Mycodo 8 module (OUTPUT_INFORMATION)" in out
    assert f"{broken}: can't be used" in out
    assert "  measurements[0]: Unknown unit 'F'" in out
    assert "  options.City: An option's id is lowercase" in out
