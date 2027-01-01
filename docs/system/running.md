# Starting, stopping and failing

A system that regulates something around the clock has to be judged by what it does when things go wrong and nobody is there. This page goes through those situations one at a time, so you can decide whether the settings of your devices are right for each of them.

## When Mycodo starts

1. Each output goes to its **Default state**, whatever state it was in before. Mycodo can't tell at this point how long the computer was off, and a pump that was running before a power outage shouldn't simply resume hours later. If an output shouldn't be switched at all, there's [Left as it is](../outputs/control.md#left-as-it-is).
2. The Inputs begin to measure.
3. The Functions start, and take control of their outputs.

Functions remember what they need in order to continue. A program resumes at the day it would have reached by now, unless it has [steps that wait for the measurement](../methods/waiting.md), which continue with the time they had left. A Timer knows when it last ran, and a PID that was stopped for less than ten minutes keeps the integral it had built up.

## The time of day

Most Raspberry Pis have no clock that keeps running while they're off. They start with the wrong time and correct it from the network, which usually takes less than a minute. A light schedule that ran in that minute could be hours off.

Functions that depend on the time of day therefore wait until the clock is correct, with their outputs in the default state and **Waiting until the clock is right** shown on their page. If the computer has no network connection, set its clock yourself and press **The clock is right**. If a Function shouldn't wait, disable **Wait until the clock is right** in its settings.

Everything else starts immediately, since a thermostat doesn't need to know what day it is.

When daylight saving time begins, a time that falls within the skipped hour takes place at the moment the clock jumps forward. When it ends, a time within the repeated hour takes place once, the first time around.

If Mycodo wasn't running at one of the times of an **At Set Times** Function, its Actions still run if that time was less than five minutes ago. You can extend this to as much as 12 hours, or have it skip any it missed.

## Sunrise and sunset

Mycodo calculates sunrise and sunset itself, without needing the internet. In an **At Set Times** Function, select **Sunrise** or **Sunset** and enter the latitude and longitude of the place whose sun it should follow. That's usually your own location, but it doesn't have to be: two lights can follow the sun of two different places at the same time, each with its own Function, if one of your terrariums is meant to be in Madagascar and the other in Arizona. The page of the Function shows when the sun rises and sets there today, by the clock of the computer Mycodo runs on, which is a good way to verify the coordinates. Two decimal places are sufficient, as this is accurate to about a kilometer and changes the time by only a few seconds.

Three more settings adjust the time:

- **Time offset** shifts it by a number of minutes, and is negative for before. -30 is half an hour before sunset.
- **Date offset** uses the sun of another day of the year. With 30, today's sunset occurs when it will in 30 days. With 182, a light in June follows the days of December. It goes by the sun rather than the clock, so if daylight saving time begins or ends between the two days, the time on the clock will be an hour off from the one that day has.
- **Zenith** is the angle between the sun and the point directly overhead at which it's considered to have risen or set. 0° is straight up and 90° is the horizon. A greater angle is earlier in the morning and later in the evening. For ordinary sunrise and sunset, leave it at 90.8°.

| Zenith | In the morning and in the evening | What it's like |
|---|---|---|
| 90.8° | sunrise and sunset | the upper edge of the sun is at the horizon |
| 96° | civil dawn and dusk | there's enough light to see what you're doing outside |
| 102° | nautical dawn and dusk | the horizon at sea can barely be made out |
| 108° | astronomical dawn and dusk | the sky is dark |

A time offset is always the same number of minutes, whereas a zenith is always the same height of the sun, and therefore about the same amount of daylight. The farther you are from the equator, the more the two differ. Between sunset and civil dusk there are some twenty minutes at the equator, but more than an hour and a half in Oslo in summer. For an outdoor light that should turn on once it's dark, civil or nautical dusk follows the seasons better than a fixed number of minutes after sunset. For a light that should be on *before* it gets dark, use a time before sunset: a time offset of -30, or more for a room that gets dark early. Select **Another** to enter an angle of your own, such as 84° for when the sun is still 6° above the horizon.

If you choose a place in another time zone, the Actions run at the moment the sun sets there. Sunset in Tokyo takes place in the morning in London.

The times are accurate to about a minute, assuming a flat horizon. If there's a hill to the west, the sun will disappear sooner. In the far north and south there are days when the sun doesn't rise or doesn't set, and in much of Europe and Canada the sun never gets as low as 108° in summer. On days when a time doesn't occur, it's skipped, and the page of the Function shows when the next one is.

## When a sensor fails

The Input shows an error and tries again at every period. Functions that use it continue with the last measurement for as long as it's considered valid, which is two minutes by default. After that they do what you've selected under **Without a measurement**, which is to set their outputs either to their default state or to a percentage of your choice. When the sensor works again, the Functions resume without intervention. [The age of a measurement](../inputs/measurements.md#the-age-of-a-measurement) explains this in more detail.

You don't have to look at a page to find out: Mycodo can [send you a message](../notifications.md) when a device stops working, and when it works again.

## When a Function fails

If a run fails, the Function tries again within a minute. A request it made earlier isn't extended in the meantime, so a relay that was supposed to be on for 9 seconds isn't on for longer than that. If it fails twice in a row, all of its requests end, and its outputs go to their default state, or to whatever other Functions request.

## When you stop or update Mycodo

The Functions stop first, without switching anything. Each output is then set to the state selected under **When Mycodo stops**, which can be off, on, or left as it is. One that you hold off stays off, and so does one that a [Rule](../functions/rules.md) keeps off. [What happens during an update](updating.md) describes the rest.

## When Mycodo crashes

The operating system notices, sets the outputs in the same way as if you had stopped Mycodo, and starts it again after a few seconds. It also notices if Mycodo is still running but no longer responding.

## During a power outage

Software can't switch anything without power, so what an output does is determined by how it's wired. Most relays return to off. The critical moment is when the power comes back: some relay boards turn on for the seconds it takes Mycodo to start, because until then nothing sets the level of their pin. You can have the computer set the pin much earlier, as part of starting up. For a relay that's off when its pin is high, that's:

```bash
sudo mycodo-admin hardware pin GPIO17 --boot high
```

This takes effect the next time the computer is restarted. It's described with the other [mycodo-admin commands](../reference/mycodo-admin.md).

## When the network or InfluxDB is unavailable

Mycodo continues to measure and regulate. Measurements are kept until InfluxDB is available again, and are then written to it. Only devices that are reached over the network, such as a Kasa plug or a sensor that publishes to MQTT, are unavailable until the network returns.
