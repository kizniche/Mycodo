# Your first output

You'll switch something by hand, and decide what it does when nothing tells it otherwise. A relay on a pin is the example. A [Kasa plug](../reference/outputs/kasa_plug.md) or a device that listens to [MQTT](../reference/outputs/mqtt_on_off.md) goes the same way, with its address in place of the pin.

## 1. Add it

1. Open **Outputs** and press **Add**.
2. Find **GPIO pin: on and off** and press its **Add** button.

## 2. Say where it is

- **Pin:** the one the relay's input is on. Mycodo goes by the pin's GPIO number: GPIO17 is pin 11 on the header. The list shows both, and what else a pin is for.
- **On is:** many relay boards switch on when the pin is `low`. If yours does the opposite of what you press, change this.

Press **Save and activate**.

## 3. Switch it

Under **Channels** press **On**. The relay clicks. Press **Off**.

- **On for that long** switches it off again by itself, after the seconds you type.
- **Hold off** keeps it off whatever asks for it, until you press **Release**. That's the one for working on a pump, and it even lasts over a restart of Mycodo.

An Output can have several channels: a power strip has one for each outlet.

## 4. What it's at otherwise

Below are settings that every channel has.

- **Default state** is what it's at when Mycodo starts, and whenever nothing controls it. **Off** suits nearly everything. A fan that must never stand still is a case for **On**, and a light that shouldn't blink each time Mycodo is updated for **Left as it is**. [More about that](../understand/outputs.md#left-as-it-is).
- **When Mycodo stops** is what it's left at when you stop or update Mycodo.

Under **Limits** you can say how it's to be treated, whoever asks:

- **Shortest time on** and **Shortest time off** protect what doesn't like to be switched often. A fridge's compressor wants some minutes of rest: 300 seconds off.
- **Longest time on** is for what does harm when it stays on, such as a pump.
- **Never on together with** keeps two outputs apart, such as a heater and a cooler.

[Who decides about an output](../understand/outputs.md) has the whole story.

Next: [your first automation](first-automation.md).
