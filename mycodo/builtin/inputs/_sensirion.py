"""What Sensirion's sensors have in common: commands of 16 bits, and values of 16 bits with a checksum after each."""

from typing import Any

from mycodo.module import ModuleError, NoAnswer


def command(code: int, *arguments: int) -> bytes:
    """A command, and the values that go with it, each with its checksum."""
    data = code.to_bytes(2, "big")
    for value in arguments:
        part = value.to_bytes(2, "big")
        data += part + bytes([crc8(part)])
    return data


def read(device: Any, count: int, name: str) -> list[int]:
    """So many values. Raises ModuleError if one doesn't fit its checksum, and NoAnswer while the sensor is busy."""
    answer = bytes(device.read(count * 3))
    values = []
    for start in range(0, count * 3, 3):
        part = answer[start : start + 2]
        if crc8(part) != answer[start + 2]:
            raise ModuleError(
                f"What came from the {name}'s address isn't a value (its checksum doesn't fit): "
                f"check the wiring, and that the device there is an {name}"
            )
        values.append(int.from_bytes(part, "big"))
    return values


def read_when_ready(module: Any, device: Any, count: int, name: str) -> list[int]:
    """The same, for a sensor that doesn't answer until its measurement is done."""
    for _ in range(10):
        try:
            return read(device, count, name)
        except NoAnswer:
            module.sleep(0.01)
    raise ModuleError(f"The {name} didn't finish its measurement")


def crc8(data: bytes) -> int:
    """Their checksum: CRC-8 with the polynomial x^8 + x^5 + x^4 + 1, starting from 0xFF."""
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc << 1) ^ 0x131 if crc & 0x80 else crc << 1
    return crc & 0xFF
