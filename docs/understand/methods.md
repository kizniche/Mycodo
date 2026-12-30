# Methods: schedules and programs

Normally a controller regulates to a setpoint that stays the same. Changing the setpoint over time is called *setpoint tracking*, and a *method* is what describes the change: a temperature that's lower at night, a light that brightens gradually in the morning, a mash that's raised in steps, or the humidity for plantlets that are being acclimatized over several weeks. You create a method once, under **Methods**, and any number of Functions can follow it.

A method doesn't do anything on its own. It's only the plan, and it takes a Function, such as a PID or a Follow Function, to carry it out.

## Two kinds of method

| | Schedule | Program |
| --- | --- | --- |
| __Consists of__ | points in time that repeat | steps that follow one another |
| __Begins__ | never, since it's always under way | when the Function that uses it starts it |
| __Ends__ | never, or after a number of repetitions | after the last step |
| __Used for__ | day and night, days of the week, seasons, the phases of the moon | a grow, an incubation, a fermentation, a mash |

If you're not sure which one you need, ask whether it matters when it was started. A light that turns on at 6:00 does so no matter when you set it up, so it's a schedule. The first 14 days of a grow have to be counted from the day it began, so that's a program.

## Schedules

A schedule consists of points, and each of them specifies the value from that moment on, until the next point.

| Time | Value | |
| --- | --- | --- |
| 06:00 | 24 °C | **Stays at** |
| 20:00 | 18 °C | **Stays at** |

This is 24 °C during the day and 18 °C at night, and midnight needs no point of its own, because the last point of one day continues into the next. With **Goes in a line from** instead of **Stays at**, the value changes gradually until it reaches the next point.

A schedule can repeat every day, week, month, or year, or after any other length of time, such as the 29.53 days of a lunar cycle. In a weekly schedule every day can have its own points, and the points of one day can be copied to others.

The values can be any kind of measurement, plain numbers such as a duty cycle, or simply on and off.

## Programs

A program consists of steps, and each of them specifies how long it lasts and what the value does during that time.

| Step | Lasts | What it does |
| --- | --- | --- |
| Seedlings | 14 days | **Stays at** 25 °C |
| Growth | 40 days | **Follows a schedule**: 26 °C during the day, 20 °C at night |
| Flowering | 60 days | **Follows a schedule**: 24 °C during the day, 17 °C at night |

A step can stay at a value, change gradually to the value of the next step, follow a schedule, or do nothing. If a step is set to **then it waits for you**, the program remains in it until you press **Next step**, which is useful when the next phase depends on what you see rather than on the calendar.

What happens after the last step is up to you. The program can end, which turns off whatever was following it, continue with its last value, or start over. These are the settings **It runs** and **When it's over**.

## Several programs in step with each other

In a grow, the temperature, the humidity, and the light all change from one phase to the next. Each needs its own program, because each has its own values, but they have to agree on which day it is. And if the plants need another week in the current phase, that shouldn't have to be changed in three places.

[Run a Program](../reference/functions/run_program.md) solves this. It runs one program, keeps count of the days, and has commands to freeze the count or move it to a different day. In a PID or a Follow Function you then select it under **Goes by the run**, and the program of that Function will always be at the same step and day as the run. The programs need to have the same steps, but each has values of its own.

## Combining methods

One method can shift or scale another. Say your day and night schedule is meant for spring, and you'd like the summers to be warmer and the winters colder. Rather than editing it every few weeks, create a schedule that repeats every year and goes from -3 to 3, and use it to shift the daily one. A schedule in percent scales instead of shifting: one that repeats every 29.53 days can dim a night light according to the phase of the moon.

## Good to know

- __The graph__ on the page of a method shows what will happen, calculated in the same way as the Function calculates it. Check it before you use the method.
- __Changes take effect immediately__ in everything that uses the method. A program that's running stays in its current step.
- __Times of day__ are those of the computer's clock, including daylight saving time.
- __A program that's followed by a PID directly__, without a run, begins when the PID is activated. **Start over** begins it again.
