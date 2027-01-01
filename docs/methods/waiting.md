# Steps that wait for the measurement

A mash is supposed to be at 66 °C for an hour. That hour begins when the water reaches 66 °C, and how long the heating takes depends on the kettle, the amount of water, and how cold it was to begin with. If the time of the step were simply counted from its beginning, a slow kettle would shorten the mash. Holding a value for a certain time once it's been reached is called a *soak*, and besides brewing it's used for kilns, incubators, and pasteurization.

In the steps of a program that has temperatures or other values that can be measured, press **Change** and turn **Its time counts all the time** into **Its time counts while the measurement is there**. The step then sets the value, waits until the measurement reaches it, and counts from that moment on.

| Step | Lasts | What it does | Its time counts |
| --- | --- | --- | --- |
| Heat the water | 0 minutes | **Stays at** 68 °C | while the measurement is there |
| Mash | 60 minutes | **Stays at** 66 °C | while the measurement is there |
| Mash out | 10 minutes | **Stays at** 76 °C | while the measurement is there |

The first step lasts 0 minutes, so it's over as soon as the water is at 68 °C. If you have to add the malt before the mash can begin, set that step to **then it waits for you**.

- **Close enough** is how far from its value the measurement can be for the time to count. It's 1 °C unless you change it, either for the whole program in its settings or for a single step.
- **Should be reached within** is optional. If the measurement takes longer than that to get there, the Actions you've added under **When a step isn't reached in time** run, so you can be told that the heater isn't working or was never turned on.
- **If it leaves that again** determines what happens when the measurement drifts away after it was reached, for instance because you've added cold water. The time can wait until it's back, which is the default, go on regardless, or start over. It only starts over after a full minute, so that a single wrong reading doesn't cost you a step.

A step that **Goes in a line from** one value to the next can wait as well. The setpoint then never gets further ahead of the measurement than what's close enough, so a kiln that's supposed to heat by 100 °C per hour but can't keep up will take longer, rather than having the setpoint run away from it. For this, 5 to 10 °C is a good start for **Close enough**: with only 1 °C the PID sees so little difference that it may hardly heat.

Allow more than 1 °C for a line like that. A PID heats harder the further the measurement is below its setpoint, and here that's never further than what's close enough. In a simulation of a kiln that was to rise by 580 °C in 5.8 hours, it took between 6.2 and 12.5 hours with 1 °C, depending on how the PID was tuned, and 6 hours at most with 5 °C. For a kiln, 5 to 10 °C is a good start. A PID that uses only its P part can stand still with 1 °C.

## At it, above it, or below it

Whether the measurement is there is judged by one of three rules, which you select in the step:

- **is near it** is for holding something: the mash has to be neither colder nor hotter than 66 °C, give or take what's close enough.
- **is at it or more** is for heating up. Water that has to be at least 72 °C before you can use it is ready at 72 °C, and just as ready at 74 °C. With **is near it**, a kettle that shoots past its setpoint would have you waiting for it to cool down again.
- **is at it or less** is the same for cooling, such as chilling the wort to 20 °C.

With the last two, **Close enough** is how far the measurement can fall back once it was there. The time only waits again when it's on the wrong side by more than that.

## Boiling is different

A boil is where a program like this usually goes wrong, because water doesn't get any hotter than its boiling point no matter what the setpoint is, and that point isn't always 100 °C. It drops by about 1 °C for every 300 meters of altitude, so at 1,500 meters it's about 95 °C. Add a sensor that's off by half a degree, and a step that waits for 98 °C might wait forever, or stop counting in the middle of the boil.

Use two steps instead. The first heats up to something your kettle certainly reaches, and in the second the time simply counts:

| Step | Lasts | What it does | Its time counts |
| --- | --- | --- | --- |
| Heat to the boil | 0 minutes | **Stays at** 94 °C, until it **is at it or more** | while the measurement is there |
| Boil | 60 minutes | 75 % power | all the time |

The 60 minutes are 60 minutes, whatever the sensor says. How vigorously it boils depends on the power and not on a temperature, which is why the second step sets a power. That's one of [several values in the program](programs.md#several-values-in-one-program), and the power your kettle needs is something to find out with plain water. If you'd rather keep it to temperatures, set the second step to a value that can't be reached, such as 105 °C, and the heater will be on all the time.

## The longest a step can take

Under **Change**, a step can have a limit. **It lasts at most** is counted from the beginning of the step, including the time it spends waiting, and not while you've frozen the program. When it's reached, one of two things happens:

- **then it stops there, and what follows it is off** is for when something must have gone wrong. The pump that should have filled the kettle in 10 minutes is still running after 12, and the level switch hasn't said a word. The program stops where it is until you press **Resume**, which gives the step the same time again. If you can see that it'll take longer, press **More time** before that: while the step is still waiting, what you add is added to its longest time.
- **then the next step begins** is for when it doesn't matter that much, and going on is better than waiting.

**Should be reached within** doesn't end or stop anything. It only lets you know, and you can use both: a message after 45 minutes, and a stop after 90.

## When somebody should be there

Mark a step with **Somebody should be there** if it shouldn't be running in an empty house, such as a boil, or a pump that empties one vessel into another. It changes two things:

- After Mycodo was off, even for a few seconds, the program always waits for you to press **Resume**. The usual hour, during which it goes on by itself, isn't for steps like this. If you press **Done** in the meantime, that's ticked off, and the next step still doesn't begin before you've pressed **Resume**. A program that was to begin with such a step on a date waits as well if Mycodo was off when that date came.
- While the program is frozen, whatever isn't held at a measurement is off, such as a pump or a heater that's set to 75 %. That includes a heater that has a temperature to hold as well. In a step with nothing but a temperature, it's still held. For a boil that's done with 105 °C, that means full power while it's frozen, so set a power for one that you'd like to be able to freeze.

After its longest time, a step like that can only stop, and not go on to the next.

## Setting it up

A program can't measure anything, so something has to tell it what the temperature is. That's [Run a Program](../reference/functions/run_program.md), which has the setting **Measurement**. The PID or Bang-Bang Control that heats the kettle then goes by it: **Setpoint from** is "A program", and the Function is selected under **Run by**.

If you don't have that Function yet, add it right there. Open **Add a new one** under **Run by**, select the program and press **Add Run a Program, and save**. It's added with the measurement of the PID and selected in it. If the program has [several values](programs.md#several-values-in-one-program), select what measures them on the page of the new Function. If its steps wait for one of those, add Run a Program on the page **Functions** instead, because it has to know right away what measures them. Activate both of them to begin. Until then, the PID keeps its output off and says which Function it waits for.

What's close enough has to be more than the distance the controller leaves the measurement from its setpoint. A Bang-Bang Control that only turns the heater on 2 °C below the setpoint could leave the kettle at 64.5 °C, and a step that wants it within 1 °C of 66 °C would never end. Mycodo refuses to save a combination like that, and tells you which of the two to change. The same goes for a step that waits for "66 °C or more" and a PID with a **Band**: the PID is content as soon as it's inside the band, so it might never get there.

## While it runs

The page of the Function shows what it's doing: "Mash, until it's at 66 °C", "Mash, 42 min left", or "Mash, waits until it's back at 66 °C, 42 min left". If you need another ten minutes, press **More time**. That applies to this run only and leaves the program as it is. Its Actions can tell you **When it's reached**, which is when you'd want to know that it's time to add the malt.

All of this can be on a dashboard as well: the [Program widget](../dashboards/widgets.md#a-program-and-its-steps) draws the measured temperature over the program, with a line that moves along with the time.

If the sensor stops working, the Function says "waits for the measurement", and the time waits until there is one again, whatever you've selected for when the measurement drifts away.

After a power outage, it continues with the time that was left, provided that Mycodo was off for less than an hour. If it was off for longer, it waits with everything that follows it off until you press **Resume**, because a kettle shouldn't start heating at night when nobody expects it to. You can change how long under **Goes on by itself if Mycodo was off for less than**.

The time counts whenever the measurement is close enough, regardless of whether anything is heating. If you pause the PID of a well-insulated kettle, the mash continues for as long as the kettle stays warm.
