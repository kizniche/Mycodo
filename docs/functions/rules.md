# Rules

Some things should only happen while something else is the case. A pump mustn't run while the tank is empty, and a fan should run while the light is on. The Function **Rule** handles these without any code: you tell it what to look at, and what happens for as long as that's so.

A Rule has three parts, and you need at least one of the last two:

- __Conditions__, each about a measurement, an output, a device, the time of day, or the day of the week. **While** determines whether all of them have to be met, or just one.
- __Outputs__ that are kept off, or are on, for as long as the conditions are met.
- __Actions__, in two lists: **When it begins** and **When it ends**.

## Three examples

### A pump that must not run dry

The tank has a level sensor, and several things can turn the pump on: a schedule, a button, and you.

1. Add a **Rule**, and under **Conditions** select the volume of the tank. Set **Is** to **Below**, and enter 5 L.
2. Set **Is over again once it's back by** to 2 L. The pump is then released at 7 L, and doesn't turn on and off with every wave in the tank.
3. Under **Outputs while it's so**, select the pump and leave it at **Kept off**.

The pump now stays off below 5 L, no matter what requests it. Its page shows which Rule keeps it off and why. You can still turn it on by hand, but you're told the reason first.

This works for outputs that are on or off, or at a duty cycle. One that gives an amount, such as a dosing pump, can't be kept off by a Rule.

With a level switch instead of a sensor, select its measurement and set **Is** to **Off** or **On**, depending on how the switch works.

### A freezer that's been left open

1. Select the temperature of the freezer, and set **Is** to **Above**, with a value of -10 °C.
2. Set **For at least** to 600 seconds. Putting something in the freezer doesn't take ten minutes, so this only leaves the times you'd want to know about.
3. Add the Action **Send a message** to the list **When it begins**, with `{message}` as its text. The message will then say what the Rule found, such as "Freezer: Temperature is -6.2 °C, above -10 °C".
4. If one message isn't enough, set **Again while it lasts, every** to 1800 seconds. To be told when it's cold again, add a second message to **When it ends**.

### A fan that runs with the light

1. Set **About** to **An output**, and select the light. **Is** is already set to **On**.
2. Under **Outputs while it's so**, select the fan, and choose **On** or **At a duty cycle**.

There's no second step for turning the fan off, because it's only on for as long as the Rule requests it.

## Output or Action?

An output can be switched by a Rule in two ways, and they aren't the same.

An output under **Outputs while it's so** is tied to the conditions. When they're no longer met, it's released. After a restart of Mycodo it's on again if they're still met. Use this whenever "as long as" describes what you want.

An Action does something once, at the moment the conditions begin or end. This is the right choice for a message, for a button that toggles a light, or for anything that should go on after the conditions have ended.

**Kept off** and **On** also differ in what they do to everything else that uses the output. **Kept off** overrules all of it. **On** is an ordinary request, so the output is also on while another Function wants it on. [Who decides about an output](../outputs/control.md) has the details.

## When a sensor fails

If a sensor stops working, a Rule can't know whether its condition is met. What it does then depends on what would be safe:

- An output that's **Kept off** is turned off as soon as the last measurement is too old to count, and remains off until the sensor works again. The same applies from the moment Mycodo starts until the first measurement has arrived, and if the Rule itself fails. It also stays off while Mycodo is stopped, even if **When Mycodo stops** is set to **On**. An empty tank and an unknown one are treated alike.
- An output that's **On**, and the Actions, go by what was last known for another 30 seconds. After that the Rule counts as ended. A sensor that's briefly interrupted, such as when you save its settings, doesn't send you two messages. Right after Mycodo starts, they wait for the first measurement for as long as one counts, and for a minute at least.

How old a measurement can be is set by **A measurement counts for**. If your sensor only measures every five minutes, two minutes isn't enough. A switch that's only recorded when it changes remains valid for as long as its Input works.

If you delete the sensor, the Rule can't work without it and is deactivated, and from then on nothing keeps the output off. Mycodo tells you so before you confirm.

To be told about the sensor itself, use a Rule whose condition is that the measurement is **Missing**.

A Rule only works while Mycodo does. It's not a substitute for a safety device: anything that can start a fire or a flood needs a cut-off that works without a computer.

## Buttons and switches

A button connected to a GPIO pin is a measurement that's on or off. A Rule with the condition **On** and an Action under **When it begins** runs that Action with each press, even a very short one. The Action can be **Output** to toggle a light, or **Run a command** to do what a button on another device's page does, such as **Done** in a program that waits for you.

Mechanical contacts often send several signals for a single press. **At most every** ignores any that follow too soon: with 1 second, one press counts once. When a beginning is ignored, so is its end. If you've also set **Again while it lasts, every**, the Actions run as soon as that time is over, provided the conditions are still met. An alarm that's been ignored because it came too soon after the last one is therefore only late.

## After a restart

A Rule remembers whether its conditions were met, so you don't get the same message again just because Mycodo was updated. What began or ended in the meantime is still acted on. If you'd rather have the Actions run again, set **When it was so before Mycodo was started again** to **Those of its beginning are run again**. This is useful if they set something on a device that loses its state in a power outage.

**For at least** continues counting if Mycodo itself was restarted within ten minutes, such as by an update. After a power outage or a restart of the computer, it starts over.

Conditions about the time of day or the day of the week wait until the computer has the [correct time](../system/running.md).

## Pausing a Rule

**Pause** lets go of everything: the outputs are no longer kept off or on, and whatever its Actions turned on ends as well. No Actions are run. It remains paused after a restart, until you press **Resume**. It then looks at its conditions as if it had just been activated.
