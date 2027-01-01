# Glossary

__Action__: A single thing that's done when a Function runs, or when an Input stores a measurement, such as switching an output, waiting, or sending a message. [More](understand/parts.md)

__Active__: The state of a device that's been activated. An inactive device does nothing, but keeps its settings.

__Blueprint__: Sets up several devices and a dashboard that belong together, after asking a few questions. [More](understand/blueprints.md)

__Channel__: One of the things an Output can switch. A power strip with six outlets is one Output with six channels.

__Daemon__: The part of Mycodo that's always running in the background. It takes the measurements, switches the outputs, and runs the Functions, whether or not a browser is open.

__Dashboard__: A page of widgets that you arrange yourself, such as graphs, gauges, and the buttons of an output. [More](understand/dashboards.md)

__Default state__: The state an output is in when Mycodo starts, and whenever nothing controls it. It can also be left as it is. [More](understand/outputs.md)

__Device__: Any Input, Output, or Function you've added.

__Duty cycle__: The percentage of time that something is on. A light at a duty cycle of 30 % is on for 30 % of each cycle, and because there can be a thousand cycles in a second, it appears dimmed instead of flickering.

__Function__: The part that decides what the Outputs do, and when. [More](understand/parts.md)

__Gain__: How strongly each part of a PID controller responds, set by Kp, Ki, and Kd. [More](understand/holding.md)

__GPIO__: General-purpose input/output, the pins of a Raspberry Pi and similar boards that software can read or switch. GPIO17 is the name of a pin, not its position on the header.

__Hold__: Keeps an output on or off until it's released, regardless of what's requested of it. A PID that's on hold continues with its last output. [More](understand/holding.md)

__Hysteresis__: The distance from the setpoint at which a Bang-Bang Control switches, which keeps it from switching at every small fluctuation. [More](understand/holding.md)

__I2C__: A bus of two wires that's shared by several sensors, each with an address of its own, such as `0x40`.

__InfluxDB__: The time-series database in which measurements are stored.

__Input__: The part that acquires measurements and stores them. [More](understand/parts.md)

__Interlock__: Prevents two outputs from being on at the same time.

__Manual override__: Switching an output by hand while a Function controls it. It lasts for the time you choose, after which the Function takes control again. [More](understand/outputs.md)

__Method__: Describes how a value changes over time. It's either a schedule or a program. [More](understand/methods.md)

__Module__: The file that describes one kind of sensor, output, Function, or Action to Mycodo. [More](understand/modules.md)

__MQTT__: A protocol that devices on a network use to publish values and subscribe to them, by way of a server called a broker.

__ntfy__: An app and a service that display messages on your phone. Mycodo can use it to tell you about problems. [More](understand/notifications.md)

__Output__: The part that acts on the environment, usually by switching something. [More](understand/parts.md)

__Period__: The time between two measurements of an Input, or between two runs of a Function.

__PID__: Proportional-integral-derivative, a controller that varies its output to bring a measurement to the setpoint and hold it there. [More](understand/holding.md)

__Program__: A method that consists of steps, which follow one another from the moment it's started.

__PWM__: Pulse-width modulation, which switches a signal so quickly that the connected device responds to the average. It's how a duty cycle is produced.

__Rule__: A Function that keeps outputs off or on, and runs Actions, while its conditions are met. [More](understand/rules.md)

__Run__: A program that's in progress, at a particular step and day.

__Schedule__: A method that consists of points in time, which repeat.

__Setpoint__: The value that a measurement should be held at, such as 24 °C.

__Soak__: Holding a value for a certain time, counted from when it's been reached, such as a mash at 66 °C for an hour. [More](understand/methods.md#steps-that-wait-for-the-measurement)
