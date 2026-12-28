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

## What isn't stored

- __A value that a sensor can't have measured.__ A sensor that's made for -40 to 125 °C and says 4095 has failed to measure. That's an error and not a value.
- __A value whose time isn't known__, such as an old message that an MQTT broker kept.
- __A measurement you've turned off__ under **Recorded**. Nothing can use it then, so look at **Used by** first.

## Where they are

Measurements are in InfluxDB, a database made for values over time. If it can't be reached, Mycodo keeps them and writes them later, also over a restart of Mycodo. What you set up, such as devices and methods, is in a file of Mycodo's own.
