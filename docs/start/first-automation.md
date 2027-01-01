# Your first automation

With a sensor that measures temperature and a relay that switches a heater, all that's missing is something to connect the two. This guide builds a thermostat from them, and then deliberately breaks it to show what happens. It uses the HTU21D and the relay of the previous two guides, but any temperature Input and any on/off Output will do. The heater can stay unplugged for now, since the click of the relay is enough to follow along.

## 1. Add a Function

1. Open **Functions** and press **Add**.
2. Find **Bang-Bang Control** and press its **Add** button.

Bang-bang control is the engineering term for a controller that only knows two states, fully on and fully off, which is how the thermostat on most walls works. **What it does**, at the top of the page, describes the Function and its settings in more detail. Every Function has such a description.

## 2. Configure it

Check the temperature your sensor currently measures. This example assumes it's 22 °C.

| Setting | Value |
| --- | --- |
| **Measurement** | the temperature of the sensor |
| **Setpoint from** | **A number** |
| **Setpoint** | 24, or two degrees above the current temperature |
| **It can** | **Raise it: heat, humidify, add** |
| **Output that raises it** | the relay |
| **Hysteresis below** | 0.5 |
| **Hysteresis above** | 0.5 |

Press **Save and activate**.

## 3. Watch it regulate

At 22 °C the temperature is below 23.5 °C, the lower limit, so the relay turns on. The page of the Function summarizes this in one line: the temperature, the setpoint, and that it's raising.

Warm the sensor between your fingers. Once it passes 24.5 °C the relay turns off, and as the sensor cools it remains off at 24 °C and at 23.9 °C, until it falls below 23.5 °C and the relay turns on again. The distance between the two limits is called *hysteresis*. If there were none, the relay would switch at every small fluctuation around 24 °C, and wear out long before it had to.

## 4. Try to disturb it

Open the page of the relay, which now says that it's controlled by your Function. If you switch it by hand, Mycodo asks for how long, because the Function would otherwise switch it back a moment later. This is called a __manual override__. When its time is up the Function takes control again, and **Give back now** ends it sooner. Do that before you continue.

Now see what happens when the sensor fails. Wait until the relay is on, then disconnect the sensor. Nothing changes for the first two or three minutes, because the last measurement is still considered recent enough to act on. After that the Function reports an error and the relay goes to its default state, which is off. A thermostat that kept heating by the last temperature it knew could heat for days, and this is what prevents it. Reconnect the sensor and the regulation resumes without any help from you.

## 5. Where to go from here

- **Set the setpoint**, under **Commands**, changes the temperature without opening the settings.
- A [method](../methods/index.md) changes the setpoint over time, for a night that's cooler than the day.
- A [PID controller](../functions/holding.md) regulates more closely than any thermostat can, if half a degree in either direction is too much for what you're doing.

You've now used the three kinds of parts that every Mycodo system is made of. [How the parts work together](parts.md) explains why they're separate, and what you gain from it.
