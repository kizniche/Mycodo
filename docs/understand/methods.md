# Methods: schedules and programs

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

## Steps that wait for the measurement

A mash is supposed to be at 66 °C for an hour. That hour begins when the water reaches 66 °C, and how long the heating takes depends on the kettle, the amount of water, and how cold it was to begin with. If the time of the step were simply counted from its beginning, a slow kettle would shorten the mash. Holding a value for a certain time once it's been reached is called a *soak*, and besides brewing it's used for kilns, incubators, and pasteurization.

In the steps of a program that has temperatures or other values that can be measured, change **Its time counts all the time** to **Its time counts while the measurement is there**. The step then sets the value, waits until the measurement reaches it, and counts from that moment on.

| Step | Lasts | What it does | Its time counts |
| --- | --- | --- | --- |
| Heat the water | 0 minutes | **Stays at** 68 °C | while the measurement is there |
| Mash | 60 minutes | **Stays at** 66 °C | while the measurement is there |
| Mash out | 10 minutes | **Stays at** 76 °C | while the measurement is there |
| Boil | 60 minutes | **Stays at** 98 °C | while the measurement is there |

The first step lasts 0 minutes, so it's over as soon as the water is at 68 °C. If you have to add the malt before the mash can begin, set that step to **then it waits for you**.

- **Close enough** is how far from its value the measurement can be for the time to count. It's 1 °C unless you change it, either for the whole program in its settings or for a single step.
- **Should be reached within** is optional. If the measurement takes longer than that to get there, the Actions you've added under **When a step isn't reached in time** run, so you can be told that the heater isn't working or was never turned on.
- **If it leaves that again** determines what happens when the measurement drifts away after it was reached, for instance because you've added cold water. The time can wait until it's back, which is the default, go on regardless, or start over. It only starts over after a full minute, so that a single wrong reading doesn't cost you a step.

A step that **Goes in a line from** one value to the next can wait as well. The setpoint then never gets further ahead of the measurement than what's close enough, so a kiln that's supposed to heat by 100 °C per hour but can't keep up will take longer, rather than having the setpoint run away from it.

Allow more than 1 °C for a line like that. A PID heats harder the further the measurement is below its setpoint, and here that's never further than what's close enough. In a simulation of a kiln that was to rise by 580 °C in 5.8 hours, it took between 6.2 and 12.5 hours with 1 °C, depending on how the PID was tuned, and 6 hours at most with 5 °C. For a kiln, 5 to 10 °C is a good start. A PID that uses only its P part can stand still with 1 °C.

!!! tip "The boil"
    Water boils at a lower temperature the higher up you are: at about 95 °C at an altitude of 1,500 meters. A step that waits for 98 °C would wait forever there. Set it to a value the kettle will actually reach.

### Setting it up

A program can't measure anything, so something has to tell it what the temperature is. That's [Run a Program](../reference/functions/run_program.md), which has the setting **Measurement**. The PID or Bang-Bang Control that heats the kettle follows it under **Goes by the run**.

You don't have to do this by hand. Select the program in the PID and save it: the PID will say that the program has steps that wait for a measurement, and offers the button **Set that up, and save**. It adds the Function with the same measurement and selects it. Activate both of them to begin.

What's close enough has to be more than the distance the controller leaves the measurement from its setpoint. A Bang-Bang Control that only turns the heater on 2 °C below the setpoint could leave the kettle at 64.5 °C, and a step that wants it within 1 °C of 66 °C would never end. Mycodo refuses to save a combination like that, and tells you which of the two to change.

### While it runs

The page of the Function shows what it's doing: "Mash, until it's at 66 °C", "Mash, 42 min left", or "Mash, waits until it's back at 66 °C, 42 min left". If you need another ten minutes, press **More time**. That applies to this run only and leaves the program as it is. Its Actions can tell you **When it's reached**, which is when you'd want to know that it's time to add the malt.

All of this can be on a dashboard as well: the [Program widget](dashboards.md#a-program-and-its-steps) draws the measured temperature over the program, with a line that moves along with the time.

If the sensor stops working, the Function says "waits for the measurement", and the time waits until there is one again, whatever you've selected for when the measurement drifts away.

After a power outage, it continues with the time that was left, provided that Mycodo was off for less than an hour. If it was off for longer, it waits with everything that follows it off until you press **Resume**, because a kettle shouldn't start heating at night when nobody expects it to. You can change how long under **Goes on by itself if Mycodo was off for less than**.

The time counts whenever the measurement is close enough, regardless of whether anything is heating. If you pause the PID of a well-insulated kettle, the mash continues for as long as the kettle stays warm.

## Steps with something for you to do

A heater can be switched, but somebody has to add the hops. What you have to do yourself can be part of a step: press **+ To do**, and enter what it is and when. The time is counted from the step's beginning or back from its end, whichever is more natural. The aroma hops of a boil go in 10 minutes before the end, whether it lasts 60 minutes or 90.

| In the step | What there is to do | When | If it isn't done |
| --- | --- | --- | --- |
| Mash | Stir the mash | 0 minutes **after the step's beginning** | **the step goes on without it** |
| Boil | Add the aroma hops | 10 minutes **before the step's end** | **the step goes on without it** |
| Boil | Turn on the chiller | 0 minutes **before the step's end** | **the step waits until it's done** |

When it's time, it appears on the page of [Run a Program](../reference/functions/run_program.md) and in the [To Do widget](dashboards.md#a-program-and-its-steps), with the button **Done**. You aren't always looking at a screen, so add an Action under **When there's something to do** to have a message sent to your phone.

What happens if you don't get to it is up to you:

- **the step goes on without it** is for whatever isn't worth stopping a boil for. If the step ends before you've pressed **Done**, the list keeps it as something that wasn't done in that step, until you tick it off or the program is over. If you put the program on another day or move it, what you skip that way isn't listed.
- **the step waits until it's done** keeps the program at the end of the step, at the same value, until you press **Done**.

In a step that waits for the measurement, the time only counts once the measurement is there. "15 minutes after the step's beginning" is then 15 minutes into the mash, not 15 minutes after the heating began.

A PID, a Bang-Bang Control, and a Follow can run a program on their own, but they have neither the list nor the buttons. If your program has something to do in it, or a step that waits for you, run it with Run a Program and select that under **Goes by the run**.

## Several programs in step with each other

In a grow, the temperature, the humidity, and the light all change from one phase to the next. Each needs its own program, because each has its own values, but they have to agree on which day it is. And if the plants need another week in the current phase, that shouldn't have to be changed in three places.

[Run a Program](../reference/functions/run_program.md) solves this. It runs one program, keeps count of the days, and has commands to freeze the count or move it to a different day. In a PID or a Follow Function you then select it under **Goes by the run**, and the program of that Function will always be at the same step and day as the run. The programs need to have the same steps, but each has values of its own.

## Combining methods

One method can shift or scale another. Say your day and night schedule is meant for spring, and you'd like the summers to be warmer and the winters colder. Rather than editing it every few weeks, create a schedule that repeats every year and goes from -3 to 3, and use it to shift the daily one. A schedule in percent scales instead of shifting: one that repeats every 29.53 days can dim a night light according to the phase of the moon.

## Good to know

- __The graph__ on the page of a method shows what will happen, calculated in the same way as the Function calculates it. Check it before you use the method.
- __Changes take effect immediately__ in everything that uses the method. A program that's running stays in its current step.
- __A program with steps that wait for the measurement__ is drawn as if the measurement were there at once, since nobody knows how long the heating will take. No other method can shift or scale it.
- __Times of day__ are those of the computer's clock, including daylight saving time.
- __A program that's followed by a PID directly__, without a run, begins when the PID is activated. **Start over** begins it again.
