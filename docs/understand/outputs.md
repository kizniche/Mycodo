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

"In charge" are a PID, an On/Off Control and a Follow Function, for as long as they work. A Timer is only in charge while it asks for something.

## When one is to decide alone

Sometimes "on while any asks" is wrong. Say a tent has a good sensor and a cheap one as a backup, each with an On/Off Control for the same heater. The backup should only heat when the good one has failed. Then give them an order.

On the output's page, under **Which Function decides**, give a number to the ones that decide alone. Number 1 decides, on *and* off, while it works. When it fails, has no measurement, is paused or deactivated, the next one takes over. The ones without a number come after those that have one.

For the next one to take over when the sensor fails, number 1 has to let go: under **Without a measurement**, leave **Without one, the outputs** at **Go to their default state**. With a percentage it goes on deciding.

## Switching by hand

- __Nothing controls the output:__ **On** and **Off** switch it, and it stays so.
- __A Function controls it:__ the Function would switch it back a moment later. So Mycodo asks for how long, and calls it a __manual override__. The page shows until when, and who has it then. **Give back now** ends it.
- **Hold off** and **Hold on** switch it and keep it so, whatever asks for something else, until you release it. They're there while no Function controls the output. With one, the override is what you want.

An override or hold to *off* lasts over a restart of Mycodo: a pump you switched off to work on doesn't start by itself. One to *on* doesn't.

## What no one gets around

These settings of a channel count for everyone, by hand or not:

| Setting | What it does | Good for |
| --- | --- | --- |
| **Shortest time on**, **Shortest time off** | A change that comes too soon isn't made yet. | compressors, gas valves, relays |
| **Longest time on** | It goes off after that, whoever switched it on. You choose whether it rests for a while or stays off until you say so. | pumps, heaters, anything that floods or burns |
| **Never on together with** | The second one isn't switched on until the first is off, and longer if you say so. | heating and cooling, a motor's two directions |

What a Function or an override asks for isn't lost then: it's done as soon as it can be, and the output's page says what it waits for. When you switch *on* by hand what nothing controls, the page tells you why not yet, and you press again later. An *off* by hand is done by itself once the shortest time on is over.

## An output that doesn't obey

A plug that's out of reach, or a relay board that has come loose, can't be switched. The output then shows an error. An *off* that failed is tried again until it works, after a second at first and later every 30 seconds, and the page says that it should be off. What Mycodo asked for and what the device says it's at are kept apart, so you can see a difference.
