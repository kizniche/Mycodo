import pytest

from mycodo.db import Channel, Device, DeviceKind, Measurement


@pytest.fixture
def add_input():
    """Adds an Input with one channel and its measurement, like a temperature sensor."""

    def add(session, name="Chamber climate"):
        device = Device(kind=DeviceKind.INPUT, module="BME280", name=name, period=15)
        channel = Channel(number=0, name="Temperature")
        channel.measurements.append(
            Measurement(device=device, kind="temperature", source_unit="C", name="Temperature")
        )
        device.channels.append(channel)
        session.add(device)
        session.flush()
        return device

    return add


@pytest.fixture
def add_function():
    def add(session, name="Humidity PID", module="pid"):
        device = Device(kind=DeviceKind.FUNCTION, module=module, name=name, period=60)
        session.add(device)
        session.flush()
        return device

    return add
