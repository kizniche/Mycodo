# Holding a setpoint

Most of what Mycodo is used for comes down to regulation: something is measured, something else can change it, and the measurement should stay at a *setpoint*, whether that's 24 °C, 60 % humidity, or a pH of 5.8. There are two Functions for this, and they go about it very differently.

## Bang-bang control or PID?

A **Bang-Bang Control** works like a thermostat. It turns the heater fully on when the temperature falls below the lower limit, and fully off when it rises above the upper one. The distance from the setpoint to each limit is the *hysteresis*. The temperature is always on its way from one limit to the other, never at rest, but the controller is simple to configure, works right away, and doesn't switch more often than it needs to.

A [PID controller](https://en.wikipedia.org/wiki/PID_controller) varies how much it heats. The closer the temperature gets to the setpoint, the less heat it applies, until it's applying exactly as much as is being lost. A well-tuned PID raises the temperature to the setpoint quickly, with little overshoot, and then holds it there with little oscillation. This precision comes at a price: it has to be tuned for the system it's controlling, and if it controls a relay, that relay switches in every period.

| Use a Bang-Bang Control for | Use a PID for |
| --- | --- |
| a fridge, a freezer, or anything else with a compressor | a grow tent, an incubator, a sous-vide bath, a mash |
| a room in which a degree more or less doesn't matter | anything that has to stay within a few tenths of a degree |
| a first attempt at regulating something new | a heater or a fan that's controlled by a duty cycle |

If you're undecided, start with bang-bang control. It takes a few minutes to set up, and it may turn out to be all you need.

### One output that works in both directions

Some outputs can both raise and lower a condition, depending on how far they're open. A valve that mixes warm and cold water is one. For these, select **Do both, with one output** under **It can**. The output has to be one with a duty cycle, and there are three of them to configure:

| Setting | Used when the measurement is | Initially |
| --- | --- | --- |
| **Duty cycle to increase it** | below the setpoint by more than the hysteresis | 90 % |
| **Duty cycle to maintain it** | between the two limits | 55 % |
| **Duty cycle to decrease it** | above the setpoint by more than the hysteresis | 20 % |

If a higher duty cycle makes it colder, as with a fan that brings in air from outside, enter them the other way around.

## How a PID controller works

At every period, the controller calculates the *error*, which is the difference between the setpoint and the measurement, and derives an output from it in three ways. The sum of the three is a percentage between 0 and 100 %. How much each one contributes is set by its gain.

- The __proportional__ part, **Kp**, responds to the present error. With a Kp of 10, a temperature that's 3 °C too low yields 30 %.
- The __integral__ part, **Ki**, responds to errors of the past by accumulating them. With a Ki of 0.5, a temperature that stays 1 °C too low adds another 5 % over 10 minutes. This is the part that compensates for the heat a system constantly loses. With the proportional part alone, the temperature would settle somewhat below the setpoint and stay there.
- The __derivative__ part, **Kd**, responds to how fast the measurement is changing. If the temperature is already rising quickly, it reduces the output, which dampens overshoot. It also amplifies any noise from the sensor, and most systems regulate well without it.

What the percentage does depends on the output. A relay is on for that portion of each period, so 30 % of a 30-second period is 9 seconds. A dimmer is set to a duty cycle of 30 %. A pump dispenses 30 % of the largest amount you allow in one run.

## Tuning the gains

There are no values that work for every system, because they depend on the power of the heater, the volume it heats, the insulation, and the surroundings. That's why tuning has a reputation for being difficult, and it does take patience, but it doesn't require any mathematics:

1. __Record the parts of the output.__ Turn on **P** and **I** under **Measurements** so you can see what each contributes. Their sum, **Raising**, is recorded from the start.
2. __Start with reasonable values.__ For a temperature, use the ones that are already entered. For anything else, consider the largest error you'd ever tolerate: **Kp** is 25 divided by that, and **Ki** is a twentieth of **Kp**. For a humidity that may be off by 10 %, this gives 2.5 and 0.125.
3. __Observe it for several hours__, or longer if it's an aquarium or a room, which respond slowly.
4. __Change one gain at a time__, and observe it again before you change another.

| What you see | What to do |
| --- | --- |
| It oscillates above and below the setpoint without settling | Halve **Ki**. If that isn't enough, halve **Kp**. |
| It overshoots once and then settles | This may be perfectly acceptable. If not, lower **Ki** a little. |
| It remains below the setpoint, and the output hardly increases | Raise **Ki**. |
| It takes a very long time to reach the setpoint | Raise **Kp**. |
| The output is at 100 %, and it still doesn't reach the setpoint | The heater isn't powerful enough, and no gain will change that. |
| The output jumps with every measurement | The sensor is noisy. Set **Kd** to 0, and if it already is, lower **Kp**. |

The gains can be changed while the PID is running, without starting it over.

If you have a tuned PID in Mycodo 8, its gains can't be copied as they are. There they yielded the number of seconds an output was on in each period, and here they yield a percentage. The command **Convert gains of Mycodo 8** converts them for you.

## Heating and cooling

When there's one output that raises and another that lowers, select **Do both, with an output for each**, and set a **Band**. As long as the measurement is within that distance of the setpoint, neither output is used. Without a band, a small overshoot from the heater would turn on the air conditioner, whose own overshoot would turn on the heater, and you'd be paying for both of them to fight each other.

## Holding it for a set time

Some things only need a temperature for so long: a mash for an hour, a sous-vide steak for two, a part in an annealing oven for four. Under **How long**, set **Holds it** to **For a set time, from when it's there**, and enter the time under **For**. The time doesn't begin when you press a button. It begins once the temperature is there, however long the heating takes.

**Close enough** defines what "there" means, such as 1 °C. The time counts while the measurement is within that distance of the setpoint. If someone opens the lid and the temperature drops further than that, the time waits until it's back, unless you select something else under **If it leaves that again, the time**. The distance has to be larger than the hysteresis or the band, because the controller does nothing within those.

When the time is over, the outputs go off and stay off, also if Mycodo is restarted. Under **After that** you can have it go on holding the setpoint instead. Either way you can have a message sent when it gets there and when it's done, with the Actions of the Function.

If you need longer, **More time** adds to it, even once it's over. A new setpoint while it's running keeps the time it already had, and after the time is over, it begins a new one. **Start its time over** begins again with the same setpoint.

After a power cut of less than an hour it goes on by itself where it was. If it was longer than that, a mash has cooled down and the oven is cold, so Mycodo leaves the outputs off and waits for you to press **Resume**. How long is too long can be changed as well. If its time was already over and it goes on holding the setpoint, it does so after any power cut, like a controller without a set time.

This is for a single temperature. If you need several one after the other, use a [program](../methods/programs.md), whose steps can wait in the same way.

## Setting the output by hand

A controller only knows the temperature. You know that the water should boil vigorously rather than just sit at 100 °C, or that you're about to add ten liters of cold water. With **Set by hand** you decide how much the output gives, such as 80 %, and the controller stops calculating until you press **Resume**.

- If there's one output that raises and another that lowers, a value below 0 is for the one that lowers.
- A relay that's controlled by a Bang-Bang Control can only be on or off, so it takes 100 % and 0 %. With a PID, a relay is on for that portion of each period, as usual.
- The limits you've set for the output still apply, and so does the need for a measurement. Without one, the output does what you selected under **Without a measurement**.
- When a PID takes over again, it starts from what you had set, so that the output doesn't jump.

If Mycodo is restarted, your setting stays, unless it was off for more than 10 minutes. After that nobody knows whether it's still what you want, and the controller regulates again.

This differs from **Hold**, which keeps the output at whatever the controller last gave, and from **Pause**, which lets go of the output altogether. None of the three stops a program that the controller follows: [that's done in Run a Program](../methods/running.md#stopping-the-program-or-one-heater).

## Dosing pumps

Regulating the pH or the nutrients of a reservoir differs from regulating a temperature in one important respect: a tent cools down again on its own, but acid that's been added to a reservoir stays there. For a nutrient solution, there's a Function made for this: [Regulate pH and EC](dosing.md). It also notices when a bottle is empty.

A PID can control a dosing pump too, but it will overdose unless it's configured for that:

- Set **Ki** to 0. The integral part would keep adding acid to make up for errors that have already been corrected.
- Set a **Period** long enough for each dose to mix before the next measurement is taken, such as 10 minutes.
- Set **Most per run** to a small amount. Several small doses that approach the setpoint are far safer than one that passes it.

## When there's no measurement

A controller can't regulate without a measurement, and at some point a sensor will fail. **Without a measurement** determines what the output does then. The default state, which is usually off, is the right choice for a heater. For a fan that prevents a tent from overheating, running it at a fixed percentage may be much safer than turning it off.
