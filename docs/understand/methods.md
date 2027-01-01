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

A step can stay at a value, change gradually to the value of the next step, follow a schedule, or do nothing. What a step waits for, what you have to do in it, and the longest it can take are said below its values, and **Change** is where you set them. If a step is set to **then it waits for you**, the program remains in it until you press **Next step**, which is useful when the next phase depends on what you see rather than on the calendar.

What happens after the last step is up to you. The program can end, which turns off whatever was following it, continue with its last value, or start over. These are the settings **It runs** and **When it's over**.

## Steps that wait for the measurement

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

### At it, above it, or below it

Whether the measurement is there is judged by one of three rules, which you select in the step:

- **is near it** is for holding something: the mash has to be neither colder nor hotter than 66 °C, give or take what's close enough.
- **is at it or more** is for heating up. Water that has to be at least 72 °C before you can use it is ready at 72 °C, and just as ready at 74 °C. With **is near it**, a kettle that shoots past its setpoint would have you waiting for it to cool down again.
- **is at it or less** is the same for cooling, such as chilling the wort to 20 °C.

With the last two, **Close enough** is how far the measurement can fall back once it was there. The time only waits again when it's on the wrong side by more than that.

### Boiling is different

A boil is where a program like this usually goes wrong, because water doesn't get any hotter than its boiling point no matter what the setpoint is, and that point isn't always 100 °C. It drops by about 1 °C for every 300 meters of altitude, so at 1,500 meters it's about 95 °C. Add a sensor that's off by half a degree, and a step that waits for 98 °C might wait forever, or stop counting in the middle of the boil.

Use two steps instead. The first heats up to something your kettle certainly reaches, and in the second the time simply counts:

| Step | Lasts | What it does | Its time counts |
| --- | --- | --- | --- |
| Heat to the boil | 0 minutes | **Stays at** 94 °C, until it **is at it or more** | while the measurement is there |
| Boil | 60 minutes | 75 % power | all the time |

The 60 minutes are 60 minutes, whatever the sensor says. How vigorously it boils depends on the power and not on a temperature, which is why the second step sets a power. That's one of [several values in the program](#several-values-in-one-program), and the power your kettle needs is something to find out with plain water. If you'd rather keep it to temperatures, set the second step to a value that can't be reached, such as 105 °C, and the heater will be on all the time.

### The longest a step can take

Under **Change**, a step can have a limit. **It lasts at most** is counted from the beginning of the step, including the time it spends waiting, and not while you've frozen the program. When it's reached, one of two things happens:

- **then it stops there, and what follows it is off** is for when something must have gone wrong. The pump that should have filled the kettle in 10 minutes is still running after 12, and the level switch hasn't said a word. The program stops where it is until you press **Resume**, which gives the step the same time again. If you can see that it'll take longer, press **More time** before that: while the step is still waiting, what you add is added to its longest time.
- **then the next step begins** is for when it doesn't matter that much, and going on is better than waiting.

**Should be reached within** doesn't end or stop anything. It only lets you know, and you can use both: a message after 45 minutes, and a stop after 90.

### When somebody should be there

Mark a step with **Somebody should be there** if it shouldn't be running in an empty house, such as a boil, or a pump that empties one vessel into another. It changes two things:

- After Mycodo was off, even for a few seconds, the program always waits for you to press **Resume**. The usual hour, during which it goes on by itself, isn't for steps like this. If you press **Done** in the meantime, that's ticked off, and the next step still doesn't begin before you've pressed **Resume**. A program that was to begin with such a step on a date waits as well if Mycodo was off when that date came.
- While the program is frozen, whatever isn't held at a measurement is off, such as a pump or a heater that's set to 75 %. That includes a heater that has a temperature to hold as well. In a step with nothing but a temperature, it's still held. For a boil that's done with 105 °C, that means full power while it's frozen, so set a power for one that you'd like to be able to freeze.

After its longest time, a step like that can only stop, and not go on to the next.

### Setting it up

A program can't measure anything, so something has to tell it what the temperature is. That's [Run a Program](../reference/functions/run_program.md), which has the setting **Measurement**. The PID or Bang-Bang Control that heats the kettle then goes by it: **Setpoint from** is "A program", and the Function is selected under **Run by**.

If you don't have that Function yet, add it right there. Open **Add a new one** under **Run by**, select the program and press **Add Run a Program, and save**. It's added with the measurement of the PID and selected in it. If the program has [several values](#several-values-in-one-program), select what measures them on the page of the new Function. If its steps wait for one of those, add Run a Program on the page **Functions** instead, because it has to know right away what measures them. Activate both of them to begin. Until then, the PID keeps its output off and says which Function it waits for.

What's close enough has to be more than the distance the controller leaves the measurement from its setpoint. A Bang-Bang Control that only turns the heater on 2 °C below the setpoint could leave the kettle at 64.5 °C, and a step that wants it within 1 °C of 66 °C would never end. Mycodo refuses to save a combination like that, and tells you which of the two to change. The same goes for a step that waits for "66 °C or more" and a PID with a **Band**: the PID is content as soon as it's inside the band, so it might never get there.

### While it runs

The page of the Function shows what it's doing: "Mash, until it's at 66 °C", "Mash, 42 min left", or "Mash, waits until it's back at 66 °C, 42 min left". If you need another ten minutes, press **More time**. That applies to this run only and leaves the program as it is. Its Actions can tell you **When it's reached**, which is when you'd want to know that it's time to add the malt.

All of this can be on a dashboard as well: the [Program widget](dashboards.md#a-program-and-its-steps) draws the measured temperature over the program, with a line that moves along with the time.

If the sensor stops working, the Function says "waits for the measurement", and the time waits until there is one again, whatever you've selected for when the measurement drifts away.

After a power outage, it continues with the time that was left, provided that Mycodo was off for less than an hour. If it was off for longer, it waits with everything that follows it off until you press **Resume**, because a kettle shouldn't start heating at night when nobody expects it to. You can change how long under **Goes on by itself if Mycodo was off for less than**.

The time counts whenever the measurement is close enough, regardless of whether anything is heating. If you pause the PID of a well-insulated kettle, the mash continues for as long as the kettle stays warm.

## Steps with something for you to do

A heater can be switched, but somebody has to add the hops. What you have to do yourself can be part of a step: press **Change** and **+ To do**, and enter what it is and when. The time is counted from the step's beginning or back from its end, whichever is more natural. The aroma hops of a boil go in 10 minutes before the end, whether it lasts 60 minutes or 90.

| In the step | What there is to do | When | If it isn't done |
| --- | --- | --- | --- |
| Mash | Stir the mash | 0 minutes **after the step's beginning** | **the step goes on without it** |
| Boil | Add the aroma hops | 10 minutes **before the step's end** | **the step goes on without it** |
| Boil | Turn on the chiller | 0 minutes **before the step's end** | **the step waits until it's done** |
| Drain the mash tun, 30 minutes at most | It's empty | 0 minutes **after the step's beginning** | **the step is over once it's done** |

When it's time, it appears on the page of [Run a Program](../reference/functions/run_program.md) and in the [To Do widget](dashboards.md#a-program-and-its-steps), with the button **Done**. You aren't always looking at a screen, so add an Action under **When there's something to do** to have a message sent to your phone.

What happens if you don't get to it is up to you:

- **the step goes on without it** is for whatever isn't worth stopping a boil for. If the step ends before you've pressed **Done**, the list keeps it as something that wasn't done in that step, until you tick it off or the program is over. If you put the program on another day or move it, what you skip that way isn't listed.
- **the step waits until it's done** keeps the program at the end of the step, at the same value, until you press **Done**.
- **the step is over once it's done** makes **Done** the end of the step. It's for what you can see and Mycodo can't: the tun is empty, so the pump can stop and the next step can begin. If the step has a time or waits for a measurement as well, whichever comes first ends it. That way a level switch and a person can back each other up. A step without either needs a time that's long enough, or it would be over at once. To have no limit at all, enter 0 minutes and select **the step waits until it's done** instead.

A sensor can press **Done** for you. Beside each thing to do is a list that says **you say when it's done**. Select one of the [program's values](#several-values-in-one-program) there instead, such as a level switch, or a thermometer that has to be at least at 78 °C. As soon as it's due and the sensor says so, it's ticked off. The button stays, for the day the switch gets stuck. In Run a Program, select what measures that value.

### Being told in time

Being told that the hops are due is of little use if they're still in the freezer. Under **Reminders**, each thing to do has two times, both of them optional:

- **Tell me before** sends word a few minutes ahead, so you can weigh the hops while the boil is still going. This looks ahead through the steps whose length is known, even into the next ones. It can't look past a step that waits for a measurement or for you, since nobody knows how long that will take. You're then told as soon as it can be known.
- **Again until it's done, every** repeats it until you've pressed **Done**, 30 times at most.

If you press **More time** or move the program back, and the hops are further away again than **Tell me before** says, you're told a second time when they come closer.

What you're told with is up to you, because a reminder runs Actions of Run a Program. For a message on your phone, add **Send a message** to the lists **Some time before there's something to do** and **When there's something to do**. In a noisy brewery, a lamp or a buzzer may be the better choice: any Output will do. Turn it on in **When there's something to do**, and off in **When nothing is left to do**.

If you've entered the address of your Mycodo under [Notifications](notifications.md#a-message-from-a-function), tapping the message opens the page with the button **Done**.

Above the buttons, the page of the Function and the [Program widget](dashboards.md#a-program-and-its-steps) show when **You're needed** next, and for what: "in 25 min: Add the aroma hops". That's how you know whether there's enough time to walk the dog. If there's a step in between whose length isn't known, it says "at the earliest".

### When the time counts

In a step that waits for the measurement, the time only counts once the measurement is there. "15 minutes after the step's beginning" is then 15 minutes into the mash, not 15 minutes after the heating began.

## Several values in one program

A step often has more to it than one temperature. While the mash is held at 66 °C, the water for rinsing has to be at 76 °C in another vessel, and a pump has to be running. All of that belongs to the same step, so it can be in the same program.

Add what else there is under **More values** in the settings of the program, with **Add a value**. Each has a name and is either on and off, a kind of measurement, or a plain number. For how much power something gets, select "Duty cycle, %". In a step, **+ Value** lists them, and you add the ones it needs. What isn't in a step is off for as long as it lasts, and the ✕ beside a value takes it out again. That way a step shows what it does and nothing else, even in a program with ten values.

| Step | Mash | Hot water | Pump | Kettle full | Boil power | It's over |
| --- | --- | --- | --- | --- | --- | --- |
| Heat the water | | 76 °C | | | | once "Hot water" is at 76 °C or more |
| Mash | 66 °C | 76 °C | On | | | after 60 minutes at 66 °C |
| Fill the kettle | | | On | On | | once "Kettle full" is on, or you say so |
| Boil | | | | | 75 % | after 60 minutes |

Here the mash is the program's own value, the one under **What its values are**, and the others were added to it.

This isn't only for beer. A greenhouse can have the temperature, the light, and the irrigation of each phase in a single program, and a kiln its vent.

- __What a step waits for__ can be any of these values. Select it beside **Its time counts while the measurement is there**. A value that's on and off can be waited for too, such as a level switch or a door contact.
- __What follows the program__ selects one of its values. In a PID, a Bang-Bang Control, and a Follow, that's **Which value of the program**. So there's one PID for the mash, one for the hot water, and a Follow for the pump, and all of them have the same Function under **Run by**.
- __A power instead of a temperature__ is what **Power from the program** in a PID is for. In a step that has a value for it, the output gets that much, and the PID doesn't calculate anything. In all other steps it holds its setpoint. So a single PID heats the kettle to the boil and then keeps it boiling at 75 %. The output has to be able to give that much: a Bang-Bang Control can only turn a relay on and off, so 75 % is refused there, while a PID turns it on for three quarters of the time.
- __What measures them__ is selected in [Run a Program](../reference/functions/run_program.md), under **Measurements for more values**. Only those that a step waits for need one.

The program's own value is the one that's drawn. It's also the only one that can change in a line, follow a schedule, or be shifted by another method. The others stay the same for the whole step.

If a device already goes by a value, it goes on doing so when you rename the value. A value can't be removed while something uses it.

## Taking over while it runs

A program is a plan, and plans meet reality: a hose comes off, the malt needs longer, the pump has to run for a moment to clear the pipe. You can step in at any time, on the page of Run a Program or in the [Program widget](dashboards.md#a-program-and-its-steps), without changing the program itself.

- **Stop** is for when something is wrong. Everything that goes by the run is off at once, and so is whatever its Actions turned on, including outputs that are otherwise left as they are. An Action that's in the middle of something, such as waiting, is ended. A Function that an Action activated stays active, so if one of them heats something, have it go by the run instead, or deactivate it yourself. The program keeps its place. You aren't asked whether you're sure, because the question would cost time when there is none.
- **Freeze** is for when you need a moment. The time stops, and a temperature is still held.
- **Resume** goes on from there, after either of them. If something is about to come on, you're told what, and asked first. What the Actions turned on doesn't come on again by itself, since only you know whether it should: add Actions for that to the list **When it goes on after that**.
- **Set a value** changes one of the program's values for the rest of the step, or for a few seconds: the mash at 68 °C instead of 66 °C, or the pump on for 5 seconds. After those seconds it's back to what it was before. The next step has its own values again. A value that changes in a line or follows a schedule in this step can't be changed.
- **Next step**, **Previous step**, and **More time** move it along, back, or keep it where it is.

These only reach what goes by the run and what its Actions switched. If you turned on an output yourself, or another Function did, it stays on.

### Stopping the program, or one heater

There are two places where you can step in, and they do different things:

| | Where | What happens |
| --- | --- | --- |
| **Freeze** | Run a Program | The time stands still. Temperatures are still held. |
| **Stop** | Run a Program | Everything that goes by the program is off, until you press **Resume**. |
| **Hold** | The PID or Bang-Bang Control | Its output stays as it is, whatever is measured. The program goes on. |
| **Set by hand** | The PID or Bang-Bang Control | You say how much the output gives. The program goes on. |
| **Pause** | The PID or Bang-Bang Control | It lets go of its output, which goes to its default state. The program goes on. |

If something is wrong with the whole thing, press **Stop** in Run a Program. If only one heater or pump is the problem, take it over on its own and leave the rest running.

### Running another program

A run isn't tied to one program. Keep a program for each recipe, one for cleaning, and one for a trial with plain water, and start whichever you need with **Another program** in the widget. The one that's running ends, and the new one begins with its first step, right away, whatever the date under **Starts on** is.

The PIDs and Follows that go by the run and had the same program get the new one too, so you don't have to change each of them. For this the programs have to have the same values: if a PID goes by "Hot water" and the new program has nothing of that name, it's refused, and nothing changes. The simplest way to get there is to copy a program that works and change its steps. What Run a Program has under **Measurements for more values** stays there, even if the new program has no use for it, so your brew still finds its level switch after you've run the one for cleaning.

## What happened in a run

A brew that turned out well is worth repeating, and one that didn't is worth understanding. Run a Program keeps a log of every run. You'll find the newest ones under **Runs** on its page.

Select one to see each step it went through: when it began, how long it was meant to last and how long it did, what ended it, and the lowest, average, and highest value of everything the run measured. Below each step is what happened in it, with the time. That includes what you ticked off and what you didn't, every value you set by hand, a freeze, and how long Mycodo was off.

If you select another program in the settings and the run goes on with it, the run keeps the name it began with, and the log says from when on it went by the other one. **Another program** in the widget begins a new run instead.

There's room for a **Note** as well, such as "Missed the mash temperature by 2 °C, next time heat the water to 74 °C".

A run is over when the program has finished, when you begin another one, or when you deactivate the Function. The 50 newest are kept, which you can change under **Runs kept in the log**. Deleting a run only deletes its log and its note, not what was measured. If you delete the Function, its log is deleted with it.

## Several programs in step with each other

Values that change in a line or follow a schedule of their own need a program each. In a grow, the temperature, the humidity, and the light all change from one phase to the next. Each needs its own program, because each has its own values, but they have to agree on which day it is. And if the plants need another week in the current phase, that shouldn't have to be changed in three places.

[Run a Program](../reference/functions/run_program.md) solves this. It runs one program, keeps count of the days, and has commands to freeze the count or move it to a different day. Add the others to it under **Programs in step with it**. They're always at the same step and day, and each has values of its own.

Say the program for the temperature is the one it runs, and the one for the humidity is in step with it. Both PIDs then have the same Function under **Run by**, and the one for the humidity has the humidity under **Which of its programs**. Press **Freeze** once, and both wait.

The programs should have the same steps. If a program has another number of steps than the one that runs, or steps of another length, it goes by the time since the beginning instead of the step.

**Another program** changes the one that runs. Those in step with it stay.

## Combining methods

One method can shift or scale another. Say your day and night schedule is meant for spring, and you'd like the summers to be warmer and the winters colder. Rather than editing it every few weeks, create a schedule that repeats every year and goes from -3 to 3, and use it to shift the daily one. A schedule in percent scales instead of shifting: one that repeats every 29.53 days can dim a night light according to the phase of the moon.

## Good to know

- __The graph__ on the page of a method shows what will happen, calculated in the same way as the Function calculates it. Check it before you use the method.
- __Changes take effect immediately__ in everything that uses the method. A program that's running stays in its current step.
- __A program with steps that wait for the measurement__ is drawn as if the measurement were there at once, since nobody knows how long the heating will take. No other method can shift or scale it.
- __Times of day__ are those of the computer's clock, including daylight saving time.
- __A program only runs in Run a Program.__ A PID, a Bang-Bang Control, or a Follow goes by that Function, and a program that isn't selected in one does nothing.
