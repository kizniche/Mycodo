# Your first output

This guide switches a relay by hand and then decides what state it's in when nothing controls it, which deserves more thought than it usually gets. A relay on a GPIO pin serves as the example. A [Kasa plug](../reference/outputs/kasa_plug.md) or a device that subscribes to [MQTT](../reference/outputs/mqtt_on_off.md) is set up the same way, except that it has an address instead of a pin.

## 1. Add an Output

1. Open **Outputs** and press **Add**.
2. Find **GPIO pin: on and off** and press its **Add** button.

## 2. Select the pin

- **Pin** is the one connected to the relay's input. Mycodo uses GPIO numbers, which aren't the same as the position on the header: GPIO17 is pin 11, for example. The list shows both, along with any other purpose a pin has.
- **On is** determines whether the relay is switched on by a `high` or a `low` signal. Many relay boards are active low. If yours turns off when you press on, this is the setting to change.

Press **Save and activate**.

## 3. Switch it

Under **Channels**, press **On**, and you should hear the relay click. **Off** releases it. An Output can have more than one channel, such as a power strip that has one for each of its outlets.

There are two more ways to switch it:

- **On for that long** turns it off again after the number of seconds you enter.
- **Hold off** keeps it off until you press **Release**, regardless of what asks for it to be on, and even if Mycodo is restarted in the meantime. Use it when you're working on a pump and don't want a Function to start it.

## 4. Decide what it does by default

Every channel has a set of settings below its buttons. The first two are about the times when nobody is deciding:

- **Default state** is the state the output is in when Mycodo starts, and whenever nothing controls it. **Off** is right for nearly everything. A fan that must never stop is a reason to choose **On**, and a light that shouldn't turn off each time Mycodo is updated is a reason to choose [Left as it is](../understand/outputs.md#left-as-it-is).
- **When Mycodo stops** is the state it's left in when Mycodo is stopped or updated.

**Limits** protect the device that's connected, and apply no matter who or what switches it:

- **Shortest time on** and **Shortest time off** are for devices that are damaged by rapid cycling. The compressor of a fridge, for instance, needs a few minutes for the pressure to equalize before it starts again, so 300 seconds off is a common choice. The shortest time on isn't waited for when you press **Hold off** or stop Mycodo.
- **Longest time on** is for anything that causes harm if it's left on, such as a pump that would empty a reservoir onto the floor.
- **Never on together with** prevents two outputs from being on at the same time, such as a heater and an air conditioner.

[Who decides about an output](../understand/outputs.md) explains what happens when several Functions use the same one.

Next: [your first automation](first-automation.md).
