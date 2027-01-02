# Regulating pH and EC

In a hydroponic system, the plants get everything they need from the water, and they change that water all day long. They take up nutrients, which lowers the *electrical conductivity* (EC), and the pH drifts along with it. **Regulate pH and Electrical Conductivity** keeps both in range with up to six pumps: one for acid, one for base, and up to four for nutrients.

## How it works

It doesn't calculate how much is needed. It gives one small dose, waits for it to mix, measures again, and decides anew. With a setpoint of 5.85 and a hysteresis of 0.35, the pH may be anywhere from 5.5 to 6.2. At 6.3 it gives a dose of acid, five minutes later perhaps another, and at 6.2 it stops.

Only one thing is corrected at a time, in this order:

1. __A pH in the danger range__, below 5.0 or above 7.0 unless you change that. Acid or base is given, and everything else waits. Only if that can't be given, because there's no such pump or it was stopped, are the nutrients still looked after.
2. __An EC that's too low.__ All nutrients are given, one after the other. They come before the pH because most of them change it.
3. __A pH that's out of range.__

An EC that's too high can't be corrected with any of these pumps, because it takes water. You can have a message sent, or let an Action open a valve for fresh water for a few seconds.

## Setting it up

You need an Input for each sensor, and an Output for each pump. This works with relays and ordinary peristaltic pumps, which are on for a number of seconds, and with pumps that dispense a volume, such as the [EZO-PMP](../reference/outputs/pump_atlas_ezo_pmp.md) from Atlas Scientific. You can mix the two.

1. Calibrate your sensors. Whatever a sensor gets wrong, this will faithfully add to the reservoir.
2. Add **Regulate pH and Electrical Conductivity** under **Functions**, and select the measurements. If you only want to regulate one of the two, leave the other empty.
3. Enter the setpoint and the hysteresis of each. There's no default for the EC, because it depends on your plants: lettuce grows at about half of what tomatoes need.
4. Select the outputs of the pumps you have, and how much one dose is.
5. Under **Actions**, add a message to each of the four lists, so that you know when it needs you.
6. Press **Save and activate**, and stay with it for the first few doses.

### How large a dose should be

Start with an amount that changes the pH by about 0.1. To find it, press **Pause**, turn the acid pump on by hand for two seconds, wait for it to mix, and look at the graph. The hysteresis should be larger than what one dose changes, or else acid and base will take turns.

The amounts of the nutrients are their ratio. If the label says 3 mL of A to 2 mL of B, enter 3 and 2.

### How long to wait

The **Period** is the time from one dose to the next. Five minutes suits a small reservoir with a circulation pump. If the pH keeps falling for a while after a dose, the period is too short, and it will give more than it should.

A new dose also waits for a measurement that was taken after the last one. If your sensor is only read every ten minutes, a period of five won't make it any faster.

**Wait Between Nutrients** keeps concentrated nutrients apart. Calcium from one bottle and sulfate or phosphate from another form a solid where they meet undiluted, and it doesn't dissolve again. A pump that can't report when it has finished is counted from when it began, so for one that takes long, increase the time.

## A setpoint that changes

Seedlings need less than plants that are bearing fruit. Instead of a number, the setpoint can come from a [program](../methods/programs.md) with an EC of 800 µS/cm for the first week and 1600 by the fourth, or from a [schedule](../methods/schedules.md). Where the program has no setpoint, or once it's been stopped, nothing is given, not even in the danger range.

## When something goes wrong

Acid can't be taken out again, so this Function would rather do nothing than guess.

| What happens | What it does |
| --- | --- |
| __Doses change nothing.__ A bottle is empty, a hose has slipped out, or the sensor is stuck. | After 10 doses it stops giving that solution and runs the Actions under **When a solution isn't given any more**. The others go on. Once you've fixed it, press **Dose Again**. |
| __A sensor stops measuring.__ | Nothing is given for it. The other measurement is still regulated. |
| __A pump doesn't respond__, or you've overridden it. | It tries again next time. If the pump reported an error, it may have given something all the same, so that dose counts toward the 10 above and toward **Most per Day**, but not toward the total. If it's one of several nutrients, that one is given before any other, so that the ratio stays right. |
| __Mycodo is restarted.__ | It waits until the period since the last dose is over, and for a new measurement. If this was in the middle of several nutrients, the rest of them aren't given, so their ratio is off that one time. The same happens if you change a setting right then that starts it anew, such as an output. |

For a very large reservoir, ten doses may really change less than 0.1. Increase **Stop After Doses Without Effect**, or lower **Smallest Effect on the pH**.

As a last safeguard, each solution has a **Most per Day** among its advanced settings. It isn't set unless you enter something. Think of how much would do harm to your plants, and enter less than half of that: the 24 hours begin with the first dose and then start over, so there can be one amount just before and another right after. When one of the nutrients has had that much, the others aren't given either.

## Seeing what was given

Its page shows the pH and the EC with their ranges, when it looks again, and how much of each solution was given in total. With a new bottle, **Reset Totals** starts counting from 0, and you'll know how much is left.

Every dose is recorded as a measurement. Add **Acid** to a graph next to the pH, and you can see what each dose did. A pump that dispenses a volume is recorded in mL, and a relay in seconds, under **Acid, time**.

## Doing it by hand

While this Function is active, the pumps are its own. To fill an empty hose or add something yourself, press **Pause** first. It stays paused until you press **Resume**, even after a restart. After that it waits for one period, so that what you added can mix, and for a new measurement.
