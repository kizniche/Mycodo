# Starting, stopping and failing

Mycodo looks after things while nobody watches. This page says what it does when something goes wrong.

## When Mycodo starts

1. Every output goes to its **Default state**, whatever it was at before. How long the computer was off isn't known at first, and a pump that was on an hour ago shouldn't just go on. For an output that shouldn't be switched then, there's [Left as it is](outputs.md#left-as-it-is).
2. The Inputs begin to measure.
3. The Functions begin, and take over their outputs.

What counts on is kept: a program goes on at the day it's at by now, a Timer knows when it ran last, and a PID that was stopped for less than ten minutes keeps what it had learned.

## The time of day

Some computers, most Raspberry Pis among them, have no clock that runs while they're off. They start with a wrong time and learn the right one from the network, usually within a minute.

What goes by the time of day waits for that, with its outputs at their default state. Its page says **Waiting until the clock is right**. If the computer has no network, set its clock and then press **The clock is right**. Each of these Functions has the setting **Wait until the clock is right**, for one that shouldn't wait.

Everything else begins at once. A thermostat doesn't need to know the date.

When the clocks change, a time in the hour that's skipped comes as they jump, and one in the hour that's repeated comes once, the first time.

If Mycodo was off at one of the times of an **At Set Times** Function, its Actions still run when that's less than five minutes ago. You can make that longer, up to 12 hours, or leave out all that were missed.

## Sunrise and sunset

Mycodo works them out itself, without the internet. In an **At Set Times** Function, choose **Sunrise** or **Sunset** and enter the latitude and the longitude of the place whose sun it goes by. That's usually where you are, and it doesn't have to be: two lights can follow the sun of two different places at the same time, each with a Function of its own. The Function's page shows when the sun rises and sets there today, by the clock of the computer Mycodo runs on, so you see whether the coordinates are right. Two digits after the point are enough: that's within a kilometer or so, and the sun's times change by seconds over that.

Three more settings change the moment:

- **Time offset**: minutes after it, or with a minus before it. -30 is half an hour before sunset.
- **Date offset**: the sun of another day of the year. With 30, today's sunset comes as it is 30 days from now. With 182, a light in June follows the days of December. It goes by the sun and not by the clock: when the clocks change between the two days, the time on the clock is an hour off the one that day has.
- **Zenith**: how low the sun is when it counts as risen or set. It's the angle between straight up and the sun: 0° is overhead and 90° is the horizon. A larger one is later in the evening and earlier in the morning. Leave it at 90.8° for the sunrise and sunset you know.

| Zenith | In the morning and in the evening | What it's like |
|---|---|---|
| 90.8° | sunrise and sunset | the sun's upper edge is on the horizon |
| 96° | civil dawn and dusk | light enough outside to see what you do |
| 102° | nautical dawn and dusk | the horizon at sea can just be seen |
| 108° | astronomical dawn and dusk | the sky is dark |

A time offset is always the same number of minutes, and a zenith is always the same height of the sun, so about the same daylight. The two differ most far from the equator: between sunset and civil dusk lie some twenty minutes at the equator, and in summer in Oslo more than an hour and a half. So for a light outside that's to go on once it's dark, civil or nautical dusk follows the seasons better than a number of minutes after sunset. A light that's to be on before it gets dark needs a moment before sunset: a time offset of -30, or more where it's dark inside earlier. With **Another** you enter an angle of your own: 84° is when the sun is still 6° above the horizon.

A place in another time zone has its sunset while it's another time where you are. The Actions run at that very moment: at the sunset of Tokyo it's morning in London.

The times are right to about a minute, for a flat horizon. Behind a hill the sun is gone earlier. In the far north and south there are days on which the sun doesn't rise or doesn't set, and in summer it doesn't get as dark as 108° in much of Europe and Canada. A time that goes by it is left out on those days, and the Function's page says when the next one is.

## When a sensor stops

Its Input shows an error and tries again at each period. The Functions that use it go on with the last value for as long as it counts, two minutes at first, and then do what you chose under **Without a measurement**: their outputs go to their default state, or to a percentage you set. When the sensor is back, they go on by themselves. [More about a value's age](measurements.md).

## When a Function fails

If one run fails, it's tried again within a minute. What it asked for may end until then: a relay that was to be on for 9 seconds isn't on for longer. If it fails twice in a row, everything it asked for ends, and its outputs are at their default state or with whoever else asks for them.

## When you stop or update Mycodo

The Functions stop first, without switching anything. Then each output goes to what you chose under **When Mycodo stops**: off, on, or left as it is. One that you hold off stays off. [What happens during an update](updating.md).

## When Mycodo itself crashes

The system notices, sets the outputs as if you had stopped Mycodo, and starts it again some seconds later. It notices too when Mycodo is running but no longer does anything.

## In a power cut

Nobody can switch anything then. What an output does is up to how it's wired: most relays fall back to off. When the power is back, some relay boards switch on for the seconds until Mycodo runs, since their pin isn't at a level yet. `sudo mycodo-admin hardware pin GPIO17 --boot high` has the computer set the pin long before that, here for a relay that's off at high. It counts from the next restart of the computer. [The command](../reference/mycodo-admin.md).

## When the network or InfluxDB is away

Mycodo goes on measuring and switching. Measurements are kept, and written when InfluxDB is back. Only what's reached over the network, such as a Kasa plug or a sensor over MQTT, is missing until then.
