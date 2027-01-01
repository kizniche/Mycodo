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
| A pH, conductivity or PT1000 probe on a board of Atlas Scientific | [Atlas pH](../reference/inputs/atlas_ph.md), [Atlas EC](../reference/inputs/atlas_ec.md), [Atlas PT-1000](../reference/inputs/atlas_pt1000.md) |
| A DS18B20 or a relative of it, on a 1-Wire bus | [DS18B20](../reference/inputs/ds18b20.md) |
| A sensor that gives a voltage, such as many for soil moisture or pressure | [ADS1115](../reference/inputs/ads1115.md), a converter that the sensor is connected to. What the voltage stands for is set with [rescaling](measurements.md#rescaling) |
| A switch, a door contact, or a float switch on a pin | [GPIO pin: switch](../reference/inputs/gpio_switch.md) |
| A flow meter, an anemometer, or a fan's tachometer on a pin | [GPIO pin: pulses](../reference/inputs/pulse_counter.md) |
| A sensor that publishes to an MQTT broker, such as one with Tasmota or ESPHome, or through Zigbee2MQTT | [MQTT: values from topics](../reference/inputs/mqtt_subscribe.md) |
| A LoRaWAN node on The Things Network | [The Things Network: values of a device](../reference/inputs/ttn_storage.md) |
| Nothing yet, or you want to keep an eye on the computer | The [System Measurements](../blueprints/system-measurements.md) Blueprint, which adds the Inputs for it together with a dashboard |

The Inputs for the DS18B20, the SHT3x, the SCD4x, the ADS1115 and the boards of Atlas Scientific are new. They were written from the datasheets and tested with simulated sensors, but not yet with real ones. If you have one of them, [tell us](https://github.com/kizniche/Mycodo/issues) whether it works, and above all if it doesn't.

If your sensor isn't among them, it takes a [module](../develop/modules.md), which is a file that describes how the sensor is read.

--8<-- "inputs.md"
