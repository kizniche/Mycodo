"""The Kasa outputs, against played devices in place of python-kasa's discovery.

python-kasa's own code (its protocols and devices) isn't run here: without a Kasa device on the
network, what's tested is what Mycodo does with what python-kasa gives it.
"""

import kasa
import pytest

from mycodo.builtin.outputs import _kasa, kasa_plug, kasa_strip_2, kasa_strip_3, kasa_strip_6
from mycodo.module import ModuleError, SetupError
from mycodo.module.testing import FakeContext, create
from mycodo.registry import Registry

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class PlayedOutlet:
    def __init__(self, device, name):
        self.device, self.alias, self.is_on = device, name, False

    async def turn_on(self):
        self.device.answer()
        self.is_on = True

    async def turn_off(self):
        self.device.answer()
        self.is_on = False


class PlayedKasa(PlayedOutlet):
    """A plug, or a strip with its outlets as children, as python-kasa gives them."""

    def __init__(self, model, outlets=1):
        super().__init__(self, model)
        self.model = model
        self.children = [PlayedOutlet(self, f"Outlet {n + 1}") for n in range(outlets)] if outlets > 1 else []
        self.updates, self.disconnected, self.down = 0, False, False

    def answer(self):
        if self.down:
            raise kasa.TimeoutError("Timed out")

    async def update(self, update_children=True):
        self.answer()
        self.updates += 1

    async def disconnect(self):
        self.disconnected = True


@pytest.fixture
def found(monkeypatch):
    """What discovery finds: set ``found.device`` (or ``found.error``); what it was asked is in ``found.asked``."""

    class Found:
        device = None
        error = None
        asked = []

    async def discover_single(host, **given):
        Found.asked.append((host, given))
        if Found.error is not None:
            raise Found.error
        return Found.device

    monkeypatch.setattr(kasa.Discover, "discover_single", staticmethod(discover_single))
    return Found


def test_they_load_with_the_other_modules_that_come_with_mycodo():
    registry = Registry.with_builtin()
    assert registry.problems == {}
    counts = {
        module.id: len(module.declaration["channels"]) for module in registry.all("output") if "kasa" in module.id
    }
    assert counts == {"kasa_plug": 1, "kasa_strip_2": 2, "kasa_strip_3": 3, "kasa_strip_6": 6}
    plug = registry.find("output", "kasa_plug")
    assert [(option["id"], option["type"]) for option in plug.options] == [
        ("host", "text"),
        ("status_update", "duration"),
        ("username", "text"),
        ("password", "secret"),
    ]


async def test_a_plug_is_switched_and_read(found, monkeypatch):
    found.device = device = PlayedKasa("KP115")
    plug = create(kasa_plug.KasaPlug, {"host": " 192.0.2.10 "}, FakeContext())
    await plug.setup()
    # Older devices need no login
    assert found.asked == [("192.0.2.10", {"credentials": None, "timeout": _kasa.TIMEOUT})]
    await plug.set(0, "on")
    assert device.is_on is True and await plug.get(0) is True
    await plug.set(0, "off", duration=None)
    assert device.is_on is False and await plug.get(0) is False
    # Read again after each switch, and otherwise at most once a second
    reads = device.updates
    assert await plug.get(0) is False and device.updates == reads
    # Switched elsewhere (the Kasa app, its button): read as it is
    monkeypatch.setattr(_kasa, "READ_FOR", 0.0)
    device.is_on = True
    assert await plug.get(0) is True
    # Gone from the network
    device.down = True
    with pytest.raises(ModuleError, match="The Kasa device at 192.0.2.10 didn't answer"):
        await plug.set(0, "on")
    with pytest.raises(ModuleError, match="didn't answer"):
        await plug.get(0)
    await plug.teardown()
    assert device.disconnected is True
    await plug.teardown()


async def test_a_strips_outlets_are_its_channels(found):
    found.device = device = PlayedKasa("KP303", outlets=3)
    strip = create(kasa_strip_3.KasaStrip3, {"host": "strip.local", "username": "me@example.com", "password": "pw"})
    await strip.setup()
    # A newer device: the Kasa app's account
    (_, given), *_ = found.asked
    assert given["credentials"] == kasa.Credentials("me@example.com", "pw")
    await strip.set(1, "on")
    await strip.set(2, "on")
    await strip.set(2, "off")
    assert [outlet.is_on for outlet in device.children] == [False, True, False]
    # One read answers for every outlet
    reads = device.updates
    assert [await strip.get(number) for number in range(3)] == [False, True, False]
    assert device.updates == reads + 1
    await strip.teardown()


async def test_a_device_with_another_number_of_outlets_is_refused(found):
    found.device = device = PlayedKasa("HS300", outlets=6)
    with pytest.raises(
        SetupError, match="The HS300 at h has 6 outlets, and this module is for 1: add it as a Kasa strip"
    ):
        await create(kasa_plug.KasaPlug, {"host": "h"}).setup()
    assert device.disconnected is True
    found.device = PlayedKasa("KP115")
    with pytest.raises(SetupError, match="has 1 outlet, and this module is for 2: add it as a Kasa plug"):
        await create(kasa_strip_2.KasaStrip2, {"host": "h"}).setup()
    found.device = PlayedKasa("HS300", outlets=6)
    six = create(kasa_strip_6.KasaStrip6, {"host": "h"})
    await six.setup()
    await six.set(5, "on")
    assert found.device.children[5].is_on is True
    await six.teardown()


async def test_a_device_that_doesnt_answer_or_refuses_the_login(found):
    plug = create(kasa_plug.KasaPlug, {"host": "192.0.2.10", "username": "me@example.com"})
    found.error = kasa.AuthenticationError("bad")
    with pytest.raises(SetupError, match="didn't take the login: check the TP-Link account and its password"):
        await plug.setup()
    # Without a password typed, an empty one is sent
    assert found.asked[-1][1]["credentials"] == kasa.Credentials("me@example.com", "")
    found.error = kasa.TimeoutError("Timed out getting discovery response for 192.0.2.10")
    with pytest.raises(SetupError, match="No Kasa device answers at 192.0.2.10: Timed out"):
        await plug.setup()
    found.error = None
    found.device = None
    with pytest.raises(SetupError, match="No Kasa device answers at 192.0.2.10"):
        await plug.setup()
    # Found, and then its first read fails: its connection is closed
    found.device = device = PlayedKasa("KP115")
    device.down = True
    with pytest.raises(SetupError, match="No Kasa device answers at 192.0.2.10: Timed out"):
        await plug.setup()
    assert device.disconnected is True
    # Nothing was opened, so nothing is closed
    await plug.teardown()
