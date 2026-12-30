# Measurements and units

A device records *measurements*: an HTU21D has four, a PID has its setpoint and how much it asks of its outputs. Another device chooses one of them by name, such as "Tent sensor: Temperature".

## The unit you see and the unit that's stored

Nearly every kind of measurement is stored in one unit, and shown in the one you like. A temperature is stored in °C. When you choose °F under **Shown in**, every page shows °F, and what you type for a setpoint is taken as °F too. Nothing that's stored changes, so you can go back at any time.

[All kinds and units](../reference/units.md).

## Rescaling

An analog sensor doesn't report a pH or a water level. It reports volts, and only you know what they mean. Press **Rescale** beside a measurement on its Input's page, and choose a **Rescale Method**:

- **Linear** takes two points. A pressure sensor with 0.5 V at 0 psi and 4.5 V at 100 psi has **Unscaled Unit Min** 0.5, **Unscaled Unit Max** 4.5, **Rescaled Unit Min** 0 and **Rescaled Unit Max** 100. At 2.5 V, 50 psi are recorded. The line goes on beyond the two points, so 0.4 V are -2.5 psi. **Invert Scale** swaps the two rescaled values, for a sensor that reports less the more there is.
- **Equation** takes a formula, in which x is what the sensor reports: `(x - 2.5) * -5.7 + 7`. Use it for a sensor whose curve isn't a line, or to correct one that's always 0.3 °C too high: `x - 0.3`.

Then choose what the result is and its unit, under **Rescaled Measurement** and **Rescaled Unit**. From then on everything goes by the rescaled value: graphs, setpoints, and Functions. What was recorded before stays as it was. If a Function already uses the measurement, Mycodo doesn't turn it into another kind, because a setpoint of 2.5 V would become a setpoint of 2.5 psi. Choose another measurement there first.

The duty cycle of an output can be recorded inverted, for a dimmer that's fully on at 0 %. That's in the channel's settings, under **Record the duty cycle inverted**.

## Values out of a message

Devices on MQTT, and LoRaWAN nodes on The Things Network, often send several values in one message, as JSON:

```json
{"battery": 3.1, "sensors": [{"id": "roof", "t": 21.4}, {"id": "cellar", "t": 14.9}]}
```

A **JMESPATH Expression** says which one you mean. For most messages that's only a name, and it can do a good deal more:

| Expression | Finds |
| --- | --- |
| `battery` | 3.1 |
| `sensors[0].t` | 21.4, of the first in the list |
| `sensors[?id=='cellar'].t | [0]` | 14.9, of the one with that name, wherever it is in the list |
| `max(sensors[].t)` | 21.4, the highest of all |

A name inside another one with characters other than letters, digits and `_` is put in double quotes: `air."pm2.5"`. You can try an expression with a message of your own at [jmespath.org](https://jmespath.org), where all of it is explained.

## Something that has to run first

Some sensors need a hand before they measure: a pump that brings fresh water to the probe, or a fan that draws air past it. Under **Pre Output**, choose that output on the Input's page. **Pre Out Duration** is how long it's on before each measurement. With **Pre During Measure** ticked it stays on until the measurement is done, which is what you want for a fan. Otherwise it goes off first, and the water has settled. Don't switch the sensor's own power this way: most sensors are set up once, when the Input starts, and forget that when their power goes.

If two Inputs share a pump, they take turns. If the output can't be switched on, because someone holds it off for example, nothing is measured and the Input says why: a pH of the water that has been standing in the pipe since last night isn't the pH of your reservoir. An output that something else has on stays on afterwards.

## A value has an age

A sensor that breaks leaves its last value behind. If a Function went on using it, a heater could stay on for days by a temperature from last week. So Mycodo always asks how old a value is:

- __On the pages__, a value that should have been followed by a newer one is marked as old. For an Input that measures every 15 seconds that's after a bit more than 30.
- __In a Function__, you say how old a value may be. **A measurement counts for** is 120 seconds at first. After that the Function does what you chose for having none, such as putting its outputs to their default state.

Make that time longer than the Input's period. With an Input that measures every 5 minutes and these 120 seconds, its Function would have nothing to go by for 3 of every 5 minutes. 600 seconds are right for it: that also gets over one measurement that failed.

A switch or a door contact is different. It's stored when it changes, and "closed since yesterday" isn't old: it holds for as long as its Input runs.

## Values that arrive after they were measured

Not every value reaches Mycodo at the moment it's measured. A LoRaWAN sensor sends its readings by radio to The Things Network, which keeps them until they're collected, and a Tasmota plug puts the time of a reading into its message. Mycodo stores such a value at the time that came with it, not the time it was collected. If your internet connection drops for an evening, **The Things Network: values of a device** asks for everything since the last message it has, and the graph is filled in as if nothing had happened, provided that the network still has the messages: the free one keeps them for a day or two.

Values that turn up late are only recorded. The Input's Actions, and Functions that run when a measurement changes, get the newest one and none of those before it, so a pump isn't switched because of what the soil was like last night.

Bear this in mind before you control something with such a sensor. A node that reports every 20 minutes gives a heater nothing to react to in between, and nothing at all while the connection is down. **A measurement counts for** has to be longer than the time between two messages plus the time between two requests, and what's right for your setup when it runs out is worth deciding deliberately.

## What isn't stored

- __A value that a sensor can't have measured.__ A sensor that's made for -40 to 125 °C and says 4095 has failed to measure. That's an error and not a value.
- __A value whose time isn't known__, such as an old message that an MQTT broker kept.
- __A measurement you've turned off__ under **Recorded**. Nothing can use it then, so look at **Used by** first.

## Where they are

Measurements are in InfluxDB, a database made for values over time. If it can't be reached, Mycodo keeps them and writes them later, also over a restart of Mycodo. What you set up, such as devices and methods, is in a file of Mycodo's own.
