# Who decides about an output

You can switch an output by hand, several Functions can use it, and it has limits of its own. This page says who wins.

## Functions ask, Mycodo decides

A Function doesn't switch an output. It *asks* for it: "on", "at 40 %", "on for 60 seconds". Mycodo takes together what everyone asks and sets the output.

| What's asked | What happens |
| --- | --- |
| Several want something on or off | It's on while any of them asks for on. |
| Several want a duty cycle | It gets the highest one. |
| Several Actions want something "until something switches it" | The last one counts, also when it says "off". |
| Nobody asks, and a Function that holds or follows something is in charge of it | It's off. |
| Nobody asks, and nobody is in charge | Its **Default state**. |

An example: a fan is used by a Function against heat and by one against humidity. It's warm enough, but too humid: the fan runs. Neither has to know about the other.

"In charge" are a PID, a Bang-Bang Control and a Follow Function, for as long as they work. A Timer is only in charge while it asks for something.

## Left as it is

**Default state** can also be **Left as it is**. Starting Mycodo then switches nothing: a light that was on before an update is still on after it, provided that **When Mycodo stops** leaves it alone as well. Mycodo asks the device what it's at. One that can't say has an unknown state until something switches it.

From then on it stays as you or an Action switched it. There's one exception, on purpose. It goes *off* after something that was meant to end:

- a time it was on for, or a manual override. The end is remembered, so this also works if Mycodo is updated or the power fails in between: the output goes off at that time, or as soon as Mycodo runs again.
- a Function that was in charge, once it's deactivated or fails, or has had nothing to go by for a minute after Mycodo started

So a heater doesn't stay on because the thermostat that switched it on is gone. A GPIO pin has the choice only if it can be read back, since a pin is reset when the computer starts.

## A device that misses a command

A relay on a pin does what it's told. A plug on Wi-Fi can miss a command, and Mycodo then believes something that isn't so. With **Force Command** ticked in a channel's settings, what a Function or an Action asks for is sent each time, although the output should be at it already. It's ticked from the beginning for outputs on the network, over Bluetooth and for linked outputs. What you switch by hand is always sent.

## When one is to decide alone

Sometimes "on while any asks" is wrong. Say a tent has a good sensor and a cheap one as a backup, each with a Bang-Bang Control for the same heater. The backup should only heat when the good one has failed. Then give them an order.

On the output's page, under **Which Function decides**, give a number to the ones that decide alone. Number 1 decides, on *and* off, while it works. When it fails, has no measurement, is paused or deactivated, the next one takes over. The ones without a number come after those that have one.

For the next one to take over when the sensor fails, number 1 has to let go: under **Without a measurement**, leave **Without one, the outputs** at **Go to their default state**. With a percentage it goes on deciding.

## Switching by hand

- __Nothing controls the output:__ **On** and **Off** switch it, and it stays so.
- __A Function controls it:__ the Function would switch it back a moment later. So Mycodo asks for how long, and calls it a __manual override__. The page shows until when, and who has it then. **Give back now** ends it.
- **Hold off** and **Hold on** switch it and keep it so, whatever asks for something else, until you release it. They're there while no Function controls the output. With one, the override is what you want.

An override or hold to *off* lasts over a restart of Mycodo: a pump you switched off to work on doesn't start by itself, not even if **When Mycodo stops** is set to **On**. One to *on* doesn't last.

## Several outputs as one

Four lights that always go on and off together don't need four Actions. The Output **Linked outputs** has one channel that switches all of its list. By hand, in a schedule or from a button, you use that one.

- **Invert** is for the one that does the opposite: three lights go on, and the fourth goes off. Two that are **Never on together with** each other can be in one list that way, like a motor's two directions. If you set a wait between them, press again once it's over.
- An output of the list can still be switched by itself. The linked one then shows what follows from it: under **It's on when** you choose whether that takes any of them, all of them, or the first.
- One that you switched off by itself stays off. The next request for the linked one, like a schedule's at sunset or an **On** by hand, switches on all that aren't.
- One that doesn't answer, is held, or is controlled by a Function doesn't keep the others from it. The linked output's page names it and says why. While a Function or an override still asks for it, that one is tried again: every 30 seconds, or as soon as its shortest time off is over.
- One whose own Output starts later, such as a plug you activate in the evening, gets what a Function or an override still asks of the linked one. If you had switched the linked one by hand, it starts at its own default state.
- With **On for that long**, a timer or a longest time on, all of them go off at the end, also one that was switched on by itself meanwhile.

**Hold off** and the limits of a linked output only count for what goes through it. Holding "All pumps" off doesn't keep a schedule from switching one of those pumps. If you work on a pump, hold that pump off. While "All pumps" is held off, or overridden to off, its pumps also stay off when Mycodo stops and starts, whatever is set for them. One with **Invert** starts at its own when it's a hold. An override switches it on.

When a Function controls the linked output and you switch its lights one by one until it counts as the opposite of what the Function wants, all of them are switched back after 30 seconds. To have it your way for longer, override the linked output, or hold the light you mean.

One that you take out of the list stays as it is, also when it was switched on for a time. Starting a linked output switches nothing, and neither does Mycodo's start: each output has its own **Default state**. When you deactivate it, its outputs go to what's set under **When it's deactivated**. A linked output can be in the list of another one, but not in a circle.

For a button that switches between on and off, an Action **Output** has **Toggle: on if it's off, off if it's on**.

## What no one gets around

These settings of a channel count for everyone who switches that channel, by hand or not:

| Setting | What it does | Good for |
| --- | --- | --- |
| **Shortest time on**, **Shortest time off** | A change that comes too soon isn't made yet. | compressors, gas valves, relays |
| **Longest time on** | It goes off after that, whoever switched it on. You choose whether it rests for a while or stays off until you say so. | pumps, heaters, anything that floods or burns |
| **Never on together with** | The second one isn't switched on until the first is off, and longer if you say so. | heating and cooling, a motor's two directions |

What a Function or an override asks for isn't lost then: it's done as soon as it can be, and the output's page says what it waits for. When you switch *on* by hand what nothing controls, the page tells you why not yet, and you press again later. An *off* by hand is done by itself once the shortest time on is over.

## An output that doesn't obey

A plug that's out of reach, or a relay board that has come loose, can't be switched. The output then shows an error. An *off* that failed is tried again until it works, after a second at first and later every 30 seconds, and the page says that it should be off. What Mycodo asked for and what the device says it's at are kept apart, so you can see a difference.
