# Your first sensor

This guide adds an Input, shows it measuring, and covers where to look when one doesn't. The first half needs no hardware at all, since the computer Mycodo runs on can report how busy it is. The second half does the same with a real temperature and humidity sensor.

## 1. Add an Input

1. Open **Inputs** in the menu and press **Add**.
2. Find **CPU load** in the list and press its **Add** button.

This takes you to the page of the new Input. It's **Inactive**, as every device is when it's added, so that nothing runs before it has been configured.

## 2. Activate it

The CPU load Input has no settings that need to be made, so press **Activate**. After a few seconds its state changes to **Running** and the first measurements appear. From now on it measures every 30 seconds and stores each value in the database.

## 3. Change a setting

Under **Settings**, change the **Period** to 10 and press **Save**. The Input now measures every 10 seconds, and it didn't have to be deactivated for the change.

**Measure now** takes a measurement immediately instead of waiting for the period to pass, which makes it the quickest way to find out whether a sensor works.

## A sensor on the I2C bus

A sensor that's wired to the computer has at least one more setting, which is where it's connected. The HTU21D is an inexpensive temperature and humidity sensor that communicates over I2C, a bus of two wires that several devices can share, each with an address of its own.

1. If you haven't used I2C on this computer before, enable it with `sudo raspi-config`, under "Interface Options", "I2C".
2. Connect the sensor to 3.3 V, ground, GPIO2 (SDA), and GPIO3 (SCL). The [pins of each board](../reference/boards.md) show where these are on the header.
3. Add the Input **HTU21D**.
4. Select the bus on the Input's page. **See what answers** queries every address on that bus and lists the devices that respond. The HTU21D should be found at `0x40`.
5. Press **Save and activate**.

This Input has four measurements. The sensor itself reports temperature and humidity, and Mycodo calculates the dew point and the vapor pressure deficit (VPD) from the two. If you'd rather see the temperature in Fahrenheit, select it under **Shown in**. This only changes how it's displayed, not what's stored, so it can be changed back at any time.

## When it doesn't work

If the state is **Error**, the line beside it gives the reason. With an I2C sensor, it's usually one of these:

- __Nothing answers at the address.__ A wire is loose or two are swapped, or the sensor uses a different address than the one selected. **See what answers** will tell you which: if the sensor appears at another address, select that one, and if nothing appears at all, check the wiring. The **System** page [searches all buses at once](../system/computer.md#i2c-devices).
- __There's no I2C bus.__ I2C hasn't been enabled yet. Do the first step above, then restart the computer.

You don't have to reactivate the Input after correcting the problem. It tries again at every period, and the error clears with the first measurement that succeeds.

Next: [your first output](first-output.md).
