# Modules, and whose code runs where

Mycodo doesn't know any sensor by itself. What it knows about an HTU21D is in a *module*: one file that says what the sensor measures, what settings it has, and how it's read. Each entry in the list where you add a device is a module.

You can add your own, for a sensor Mycodo doesn't have, or for a rule that only you need.

## Adding a module

On the computer Mycodo runs on, check its file first, here one called `my_sensor.py`. This one goes without `sudo`:

```bash
mycodo-admin module check my_sensor.py
```

Then put it into Mycodo's folder for them, and restart Mycodo:

```bash
sudo install -D -m 644 my_sensor.py /var/lib/mycodo/custom/my_sensor.py
sudo mycodo-admin service restart
```

It's in the list then, marked as **added by you**. A file with a mistake in it is listed under **Module files that couldn't be loaded**, with what to change.

A file whose name begins with `_` isn't taken for a module. Give such a name to one that only holds tests or helps another.

!!! warning "A module is a program"
    A module's code runs on your computer. Mycodo keeps it apart from everything it can, but only add one from someone you trust, or that you've read.

## When a module changes

An update of Mycodo can teach a module to measure something more, and so can you with one of your own. The devices you already have get the new measurement by themselves the next time Mycodo starts. Their other measurements keep their names, their settings and their past values, and nothing has to be added again.

In a module of your own, give something new a channel number that wasn't used before. A channel that's there keeps the kind and unit it began with, so that its past values stay right: if it measured °F and your module reports °C on it from now on, those would be taken for °F. Mycodo writes a warning in the log when it sees that.

If a module stops measuring something, that measurement stays on the device with the values it has, and gets no new ones.

## Why your modules run apart

Mycodo itself, and the modules that come with it, run in the daemon. A module of yours runs in a process of its own, one for each device, as a user that may do little. That's for your sake:

- __A mistake stays where it is.__ If a module crashes or never comes back, its device shows an error and is started again. The heater's PID doesn't notice.
- __Libraries can't get in each other's way.__ What a module needs is installed apart from Mycodo's own, so it can't replace a version that something else depends on.
- __It can't read what isn't its business__, such as Mycodo's passwords and settings.

You don't have to do anything for that, and for you such a device looks like any other.
