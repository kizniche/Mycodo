# Who decides about an output

An output can be switched by hand, used by several Functions at once, and restricted by limits of its own. Sooner or later these will contradict each other, and this page explains which of them prevails.

## Functions request, Mycodo decides

A Function never switches an output directly. It makes a *request*, such as "on", "at 40 %", or "on for 60 seconds", and Mycodo sets the output according to all the requests that exist for it.

| What's requested | What the output does |
| --- | --- |
| Several Functions request on or off | It's on as long as at least one of them requests on. |
| Several Functions request a duty cycle | It's set to the highest one. |
| Several Actions request something "until something switches it" | The last one counts, even if it requested off. |
| Nothing is requested, but a Function is in control of it | It's off. |
| Nothing is requested, and no Function is in control | It's in its **Default state**. |

Take an exhaust fan that's used by two Functions, one that regulates temperature and one that regulates humidity. If the temperature is fine but it's too humid, the fan runs, and neither Function needs to know that the other exists.

A [Rule](../functions/rules.md) can also keep an output *off*. This overrules every request, because it's meant for cases like a pump without water. The page of the output shows which Rule it is, and the reason.

A PID, a Bang-Bang Control, and a Follow Function are *in control* of their outputs for as long as they're working, even while they request nothing. A Timer is only in control during the time it requests something, and a Rule while its conditions are met.

## Left as it is

The **Default state** can also be **Left as it is**, in which case nothing is switched when Mycodo starts. A light that was on before an update is still on after it, provided that **When Mycodo stops** is set to leave it alone too. Mycodo asks the device what state it's in, and if the device can't tell, the state is unknown until something switches it.

From then on it remains the way you or an Action switched it. The exception is anything that was meant to be temporary, after which the output turns *off*:

- when a duration it was turned on for has passed, or a manual override has ended. Mycodo remembers this time, so it also applies if Mycodo is updated or the power fails in between: the output is turned off at that time, or as soon as Mycodo runs again.
- when a Function that was in control of it is deactivated or fails, or still has nothing to go by one minute after Mycodo started, such as a measurement or the correct time

Without this exception, a heater would remain on because the thermostat that turned it on no longer exists. A GPIO pin only offers this choice if its state can be read back, since pins are reset when the computer starts.

## Devices that miss a command

A relay that's wired to a pin does what the pin does. A plug on Wi-Fi may miss a command, and from then on Mycodo assumes a state that the plug isn't in. With **Force Command** enabled in the settings of the channel, every request of a Function or an Action is sent to the device, even if it should already be in that state. This is enabled by default for outputs that are reached over a network or Bluetooth, and for linked outputs. Anything you switch by hand is always sent.

## Giving one Function priority

The rule that an output is on while anything requests it isn't always what you want. Suppose a tent has a good sensor and an inexpensive one as a backup, each with its own Bang-Bang Control for the same heater. The backup should only take over if the good sensor fails, not add its opinion while both are working.

For this, assign numbers under **Which Function decides** on the page of the output. The Function with number 1 has the sole decision, both on *and* off, for as long as it works. If it fails, has no measurement, or is paused or deactivated, the next one takes over. Functions without a number come after all of those that have one.

There's one setting to check for this to work. When its sensor fails, the first Function has to give up control, which it does if **Without one, the outputs** is set to **Go to their default state** under **Without a measurement**. If you've set a percentage there instead, it keeps deciding.

## Switching by hand

- __If no Function controls the output__, **On** and **Off** switch it, and it stays that way.
- __If a Function controls it__, anything you switch would be reversed moments later. Mycodo therefore asks how long your decision should last, and calls this a __manual override__. The page shows when it ends and which Function will take over. **Give back now** ends it early.
- **Hold off** and **Hold on** switch the output and keep it there until you release it, regardless of any request. They're available while no Function controls the output. If one does, use an override.

An override or a hold to *off* survives a restart of Mycodo, because a pump you've turned off to work on must not start by itself. It also remains off while Mycodo is stopped, even if **When Mycodo stops** is set to **On**. An override or a hold to *on* doesn't survive a restart.

## Several outputs as one

If four lights always turn on and off together, they don't need four Actions. The Output **Linked outputs** has a single channel that switches all the outputs in its list, and can be used by hand, in a schedule, or with a button, like any other output.

- **Invert** is for an output that should do the opposite, such as a fourth light that turns off when the other three turn on. Two outputs that are **Never on together with** each other, like the two directions of a motor, can be linked this way too. If a wait is set between them, press again after it has passed.
- Each output in the list can still be switched individually. What state the linked output is in then depends on **It's on when**: any of them are on, all of them are, or the first one is.
- An output that you've turned off individually stays off until the next request for the linked output, such as a schedule at sunset or **On** by hand, which turns on all that aren't on yet.
- An output that doesn't respond, is on hold, or is controlled by a Function doesn't prevent the others from being switched. The page of the linked output names it and gives the reason. If the request comes from a Function or an override, Mycodo tries that output again every 30 seconds, or as soon as its shortest time off has passed.
- An output whose device is activated later, such as a plug you only activate in the evening, is set to whatever a Function or an override still requests. If you switched the linked output by hand, it starts in its own default state.
- **On for that long**, a timer, and a longest time on turn all of them off when the time is up, including any that were turned on individually in the meantime. If Mycodo is restarted before that, each output that's **Left as it is** still turns off at that time. One with **Invert** isn't turned back on in this case, and stays as it was.

A hold and the limits of a linked output only apply to what goes through it. If "All pumps" is held off, a schedule that uses one of those pumps directly will still turn it on, so if you're working on a pump, hold off that pump and not the group. While "All pumps" is held off, or overridden to off, its pumps do remain off when Mycodo stops and starts, whatever is set for them. The exception is a pump with **Invert**: with a hold it starts in its own default state, and with an override it's turned on.

If a Function controls the linked output and you switch its lights individually, until the group as a whole counts as the opposite of what the Function requests, all of them are switched back after 30 seconds. To keep them your way for longer, override the linked output, or hold the individual light.

Removing an output from the list leaves it as it is, even if it was turned on for a limited time. Activating a linked output doesn't switch anything, and neither does the linked output when Mycodo starts, because each output in it has a **Default state** of its own. When you deactivate a linked output, its outputs go to the state selected under **When it's deactivated**. A linked output can contain other linked outputs, as long as they don't form a circle.

To toggle a light with a single button, use the Action **Output** with **Toggle: on if it's off, off if it's on**.

## Limits that always apply

These settings of a channel apply to everything that switches it, including you:

| Setting | What it does | Useful for |
| --- | --- | --- |
| **Shortest time on**, **Shortest time off** | A change that comes too soon is delayed. | compressors, gas valves, relays |
| **Longest time on** | It's turned off after this time, no matter what turned it on. You choose whether it then rests for a while or remains off until you allow it again. | pumps, heaters, anything that can flood or burn |
| **Never on together with** | It isn't turned on until the other output is off, plus a wait if you've set one. | heating and cooling, the two directions of a motor |

A request that's delayed by a limit isn't lost. It's carried out as soon as the limit allows it, and the page of the output shows what it's waiting for. Switching by hand is a little different: if you turn an output *on* that no Function controls, and a limit prevents it, the page tells you why, and you'll have to press again later. Turning it *off* is carried out automatically once the shortest time on has passed.

The shortest time on isn't waited for when you press **Hold off**, deactivate the Output, or stop Mycodo. In these cases it's turned off immediately, which is worth keeping in mind for a compressor.

## Outputs that don't respond

A plug that's out of range or a relay board that's come loose can't be switched, and the output shows an error. If it was supposed to turn *off*, Mycodo keeps trying, first after a second and later every 30 seconds, and the page says that it should be off. What Mycodo requested and what the device reports are stored separately, so you can always see if they differ.
