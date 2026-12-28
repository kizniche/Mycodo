# What Mycodo is

Mycodo watches over a place and keeps it the way you want it: a grow tent at 24 °C, a tank at pH 5.8, lights that follow the time of day, a fridge that ferments a beer. It runs on a small computer such as a Raspberry Pi, next to what it looks after. You set it up and watch it in a browser.

![A sensor is read by an Input, a Function decides, and an Output switches the heater](images/parts.svg)

- An **Input** reads something and records it, such as the temperature of a sensor.
- An **Output** switches something, such as a relay with a heater on it.
- A **Function** goes between them. It looks at what the Input measured and asks the Output for what's needed.

Nearly everything you do with Mycodo is adding one of these three, setting it up, and activating it.

## What it can do

- __Measure__, and keep every value with its time.
- __Hold something at a value__: a temperature, a humidity, a level. [How that works](understand/holding.md).
- __Follow the clock__: lights by day, a colder night, a season. [How that works](understand/methods.md).
- __Run a program__: the phases of a grow, an incubation, day by day.
- __Do things in turn__: water for a minute every six hours, one pump after the other.
- __Be asked by other programs__, through [its API](reference/api.md).

It keeps going without a browser open, and after a power cut it goes on where it should.

## Where to begin

1. [Install Mycodo](start/install.md).
2. Look around [the pages](start/pages.md).
3. Set up [your first sensor](start/first-sensor.md). It needs no hardware.
4. Switch [your first output](start/first-output.md).
5. Let the one follow the other: [your first automation](start/first-automation.md).

If you'd rather understand it first, begin with [what the parts are for](understand/parts.md).
