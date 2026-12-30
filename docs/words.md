# Words

__Action__: One thing a Function does when its time comes, or an Input with each measurement: switch an output, wait, write in the log. [More](understand/parts.md)

__Active__: A device that's been switched on in Mycodo. One that isn't does nothing and keeps its settings.

__Channel__: One of the things an Output switches. A power strip with six outlets is one Output with six channels.

__Daemon__: The part of Mycodo that runs all the time. It measures, switches and runs Functions, also while no browser is open.

__Default state__: What an output's channel is at when Mycodo starts, and whenever nothing controls it. It can also be left as it is. [More](understand/outputs.md)

__Device__: What Mycodo calls every Input, Output and Function you've added.

__Duty cycle__: How much of the time something is on, from 0 to 100 %. A light at 30 % is on for 30 % of each thousandth of a second, which looks like a dimmed light.

__Function__: What makes things happen by itself. [More](understand/parts.md)

__Gain__: How strongly a PID acts: Kp, Ki and Kd. [More](understand/holding.md)

__GPIO__: The pins of a Raspberry Pi and boards like it, that a program can switch or read. GPIO17 is the pin's name, not its place on the header.

__Hold__: Switches an output on or off and keeps it so, whatever asks for something else, until it's released. A PID on hold goes on giving what it gave.

__I2C__: Two wires that several sensors can share. Each has an address, such as `0x40`.

__InfluxDB__: The database that keeps the measurements.

__Input__: What reads something and records it. [More](understand/parts.md)

__Interlock__: Two outputs that are never on together.

__Manual override__: When you switch an output that a Function controls. It lasts for a time you choose, and then the Function decides again. [More](understand/outputs.md)

__Method__: A value that changes over time. It's a schedule or a program. [More](understand/methods.md)

__Module__: The file that tells Mycodo about one kind of sensor, output, Function or Action. [More](understand/modules.md)

__MQTT__: A way for devices on a network to send each other values, through a program called a broker.

__Output__: What switches something. [More](understand/parts.md)

__Period__: How long there is between two measurements of an Input, or two runs of a Function.

__PID__: A Function that gives the more the further away it is from the setpoint, and settles there. [More](understand/holding.md)

__Program__: A method with steps that run one after the other, once it's started.

__PWM__: Switching so fast that it looks like a part of the power. It's what a duty cycle is made with.

__Run__: A program that's under way, at a step and a day of it.

__Schedule__: A method whose points repeat by the clock.

__Setpoint__: The value something is to be held at, such as 24 °C.
