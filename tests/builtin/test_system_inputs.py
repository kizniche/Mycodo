"""The Inputs that measure the computer Mycodo runs on, against files as Linux writes them."""

import asyncio
import shutil
from types import SimpleNamespace

import pytest

from mycodo.builtin.inputs import (
    raspberry_pi_power,
    system_cpu_load,
    system_disk,
    system_memory,
    system_temperature,
    system_uptime,
)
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
    assert module.measure() == {0: 6144.0, 1: 2048.0, 2: 102.4, 4: 25.0, 5: 8192.0}
    # The web server is a program of its own, among others
    for number, command in (
        ("10", b"/opt/mycodo/current/venv/bin/python\0/opt/mycodo/current/venv/bin/mycodo-web\0"),
        ("11", b"/usr/bin/less\0-N\0/var/log/mycodo-web\0"),
        ("12", b"/opt/mycodo/current/venv/bin/python\0/opt/mycodo/current/venv/bin/mycodo-daemon\0"),
        ("13", b""),
    ):
        (tmp_path / number).mkdir()
        (tmp_path / number / "cmdline").write_bytes(command)
        (tmp_path / number / "status").write_text("VmRSS:\t   50000 kB\n")
    # It ended while it was looked for
    (tmp_path / "14").mkdir()
    assert module.measure() == {0: 6144.0, 1: 2048.0, 2: 102.4, 3: 51.2, 4: 25.0, 5: 8192.0}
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
        return SimpleNamespace(total=64e9, used=20e9, free=30e9)

    monkeypatch.setattr(system_disk.shutil, "disk_usage", usage)
    assert create(system_disk.SystemDisk, {}, FakeContext()).measure() == {0: 30.0, 1: 20.0, 2: 40.0, 3: 50.0}
    create(system_disk.SystemDisk, {"path": " /mnt/usb "}, FakeContext()).measure()
    assert asked == ["/", "/mnt/usb"]


def test_the_disks_there_are_to_choose_from(tmp_path, monkeypatch):
    monkeypatch.setattr(system_disk, "MOUNTS", tmp_path / "mounts")
    sizes = {"/": 64e9, "/mnt/my disk": 2e12}
    monkeypatch.setattr(system_disk.shutil, "disk_usage", lambda path: SimpleNamespace(total=sizes[path]))
    with pytest.raises(ModuleError, match="doesn't say which disks"):
        system_disk.SystemDisk.find("path")
    (tmp_path / "mounts").write_text(
        "proc /proc proc rw 0 0\n/dev/sda1 /mnt/my\\040disk ext4 rw 0 0\n/dev/mmcblk0p2 / ext4 rw 0 0\n"
        "/dev/mmcblk0p2 /var/lib/docker ext4 rw 0 0\n/dev/loop3 /snap/core squashfs ro 0 0\n"
    )
    assert system_disk.SystemDisk.find("path") == [
        ("/", "/ (64 GB, ext4)"),
        ("/mnt/my disk", "/mnt/my disk (2000 GB, ext4)"),
    ]


def test_the_sensors_there_are_to_choose_from(thermal):
    assert system_temperature.SystemTemperature.find("zone") == []
    zones(thermal, ("cpu-thermal", 48312), ("iwlwifi_1", "none"))
    assert system_temperature.SystemTemperature.find("zone") == [
        ("cpu-thermal", "cpu-thermal (48 °C)"),
        ("iwlwifi_1", "iwlwifi_1"),
    ]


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


def test_how_much_of_the_processors_time_is_used(tmp_path, monkeypatch):
    stat = tmp_path / "stat"
    monkeypatch.setattr(system_cpu_load, "STAT", stat)
    monkeypatch.setattr(system_cpu_load.os, "getloadavg", lambda: (0.5, 0.25, 0.1), raising=False)
    module = create(system_cpu_load.SystemCpuLoad, {}, FakeContext())
    module.setup()
    stat.write_text("cpu  100 0 100 700 100 0 0 0 50 0\ncpu0 1 2 3\n")
    assert module.measure() == {0: 0.5, 1: 0.25, 2: 0.1}
    # Asked again at once: no time has passed
    assert 3 not in module.measure()
    # 200 of 800 hundredths of a second were used. Waiting for a disk isn't use
    stat.write_text("cpu  250 0 140 1200 200 10 0 0 90 0\n")
    assert module.measure()[3] == pytest.approx(25.0)
    # The time spent waiting for a disk went back
    stat.write_text("cpu  260 0 140 1200 100 10 0 100 90 0\n")
    assert module.measure()[3] == 100.0
    stat.write_text("intr 1 2 3\n")
    with pytest.raises(ModuleError, match="how busy"):
        module.measure()


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_a_raspberry_pis_voltage_is_recorded_when_it_changes(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(raspberry_pi_power, "SENSORS", tmp_path)
    monkeypatch.setattr(raspberry_pi_power, "LOOK_EVERY", 0.01)
    for place, name in enumerate(("cpu_thermal", "rpi_volt")):
        (tmp_path / f"hwmon{place}").mkdir()
        (tmp_path / f"hwmon{place}" / "name").write_text(f"{name}\n")
    alarm = tmp_path / "hwmon1" / "in0_lcrit_alarm"
    alarm.write_text("0\n")
    context = FakeContext()
    module = create(raspberry_pi_power.RaspberryPiPower, {}, context)
    module.setup()
    task = asyncio.create_task(module.listen())

    async def recorded(*values):
        async with asyncio.timeout(5):
            while [stored[0] for stored, _ in context.stored] != list(values):
                await asyncio.sleep(0.01)

    await recorded(0.0)
    await asyncio.sleep(0.05)
    alarm.write_text("1\n")
    await recorded(0.0, 1.0)
    alarm.write_text("0\n")
    await recorded(0.0, 1.0, 0.0)
    alarm.unlink()
    with pytest.raises(ModuleError, match="didn't say"):
        await asyncio.wait_for(task, 5)


def test_another_computer_doesnt_say_whether_its_voltage_is_right(tmp_path, monkeypatch):
    monkeypatch.setattr(raspberry_pi_power, "SENSORS", tmp_path)
    (tmp_path / "hwmon0").mkdir()
    with pytest.raises(SetupError, match="Only a Raspberry Pi"):
        create(raspberry_pi_power.RaspberryPiPower, {}, FakeContext()).setup()
