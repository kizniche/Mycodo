# Modules, and where their code runs

Mycodo has no built-in knowledge of any particular sensor. What it knows about the HTU21D comes from a *module*, a single file that describes what the sensor measures, which settings it has, and how it's read. The same is true of every Output, Function, and Action. Each entry in the list from which you add a device is a module.

You can also add modules of your own, whether it's for a sensor that Mycodo doesn't support or for a rule that nobody but you would ever need.

## Adding a module

First, check the file on the computer that runs Mycodo. In this example it's called `my_sensor.py`. This command doesn't need `sudo`:

```bash
mycodo-admin module check my_sensor.py
```

If no problems are found, copy it to the directory for custom modules and restart Mycodo:

```bash
sudo install -D -m 644 my_sensor.py /var/lib/mycodo/custom/my_sensor.py
sudo mycodo-admin service restart
```

The module is now in the list, labeled **added by you**. If a file contains an error, it's shown under **Module files that couldn't be loaded** instead, along with what needs to be corrected.

Files with a name that begins with `_` are ignored, which is how to name one that contains the tests of a module. A module can't import another file from this directory, so everything it needs has to be in its own file or in a library.

!!! warning "A module is a program"
    The code of a module runs on your computer. Mycodo isolates it as far as it can, but you should still only add modules that you've read, or that come from someone you trust.

A module can send you a message with `self.send_message("The filter needs cleaning")`, in whichever way you've set up under [Notifications](../notifications.md). It doesn't need to do this when something goes wrong: if it raises an error, its device has a problem, and Mycodo tells you about those itself.

## When a module changes

A module can gain measurements, either through an update of Mycodo or because you've edited one of your own. Devices that already exist receive the new measurement the next time Mycodo starts, and there's no need to add them again. The measurements they already had keep their names, their settings, and their history.

If you're editing your own module, give anything new a channel number that hasn't been used before. The kind and unit of an existing channel can't change, because its history was recorded in them. If a channel has measured °F and your module starts to report °C, the new values would be mistaken for °F. Mycodo writes a warning to the log when it notices this.

If a module no longer measures something, the measurement and its history remain, but no new values are added.

## Why custom modules are isolated

Mycodo itself and the modules that come with it run in the daemon. Custom modules don't. Each device that uses one runs in a process of its own, as a user with very few permissions, for three reasons:

- __An error can't spread.__ If a module crashes or gets stuck, its device shows an error and is started again, while the PID that controls your heater continues undisturbed.
- __Libraries can't conflict.__ Whatever a module needs is installed separately from Mycodo's own libraries, so it can't replace a version that something else depends on.
- __Private data stays private.__ A module can't read Mycodo's passwords or configuration.

None of this requires anything from you, and in the web interface a device with a custom module looks and works like any other.
