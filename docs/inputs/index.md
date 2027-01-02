# Inputs

An Input acquires measurements and stores them. It usually reads a sensor, but it can also record the state of a pin, a value that another device publishes over MQTT, or something about the computer itself, such as the temperature of its processor. Everything else in Mycodo builds on what the Inputs record: dashboards show it, and Functions regulate by it.

## Adding one

1. Open **Inputs** in the menu and press **Add**. You can search by the name of the sensor, by its maker, or by what it measures.
2. Press **Add** beside the one you need. It's added inactive, and its page opens.
3. Make its settings. For a sensor that's wired to the computer, the most important one is where it's connected.
4. Press **Save and activate**. The first measurements appear within its period, and **Measure now** takes one right away.

[Your first sensor](../start/first-sensor.md) goes through this with an example, and explains where to look if nothing is measured. To see what's measured over time, add a graph to a [dashboard](../dashboards/index.md).

## Which one to use

| What you have | Input |
| --- | --- |
| A sensor that's wired to the computer, for example over I2C | The one with the sensor's name, such as [HTU21D](../reference/inputs/htu21d.md) |
| A probe on a board of Atlas Scientific, for pH, conductivity, dissolved oxygen, ORP or temperature, or one of their sensors | The one that begins with Atlas and what it measures, such as [Atlas pH](../reference/inputs/atlas_ph.md) |
| A DS18B20 or a relative of it, on a 1-Wire bus | [DS18B20](../reference/inputs/ds18b20.md) |
| A sensor that gives a voltage, such as many for soil moisture or pressure | [ADS1115](../reference/inputs/ads1115.md), a converter that the sensor is connected to. What the voltage stands for is set with [rescaling](measurements.md#rescaling) |
| A switch, a door contact, or a float switch on a pin | [GPIO pin: switch](../reference/inputs/gpio_switch.md) |
| A flow meter, an anemometer, or a fan's tachometer on a pin | [GPIO pin: pulses](../reference/inputs/pulse_counter.md) |
| A sensor that publishes to an MQTT broker, such as one with Tasmota or ESPHome, or through Zigbee2MQTT | [MQTT: values from topics](../reference/inputs/mqtt_subscribe.md) |
| A LoRaWAN node on The Things Network | [The Things Network: values of a device](../reference/inputs/ttn_storage.md) |
| Nothing yet, or you want to keep an eye on the computer | The [System Measurements](../blueprints/system-measurements.md) Blueprint, which adds the Inputs for it together with a dashboard |

The Inputs for the DS18B20, the SHT3x, the SCD4x, the ADS1115 (also with pH and EC probes), the MH-Z19B and the boards of Atlas Scientific are new. They were written from the datasheets and tested with simulated sensors, but not yet with real ones. If you have one of them, [tell us](https://github.com/kizniche/Mycodo/issues) whether it works, and above all if it doesn't.

If your sensor isn't among them, it takes a [module](../develop/modules.md), which is a file that describes how the sensor is read.

## A sensor on a serial port or USB

Some sensors send text or bytes over two wires, TX and RX, instead of using a bus. That's a serial port, also called a UART. A Raspberry Pi has one on its pins, and an adapter with an FTDI chip or a similar one adds more over USB.

1. To use the port on the Raspberry Pi's pins, run `sudo raspi-config`, and go to "Interface Options", "Serial Port". Answer no to the login shell, yes to the serial port hardware, and restart the Raspberry Pi. If the login shell is left on, the system uses the port itself. A USB adapter needs none of this.
2. Connect the sensor's TX to RX, and its RX to TX.
3. In the Input's settings, click the field of the port to see the ports there are. `/dev/serial0` is the one on the pins. For USB, use a name that begins with `/dev/serial/by-id/`: it belongs to that adapter, while `/dev/ttyUSB0` can become another one when several are plugged in.

Only one device can use a port at a time. If an adapter is unplugged, the Input shows an error, and goes on when it's back.

--8<-- "inputs.md"
