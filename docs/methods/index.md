# Methods

Normally a controller regulates to a setpoint that stays the same. Changing the setpoint over time is called *setpoint tracking*, and a *method* is what describes the change: a temperature that's lower at night, a light that brightens gradually in the morning, a mash that's raised in steps, or the humidity for plantlets that are being acclimatized over several weeks. You create a method once, under **Methods**, and any number of Functions can follow it.

A method doesn't do anything on its own. It's only the plan, and it takes a Function, such as a PID or a Follow Function, to carry it out.

## Two kinds of method

| | Schedule | Program |
| --- | --- | --- |
| __Consists of__ | points in time that repeat | steps that follow one another |
| __Begins__ | never, since it's always under way | when the Function that uses it starts it |
| __Ends__ | never, or after a number of repetitions | after the last step |
| __Used for__ | day and night, days of the week, seasons, the phases of the moon | a grow, an incubation, a mash |

If you're not sure which one you need, ask whether it matters when it was started. A light that turns on at 6:00 does so no matter when you set it up, so it's a schedule. The first 14 days of a grow have to be counted from the day it began, so that's a program.

## Adding one

1. Open **Methods** in the menu, and press **Add** beside **Schedules** or **Programs**.
2. Enter a name and select what its values are, such as a temperature, and press **Add**.
3. Add the points of the [schedule](schedules.md), or the steps of the [program](programs.md). The graph on its page shows what will happen.
4. Select it in a Function. A PID, a Bang-Bang Control, and a Follow take a schedule directly. A program is run by [Run a Program](../reference/functions/run_program.md), and the others go by that.

## Combining methods

One method can shift or scale another. Say your day and night schedule is meant for spring, and you'd like the summers to be warmer and the winters colder. Rather than editing it every few weeks, create a schedule that repeats every year and goes from -3 to 3, and use it to shift the daily one. A schedule in percent scales instead of shifting: one that repeats every 29.53 days can dim a night light according to the phase of the moon.

## Good to know

- __The graph__ on the page of a method shows what will happen, calculated in the same way as the Function calculates it. Check it before you use the method.
- __Changes take effect immediately__ in everything that uses the method. A program that's running stays in its current step.
- __A program with steps that wait for the measurement__ is drawn as if the measurement were there at once, since nobody knows how long the heating will take. No other method can shift or scale it.
- __Times of day__ are those of the computer's clock, including daylight saving time.
- __A program only runs in Run a Program.__ A PID, a Bang-Bang Control, or a Follow goes by that Function, and a program that isn't selected in one does nothing.
