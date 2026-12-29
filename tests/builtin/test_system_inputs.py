"""The Inputs that measure the computer Mycodo runs on, against files as Linux writes them."""

import shutil
from types import SimpleNamespace

import pytest

from mycodo.builtin.inputs import system_disk, system_memory, system_temperature, system_uptime
from mycodo.module import ModuleError, SetupError
from mycodo.module.testing import FakeContext, create


def zones(folder, *sensors):
    for place, (name, value) in enumerate(sensors):
        zone = folder / f"thermal_zone{place}"
        zone.mkdir()
        (zone / "type").write_text(f"{name}\n")
        (zone / "temp").write_text(f"{value}\n")
    return folder


@pytest.fixture
def thermal(tmp_path, monkeypatch):
    monkeypatch.setattr(system_temperature, "ZONES", tmp_path)
    return tmp_path


def temperature(**options):
    module = create(system_temperature.SystemTemperature, options, FakeContext())
    module.setup()
    return module.measure()


def test_the_processors_temperature_on_a_raspberry_pi_and_a_pc(thermal):
    zones(thermal, ("cpu-thermal", 48312))
    assert temperature() == {0: 48.312}
    shutil.rmtree(thermal / "thermal_zone0")
    # The board's sensor comes first on a PC, and isn't the processor's
    zones(thermal, ("acpitz", 27800), ("iwlwifi_1", 40000), ("x86_pkg_temp", 51000))
    assert temperature() == {0: 51.0}
    assert temperature(zone="iwlwifi_1") == {0: 40.0}
    with pytest.raises(SetupError, match="No sensor called 'gpu'. There are: acpitz, iwlwifi_1, x86_pkg_temp"):
        temperature(zone="gpu")


def test_a_computer_without_a_sensor_or_with_one_that_isnt_known(thermal):
    with pytest.raises(SetupError, match="no temperature sensor"):
        temperature()
    zones(thermal, ("iwlwifi_1", 40000))
    with pytest.raises(SetupError, match="Name one under Sensor: iwlwifi_1"):
        temperature()


def test_a_sensor_that_gives_nothing_is_a_failed_read(thermal):
    zones(thermal, ("cpu-thermal", 48312))
    module = create(system_temperature.SystemTemperature, {}, FakeContext())
    module.setup()
    (thermal / "thermal_zone0" / "temp").write_text("")
    with pytest.raises(ModuleError, match="gave no temperature"):
        module.measure()


def test_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(system_memory, "PROC", tmp_path)
    (tmp_path / "self").mkdir()
    (tmp_path / "meminfo").write_text(
        "MemTotal:        8000000 kB\nMemFree:          500000 kB\nMemAvailable:    6000000 kB\n"
        "HugePages_Total:       0\n"
    )
    (tmp_path / "self" / "status").write_text("Name:\tpython\nUid:\t1 1 1 1\nVmRSS:\t  100000 kB\n")
    module = create(system_memory.SystemMemory, {}, FakeContext())
    assert module.measure() == {0: 6144.0, 1: 2048.0, 2: 102.4}
    (tmp_path / "meminfo").write_text("MemTotal:        8000000 kB\n")
    with pytest.raises(ModuleError, match="no MemAvailable"):
        module.measure()
    (tmp_path / "meminfo").unlink()
    with pytest.raises(ModuleError, match="can't be read"):
        module.measure()


def test_disk_space(monkeypatch, tmp_path):
    asked = []

    def usage(folder):
        asked.append(folder)
        return SimpleNamespace(total=64e9, used=20.5e9, free=40e9)

    monkeypatch.setattr(system_disk.shutil, "disk_usage", usage)
    assert create(system_disk.SystemDisk, {}, FakeContext()).measure() == {0: 40.0, 1: 20.5}
    create(system_disk.SystemDisk, {"path": " /mnt/usb "}, FakeContext()).measure()
    assert asked == ["/", "/mnt/usb"]


def test_a_folder_that_isnt_there():
    with pytest.raises(ModuleError, match="There's no folder /not/there"):
        create(system_disk.SystemDisk, {"path": "/not/there"}, FakeContext()).measure()
    with pytest.raises(ModuleError, match="from the beginning"):
        system_disk.SystemDisk.validate(SimpleNamespace(path="mnt/usb"))


def test_uptime(tmp_path, monkeypatch):
    monkeypatch.setattr(system_uptime, "UPTIME", tmp_path / "uptime")
    module = create(system_uptime.SystemUptime, {}, FakeContext())
    (tmp_path / "uptime").write_text("216000.52 800000.11\n")
    assert module.measure()[0] == pytest.approx(2.5, abs=0.001)
    (tmp_path / "uptime").write_text("")
    with pytest.raises(ModuleError, match="how long"):
        module.measure()
