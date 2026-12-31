"""What one output channel should be at, from everything that wants something of it.

A Function asks for an output for as long as it needs it, instead of sending "on" and later "off":
one that stops or fails leaves nothing on behind it. Here is who asks, and which of it counts. What
is switched, and when it can be, is the Output's (outputs.py): limits, interlocks, hardware that
doesn't answer.

What counts, the first that applies:

1. Its longest time on is over: off, for a rest time or until a user says so.
2. A manual override: a user's, over the Functions, for a time or until it's given back.
3. "Keep off": a rule's, whoever asks. An override given in spite of it comes before it.
4. The Functions, in the user's order where there's one. The others together: on while any asks, at
   the highest duty cycle.
5. What a user switched by hand, where no Function controls the channel.
6. The channel's default state. That can be that it's left as it is: then nothing is switched, except off
   after something that wanted it for as long as it works, or for a time.

Two kinds of Functions ask. Some **control** their channels as long as they work: a PID that doesn't
ask means off. Others switch through Actions, and count only while they ask for something.

Nothing here waits, reads a clock or touches hardware: every time is given, in seconds on a clock
that isn't set.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field, replace

# Where a decision comes from
LIMIT, OVERRIDE, KEEP_OFF, ASKED, HAND, DEFAULT = "limit", "override", "keep_off", "asked", "hand", "default"
# A Function that controls the channel and can't know yet what it wants: no measurement yet, or the
# clock isn't right
WAITING = "waiting"
# Seconds a channel that's left as it is stays so when a Function that controls it starts and can't know yet
# what it wants. Then it's off: one whose sensor is gone never knows.
LEFT_WAITING = 60.0


@dataclass(frozen=True)
class Want:
    """On or off, and the duty cycle where the channel has one. On such a channel, "on" always comes with
    a number, the last one it had if nobody said: of several, the highest counts."""

    on: bool
    amount: float | None = None

    def __post_init__(self) -> None:
        if self.on and self.amount == 0:
            # On at 0 % is off
            object.__setattr__(self, "on", False)
            object.__setattr__(self, "amount", None)


OFF = Want(False)


@dataclass(frozen=True)
class Decision:
    """What the channel should be at.

    ``by`` names what it comes from, for the page and the log.
    ``until`` is when it goes off by itself, if nothing changes: a device that can time itself is told.
    ``again`` is when to decide again, though nothing may have changed then.
    """

    want: Want
    source: str
    by: tuple[str, ...] = ()
    until: float | None = None
    again: float | None = None
    # Which request it comes from: a later one has a higher number. 0 for what nobody asked for
    number: int = field(default=0, compare=False)
    # The last time any of those asked for it, also for the same: for a channel that's sent it each time
    last: int = field(default=0, compare=False)
    # Nothing is to be switched: ``want`` is what the channel is at, or off where that isn't known
    stays: bool = False


@dataclass(frozen=True)
class _Ask:
    name: str
    want: Want
    # Which came last: two can be asked in the same instant
    number: int
    ends: float | None = None
    # Asked for without an end, also where it lapses unless it's asked again
    endless: bool = False
    # For as long as a rule's condition holds, not until the next Action
    holds: bool = False
    # Made by one of the Function's Actions, not by its own runs: it doesn't end because the Function is
    # started again, only with the Function
    action: bool = False
    # The number it counts from: of one that's asked in steps, like a ramp, the first step's
    place: int = 0
    # The number of the first one that asked for the same, of a Function that asks for it in each run
    since: int = 0
    # Nobody asked for it: it's what the channel was left at
    stays: bool = False

    def live(self, now: float) -> bool:
        return self.ends is None or now < self.ends


@dataclass(frozen=True)
class Override:
    want: Want
    by: str
    ends: float | None = None
    # The Functions the user was told keep the channel off, and who wants it on anyway
    despite: frozenset[str] = frozenset()
    number: int = 0


class Demand:
    """Everything that wants something of one channel. Functions are known by their device's ID."""

    def __init__(self, default: Want | None = OFF, order: Iterable[str] = (), rest: float | None = None) -> None:
        """
        :param default: what the channel is at when nothing controls it. None: it's left as it is
        :param order: the Functions a user put in an order, the first one first
        :param rest: seconds it stays off after its longest time on, before what's asked for counts
            again. None: until a user says so.
        """
        self.default, self.order, self.rest = default, tuple(order), rest
        # The Functions that control it, by ID: their name, and whether they know yet what they want
        self._controllers: dict[str, tuple[str, bool]] = {}
        # One request for each Function
        self._asks: dict[str, _Ask] = {}
        # Why each of them keeps it off, by the Function's ID
        self._keep_off: dict[str, tuple[str, str]] = {}
        self._hand: _Ask | None = None
        # Functions whose request was ended by something else, until they ask again: how (ASKED by another
        # Function's Action, or HAND), and by whom
        self._taken: dict[str, tuple[str, str]] = {}
        # What the channel was at when a Function that controls it began to wait, until something else
        # has a say or its time is over
        self._kept: _Ask | None = None
        self.override: Override | None = None
        # Off since its longest time on was over: until then, or None until a user says so
        self._limited = False
        self._limited_until: float | None = None
        self._number = 0
        # For one that's left as it is: what it's at, as far as that's known, and whether what had the say before
        # wanted it for as long as it works
        self.is_at = OFF
        self._ends_off = False

    # Functions

    def control(self, function: str, name: str, now: float, knows: bool = True) -> None:
        """A Function that controls the channel works, from when it's activated.

        :param knows: False while it can't know what it wants. The channel stays as it is, for as long
            as it would have, unless something else decides. After that it's at its default state.
        """
        if knows:
            self._kept = None
        elif self._controllers.get(function, ("", True))[1]:
            self._keep(now)
        self._controllers[function] = (name, knows)
        # What was switched by hand before gives way, and doesn't come back afterwards
        self._hand = None

    def _keep(self, now: float) -> None:
        """Note what the channel is at as a Function begins to wait. What something still asks for isn't
        noted: it has its say, and its end, by itself."""
        decision = self._decide(now)
        if decision.source == WAITING:
            return
        self._kept = None
        if decision.stays:
            self._kept = _Ask("", decision.want, 0, now + LEFT_WAITING, stays=True)
        elif decision.source == HAND and self._hand is not None:
            self._kept = replace(self._hand, want=decision.want, ends=self._hand.ends if decision.want.on else None)
        elif decision.source == ASKED and not any(ask.live(now) for ask in self._asks.values()):
            # Off, as a Function that works didn't ask
            self._kept = _Ask("", decision.want, 0)

    def ask(
        self,
        function: str,
        name: str,
        want: Want,
        now: float,
        lasts: float | None = None,
        holds: bool = False,
        action: bool = False,
        lapses: float | None = None,
        going_on: bool = False,
    ) -> int:
        """Make a Function's request, or change the one it has. Returns its number.

        :param lasts: seconds from now. None: until it asks for something else.
        :param holds: for a rule, as long as its condition is true
        :param action: one of its Actions asks
        :param lapses: for one without an end: seconds after which it ends unless it's asked again. A ramp's
            step is one: it counts like any other without an end, and doesn't stay when the ramp is cut off.
        :param going_on: the next step of the one it has: it doesn't count as asked for later than that
        """
        self._number += 1
        self._kept = None
        before = self._asks.get(function)
        place = before.place if going_on and before is not None and before.live(now) else self._number
        same = not action and before is not None and before.live(now) and before.want.on == want.on
        since = before.since if same and before is not None else self._number
        endless, seconds = lasts is None, lapses if lasts is None else lasts
        ends = None if seconds is None else now + seconds
        self._asks[function] = _Ask(name, want, self._number, ends, endless, holds, action, place, since)
        self._taken.pop(function, None)
        if endless and not holds and function not in self._controllers:
            self._forget_over(now)
            # Of what Actions ask without an end, the last one counts: the ones before it are over
            self._hand = None
            over = [
                other
                for other, ask in self._asks.items()
                if not (other == function or other in self._controllers or ask.holds or not ask.endless)
            ]
            for other in over:
                self._take(other, ASKED, name, now)
        return self._number

    def _forget_over(self, now: float) -> None:
        """Requests whose time is over don't end what comes after them."""
        self._asks = {function: ask for function, ask in self._asks.items() if ask.live(now)}

    def _take(self, function: str, how: str, by: str, now: float) -> None:
        """End a Function's request for something else. One whose own time was over before wasn't taken."""
        if self._asks.pop(function).live(now):
            self._taken[function] = (how, by)

    def withdraw(self, function: str, own: bool = False) -> None:
        """A Function doesn't ask any more. One that controls the channel still does: it's off.

        :param own: only what its own runs asked for. What one of its Actions asked for stays: that lasts
            until the next Action, a switch by hand, or the Function's end.
        """
        ask = self._asks.get(function)
        if ask is not None and not (own and ask.action):
            self._has_ended(function)
            del self._asks[function]
        if not own:
            self._taken.pop(function, None)

    def end_actions(self, function: str) -> None:
        """What one of a Function's Actions asked for ends. Left as it is, it goes off: a user stopped what it was
        for."""
        ask = self._asks.get(function)
        if ask is not None and ask.action:
            self._ends_off = True
            del self._asks[function]
            self._taken.pop(function, None)

    def lapse(self, function: str, at: float) -> None:
        """End a Function's request at a time, unless it asks again before: one that's started again
        with other settings has a moment to say what it wants now. Not what one of its Actions asked for."""
        ask = self._asks.get(function)
        if ask is not None and not ask.action and (ask.ends is None or ask.ends > at):
            self._asks[function] = replace(ask, ends=at, endless=False)

    def uncontrol(self, function: str) -> None:
        """A Function doesn't control the channel any more: another one was chosen in its options. What
        it asked for stays, until it's withdrawn or lapses."""
        self._ends_off = self._ends_off or function in self._controllers
        self._controllers.pop(function, None)

    def _has_ended(self, function: str) -> None:
        """A Function has no say any more. What's left as it is goes off after one that controlled it, and stays
        as one of its Actions switched it without a time."""
        ask = self._asks.get(function)
        if function in self._controllers:
            self._ends_off = True
        elif ask is not None:
            self._ends_off = not (ask.action and ask.endless)

    def rename(self, function: str, name: str) -> None:
        """A Function has another name."""
        if function in self._controllers:
            self._controllers[function] = (name, self._controllers[function][1])
        if function in self._asks:
            self._asks[function] = replace(self._asks[function], name=name)
        if function in self._keep_off:
            self._keep_off[function] = (name, self._keep_off[function][1])

    def asked(self, function: str, now: float) -> Want | None:
        """What a Function asks for now."""
        ask = self._asks.get(function)
        return ask.want if ask is not None and ask.live(now) else None

    def number(self, function: str, now: float) -> int | None:
        """Which request of a Function's counts now: another number is another request, also for the same."""
        ask = self._asks.get(function)
        return ask.number if ask is not None and ask.live(now) else None

    def taken_from(self, function: str) -> tuple[str, str] | None:
        """What ended a Function's request since it last asked, when that wasn't the Function itself or
        the request's time: ASKED with the Function whose Action asked, or HAND with who switched."""
        return self._taken.get(function)

    def keep_off(self, function: str, name: str, why: str) -> None:
        """Keep the channel off whoever asks, until ``free()``."""
        self._keep_off[function] = (name, why)
        self._kept = None
        self._ends_off = True

    def free(self, function: str) -> None:
        """A rule knows that its reason to keep the channel off is over."""
        self._keep_off.pop(function, None)

    def leave(self, function: str, failed: bool = False) -> None:
        """A Function doesn't work any more: deactivated, paused or failed.

        :param failed: it stays activated. What it keeps off stays off: whether its reason is over
            isn't known.
        """
        self._has_ended(function)
        self._controllers.pop(function, None)
        self._asks.pop(function, None)
        self._taken.pop(function, None)
        if not failed:
            self._keep_off.pop(function, None)

    # Its Output

    def set_default(self, want: Want | None, now: float) -> None:
        """Another default state was saved. That switches nothing: a channel that's at the one before stays
        there until something switches it."""
        decision = self._decide(now)
        source = decision.source
        if want != self.default and source == DEFAULT:
            self._number += 1
            self._hand = _Ask("its default state before", decision.want, self._number, stays=decision.stays)
        elif want != self.default and source == WAITING and (self._kept is None or not self._kept.live(now)):
            self._kept = _Ask("", decision.want, 0, stays=decision.stays)
        self.default = want

    def hand_ends(self, at: float) -> None:
        """Its Output was started again and carries on: what a user switched on for a time ends with the
        timer it has now."""
        if self._hand is not None and self._hand.ends is not None:
            self._hand = replace(self._hand, ends=at)

    def by_hand_is_over(self) -> None:
        """The channel was set to its default state: what was switched by hand before doesn't count."""
        self._hand = None

    def restarted(self, now: float) -> None:
        """Its Output was stopped, and starts as when Mycodo starts: what a user switched on is over. An
        override to off stays, and so does what Functions ask for."""
        self._hand = self._kept = None
        self._ends_off = False
        self._forget_over(now)
        if self.override is not None and self.override.want.on:
            self.override = None

    # Users

    def controllers(self, now: float) -> list[str]:
        """The names of all that make ``controlled()`` true."""
        names = [name for name, _ in self._controllers.values()]
        names += [name for name, _ in self._keep_off.values()]
        names += [ask.name for ask in self._asks.values() if ask.holds and ask.live(now)]
        return list(dict.fromkeys(names))

    def controlled(self, now: float) -> bool:
        """Whether a switch by hand wouldn't last, or wouldn't be done: then it's a manual override, and
        the user is asked for how long, and told what keeps the channel off."""
        rules = any(ask.holds and ask.live(now) for ask in self._asks.values())
        return bool(self._controllers) or bool(self._keep_off) or rules

    def switch(self, want: Want, by: str, now: float, lasts: float | None = None) -> None:
        """A user switches a channel that no Function controls. It takes the place of what Actions
        asked for and of an override that's left over, and ends a rest."""
        if self.controlled(now):
            raise ValueError("A Function controls this channel: a manual override switches it")
        self._number += 1
        for function in [function for function, ask in self._asks.items() if not ask.holds]:
            self._take(function, HAND, by, now)
        self._hand = _Ask(by, want, self._number, None if lasts is None else now + lasts)
        self.override = None
        if want.on:
            self.end_limit()

    def take_over(
        self, want: Want, by: str, now: float, lasts: float | None = None, despite: Iterable[str] = ()
    ) -> None:
        """Start a manual override, or change it.

        :param despite: the Functions that keep the channel off, of ``kept_off_by()``, that the user was
            told about and doesn't mind. One that keeps it off later counts until the user says so again.
        """
        self._number += 1
        ends = None if lasts is None else now + lasts
        self.override = Override(want, by, ends, frozenset(despite), self._number)
        self._kept = None
        if want.on:
            self.end_limit()

    def give_back(self) -> None:
        self._ends_off = self._ends_off or self.override is not None
        self.override = None

    def forget_ended(self, now: float) -> None:
        """Forget an override whose time is over."""
        if self.override is not None and self.override.ends is not None and self.override.ends <= now:
            self.give_back()

    # The longest time on

    def ran_out(self, now: float) -> None:
        """The channel's longest time on is over."""
        self._limited = True
        self._limited_until = None if self.rest is None else now + self.rest
        # On by hand isn't asked for again after a rest
        self._hand = self._kept = None
        self._ends_off = True

    def end_limit(self) -> None:
        """A user says it can go on again."""
        self._limited, self._limited_until = False, None

    @property
    def stays_off(self) -> bool:
        """Off since its longest time on, until a user says so."""
        return self._limited and self._limited_until is None

    @property
    def rests_until(self) -> float | None:
        return self._limited_until if self._limited else None

    def held_back(self, now: float) -> bool:
        """Whether something wants it on, and only its longest time on before keeps it off."""
        return self._decide(now).source == LIMIT and self._decide(now, limited=False).want.on

    # What counts

    def kept_off_by(self) -> dict[str, tuple[str, str]]:
        """What keeps the channel off, by the Function's ID: its name, and why. A user who overrides it is
        told first."""
        return dict(self._keep_off)

    def asking(self, now: float) -> list[str]:
        """The names of all that ask for it to be on, whether they get it or not."""
        return [ask.name for ask in self._asks.values() if ask.want.on and ask.live(now)]

    def decide(self, now: float) -> Decision:
        decision = self._decide(now)
        times = [ask.ends for ask in self._asks.values()]
        times += [
            self._hand.ends if self._hand else None,
            self._kept.ends if self._kept else None,
            self.override.ends if self.override else None,
            self._limited_until if self._limited else None,
        ]
        again = min((time for time in times if time is not None and time > now), default=None)
        until = None
        if decision.want.on:
            # When it changes first, if that's to off. Another duty cycle is told when its time comes.
            for time in sorted({time for time in times if time is not None and time > now}):
                then = self._decide(time).want
                if then != decision.want:
                    until = None if then.on else time
                    break
        return replace(decision, until=until, again=again)

    def _decide(self, now: float, limited: bool = True) -> Decision:
        if limited and self._limited and (self._limited_until is None or now < self._limited_until):
            return Decision(OFF, LIMIT)
        override = self.override
        if override is not None and override.ends is not None and now >= override.ends:
            override = None
        if override is not None and (not override.want.on or override.despite.issuperset(self._keep_off)):
            return Decision(override.want, OVERRIDE, (override.by,), number=override.number, last=override.number)
        if self._keep_off:
            return Decision(OFF, KEEP_OFF, tuple(name for name, _ in self._keep_off.values()))
        asks = {function: ask for function, ask in self._asks.items() if ask.live(now)}
        for function in self.order:
            if (decided := self._alone(function, asks)) is not None:
                return decided
        others = {function: ask for function, ask in asks.items() if function not in self.order}
        if (decided := self._together(others)) is not None:
            return decided
        waiting = tuple(name for name, knows in self._controllers.values() if not knows)
        if waiting:
            kept = self._kept
            if kept is not None and kept.live(now):
                return Decision(kept.want, WAITING, waiting, stays=kept.stays)
            return Decision(self.default or OFF, WAITING, waiting)
        if self._hand is not None:
            # On for a time is off afterwards, whatever the default state: that's what was asked
            want = self._hand.want if self._hand.live(now) else OFF
            number = self._hand.number
            return Decision(want, HAND, (self._hand.name,), number=number, last=number, stays=self._hand.stays)
        if self.default is not None:
            return Decision(self.default, DEFAULT)
        # Something that was asked for a time, or an override whose time is over, ends as off here too
        over = override is not self.override or any(not ask.live(now) for ask in self._asks.values())
        if self._ends_off or over:
            return Decision(OFF, DEFAULT)
        return Decision(self.is_at, DEFAULT, stays=True)

    def _alone(self, function: str, asks: dict[str, _Ask]) -> Decision | None:
        """What a Function in the order decides, or None when it leaves it to the next."""
        ask = asks.get(function)
        if ask is not None:
            return Decision(ask.want, ASKED, (ask.name,), number=ask.since, last=ask.number)
        name, knows = self._controllers.get(function, ("", False))
        return Decision(OFF, ASKED, (name,)) if knows else None

    def _together(self, asks: dict[str, _Ask]) -> Decision | None:
        """What the Functions that aren't in the order decide, or None when none of them has a say."""
        actions = {function: ask for function, ask in asks.items() if not ask.holds and not self._in(function)}
        # Off for a time comes before an "on" without an end that was asked for earlier
        off_since = max((ask.place for ask in actions.values() if not ask.want.on and not ask.endless), default=0)
        on = [
            ask
            for function, ask in asks.items()
            if ask.want.on and not (function in actions and ask.endless and ask.place < off_since)
        ]
        if on:
            highest = max((ask.want.amount for ask in on if ask.want.amount is not None), default=None)
            number, last = max(ask.since for ask in on), max(ask.number for ask in on)
            return Decision(Want(True, highest), ASKED, tuple(ask.name for ask in on), number=number, last=last)
        off = [ask.name for ask in asks.values() if not ask.want.on]
        off += [
            name
            for function, (name, knows) in self._controllers.items()
            if knows and function not in self.order and function not in asks
        ]
        number = max((ask.since for ask in asks.values()), default=0)
        last = max((ask.number for ask in asks.values()), default=0)
        return Decision(OFF, ASKED, tuple(off), number=number, last=last) if off else None

    def _in(self, function: str) -> bool:
        return function in self._controllers
