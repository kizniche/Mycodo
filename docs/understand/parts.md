# What the parts are for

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
- One output can also be used by several Functions, such as an exhaust fan that has to run when it's too hot *or* too humid. Mycodo has rules for the case that [they don't agree](outputs.md).

## Selecting a Function

| What you want to do | Function |
| --- | --- |
| Regulate within a couple of degrees, with a device that shouldn't switch often, such as a fridge or the heating of a room | [Bang-Bang Control](../reference/functions/bang_bang.md) |
| Regulate closely, such as a grow tent or a sous-vide bath | [PID](../reference/functions/pid.md) |
| Run a light, a fan, or a pump by the time of day | [Follow](../reference/functions/follow.md), with a schedule |
| Set the speed of a fan according to the temperature | [Follow](../reference/functions/follow.md), with a measurement |
| Do something at 8:00, or half an hour before sunset | [At Set Times](../reference/functions/at_time.md), with Actions |
| Do something at an interval | [Timer](../reference/functions/timer.md), with Actions |
| Keep a pump off while the tank is empty, or run a fan for as long as the light is on | [Rule](../reference/functions/rule.md), explained under [Rules](rules.md) |
| Get a message when something has been too warm for a while | [Rule](../reference/functions/rule.md), with an Action |
| Do several things in sequence at the press of a button | [Run Actions](../reference/functions/run_actions.md) |
| Progress through phases that last days or weeks | [Run a Program](../reference/functions/run_program.md) |

There's a difference among these that's easy to overlook. Bang-Bang Control, PID, and Follow continuously maintain a state: they check it over and over, and correct whatever has changed. So does a Rule with the outputs in its list. At Set Times, Timer, Run Actions, and Run a Program do something at a particular moment and are then finished until the next one. If your light could be controlled either way, choose the kind that maintains it. After a power outage at noon, a Follow Function turns the light back on because it's daytime, whereas an Action that ran at 6:00 won't run again until tomorrow.

## Actions

At Set Times, Timer, Run Actions, Run a Program, and Rule determine *when* something happens, and the Actions you add to them determine *what*. They run in order, each one waiting for the one before it to finish. To run two pumps with a pause in between, you'd add three Actions: turn on the first pump for 60 seconds, wait 300 seconds, and turn on the second pump for 60 seconds.

An Action is inactive when it's added, just like a device, so that it can't run before it's been configured. Activate each of the Actions, and then the Function they belong to.

Inputs can have Actions as well, which run each time a measurement is stored.

An Action doesn't have to switch anything. It can also write a line to the log or [send you a message](notifications.md#a-message-from-a-function).
