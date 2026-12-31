# Blueprints

Most of what you'd want Mycodo to do takes more than one device. Holding a temperature needs a sensor, something that heats, and the Function that connects them, and you'll probably want a dashboard to see how it's doing. You can add each of these yourself, and with some practice it doesn't take long. A Blueprint does it in one go: it asks a few questions, and adds everything that belongs together.

What it adds is nothing special. They're the same Inputs, Outputs, Functions, and widgets you'd add by hand, and you can change or delete any of them afterwards. This makes a Blueprint a good way to learn, too: set one up and look at how it's done.

## System Measurements

This is the best one to begin with, because it needs no sensor at all. It keeps an eye on the computer Mycodo runs on: the temperature and load of its processor, its memory, its disk, its fan, and on a Raspberry Pi whether the power supply can keep up.

1. Open **Blueprints** in the menu, and press **Set up** at System Measurements.
2. Answer its questions. There's only one here, which is how often to measure, and you can leave it empty. Press **Next**.
3. You now see every device and dashboard it would add. Nothing has been added yet. Press **Try the Inputs** to find out which of them work on your computer.
4. If your computer has no fan that reports its speed, for example, that Input says so. **Leave out what doesn't work** takes care of it, and the dashboard closes the gap.
5. Press **Add all of it**, and then **Activate all of it**.
6. **Open its dashboard**. The gauges show a value within a minute, and the graphs fill as time goes by.

## Before anything is added

The page that lists what a Blueprint would add is where you make it fit your setup:

- __Trying an Input__ sets it up exactly as it would be added, measures once, and lets go of it again. The values aren't stored, and no output is ever switched to try something. Nothing is tried unless you press the button.
- __Settings__ opens the settings of a device before it exists, such as the address of a sensor. If you change something, try it again.
- __Leave it out__ skips a device you don't want. Whatever can't work without it is left out as well, and the page tells you why.
- __Use__ picks a device you already have over adding a second one just like it. Your device isn't changed. It keeps its own period, and if it's inactive, it stays that way until you activate it on its own page.

If a device needs a setting that only you know, the page names it. You can also do that later on the page of the device, since a device that's missing a setting is added but can't be activated.

Then it's all or nothing: either everything on the page is added, or nothing is and you're told what's in the way. You can leave at any point and come back. A setup you haven't finished is listed at the top of **Blueprints**, where **Go on** takes you back to it and **Discard** forgets it.

## Your own hardware

A Blueprint only says what it needs, such as a temperature, or an output that can be turned on and off. It's up to you what that is. Such a question lists the measurements or outputs you already have, and below those every module that could do the job, including any you've added yourself. If you pick a module, it becomes one of the devices the Blueprint adds.

## Parts

A Blueprint for something larger can have several parts, each with a dashboard of its own, so you can take only the ones you need. Questions that concern all of them are asked once. You can add the others at any time on the page of the setup, under **More of it**, and your earlier answers are used again.

## Changing and removing it

Everything you set up is listed under **Blueprints**. Select one to see its devices and how each is doing.

**Remove…** shows what would be deleted before anything is. A device that was there before the Blueprint stays, and so does one that another part still uses. If something else of yours uses one of these devices, such as a graph on another dashboard, it's listed too, so you can decide with that in mind. As always, measurements that have been recorded remain stored.

Mycodo doesn't change a setup after it's been added, not even if a later version comes with a newer edition of the Blueprint. From then on it's yours.
