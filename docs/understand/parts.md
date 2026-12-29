# What the parts are for

Everything you set up in Mycodo is one of three kinds of device. Two more things belong to them.

| | What it does | Examples |
| --- | --- | --- |
| **Input** | Reads something and records it | a temperature sensor, a door contact, a value from MQTT |
| **Output** | Switches something | a relay, a dimmer, a smart plug, a pump |
| **Function** | Makes things happen by itself | hold a temperature, follow the time of day, water every six hours |
| **Action** | One thing a Function does when its time comes | switch an output, wait, write in the log |
| **Method** | A value that changes over time, for a Function to follow | day and night temperature, the phases of a grow |

## Why it's split up like this

A sensor doesn't know about the heater, and the heater doesn't know about the sensor. Only the Function knows both. That's what makes it easy to change one thing at a time:

- The sensor breaks, and you put in another make. You add its Input, choose its temperature in the Function, and leave the rest as it is.
- Two Functions can use one sensor. One heats by it, another writes in the log when it's too warm.
- Two Functions can use one output. A fan runs when it's too warm *or* too humid. [What happens when they disagree](outputs.md).

## Which Function for what

| You want to | Use |
| --- | --- |
| Hold something roughly, with something that shouldn't switch often: a fridge, a room | [Bang-Bang Control](../reference/functions/bang_bang.md) |
| Hold something closely: a tent, a tank | [PID](../reference/functions/pid.md) |
| Have a light, a fan or a pump follow the clock | [Follow](../reference/functions/follow.md), with a schedule |
| Have a fan turn faster the warmer it gets | [Follow](../reference/functions/follow.md), with a measurement |
| Do something at 8:00, or half an hour before sunset | [At Set Times](../reference/functions/at_time.md), with Actions |
| Do something every so often | [Timer](../reference/functions/timer.md), with Actions |
| Do several things in turn when you press a button | [Run Actions](../reference/functions/run_actions.md) |
| Go through phases, day by day | [Run a Program](../reference/functions/run_program.md) |

Bang-Bang Control, PID and Follow *keep* something as it should be. They look again and again, and put right what changed. At Set Times, Timer, Run Actions and Run a Program *do* something at a moment, and then they're done with it until the next time. When you can choose, take one that keeps: after a power cut, or when someone has switched the light by hand, it puts itself right.

## Actions

At Set Times, a Timer, Run Actions and Run a Program do nothing by themselves: you add Actions to them, and they run one after the other. Each waits for the one before it, so "pump on for 60 seconds", "wait 300 seconds", "second pump on for 60 seconds" is a list of three.

An Action is inactive when you add it, like a device, so that it can't run before it's set up. Activate each one, and then its Function.

An Input can have Actions too. They run with every measurement it stores.
