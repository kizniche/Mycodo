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

On a Raspberry Pi, the widget "Power supply" is worth a look after a few days. A supply that's too weak usually lets the voltage drop for only a second or two, whenever the processor is busy, and you'd have to be lucky to see it happen. It tells you how often it did in the last 30 days, and when.

## Keep a Temperature

This is a small one for something you'd actually build: a terrarium, a fermenter, a germination mat, a fridge. You tell it what measures the temperature, what heats or cools, and which temperature you want, and it adds the Function that connects them and a dashboard.

It asks how closely the temperature should be held. A thermostat switches when it's too far off, needs no tuning, and is the right choice for most things. A PID gets closer, but you'll have to tune it. [Holding a setpoint](holding.md) explains the difference.

If you're cooling with a compressor, open the page of that Output afterwards and set **Shortest time off** to a few minutes, because a compressor doesn't like to be switched on again right after it stopped.

## All-Grain Brewing

This is the big one: brewing beer from the grain, with up to three vessels, their heaters, and pumps, run by a program that calls you when it needs you. It has [a page of its own](all-grain-brewing.md), which is worth a look even if you don't brew, because it shows how the parts of Mycodo work together on something that takes hours and can't simply be left alone.

## Before anything is added

The page that lists what a Blueprint would add is where you make it fit your setup:

- __Trying an Input__ sets it up exactly as it would be added, measures once, and lets go of it again. The values aren't stored, and no output is ever switched to try something. Nothing is tried unless you press the button.
- __Settings__ opens the settings of a device before it exists, such as the address of a sensor. If you change something, try it again.
- __Leave it out__ skips a device you don't want. Whatever can't work without it is left out as well, and the page tells you why.
- __Use__ picks a device you already have over adding a second one just like it. Your device isn't changed. It keeps its own period, and if it's inactive, it stays that way until you activate it on its own page.

If a device needs a setting that only you know, the page names it. You can also do that later on the page of the device, since a device that's missing a setting is added but can't be activated.

Then it's all or nothing: either everything on the page is added, or nothing is and you're told what's in the way. You can leave at any point and come back. A setup you haven't finished is listed at the top of **Blueprints**, where **Go on** takes you back to it and **Discard** forgets it.

If a Blueprint adds a [program](methods.md), its steps are on this page as well, under **Its steps**. What's in them can depend on your answers: without a pump, for example, a step may ask you to open a valve. If an output you chose is switched by something else already, the page names both, because two Functions that don't know about each other can both want it. It also tells you if you chose the same output for more than one thing.

## Trying the outputs

With a board of eight relays and eight wires, it's easy to get two of them mixed up, and you'd rather find out before something is left to run by itself. Once a setup has been added, its page has **Try the outputs**:

1. **Activate only the outputs**. The Functions that would switch them stay inactive.
2. Press **Switch it on** at the first one. It's on for 5 seconds, or as long as you say, and goes off by itself. **Off now** ends it sooner.
3. Say what happened. If it was the right one, it's marked and you go on with the next.

If __another one came on__, choose which. Mycodo then exchanges the two in everything that belongs to the setup, so you don't have to move a wire or look for every place where the output is used. It asks why, since that decides what happens with their names:

- __I chose the wrong one for each__: the outputs are called what they are, and only your answers were mixed up. Nothing of the outputs changes.
- __They're connected the other way around__: the output that's called "Pump" switches the lamp. Their names are exchanged, together with their limits and what they're never on together with, because those belong to the pump and the lamp and not to the relay. The pins stay as they are.

If it went off instead of on, or if nothing happened, the page tells you where to look.

An output can't be tried while something active uses it. Deactivate that first.

## Your own hardware

A Blueprint only says what it needs, such as a temperature, or an output that can be turned on and off. It's up to you what that is. Such a question lists the measurements or outputs you already have, and below those every module that could do the job, including any you've added yourself. If you pick a module, it becomes one of the devices the Blueprint adds. A sensor or an output with several channels can answer more than one question, so a board with four relays only has to be added once.

### Changing it later

Sensors break, and sometimes you find a better one. On the page of a setup, **Hardware** lists what each question was answered with. Press **Change…**, choose another one you have or a new one, and you see everything that would use it from then on: the devices of the setup, their Actions, and the widgets on its dashboards. A Function you already had, and chose to have the setup use, is among them and marked as such. **Change it** changes all of that at once, or nothing if something is in the way.

You can have the old device deleted along with it, as long as nothing else uses it and it has no Actions of its own. What it recorded remains stored, but a graph that shows the new sensor starts where the new sensor did. A new device isn't active until you activate it.

Only what belongs to the setup changes. If something that isn't part of it uses the old sensor too, such as a Function you added on your own, it goes on doing so, and the page tells you about it. The same goes for an Output that's never on together with another one: that isn't carried over to the new Output, so set it there before you activate it.

If you gave the same sensor as the answer to two questions, changing it for one changes it for both, because Mycodo can't tell which of the two a graph was meant for.

Change a sensor before you delete it, if you can. If it's gone already, **Change…** still works: Mycodo looks up in the Blueprint what the sensor was used for, and fills in what has been empty since. Where that isn't clear, for example with two empty gauges that look the same, the page names them and you choose the measurement yourself. The same goes for a line, a condition, or a widget that you've changed since you set it up.

## Parts

A Blueprint for something larger can have several parts, each with a dashboard of its own, so you can take only the ones you need. Questions that concern all of them are asked once. You can add the others at any time on the page of the setup, under **More of it**, and your earlier answers are used again.

## Files from others

A Blueprint is a single file, so it's easy to pass on. **Import a file**, at the top of **Blueprints**, takes one from your computer or as text you've pasted. It's checked before it's saved, and an error is shown with the place it's in.

You don't have to trust it the way you'd have to trust a module, because the file is only read and never run. It can't contain code either. If a Blueprint uses a Function that runs Python code, for example, the code is left for you to write. What it does decide is which devices are added and how they're set, so look at the page that lists them before you add anything, as you would with your own.

A Blueprint can use a module that you don't have. It names the module, and you can set up the Blueprint once you've [added it](modules.md).

Select a Blueprint in the list to see what it asks and what it adds, and to **Download** its file. One of your own can also be changed there with **Edit the file**, or deleted. Neither has an effect on what you've already set up with it. If you give a file another `id` while you edit it, it's saved as a second Blueprint, and the first remains. The files are in `/var/lib/mycodo/blueprints`, if you'd like to back them up or edit them there.

### Saving your own setup

If you've built something that works well, others may want it too, or you may want a second one. **Save as a Blueprint** makes a file from devices and dashboards you have. You'll find it on **Blueprints**, and next to each group under **Arrange**, where the devices of that group are already ticked.

For every sensor and output, you choose whether the file should ask for it or add the same one again. Asking is usually best: whoever uses the file may not have your sensor, but they'll have one that measures the same.

The programs and schedules that your Functions go by are put in the file as well, with every step.

The next page shows the text of the file before it's saved. Settings that belong to your computer or to you are never in it: pins and addresses, the names of servers and accounts, passwords, Python code, and your location. The page lists what was left out, as well as every text of yours that is in it, such as the names of your devices or an MQTT topic. Read through those, since a name can say more than you'd like. The questions are called after your devices, so take a moment to give them a better label. [Writing a Blueprint](blueprint-file.md) explains the format.

## Changing and removing it

Everything you set up is listed under **Blueprints**. Select one to see its devices and how each is doing.

**Remove…** shows what would be deleted before anything is. A device that was there before the Blueprint stays, and so does one that another part still uses. If something else of yours uses one of these devices, such as a graph on another dashboard, it's listed too, so you can decide with that in mind. As always, measurements that have been recorded remain stored.

Mycodo doesn't change a setup after it's been added, not even if a later version comes with a newer edition of the Blueprint. From then on it's yours.

### A newer version

A newer version of a Blueprint may do something that yours doesn't. To get it, set it up beside the one you have. Its page tells you which version you've set up and under which name, and the new one gets its version as part of its own name, such as "Keep a Temperature 1.1". Its group, its dashboards, and its programs are named after it too, so you can always tell which is which. The list under **Blueprints** shows the version of each.

The two know nothing of each other. You can use the same sensor for both without a second thought, but not the same heater: have only one of them active at a time, and remove the old one once you're happy with the new.
