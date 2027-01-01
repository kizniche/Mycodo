# What Mycodo is

Mycodo is an open-source environmental monitoring and regulation system, built to run on single-board computers such as the [Raspberry Pi](https://www.raspberrypi.org). It acquires measurements from sensors, stores them, and uses them to control the devices that change the conditions around those sensors: heaters, humidifiers, fans, pumps, valves, and lights. Everything is configured and monitored through a web interface, from any browser on your network.

It was originally developed to cultivate edible mushrooms, a crop that needs high humidity, a steady temperature, and a supply of fresh air, where providing one of them tends to disturb the other two. It has grown to do much more since then. Mycodo has run a [hydroponic system](https://kylegabriel.com/projects/2020/06/automated-hydroponic-system-build.html), kept an underground [artificial bat cave](https://kylegabriel.com/projects/2015/10/artificial-bat-cave.html) humid, regulated a [honey bee apiary](https://kylegabriel.com/projects/2015/12/environmentally-controlled-apiary.html), cooked [sous-vide](https://hackaday.io/project/11997-mycodo-environmental-regulation-system/log/45733-sous-vide-pid-tuning-and-the-unexpected-electrical-fire), and lowered the humidity from 90 % to 50 % over the course of four weeks to acclimatize micropropagated American chestnut plantlets from the laboratory to outdoor conditions. Others use it to age cheese, cure meat, ferment beer, and incubate eggs.

What these have in common is a condition that has to be measured, compared with what it should be, and corrected, again and again, for days or months at a time.

## How it works

![A sensor is read by an Input, a Function decides, and an Output switches the heater](images/parts.svg)

A Mycodo system is made of three kinds of parts.

An **Input** acquires measurements. They typically come from a sensor, but can also be the state of a GPIO pin, a value published to an MQTT broker, or the readings of a LoRaWAN node on The Things Network. Each measurement is stored with its time in InfluxDB, a time-series database.

An **Output** acts on the environment. It may switch a relay on a GPIO pin, generate a PWM signal that sets the speed of a fan or the brightness of a light, turn on a smart plug, or publish a value to MQTT.

A **Function** couples the two. A [PID controller](functions/holding.md), for example, is a feedback loop used throughout industry: it reads the temperature from an Input, compares it with the setpoint, and calculates how long the heater has to be on during the next period to close the gap. Other Functions switch at a threshold, run at intervals, or act at sunrise and sunset for any latitude and longitude.

Because the parts are independent of each other, they can be combined in whatever way your project needs. One humidity sensor can serve the PID that runs a humidifier and also the Function that starts an exhaust fan, and if that sensor is later replaced with a better one, you select the new measurement in those Functions and the rest of the setup stays as it is.

The setpoint doesn't have to be constant, either. A [method](methods/index.md) changes it over time, which is called setpoint tracking. That's how a terrarium gets a cooler night, a fermentation gets a warmer finish, and a grow moves from one phase to the next without anyone being there to change the settings.

## Running unattended

Mycodo consists of a backend (the daemon), which does the measuring and the regulating, and a frontend (the web server), which hosts the web interface. The daemon doesn't need the frontend, so closing the browser, or even restarting the web server, has no effect on what's being regulated.

A system that's left alone for weeks will eventually meet a sensor that stops responding, a power outage, or a plug that has lost its Wi-Fi connection, and what happens then matters as much as how well it regulates on a good day. A Function doesn't regulate by a measurement that has become too old, outputs go to a state of your choosing when Mycodo starts, and an output can be given a longest time it may be on, no matter what asked for it. [Starting, stopping and failing](system/running.md) describes each of these cases, and it's worth reading before you leave a system on its own for the first time.

## New since Mycodo 8

Mycodo 9 is a new version from the foundation up. Mycodo 8 had grown for more than ten years, and its biggest problems, such as upgrades that failed partway, poor support for the Raspberry Pi 5, and modules that got in each other's way, couldn't be fixed without breaking what was built on them. That's also why the two aren't compatible: Mycodo 9 stores its settings differently and its modules are written differently, so it's installed and set up from the beginning.

What you gain:

- [Blueprints](blueprints/index.md) set up a whole system from a few questions, with its devices and a dashboard.
- [Programs](methods/programs.md) have steps that can wait for a temperature or for you, and can be stopped or changed while they run.
- [Rules](functions/rules.md) keep an output off or on while something is the case, without any code.
- [Modules you've written](develop/modules.md) run apart from Mycodo, so a mistake in one can't stop the rest.
- [Updates](system/updating.md) show beforehand what happens to your outputs, and you can go back to the previous version.
- [Notifications](notifications.md) can go to your phone.

It isn't finished, and much of what Mycodo 8 can do isn't there yet, most of its sensors included. [Coming from Mycodo 8](start/from-mycodo-8.md) has the details: why it's a new version, where to find what you know, and what's still missing.

## Where to begin

[Install Mycodo](start/install.md), then take a look around [the pages](start/pages.md) of the web interface. The three guides after that build on each other:

1. [Your first sensor](start/first-sensor.md) records the load of the computer's processor, so it can be done before any hardware arrives.
2. [Your first output](start/first-output.md) switches a relay.
3. [Your first automation](start/first-automation.md) couples a temperature sensor with that relay to make a thermostat.

If you'd rather know how the parts work together before you connect anything, begin with [how the parts work together](start/parts.md). The sections after that have the names of Mycodo's own menu, so what you see on the page **Inputs** is explained under [Inputs](inputs/index.md). Mycodo can also be controlled by your own programs, through its [REST API](reference/api.md).
