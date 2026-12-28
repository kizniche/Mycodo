# Your first sensor

You'll add an Input, see it measure, and learn where to look when one doesn't. The first part needs no hardware: Mycodo measures how busy its own computer is.

## 1. Add it

1. Open **Inputs** in the menu and press **Add**.
2. Find **CPU load** in the list and press its **Add** button.

You're on its page now. It's **Inactive**.

## 2. Activate it

It has no settings that you'd have to make. Press **Activate**.

After a few seconds it says **Running**, and its newest values are there. From now on it measures every 30 seconds.

## 3. Change something

Under **Settings**, set **Period** to 10 and press **Save**. It measures every 10 seconds now. You don't have to stop it first.

**Measure now** measures at once, without waiting for the period. That's the quickest way to see whether a sensor works.

## A real sensor

A sensor on wires has a setting more: where it's connected. For an HTU21D, a small board that measures temperature and humidity:

1. Turn I2C on, if it isn't yet: `sudo raspi-config`, then "Interface Options", then "I2C".
2. Connect the sensor to the pins for 3.3 V, ground, GPIO2 (SDA) and GPIO3 (SCL). [Where they are](../reference/boards.md).
3. Add the Input **HTU21D**.
4. On its page, choose the bus. **See what answers** asks every address on the bus, and shows whether the sensor is there: the HTU21D answers at `0x40`.
5. Press **Save and activate**.

You now have four measurements: temperature, humidity, and the dew point and vapor pressure deficit that Mycodo works out from them. If you like Fahrenheit better, choose it under **Shown in**. What's stored stays the same.

## When it doesn't work

The state is **Error**, and the line with it says why. The common ones:

- __Nothing answers at the address:__ a wire is loose or swapped, or the sensor has another address. **See what answers** tells which.
- __There's no I2C bus:__ I2C isn't turned on. Do step 1 and restart the computer.

Mycodo tries again at the next period by itself, so once the wire is right, the error goes away.

Next: [your first output](first-output.md).
