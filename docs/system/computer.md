# The computer, its pins and its I2C devices

The **System** page shows what's connected to the computer Mycodo runs on and how the computer itself is doing.

## Pins

If Mycodo runs on a [board it knows](../reference/boards.md), such as a Raspberry Pi, its 40 pins are shown in the same arrangement as on the board. Pin 1 is the square one at the top left. Each pin has the name Mycodo uses for it, and what it's used for:

- **A device of yours**, with its name, which opens its page. An Output also shows whether it's on or off, or its duty cycle, and an Input whether the pin is high or low at the moment.
- **A device that isn't active.** The pin is free right now, but it's needed again once the device is activated, so choose another one for whatever you're about to connect.
- **A bus**, such as I2C, SPI, 1-Wire or a serial port. It only appears while the bus is turned on. The pins of a bus that's turned off can be used like any other.
- **The system**, which Mycodo doesn't offer you.

The rest are free, and show their other use, if they have one, and whether they're high or low. Mycodo only reads this, so an open page has no effect on your outputs. It comes from `pinctrl`, a command of Raspberry Pi OS that older versions don't have. Without it, the pins are shown without high and low, and without the buses.

On a phone there's less room, so only the most important part is displayed.

## I2C devices

Each of your devices on an I2C bus is listed with its address and whether it's running. This is the place to look when a sensor has stopped measuring, or when you've connected one and don't know its address.

**Search** asks every address on every bus whether something is there. Addresses your active devices are using are left alone, as some sensors lose a measurement if they're interrupted. You then see what else there is:

- **Not set up** is something that answered and that none of your devices use. An address doesn't say what it belongs to, and many chips share one, but Mycodo lists the modules that it could be for. Select one to add it.
- **Doesn't answer** is a device of yours that isn't there. A wire may be loose, or it may have lost its power.
- **The system's** is a chip that Linux uses itself, for instance a clock.

Buses without anything on them are combined into a single line, which you can open to see what each bus is. If you have a multiplexer, such as a TCA9548A that Linux has been set up for, its channels are listed below the bus it's on. The buses of HDMI ports are for the monitor, so they're not searched.

## Computer

The model, temperature, memory and disk space, how long the computer has been on, and its address in your network.

On a Raspberry Pi, **Power supply** says whether the voltage is high enough at the moment. If it's too weak, the computer slows down, and it can restart or damage its SD card. That's often the cause of problems that seem to have no explanation. Use a better power supply, a shorter cable, or a powered hub for your USB devices.
