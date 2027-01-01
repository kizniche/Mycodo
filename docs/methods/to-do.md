# Steps with something for you to do

A heater can be switched, but somebody has to add the hops. What you have to do yourself can be part of a step: press **Change** and **+ To do**, and enter what it is and when. The time is counted from the step's beginning or back from its end, whichever is more natural. The aroma hops of a boil go in 10 minutes before the end, whether it lasts 60 minutes or 90.

| In the step | What there is to do | When | If it isn't done |
| --- | --- | --- | --- |
| Mash | Stir the mash | 0 minutes **after the step's beginning** | **the step goes on without it** |
| Boil | Add the aroma hops | 10 minutes **before the step's end** | **the step goes on without it** |
| Boil | Turn on the chiller | 0 minutes **before the step's end** | **the step waits until it's done** |
| Drain the mash tun, 30 minutes at most | It's empty | 0 minutes **after the step's beginning** | **the step is over once it's done** |

When it's time, it appears on the page of [Run a Program](../reference/functions/run_program.md) and in the [To Do widget](../dashboards/widgets.md#a-program-and-its-steps), with the button **Done**. You aren't always looking at a screen, so add an Action under **When there's something to do** to have a message sent to your phone.

What happens if you don't get to it is up to you:

- **the step goes on without it** is for whatever isn't worth stopping a boil for. If the step ends before you've pressed **Done**, the list keeps it as something that wasn't done in that step, until you tick it off or the program is over. If you put the program on another day or move it, what you skip that way isn't listed.
- **the step waits until it's done** keeps the program at the end of the step, at the same value, until you press **Done**.
- **the step is over once it's done** makes **Done** the end of the step. It's for what you can see and Mycodo can't: the tun is empty, so the pump can stop and the next step can begin. If the step has a time or waits for a measurement as well, whichever comes first ends it. That way a level switch and a person can back each other up. A step without either needs a time that's long enough, or it would be over at once. To have no limit at all, enter 0 minutes and select **the step waits until it's done** instead.

A sensor can press **Done** for you. Beside each thing to do is a list that says **you say when it's done**. Select one of the [program's values](programs.md#several-values-in-one-program) there instead, such as a level switch, or a thermometer that has to be at least at 78 °C. As soon as it's due and the sensor says so, it's ticked off. The button stays, for the day the switch gets stuck. In Run a Program, select what measures that value.

## Being told in time

Being told that the hops are due is of little use if they're still in the freezer. Under **Reminders**, each thing to do has two times, both of them optional:

- **Tell me before** sends word a few minutes ahead, so you can weigh the hops while the boil is still going. This looks ahead through the steps whose length is known, even into the next ones. It can't look past a step that waits for a measurement or for you, since nobody knows how long that will take. You're then told as soon as it can be known.
- **Again until it's done, every** repeats it until you've pressed **Done**, 30 times at most.

If you press **More time** or move the program back, and the hops are further away again than **Tell me before** says, you're told a second time when they come closer.

What you're told with is up to you, because a reminder runs Actions of Run a Program. For a message on your phone, add **Send a message** to the lists **Some time before there's something to do** and **When there's something to do**. In a noisy brewery, a lamp or a buzzer may be the better choice: any Output will do. Turn it on in **When there's something to do**, and off in **When nothing is left to do**.

If you've entered the address of your Mycodo under [Notifications](../notifications.md#a-message-from-a-function), tapping the message opens the page with the button **Done**.

Above the buttons, the page of the Function and the [Program widget](../dashboards/widgets.md#a-program-and-its-steps) show when **You're needed** next, and for what: "in 25 min: Add the aroma hops". That's how you know whether there's enough time to walk the dog. If there's a step in between whose length isn't known, it says "at the earliest".

## When the time counts

In a step that waits for the measurement, the time only counts once the measurement is there. "15 minutes after the step's beginning" is then 15 minutes into the mash, not 15 minutes after the heating began.
