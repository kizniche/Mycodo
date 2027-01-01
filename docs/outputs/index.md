# Outputs

An Output acts on the environment: it switches a relay, sets the speed of a fan or the brightness of a light, or sends a value to a device on the network. What it has to switch is connected to one of its *channels*. A relay on a pin has one channel, and a power strip has one for each outlet, which can be named, limited, and switched on its own.

An Output only knows how to switch something, and not when. That's decided by you, with the buttons on its page or on a [dashboard](../dashboards/widgets.md#output), or by a [Function](../functions/index.md).

## Adding one

1. Open **Outputs** in the menu and press **Add**.
2. Press **Add** beside the one you need. It's added inactive, and its page opens.
3. Make its settings, such as the pin, and check the **Default state** of each channel. That's the state it's in when Mycodo starts, and whenever nothing controls it.
4. Press **Save and activate**, and try it with its buttons before you let a Function use it.

[Your first output](../start/first-output.md) goes through this with a relay.

## Which one to use

| What you want to switch | Output |
| --- | --- |
| A relay, or anything else that's turned on and off by a pin | [GPIO pin: on and off](../reference/outputs/gpio_on_off.md) |
| A fan or an LED driver that takes a PWM signal | [GPIO pin: PWM](../reference/outputs/gpio_pwm.md) |
| A smart plug or a power strip from Kasa | [Kasa plug](../reference/outputs/kasa_plug.md), or the strip with as many outlets as yours |
| A device that listens to an MQTT broker, such as one with Tasmota, ESPHome, or Shelly | [MQTT: on and off](../reference/outputs/mqtt_on_off.md), [MQTT: duty cycle](../reference/outputs/mqtt_duty_cycle.md), or [MQTT: a value](../reference/outputs/mqtt_value.md) |
| A peristaltic pump that gives a volume, such as a dose of nutrients | [Peristaltic Pump: Atlas Scientific](../reference/outputs/pump_atlas_ezo_pmp.md). It's new, and hasn't been tried with a real pump yet |
| Several outputs at once, such as all the lights of a room | [Linked outputs](../reference/outputs/linked_outputs.md) |

Several Functions can use the same output, you can switch it by hand in between, and it can have limits such as a longest time on. [Who decides about an output](control.md) explains what happens when these don't agree.

--8<-- "outputs.md"
