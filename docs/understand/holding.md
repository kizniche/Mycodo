# Holding something at a value

You have something that measures and something that changes it, and want to stay at a *setpoint*: 24 °C, 60 % humidity, pH 5.8. Two Functions do that.

## Bang-Bang Control, or a PID?

A **Bang-Bang Control** is a thermostat. It switches the heater on when it's too cold and off when it's warm enough. The temperature goes up and down between two limits, which you set as the *hysteresis* below and above the setpoint. It's simple, it works at once, and it switches seldom.

A **PID** gives a part. The closer it gets to the setpoint, the less it gives, until it gives just what's lost. The temperature settles, instead of going up and down. But it has to be set up for its place, and a relay is switched in every period.

| Take a Bang-Bang Control for | Take a PID for |
| --- | --- |
| a fridge, a freezer, anything with a compressor | a tent, an incubator, a mash |
| a room where a degree doesn't matter | anything that has to stay within a few tenths |
| the first try at anything | a heater or fan with a duty cycle |

Begin with a Bang-Bang Control. If it's good enough, you're done.

### One output that heats and cools

Some outputs do both, and all that counts is how far they're open: a valve that mixes warm and cold water, for instance. Under **It can**, choose **Do both, with one output**. It takes an output with a duty cycle, and has three of them:

| Setting | When | At first |
| --- | --- | --- |
| **Duty cycle to increase it** | below the setpoint by more than the hysteresis | 90 % |
| **Duty cycle to maintain it** | in between | 55 % |
| **Duty cycle to decrease it** | above the setpoint by more than the hysteresis | 20 % |

If more of it means colder, as with a fan that brings in outside air, enter them the other way around.

## How a PID works it out

Every period it asks three questions, and adds up the answers. What comes out is a percentage, 0 to 100 %.

- __P: how far away is it?__ With **Kp** at 10 and 3 °C too cold, that's 30 %.
- __I: how long has it been away?__ With **Ki** at 0.5 and 1 °C too cold, it adds 5 % more in 10 minutes. That's what makes up for the heat a tent always loses: without it, the temperature would settle a little below the setpoint and stay there.
- __D: how fast is it coming?__ With **Kd** above 0 it gives less when the temperature is already rising quickly. Most setups do well without.

What the percentage means depends on the output. A relay is on for that part of each period: 30 % of 30 seconds is 9 seconds. A dimmer is set to 30 %. A pump gives 30 % of the most you let it give in one run.

## Finding the right gains

There's no table for this, since it depends on the heater, the size, the insulation and the place. But there's a way:

1. __See what it does__: tick **P** and **I** under **Measurements**, so they're recorded. **Raising**, the sum of them, is from the beginning.
2. __Begin with the values that are there__, for a temperature. For anything else: how far off is the most you'd ever accept? **Kp** is 25 divided by that, and **Ki** a twentieth of **Kp**. For a humidity that may be 10 % off that's 2.5 and 0.125.
3. __Watch it for some hours__, and longer for a tank or a room.
4. __Change one thing at a time__, and wait again.

| What you see | What to do |
| --- | --- |
| It goes above and below again and again | Halve **Ki**. If that isn't enough, halve **Kp**. |
| It shoots past the setpoint once and then settles | That may be fine. Otherwise lower **Ki** a little. |
| It stays below the setpoint, and what it gives hardly grows | Raise **Ki**. |
| It takes very long to get there | Raise **Kp**. |
| It's at 100 % and still doesn't get there | The heater is too weak. No gain helps. |
| The output jumps about with every measurement | The sensor's value jumps. Set **Kd** to 0. If it is already, lower **Kp**. |

You can change the gains while it runs. It doesn't begin anew.

Where you have gains from Mycodo 8, the command **Convert gains of Mycodo 8** works out what they are here.

## With two outputs

Choose **Do both, with an output for each** when something heats and something else cools. Then set a **Band**: within that distance of the setpoint neither does anything. Without it they'd take turns, and you'd pay for both.

## A pump that doses

A tank isn't a tent. When you've added acid, the pH stays down: it doesn't drift back in minutes. So:

- Set **Ki** to 0. It would go on adding for what was already dosed.
- Make the **Period** long enough for a dose to mix, such as 10 minutes.
- Set **Most per run** low. Several small doses are safer than one large one.

## When there's nothing to go by

If the sensor stops, the Function can't know what's needed. Under **Without a measurement** you choose what happens then. The default state, which is mostly off, is right for a heater. For a fan that keeps a tent from overheating, a fixed percentage can be the safer choice.
