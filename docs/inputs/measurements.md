# Measurements and units

A device records one or more *measurements*. An HTU21D has four, while a PID records its setpoint and how much it requests of its outputs. Every measurement can be used by other devices, which refer to it by name, such as "Tent sensor: Temperature".

## Stored units and displayed units

Almost every kind of measurement is stored in one particular unit, and displayed in the unit you prefer. Temperatures, for example, are always stored in °C. If you select °F under **Shown in**, every page displays that temperature in °F, and the setpoints you enter for it are in °F as well. Since the stored values aren't affected, you can change it as often as you like without disturbing your history.

Lengths of time and amounts of data are the exception, since no single unit suits them: a computer has been running for 40 seconds or for 40 days. They're set to **Automatic, by how large it is**, which writes them as "1 d 1 h 36 min" or "4.34 GB". Select a unit if you want them all in hours, for example.

All of the [kinds of measurement and their units](../reference/units.md) have a page of their own.

## Rescaling

An analog sensor doesn't report a pH or a water level. It reports a voltage, and it's up to you to know what that voltage means. The **Rescale** link beside each measurement of an Input converts what the device reports before it's stored, with one of two choices for the **Rescale Method**:

- **Linear** converts using two known points, which is how the output of most industrial sensors is specified. For a pressure transducer that outputs 0.5 V at 0 psi and 4.5 V at 100 psi, set **Unscaled Unit Min** to 0.5, **Unscaled Unit Max** to 4.5, **Rescaled Unit Min** to 0, and **Rescaled Unit Max** to 100. A reading of 2.5 V is then recorded as 50 psi. Readings outside of the two points are converted along the same line, so 0.4 V becomes -2.5 psi. **Invert Scale** swaps the two rescaled values, for a sensor whose voltage falls as the level rises.
- **Equation** converts with a formula of your own, in which x is the value the device reports. For a pH probe that might be `(x - 2.5) * -5.7 + 7`. It's also the simplest way to correct a sensor that consistently reads 0.3 °C too high: `x - 0.3`.

Then select what the result represents, under **Rescaled Measurement** and **Rescaled Unit**. From that point on, everything in Mycodo uses the rescaled value, including graphs, setpoints, and Functions. Values that were recorded earlier aren't converted.

A measurement that's already used by a Function can't be turned into a different kind of measurement, because the setpoint in that Function would silently change its meaning, from 2.5 V to 2.5 psi for instance. Select a different measurement in the Function first.

Related to this, the duty cycle of an output can be recorded inverted, for a dimmer that's at full brightness at 0 %. This is the setting **Record the duty cycle inverted** of the channel.

For analog pH and EC probes on an ADS1115, there's an Input that does more than this: [ADS1115: Generic Analog pH/EC](../reference/inputs/analog_ph_ec.md). You calibrate it with the probe in two solutions, and it corrects for the temperature of the water.

## Selecting a value from a message

Devices that publish to MQTT, and LoRaWAN nodes on The Things Network, commonly send several values in one message, formatted as JSON:

```json
{"battery": 3.1, "sensors": [{"id": "roof", "t": 21.4}, {"id": "cellar", "t": 14.9}]}
```

A **JMESPATH Expression** specifies which of them to record. For most messages this is nothing more than the name of the value, but [JMESPath](https://jmespath.org) is a complete query language, so there's little it can't reach:

| Expression | Result |
| --- | --- |
| `battery` | 3.1 |
| `sensors[0].t` | 21.4, from the first entry of the list |
| `sensors[?id=='cellar'].t | [0]` | 14.9, from the entry with this name, regardless of its position |
| `max(sensors[].t)` | 21.4, the highest value in the list |

If a name in a longer expression contains characters other than letters, digits, and underscores, enclose it in double quotes: `air."pm2.5"`, or `"soil-temp".value`. A name that stands alone doesn't need them. The JMESPath website has a tutorial, and lets you try an expression on a message of your own.

## Preparing a measurement

Some sensors need something to happen before they can measure: a pump has to bring fresh water to the probe, or a fan has to draw air past it. Select that output under **Pre Output** on the page of the Input, and it's turned on before every measurement for as long as you set under **Pre Out Duration**. **Pre During Measure** determines whether it stays on until the measurement has been taken, as a fan should, or is turned off first, which gives the water a moment to become still. It isn't meant for the power of the sensor itself: most sensors are configured once, when the Input starts, and lose that configuration with their power.

Inputs that share the same pump take turns using it. If the output can't be turned on, because it's held off for example, the Input doesn't measure and gives the reason, since the pH of water that's been sitting in a pipe since yesterday says nothing about your reservoir. If something else had already turned the output on, it remains on afterwards.

## The age of a measurement

A sensor that fails leaves its last measurement behind in the database. If a Function continued to act on it, a heater could run for days based on a temperature from last week. For this reason, Mycodo always considers how old a measurement is:

- __In the web interface__, a measurement is marked as old once the next one is overdue. For an Input that measures every 15 seconds, that's after a little more than 30.
- __In a Function__, you determine how old a measurement may be, with **A measurement counts for**. It's 120 seconds by default. Once the measurement is older than that, the Function does whatever you've selected for having none, such as setting its outputs to their default state.

Make sure that this time is longer than the period of the Input. If an Input measures every 5 minutes, and the Function only accepts measurements of the last 120 seconds, it'll have nothing to work with for 3 out of every 5 minutes. 600 seconds would be a better choice in this case, since it also bridges a single failed measurement.

Switches and door contacts are treated differently, because their state is only stored when it changes. A door that's been closed since yesterday isn't an old measurement, and remains valid for as long as its Input is running.

## Measurements that arrive late

Not every value reaches Mycodo the moment it's measured. A LoRaWAN sensor sends its readings by radio to The Things Network, which keeps them until they're collected, and a Tasmota plug includes the time of each reading in its message. Mycodo stores these values with the time they were measured, not the time they arrived. If your internet connection fails for an evening, **The Things Network: values of a device** requests everything since the last message it received, and the gap in your graph is filled in as if nothing had happened, provided that the network still has the messages. The free tier keeps them for a day or two.

Late values are only recorded. The Actions of the Input, and any Functions that run when a measurement changes, receive the newest one and none of those before it, so that a pump isn't switched because of how dry the soil was last night.

Keep this in mind before you use such a sensor for control. A node that reports every 20 minutes gives a heater nothing to respond to in between, and nothing at all while the connection is down. **A measurement counts for** has to be longer than the time between two messages plus the time between two requests, and it's worth deciding deliberately what should happen in your setup when it runs out.

## What isn't recorded

- __Values outside of the sensor's range.__ If a sensor with a range of -40 to 125 °C reports 4095, it has failed to measure, and Mycodo treats this as an error rather than a value.
- __Values without a known time__, such as an old message that was retained by an MQTT broker.
- __Measurements you've turned off__ under **Recorded**. No other device can use them then, so check **Used by** first.

## Where measurements are stored

Measurements are stored in InfluxDB, a database designed for time-series data. If InfluxDB can't be reached, Mycodo holds on to them, even through a restart, and writes them once it's available again. Your configuration, including devices and methods, is stored separately in a file of Mycodo's own.
