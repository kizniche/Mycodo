# How the parts work together

Everything you add to Mycodo is an Input, an Output, or a Function. Actions and methods aren't devices of their own, but belong to the devices that use them.

| | Purpose | Examples |
| --- | --- | --- |
| **Input** | Acquires measurements and stores them | a temperature sensor, a door contact, a value from MQTT |
| **Output** | Acts on the environment | a relay, a dimmer, a smart plug, a pump |
| **Function** | Decides what the Outputs do, and when | regulate a temperature, follow the time of day, water every six hours |
| **Action** | A single thing that's done when a Function runs | switch an output, wait, write to the log |
| **Method** | A value that changes over time, for a Function to follow | a day and night temperature, the phases of a grow |

## Why they're separate

A sensor has no knowledge of the heater, and the heater has none of the sensor. Only the Function that couples them knows about both, which has a few practical consequences:

- If a sensor fails and you replace it with a different model, you add an Input for the new one and select its temperature in the Function. Everything else in your configuration remains as it was.
- One sensor can be used by any number of Functions. While one uses the temperature to control a heater, another can use it to write to the log when it gets too hot.
- One output can also be used by several Functions, such as an exhaust fan that has to run when it's too hot *or* too humid. Mycodo has rules for the case that [they don't agree](../outputs/control.md).

## Where to go from here

- [Inputs](../inputs/index.md), [Outputs](../outputs/index.md), and [Functions](../functions/index.md) each have a section of this manual, which begins with how to add one and which of them to use for what.
- [Actions](../functions/actions.md) are part of the Functions, and [Methods](../methods/index.md) have a section of their own.
- A [Blueprint](../blueprints/index.md) adds all the parts of something in one go. It's also a good way to see how they're put together.
