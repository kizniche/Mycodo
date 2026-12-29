# Your first automation

Now the sensor decides about the relay. You'll build a thermostat: a heater goes on when it's too cold, and off when it's warm enough. You need the HTU21D and the relay of the last two pages, or any other Input for a temperature and Output that's on or off. Leave the heater unplugged at first: the relay's click tells you enough.

## 1. Add it

1. Open **Functions** and press **Add**.
2. Find **Bang-Bang Control** and press its **Add** button.

**What it does** explains it, and how to set it up. Every Function has that.

## 2. Tell it what you want

Look at the temperature your sensor shows now. The example assumes 22 °C.

| Setting | Choose |
| --- | --- |
| **Measurement** | the sensor's temperature |
| **Setpoint from** | **A number** |
| **Setpoint** | 24: two degrees above what it's now |
| **It can** | **Raise it: heat, humidify, add** |
| **Output that raises it** | the relay |
| **Hysteresis below** | 0.5 |
| **Hysteresis above** | 0.5 |

Press **Save and activate**.

## 3. See it work

It's 22 °C, which is below 23.5, so the relay clicks on. The Function's page says so in one line: the temperature, the setpoint, and that it's raising.

Now warm the sensor between your fingers. Above 24.5 °C the relay clicks off. Let it cool: it stays off at 24, and at 23.9, and only goes on again below 23.5. That gap is the *hysteresis*, and it's there on purpose. Without it the relay would click at every small change.

## 4. Try to get in its way

Open the relay's page and look at what it says: it's controlled by your Function. When you switch it by hand now, that's a __manual override__. You choose for how long, and after that the Function decides again. **Give back now** ends it sooner. Do that before you go on, or the relay stays as you've set it.

Then see what happens without the sensor. Wait until the relay is on, and pull the sensor's wire. For two to three minutes nothing changes, since a value counts for a while. After that the Function shows an error, and the relay goes to its default state, off. A sensor that breaks doesn't leave your heater on. Put the wire back, and it goes on by itself.

## 5. Make it yours

- **Set the setpoint**, under **Commands**, changes the temperature without opening the settings.
- For a colder night, let the setpoint follow a schedule: [methods](../understand/methods.md).
- For something that has to be held closer than half a degree, use a [PID](../understand/holding.md).

You've now used the three parts that everything in Mycodo is made of. [How they fit together](../understand/parts.md) goes on from here.
