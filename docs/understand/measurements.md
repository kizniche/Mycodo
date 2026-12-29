# Measurements and units

A device records *measurements*: an HTU21D has four, a PID has its setpoint and how much it asks of its outputs. Another device chooses one of them by name, such as "Tent sensor: Temperature".

## The unit you see and the unit that's stored

Nearly every kind of measurement is stored in one unit, and shown in the one you like. A temperature is stored in °C. When you choose °F under **Shown in**, every page shows °F, and what you type for a setpoint is taken as °F too. Nothing that's stored changes, so you can go back at any time.

[All kinds and units](../reference/units.md).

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
