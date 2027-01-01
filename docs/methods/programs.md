# Programs

A program consists of steps, and each of them specifies how long it lasts and what the value does during that time.

| Step | Lasts | What it does |
| --- | --- | --- |
| Seedlings | 14 days | **Stays at** 25 °C |
| Growth | 40 days | **Follows a schedule**: 26 °C during the day, 20 °C at night |
| Flowering | 60 days | **Follows a schedule**: 24 °C during the day, 17 °C at night |

A step can stay at a value, change gradually to the value of the next step, follow a schedule, or do nothing. What a step waits for, what you have to do in it, and the longest it can take are said below its values, and **Change** is where you set them. If a step is set to **then it waits for you**, the program remains in it until you press **Next step**, which is useful when the next phase depends on what you see rather than on the calendar.

What happens after the last step is up to you. The program can end, which turns off whatever was following it, continue with its last value, or start over. These are the settings **It runs** and **When it's over**.

## Running it

A program is only the list of steps. The Function [Run a Program](../reference/functions/run_program.md) starts it and keeps track of the step it's in, and a PID, a Bang-Bang Control, or a Follow goes by that Function: select "A program" in it, and the Function under **Run by**. Any number of them can go by the same run, so the heating, the humidity, and the light of a grow are always in the same phase.

- Steps can [wait for the measurement](waiting.md), so that an hour at 66 °C is an hour at 66 °C.
- They can have [something for you to do](to-do.md), such as adding the hops, and remind you of it.
- While it runs, you can [stop it, freeze it, or change a value](running.md).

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

## Several programs in step with each other

Values that change in a line or follow a schedule of their own need a program each. In a grow, the temperature, the humidity, and the light all change from one phase to the next. Each needs its own program, because each has its own values, but they have to agree on which day it is. And if the plants need another week in the current phase, that shouldn't have to be changed in three places.

[Run a Program](../reference/functions/run_program.md) solves this. It runs one program, keeps count of the days, and has commands to freeze the count or move it to a different day. Add the others to it under **Programs in step with it**. They're always at the same step and day, and each has values of its own.

Say the program for the temperature is the one it runs, and the one for the humidity is in step with it. Both PIDs then have the same Function under **Run by**, and the one for the humidity has the humidity under **Which of its programs**. Press **Freeze** once, and both wait.

The programs should have the same steps. If a program has another number of steps than the one that runs, or steps of another length, it goes by the time since the beginning instead of the step.

**Another program** changes the one that runs. Those in step with it stay.
