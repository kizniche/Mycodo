"""The All-Grain Brewing Blueprint: whatever somebody has, all of it can be added, and its steps are right for that."""

import copy
import itertools
from datetime import UTC, datetime, timedelta

import pytest

from mycodo import methods as calc
from mycodo.control import pid as control
from mycodo.registry import Registry
from mycodo.registry.blueprints import Blueprints
from mycodo.services import DashboardService, DeviceService, MethodService
from mycodo.services.setups import SetupService

PUMPS = ("water_pump", "wort_pump", "valve", "cooling")
SWITCHES = ("hot_covered", "mash_full", "covered", "kettle_full")


@pytest.fixture
def brewery(database):
    registry = Registry.with_builtin()
    devices, methods = DeviceService(database, registry), MethodService(database, registry)
    boards = DashboardService(database, registry)
    setups = SetupService(database, registry, Blueprints.with_builtin(), devices, boards, methods)

    def set_up(vessels="three", has=(), **answers):
        """What somebody with this has: everything but the ``has`` is left unanswered."""

        def output(name):
            return {"channel": devices.add("output", "linked_outputs", name=name).channels[0].id}

        def sensor(name, module="htu21d"):
            made = devices.add("input", module, name=name)
            return {"measurement": made.measurements[0].id}

        given = {"vessels": vessels, "kettle_probe": sensor("Kettle"), "kettle_heater": output("Kettle heater")}
        if vessels == "three":
            given |= {
                "hot_probe": sensor("Hot water"),
                "mash_probe": sensor("Mash"),
                "hot_heater": output("Hot heater"),
            }
        given |= {name: output(name) for name in has if name in (*PUMPS, "buzzer")}
        given |= {name: sensor(name, "gpio_switch") for name in has if name in SWITCHES}
        begun = setups.begin("all_grain_brewing")
        setups.answer(begun.id, answers=given | answers)
        plan = setups.look(begun.id)
        assert plan.problems == {}, plan.problems
        # Nor does the review ask for anything else, such as the program that's filled in later
        assert {one.name: one.missing for one in plan.devices if one.missing} == {}
        return setups.add(begun.id)

    set_up.setups, set_up.devices, set_up.methods, set_up.boards = setups, devices, methods, boards
    return set_up


def steps(brewery, info, name="recipe"):
    return [row.options for row in brewery.setups.methods_of(info)[name].rows]


def names(rows):
    return [one["name"] for one in rows]


def texts(rows):
    return [task["text"] for row in rows for task in row["tasks"]]


@pytest.mark.parametrize("vessels", ["three", "one"])
def test_whatever_somebody_has(brewery, vessels):
    """Each piece with and without the others: nothing is missing, and no value names what isn't there."""
    lists = [(), (*PUMPS, *SWITCHES, "buzzer"), *((one,) for one in (*PUMPS, *SWITCHES, "buzzer"))]
    lists += list(itertools.combinations(PUMPS, 2)) if vessels == "three" else []
    for has in lists:
        info = brewery(vessels, has)
        for name in ("recipe", "trial"):
            method = brewery.setups.methods_of(info).get(name)
            if method is None:
                continue
            values = {one["id"] for one in method.settings["others"]}
            for row in method.rows:
                assert set(row.options["others"]) <= values, (has, row.options["name"])
                assert row.options["by"] in values | {""}
                assert {task["by"] for task in row.options["tasks"]} <= values | {"", None}
        for device in brewery.setups.added(info):
            # Nothing is left to be set by hand
            brewery.devices.update(device.id, enabled=True)


def test_three_vessels_with_everything(brewery):
    info = brewery("three", (*PUMPS, *SWITCHES, "buzzer"), stand=True, one_heater=True)
    rows = steps(brewery, info)
    assert names(rows) == [
        "Get ready", "Heat the water", "Water to the mash", "Add the grain", "Let it settle", "Mash", "Mash out",
        "Sparge", "Sparge and heat the kettle", "Drain the mash", "Heat it to the boil", "Foam", "Boil",
        "Connect the cooling", "Cool it to the hop stand", "Hop stand", "Cool it down", "Before it's emptied",
        "Empty the kettle",
    ]  # fmt: skip
    there = brewery.setups.there(info)
    assert {"hot", "kettle", "pump_water", "pump_wort", "to_kettle", "cools", "kettle_dry", "hot_dry", "only_one",
            "tell", "buzz", "run"} <= set(there)  # fmt: skip
    by_name = {one["name"]: one for one in rows}
    mash = by_name["Mash"]
    assert (mash["others"]["hot"], mash["others"]["mash"], mash["length"], mash["by"]) == (67, 66, 3600, "mash")
    assert by_name["Mash out"]["others"]["hot"] == 77
    # A switch ticks off what somebody without one has to say
    assert [(one["text"], one["by"]) for one in by_name["Water to the mash"]["tasks"]] == [
        ("Watch until enough water is in the mash", "mash_full")
    ]


def test_what_isnt_there_is_asked_of_the_person(brewery):
    asked = texts(steps(brewery, brewery("three")))
    for text in (
        "Move the water to the mash",
        "Lead the wort from the mash to the kettle",
        "Lead hot water over the grain. Say when the heater of the kettle is covered",
        "Lead more hot water over the grain. Say when it's enough",
        "Say when the wort is in the kettle",
    ):
        assert text in asked
    assert "Be there: next the wort goes to the kettle" not in asked


def test_no_heat_without_somebody_or_a_switch_saying_theres_water(brewery):
    """The kettle's heater isn't on before the step that ends when it's covered."""
    for has in ((), ("covered",)):
        rows = steps(brewery, brewery("three", has))
        covered = names(rows).index("Sparge")
        assert all("power" not in one["others"] and one["value"] is None for one in rows[: covered + 1])
        assert all(one["waits"] for one in rows[covered]["tasks"]) and rows[covered]["tasks"]


@pytest.mark.parametrize("vessels", ["three", "one"])
def test_what_moves_liquid_wants_somebody_there_and_has_a_longest_time(brewery, vessels):
    for name in ("recipe", "trial"):
        for row in steps(brewery, brewery(vessels, PUMPS), name):
            if row["name"] in ("Mash", "Mash out"):
                # Round in the same vessel
                continue
            if row["others"].get("water_pump") or row["others"].get("wort_pump") or row["others"].get("valve"):
                assert row["attended"] and row["longest"], row["name"]


def test_nothing_that_moves_liquid_begins_by_itself(brewery):
    """The step before one that moves it waits for the person, whatever there is."""
    some = [has for most in range(5) for has in itertools.combinations(PUMPS, most)]
    for has in (*some, (*PUMPS, *SWITCHES)):
        rows = steps(brewery, brewery("three", has))
        for before, row in itertools.pairwise(rows):
            if row["name"] in ("Water to the mash", "Sparge", "Empty the kettle"):
                assert any(task["waits"] and task["by"] is None for task in before["tasks"]), (has, before["name"])


def test_no_hops_that_werent_asked_for(brewery):
    rows = steps(brewery, brewery("one", second_hops=None, third_hops=600))
    boil = next(one for one in rows if one["name"] == "Boil")
    assert [(one["text"], one["after"]) for one in boil["tasks"]] == [
        ("Add the first hops", 0),
        ("Add the third hops", 600),
    ]


def test_one_kettle_asks_for_nothing_of_the_others(brewery):
    info = brewery("one")
    rows = steps(brewery, info)
    assert "Sparge" not in names(rows) and "Lift the grain out" in names(rows)
    assert next(one for one in rows if one["name"] == "Mash")["value"] == 66
    there = set(brewery.setups.there(info))
    assert {"run", "kettle"} <= there and "hot" not in there
    # The dashboards close up around what isn't there
    for board in brewery.setups.dashboards_of(info):
        shown = [one.name for one in brewery.setups._widgets_of(board.id)]
        assert "Mash" not in shown and "Hot water" not in shown


# A brewery that's worked out: water that's heated, pumps, and somebody who does what's asked


class Simulated:
    """Three vessels or one, 10 seconds at a time, with what the program gives done by the PID's own calculation."""

    TICK = 10.0

    def __init__(
        self,
        program,
        *,
        one=False,
        boils=100.0,
        loses=0.0,
        late=60.0,
        cuts=(),
        broken=(),
        switches=(),
        by_hand=(),
    ):
        """
        :param loses: how much colder the mash stays than the hot water that heats it
        :param late: seconds until somebody does what's asked
        :param cuts: names of steps in whose middle the power is cut
        :param broken: what never tells anything, or never switches
        """
        self.program, self.one, self.boils, self.loses, self.late = program, one, boils, loses, late
        self.cuts, self.broken, self.switches, self.by_hand = list(cuts), set(broken), set(switches), set(by_hand)
        self.now = datetime(2027, 3, 6, 9, 0, tzinfo=UTC)
        self.record = calc.begin(self.now)
        self.heat = {"hot": 15.0, "mash": 15.0, "kettle": 15.0}
        self.litres = {"hot": 0.0, "mash": 0.0, "kettle": 0.0}
        self.states = {name: control.State() for name in ("hot", "kettle")}
        self.hose = "mash"
        self.grain = False
        self.asked_at, self.did, self.stood = {}, [], []
        self.steps, self.held, self.boiled, self.most = [], [], 0.0, 0.0
        # Nobody is there any more
        self.dry, self.overflow, self.alone = [], 0.0, False
        # The vessel whose sensor slipped out of the water
        self.out = ""
        # The steps in which a pump had nothing to move, each time
        self.pumped_dry = []

    def _measured(self):
        at = self.now.timestamp()
        told = {"": self._seen("kettle"), "hot": self._seen("hot"), "mash": self._seen("mash")}
        told |= {"mash_full": self.litres["mash"] >= 18, "covered": self.litres["kettle"] >= 6}
        told |= {"kettle_full": self.litres["kettle"] >= 27}
        known = {"", "hot", "mash"} | self.switches
        return {id: calc.Measured(float(one), at) for id, one in told.items() if id in known - self.broken}

    def _seen(self, vessel):
        return 22.0 if self.out == vessel else self.heat[vessel]

    def _power(self, which, setpoint, power):
        if power is not None:
            return power
        if setpoint is None:
            self.states[which] = control.State()
            return 0.0
        settings = control.Settings(control.Gains(20, 0.5), self.TICK, raising=control.Reach())
        at = self.now.timestamp()
        found = control.step(settings, self.states[which], at, setpoint, control.Value(self._seen(which), at, at))
        self.states[which] = found.state
        return found.raising

    def _does(self, text):
        """What somebody does when it's asked of them, and when they can say that it's so."""
        full = {
            "Say when enough water is in the mash": self.litres["mash"] >= 18,
            "Say when the heater of the kettle is covered": self.litres["kettle"] >= 6,
            "Lead hot water over the grain. Say when the heater of the kettle is covered": self.litres["kettle"] >= 6,
            "Say when enough water went over the grain": self.litres["kettle"] >= 20,
            "Lead more hot water over the grain. Say when it's enough": self.litres["kettle"] >= 20,
            "Say when the wort is in the kettle": self.litres["mash"] <= 5,
            "Say when the kettle is empty": self.litres["kettle"] <= 0,
            "Watch the foam until it has settled": self.heat["kettle"] >= self.boils - 0.1,
        }
        if text == "Say when the kettle is empty" and "wort_pump" in self.by_hand:
            self.litres["kettle"] = 0.0
        elif not full.get(text, True):
            return False
        if text in ("Fill the hot water tank", "Fill up the hot water, with what goes over the grain later"):
            missing = 40 - self.litres["hot"]
            self.heat["hot"] = (self.heat["hot"] * self.litres["hot"] + 15 * missing) / 40
            self.litres["hot"] = 40.0
        elif text.startswith("Fill the kettle"):
            self.litres["kettle"] = 30.0
        elif text.startswith("Move the water"):
            self._moves("hot", "mash", 18)
        elif text.startswith("Fill the mash"):
            self.litres["mash"] = 10.0
        elif text.startswith("Lead the wort from"):
            self.hose = "kettle"
        elif text.startswith("Add the grain"):
            self.grain = True
            vessel = "kettle" if self.one else "mash"
            self.heat[vessel] -= 5
        return True

    def _moves(self, source, to, litres):
        litres = min(litres, self.litres[source])
        if to is not None and litres:
            there = self.litres[to]
            self.heat[to] = (self.heat[to] * there + self.heat[source] * litres) / (there + litres)
            self.litres[to] = there + litres
            self.overflow = max(self.overflow, self.litres["kettle"])
        self.litres[source] -= litres

    def _physics(self, given, heated, asked=""):
        for vessel, percent in heated.items():
            if percent and self.litres[vessel] < 5:
                self.dry.append((self.steps[-1], vessel))
            if self.litres[vessel] > 0:
                watts = percent / 100 * 3500 - 4 * (self.heat[vessel] - 20)
                self.heat[vessel] += watts * self.TICK / (4186 * self.litres[vessel])
                if self.heat[vessel] >= self.boils:
                    self.heat[vessel] = self.boils
                    self.litres[vessel] -= max(0.0, watts) * self.TICK / 2.26e6
        if heated["kettle"] and self.heat["kettle"] >= self.boils - 0.1:
            self.boiled += self.TICK
        pumped = 4 * self.TICK / 60
        by_hand = {one for one in self.by_hand if self.steps[-1].startswith(("Sparge", "Drain")) and not self.alone}
        if "ot water over the grain" not in asked:
            # Nobody does what isn't asked for
            by_hand.discard("water_pump")
        if given.get("water_pump") and not self.litres["hot"]:
            self.pumped_dry.append(self.steps[-1])
        from_kettle = self.one or self.steps[-1] == "Empty the kettle"
        if given.get("wort_pump") and not self.litres["kettle" if from_kettle else "mash"]:
            self.pumped_dry.append(self.steps[-1])
        if given.get("water_pump") or "water_pump" in by_hand:
            self._moves("hot", "mash", pumped)
        if (given.get("wort_pump") or "wort_pump" in by_hand) and not self.one:
            if self.litres["mash"] > 5 and ("valve" in given and given["valve"] or self.hose == "kettle"):
                self._moves("mash", "kettle", pumped)
            elif self.litres["mash"] > 0:
                self.heat["mash"] += (self.heat["hot"] - self.loses - self.heat["mash"]) * self.TICK / 300
        if given.get("wort_pump") and self.steps[-1] == "Empty the kettle":
            self._moves("kettle", None, pumped)
        if given.get("cooling") or ("cooling" in self.by_hand and self.steps[-1].startswith("Cool") and not self.alone):
            self.heat["kettle"] += (12 - self.heat["kettle"]) * self.TICK / 600

    def run(self, hours=14, to=""):
        """Until it's finished, comes to this step, or the time is over. Returns whether it's finished."""
        end, entered = self.now + timedelta(hours=hours), self.now
        while self.now < end:
            self.now += timedelta(seconds=self.TICK)
            found = calc.told(self.program, self.record, self.now, self._measured(), self.TICK)
            self.record = found.record
            if found.what is calc.Is.FINISHED:
                return True
            step = self.program.steps[found.index]
            if not self.steps or self.steps[-1] != step.name:
                self.steps.append(step.name)
                entered = self.now
                if step.name == to:
                    return False
            if step.name in self.cuts and (self.now - entered).total_seconds() >= 60:
                # Off for two hours: it stands until somebody says that it goes on
                self.cuts.remove(step.name)
                self.record = calc.cut(self.program, self.record, self.now, 7200).record
                self.now += timedelta(hours=2)
                found = calc.place(self.program, self.record, self.now)
            answer = calc.value(self.program, self.now, place=found)
            given, own = dict(answer.others), answer.value
            if self.alone and own is None and not any(given.values()) and not step.length:
                # Everything is off until somebody comes
                return False
            if found.cut:
                assert own is None and not any(given.values()), step.name
                if self.alone or self.out:
                    return False
                key = ("stands", step.name)
                if (self.now.timestamp() - self.asked_at.setdefault(key, self.now.timestamp())) >= self.late:
                    self.stood.append((step.name, found.too_long))
                    self.asked_at.pop(key)
                    self.record = calc.resume(self.program, self.record, self.now).record
                    for task in found.to_do if found.too_long else ():
                        # Somebody who was called looks, and says that it's so
                        self.record = calc.done(self.program, self.record, task.task, self.now).record
                continue
            for task in found.to_do:
                if task.due and not task.done:
                    at = self.asked_at.setdefault((step.id, task.task), self.now.timestamp())
                    by = next(one.by for one in step.tasks if one.id == task.task)
                    sensor = by is not None
                    if sensor and not self.alone and task.text.startswith("Move the water"):
                        self._does(task.text)
                    if self.alone:
                        continue
                    if not sensor and self.now.timestamp() - at >= self.late and self._does(task.text):
                        self.did.append((step.name, task.text))
                        self.record = calc.done(self.program, self.record, task.task, self.now).record
            heated = {
                "hot": self._power("hot", given.get("hot"), None),
                "kettle": self._power("kettle", own, given.get("power")),
            }
            # The Rules for a heater that isn't under water
            for vessel, switch in (("hot", "hot_covered"), ("kettle", "covered")):
                if switch in self.switches and self.litres[vessel] < 6:
                    heated[vessel] = 0.0
            self._physics(given, heated, " ".join(one.text for one in found.to_do))
            mash = self.heat["kettle" if self.one else "mash"]
            if step.name == "Mash" and (found.reached or step.counts.value != "near"):
                self.held.append(mash)
            if self.grain and step.name in ("Let it settle", "Mash", "Mash out", "Sparge"):
                self.most = max(self.most, mash)
        return False


@pytest.fixture
def simulated(brewery):
    def make(vessels="three", has=(), answers=None, which="recipe", **options):
        info = brewery(vessels, has, **(answers or {}))
        method = brewery.setups.methods_of(info)[which]
        program, _ = brewery.methods.built(method.id)
        by_hand = {"cooling", "wort_pump", "water_pump"} - set(has)
        return Simulated(program, one=vessels == "one", switches=set(has) & set(SWITCHES), by_hand=by_hand, **options)

    return make


EVERYTHING = (*PUMPS, *SWITCHES)
ONE_KETTLE = ("wort_pump", "cooling", "covered")


def went_well(brewery, mash=66.0):
    """Nothing was heated dry, the mash was held and not burnt, and it boiled for as long as it should."""
    assert brewery.dry == [] and brewery.most < 80
    # Until somebody has said that the kettle is empty
    assert set(brewery.pumped_dry) <= {"Empty the kettle"} and len(brewery.pumped_dry) <= 1
    assert brewery.boiled >= 3600
    assert len(brewery.held) * brewery.TICK >= 3590
    if "wort_pump" in brewery.by_hand and not brewery.one:
        # Nothing holds it then
        return
    assert max(abs(one - mash) for one in brewery.held) < 1.6


@pytest.mark.parametrize("has", [(), PUMPS, EVERYTHING], ids=["by hand", "pumps", "everything"])
@pytest.mark.parametrize("boils", [97.5, 100.5])
def test_a_brew_day_with_three_vessels(simulated, has, boils):
    day = simulated("three", has, boils=boils)
    assert day.run(), (day.steps, day.heat, day.litres)
    went_well(day)
    assert day.stood == [] and day.steps[-1] == "Empty the kettle"


@pytest.mark.parametrize("has", [(), ONE_KETTLE], ids=["by hand", "pumps"])
def test_a_brew_day_with_one_kettle(simulated, has):
    day = simulated("one", has, answers={"stand": True})
    assert day.run(), (day.steps, day.heat, day.litres)
    went_well(day)
    assert "Hop stand" in day.steps and day.stood == []


def test_somebody_who_comes_twenty_minutes_late(simulated):
    """Nothing runs over or dry meanwhile: what moves liquid stops by itself, and goes on when they say so."""
    day = simulated("three", EVERYTHING, late=1200)
    assert day.run(), (day.steps, day.stood)
    assert day.dry == [] and day.most < 80
    # The switch of the kettle ends the sparging
    assert day.overflow < 29


def test_a_level_switch_that_never_tells(simulated):
    """The pump stops after the longest time, and it stands there. It doesn't go on as if the mash were full."""
    day = simulated("three", EVERYTHING, broken={"mash_full"})
    assert day.run(), day.steps
    assert day.stood == [("Water to the mash", True)]


def test_a_sensor_that_tells_nothing(simulated):
    """A mash that isn't known to be warm isn't counted, however long it takes."""
    day = simulated("three", EVERYTHING, broken={"mash"})
    assert day.run(hours=8) is False
    assert day.steps[-1] == "Mash" and day.held == []


def test_a_mash_that_stays_colder_than_it_should(simulated):
    """It says that it waits, and raising how much warmer the water is helps."""
    day = simulated("three", EVERYTHING, loses=4.0)
    assert day.run(hours=8) is False and day.steps[-1] == "Mash"
    day = simulated("three", EVERYTHING, loses=4.0, answers={"warmer": 4.5})
    assert day.run()
    went_well(day)


@pytest.mark.parametrize("vessels", ["three", "one"])
def test_water_that_boils_sooner_than_was_said(simulated, vessels):
    """High up it never gets to 96 degrees: it heats until somebody changes that or goes on, and stops after a while."""
    has = EVERYTHING if vessels == "three" else ONE_KETTLE
    day = simulated(vessels, has, boils=94.0)
    day.run(to="Heat it to the boil")
    day.alone = True
    assert day.run() is False and day.steps[-1] == "Heat it to the boil"
    assert day.litres["kettle"] > 15
    day = simulated(vessels, has, boils=94.0, answers={"boils": 92})
    assert day.run()


@pytest.mark.parametrize(
    ("vessels", "has"),
    [("three", ()), ("three", ("mash_full",)), ("three", PUMPS), ("three", EVERYTHING), ("one", ()), ("one", PUMPS)],
    ids=["three by hand", "three and a switch", "three and pumps", "three and everything", "one", "one and pumps"],
)
def test_nobody_comes_any_more(simulated, vessels, has):
    """Whatever step it's in by then, no heater ends up out of the water, and nothing runs over if there's a switch."""
    has = [one for one in has if vessels == "three" or one in ONE_KETTLE]
    day = simulated(vessels, has)
    for step in day.program.steps:
        assert day.run(to=step.name) is False and day.steps[-1] == step.name
        left = copy.deepcopy(day)
        left.alone = True
        left.run(hours=9)
        assert left.dry == [] and (left.overflow < 29 or "kettle_full" not in has), (step.name, left.steps, left.litres)


@pytest.mark.parametrize("alone", [True, False], ids=["nobody there", "somebody there"])
@pytest.mark.parametrize(
    ("vessels", "out"), [("three", "hot"), ("three", "mash"), ("three", "kettle"), ("one", "kettle")]
)
def test_a_sensor_that_slips_out_of_the_water(simulated, vessels, out, alone):
    """It always reads cold, so it's heated without end: until the longest time of the step is over."""
    day = simulated(vessels, PUMPS if vessels == "three" else ("wort_pump", "cooling"))
    for step in day.program.steps:
        day.run(to=step.name)
        left = copy.deepcopy(day)
        left.out, left.alone = out, alone
        left.run(hours=24)
        assert left.dry == [], (step.name, left.steps, left.litres)


@pytest.mark.parametrize("vessels", ["three", "one"])
def test_no_step_heats_without_an_end(brewery, vessels):
    for has in ((), PUMPS, EVERYTHING):
        for name in ("recipe", "trial"):
            for row in steps(brewery, brewery(vessels, has, stand=True), name):
                power = row["others"].get("power")
                heats = power or row["others"].get("hot") is not None or (row["value"] is not None and power != 0)
                waits = row["counts"] == "near" or not row["length"] or any(one["waits"] for one in row["tasks"])
                assert row["longest"] or not (heats and waits), (name, row["name"])


@pytest.mark.parametrize("has", [(), EVERYTHING], ids=["by hand", "everything"])
def test_the_power_is_cut_in_every_step(simulated, has):
    day = simulated("three", has)
    day.cuts = [step.name for step in day.program.steps]
    assert day.run(hours=60), (day.steps, day.cuts)
    assert day.dry == []
    # Each was asked about, but for those that were over before the minute
    assert {name for name, _ in day.stood} >= {"Mash", "Sparge", "Boil", "Heat it to the boil", "Cool it down"}


@pytest.mark.parametrize("vessels", ["three", "one"])
@pytest.mark.parametrize(
    "has", [(), ("wort_pump", "valve"), ("water_pump",), EVERYTHING], ids=["by hand", "wort", "water", "everything"]
)
def test_the_trial_with_water(simulated, vessels, has):
    """It runs everything there is, heats nothing dry, and doesn't take long."""
    day = simulated(vessels, [one for one in has if vessels == "three" or one in ONE_KETTLE], which="trial")
    began = day.now
    assert day.run(), (day.steps, day.heat)
    assert day.dry == [] and day.pumped_dry == [] and day.stood == [] and (day.now - began) < timedelta(hours=1)
    assert ("Water pump" in day.steps) is (vessels == "three" and "water_pump" in has)
    assert day.steps[-1] == "Taking over"
