# System Measurements

This is the best Blueprint to begin with, because it needs no sensor at all. It keeps an eye on the computer Mycodo runs on: the temperature and load of its processor, its memory, its disk, its fan, and on a Raspberry Pi whether the power supply can keep up.

1. Open **Blueprints** in the menu, and press **Set up** at System Measurements.
2. Answer its questions. There's only one here, which is how often to measure, and you can leave it empty. Press **Next**.
3. You now see every device and dashboard it would add. Nothing has been added yet. Press **Try the Inputs** to find out which of them work on your computer.
4. If your computer has no fan that reports its speed, for example, that Input says so. **Leave out what doesn't work** takes care of it, and the dashboard closes the gap.
5. Press **Add all of it**, and then **Activate all of it**.
6. **Open its dashboard**. The gauges show a value within a minute, and the graphs fill as time goes by.

On a Raspberry Pi, the widget "Power supply" is worth a look after a few days. A supply that's too weak usually lets the voltage drop for only a second or two, whenever the processor is busy, and you'd have to be lucky to see it happen. It tells you how often it did in the last 30 days, and when.

--8<-- "blueprint_system_measurements.md"
