# Methods: schedules and programs

A *method* is a value that changes over time. A temperature that's lower at night is one, and so is a light that brightens in the morning, or a mash that climbs in steps. You make it once, under **Methods**, and any Function can follow it.

By itself a method does nothing. It's like a sheet of paper with a plan on it: someone has to read it and act. That's the Function.

## Two kinds

| | A schedule | A program |
| --- | --- | --- |
| __What it is__ | Points that repeat by the clock | Steps that run one after the other |
| __It begins__ | It's always running | When the Function that uses it starts it |
| __It ends__ | Never, or after so many rounds | After its last step |
| __Good for__ | Day and night, weekdays, the seasons, the moon | A grow, an incubation, a mash |

A question that tells them apart: does it matter *when you started it*? A light that goes on at 6:00 doesn't care. The 14 days of a grow's first phase do.

## A schedule

A schedule has points. Each says what the value is from then on, until the next point.

| Time | The value | |
| --- | --- | --- |
| 06:00 | 24 °C | **Stays at** |
| 20:00 | 18 °C | **Stays at** |

That's 24 °C by day and 18 °C by night, and after midnight it goes on with the last point of the day before. With **Goes in a line from** in place of **Stays at**, the value changes little by little until the next point.

It repeats over a day, a week, a month, a year, or any length you say, such as 29.53 days for the moon. In a week each day can have its own points, and one day can be copied to others.

Its values can be a temperature or anything else that's measured, plain numbers such as a duty cycle, or on and off.

## A program

A program has steps. Each says how long it lasts and what the value is in it.

| Step | Lasts | What it does |
| --- | --- | --- |
| Seedlings | 14 days | **Stays at** 25 °C |
| Growth | 40 days | **Follows a schedule**: 26 °C by day, 20 °C by night |
| Flowering | 60 days | **Follows a schedule**: 24 °C by day, 17 °C by night |

A step can hold a value, go in a line to the next step's value, follow a schedule, or do nothing. A step with **then it waits for you** goes on when you press **Next step**.

At the end a program is over, and what followed it is off. Or it goes on with its last value, or begins again: you choose under **It runs** and **When it's over**.

## Several Functions in the same program

In a grow, the temperature, the humidity and the light all change with the phase. Each has its own program, since each has its own values. But all of them should be at the same day, and when you want to stay in a phase for a week longer, you don't want to change that in three places.

That's what [Run a Program](../reference/functions/run_program.md) is for. It runs one program, counts the days, and has the commands to freeze it or put it on another day. A PID or a Follow Function chooses it under **Goes by the run**, and then its own program is always at the step and the day of that run. The programs need the same steps, and each its own values.

## Laying one over another

One method can scale or shift another. A schedule over a year that goes from -3 to 3 shifts a day's schedule: summer days are warmer and winter days colder, and there's one place to change either. A percentage scales: a moon's schedule over 29.53 days dims the night's light.

## What to know

- __The drawing__ on a method's page shows what will happen, worked out as the Function does it. Look at it before you use the method.
- __A change counts at once__ for everything that uses it. A program that's running stays in the step it's in.
- __Times of day__ are those of the computer's clock, so also in summer time.
- __A program that a PID follows by itself__ begins when the PID is activated, and **Start over** begins it again.
