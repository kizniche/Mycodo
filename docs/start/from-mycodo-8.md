# Coming from Mycodo 8

If you've used Mycodo 8, much of Mycodo 9 will look familiar. There are still Inputs, Outputs, and Functions, a PID still regulates to a setpoint, and the daemon still does its work whether or not a browser is open. What's underneath is new, though, and that's why you have to set it up again. This page explains the reasons, what you gain, where things have moved, and what isn't there yet.

## Why there's a new version

Mycodo had grown for more than ten years, and more and more of the work went into keeping it running instead of improving it. The same problems kept coming back:

- Upgrades could fail partway, for instance when a download was interrupted, and putting things right took work by hand.
- Several of the libraries it needed for GPIO pins don't work on the Raspberry Pi 5.
- All of the modules shared one set of libraries, so two of them could need versions that don't go together.
- It ran as root, the user who's allowed to do anything, with your own modules running inside it.
- There weren't enough automated tests to change old code with confidence.

These are all in the foundation, where they couldn't be fixed one at a time without breaking what was built on it. Mycodo 9 therefore has a new foundation, and the features are being built on top of it again, one after another.

## Why it isn't compatible

- __Settings are stored differently.__ Mycodo 8 has separate tables in its database for Inputs, Outputs, PIDs, Conditionals, and Triggers. In Mycodo 9, all of these are devices that are stored in the same way, and each setting is checked against what its module allows. Mycodo 9 can't read the database of Mycodo 8.
- __Modules are written differently.__ In Mycodo 8, a module is loaded into the program itself and can reach everything in it. In Mycodo 9, a module [describes what it needs](../develop/modules.md) and is given that. The file of a custom module for Mycodo 8 won't load, and has to be adapted.
- __It's installed differently.__ Mycodo 9 uses other directories, and runs as a user of its own who isn't root. The upgrade page of Mycodo 8 can't install it, so you [install it yourself](install.md).
- __It needs a 64-bit system and InfluxDB 2.__ Mycodo 8 also runs on 32-bit systems, and with InfluxDB 1.
- __The API is a different one.__ A script that uses the API of Mycodo 8 has to be changed to use [the new one](../reference/api.md).

There's no import for the configuration or the measurements of Mycodo 8, and it hasn't been decided whether there will be one. You can install Mycodo 9 beside Mycodo 8, though, and move one part at a time while Mycodo 8 takes care of the rest. Two things are important:

- __Mycodo 8 has to use InfluxDB 2.__ The two versions of InfluxDB can't be installed on one computer, so installing InfluxDB 2 would remove the InfluxDB 1 that Mycodo 8 stores its measurements in. [How to find out which one you have](install.md#beside-mycodo-8).
- __Don't let both use the same pin, sensor, or output.__ They don't know about each other. A sensor that's read by both can return wrong values, and a plug that's switched by both does what it was told last.

## What's new

- __[Blueprints](../blueprints/index.md)__ set up a whole system from a few questions, with its devices and a dashboard. You can save your own setup as one, and share it as a file.
- __[Programs](../methods/programs.md)__ consist of steps that can [wait until a temperature is reached](../methods/waiting.md) or until [you've done something](../methods/to-do.md). While one is running you can [stop it, freeze its time, or change it](../methods/running.md), and there's a log of every run.
- __[Rules](../functions/rules.md)__ keep an output off or on for as long as something is the case, without any code. A pump that mustn't run while the tank is empty is an example.
- __[Several Functions can share an output](../outputs/control.md).__ They no longer switch it back and forth between them: each one requests what it needs, and Mycodo decides by rules that are the same for every output.
- __[Your own modules are isolated](../develop/modules.md#why-custom-modules-are-isolated).__ Each device that uses one runs in a process of its own, with its own libraries, so a mistake in it can't stop anything else.
- __[Updates](../system/updating.md)__ are built beside the version that's running, which keeps working in the meantime. Before you start one, you see what each of your outputs will do, and you can go back to the previous version afterwards.
- __[Notifications](../notifications.md)__ can go to your phone, and not only by email. Mycodo also tells you by itself when a device has a problem.
- __GPIO pins__ are controlled in the way Linux provides for it, which isn't tied to one model and includes the Raspberry Pi 5. [Boards](../reference/boards.md) lists which models Mycodo knows, and which of them it has been tried on so far.
- __[Dashboards](../dashboards/index.md)__ can have an order of their own for phones, and can be shown on a display on the wall.

## Where to find what you know

| In Mycodo 8 | In Mycodo 9 |
| --- | --- |
| The bang-bang Functions (hysteretic, on/off, and PWM) | One Function for all of them, [Bang-Bang Control](../reference/functions/bang_bang.md) |
| PID | [PID](../reference/functions/pid.md). Its gains work differently, and [a command converts yours](../functions/holding.md#tuning-the-gains). |
| Conditional | A [Rule](../functions/rules.md), for conditions that don't need any code. Python code isn't there yet. |
| Trigger: Edge, Output (On/Off and PWM) | A [Rule](../functions/rules.md), with Actions for when it begins and when it ends |
| Trigger: Timer (Daily Time Point), Sunrise/Sunset | [At Set Times](../reference/functions/at_time.md) |
| Trigger: Timer (Duration, Daily Time Span) | [Timer](../reference/functions/timer.md) |
| Trigger: Run PWM Method | [Follow](../reference/functions/follow.md), with a schedule, or with a program that Run a Program carries out |
| Execute Actions | [Run Actions](../reference/functions/run_actions.md) |
| Method: Daily (Time-Based) | A [schedule](../methods/schedules.md), which can also repeat every week, month, or year |
| Method: Duration, Time/Date | A [program](../methods/programs.md), carried out by [Run a Program](../reference/functions/run_program.md), which can start on a date |
| Method: Daily (Sine Wave), Daily (Bezier Curve) | A [schedule](../methods/schedules.md#a-curve-instead-of-points), whose value goes by a wave or a curve |
| Method Cascade | [Combining methods](../methods/index.md#combining-methods) |
| Startup State | The [Default state](../outputs/control.md) of an output, which also applies later on, whenever nothing controls it |
| Shutdown State | __When Mycodo stops__, in the settings of an output |
| `mycodo-commands` | [`mycodo-admin`](../reference/mycodo-admin.md) |

## What isn't there yet

This is the part to read before you install it, because something you rely on may be missing:

- __Most sensors.__ Mycodo 8 supports well over a hundred, and Mycodo 9 has only just begun. These are [all of its Inputs](../inputs/index.md) so far. A sensor that publishes its values by MQTT already works.
- __Most Outputs__, including stepper motors, peristaltic pumps that dose a volume, and relay boards and port expanders on the I²C bus. These are [all of its Outputs](../outputs/index.md).
- __Python code__ that you enter on a page, in a Conditional, an Input, an Output, or a widget. For now, it has to be [a module](../develop/modules.md). Widgets of your own aren't possible yet.
- __Shell commands__, as an Input, an Output, or an Action.
- __Most Actions__, such as calling a webhook, publishing by MQTT, sending a photo by email, and restarting the computer. These are [the ones there are](../functions/actions.md).
- __Many Functions__, such as PID Autotune, the regulation of pH and electrical conductivity, and those that calculate with several measurements.
- __Cameras, notes, and displays__ that are connected to the computer.
- __Backup and restore.__ The settings are copied before an update, but you can't make a backup yourself on a page, or restore one on another computer.
- __Exporting measurements__ as a file.
- __More than one user.__
- __Languages other than English.__

Energy usage was left out on purpose. For most people it was an estimate, calculated from the current they'd entered for each output. Measuring it took a sensor that few have.

Until there's a release, anything can still change, and a configuration may have to be made again after an update. If you find something missing that you can't do without, say so in the [discussion about Mycodo 9](https://github.com/kizniche/Mycodo/discussions/1550). It helps to decide what's built next.

Next: [install Mycodo](install.md).
