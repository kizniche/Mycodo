# Functions

A Function decides what the Outputs do, and when. It may go by a measurement, by the time of day, or by the steps of a program, and it works without a browser being open, for as long as it's active.

## Adding one

1. Add the Inputs and Outputs it needs first, since you select them in its settings.
2. Open **Functions** in the menu and press **Add**, and then **Add** beside the one you need. It's added inactive, and its page opens.
3. Make its settings. If it has a list of [Actions](actions.md), add those as well, and activate each of them.
4. Press **Save and activate**.

[Your first automation](../start/first-automation.md) goes through this with a thermostat.

## Which one for what

| What you want to do | Function |
| --- | --- |
| Regulate within a couple of degrees, with a device that shouldn't switch often, such as a fridge or the heating of a room | [Bang-Bang Control](../reference/functions/bang_bang.md) |
| Regulate closely, such as a grow tent or a sous-vide bath | [PID](../reference/functions/pid.md) |
| Keep the pH and the nutrients of a reservoir in range | [Regulate pH and EC](../reference/functions/regulate_ph_ec.md), explained under [Regulating pH and EC](dosing.md) |
| Run a light, a fan, or a pump by the time of day | [Follow](../reference/functions/follow.md), with a schedule |
| Set the speed of a fan according to the temperature | [Follow](../reference/functions/follow.md), with a measurement |
| Do something at 8:00, or half an hour before sunset | [At Set Times](../reference/functions/at_time.md), with Actions |
| Do something at an interval | [Timer](../reference/functions/timer.md), with Actions |
| Keep a pump off while the tank is empty, or run a fan for as long as the light is on | [Rule](../reference/functions/rule.md), explained under [Rules](rules.md) |
| Get a message when something has been too warm for a while | [Rule](../reference/functions/rule.md), with an Action |
| Do several things in sequence at the press of a button | [Run Actions](../reference/functions/run_actions.md) |
| Progress through phases that last days or weeks | [Run a Program](../reference/functions/run_program.md) |

There's a difference among these that's easy to overlook. Bang-Bang Control, PID, and Follow continuously maintain a state: they check it over and over, and correct whatever has changed. So does a Rule with the outputs in its list. At Set Times, Timer, Run Actions, and Run a Program do something at a particular moment and are then finished until the next one. If your light could be controlled either way, choose the kind that maintains it. After a power outage at noon, a Follow Function turns the light back on because it's daytime, whereas an Action that ran at 6:00 won't run again until tomorrow.

[Holding a setpoint](holding.md) explains Bang-Bang Control and PID in detail, including how a PID is tuned, and [Rules](rules.md) has three examples of a Rule.

--8<-- "functions.md"
