# Dashboards

A device's page tells you everything about one device. A dashboard shows you what you want to see at a glance, from as many devices as you like: the temperature of the tent over the last day, whether the lights came on, and the humidity in large digits you can read from across the room. It can also have the buttons to switch your outputs, and to change what a PID holds.

You can create as many as you need, such as one for each tent and another one for the computer itself. All users share the same dashboards, but each user decides which one opens after logging in.

If you'd like to have one right away, the [System Measurements Blueprint](blueprints.md) creates a dashboard for the computer Mycodo runs on.

## Creating one

1. Open **Dashboards** in the menu, and **Manage dashboards** if you already have one. Enter a name, and press **Add dashboard**.
2. Press **Add widget** and select what to add. A widget is one of the boxes on a dashboard.
3. Choose what it should show, such as a measurement or an Output, and then press **Save**. A graph can have several measurements: press **Add measurement** for each further one.
4. Drag the widget to where you want it, and drag one of its lower corners to change its size. It's saved as you go.
5. Press **Done**.

From then on nothing can be moved by accident, since a dashboard only changes after you press **Edit**. While you're editing, each widget has three buttons in its corner, which open its settings, duplicate it, and remove it. If you remove a widget and regret it, press **Undo** at the top of the page.

The grid is 24 columns wide. If you need more precision than the mouse allows, a widget's settings have its **Column**, **Row**, and size as numbers, under **Place and size**. **Height of a row** applies to the whole dashboard, and makes every widget on it taller or shorter.

Your arrangement stays as it is on every screen. On a narrower one the widgets keep their places and get narrower along with it.

On a phone, or in a window less than 700 pixels wide, the widgets are shown one below the other, each as high as what it shows. The order is that of the wide screen, from top to bottom, and from left to right where several are side by side.

### An order for phones

What you want to see first on a phone may not be at the top of your wide arrangement. You can therefore give a dashboard an order of its own for phones, without changing how it looks elsewhere:

1. Press **Edit**, and then **Phone**. The widgets are shown the way a phone shows them. On a phone, **Edit** opens this view directly.
2. Drag a widget by its name, or use the arrows beside it, to move it.
3. Pull the bar under a widget to change its height, which is mostly useful for graphs. **Automatic height** makes it as high as what it shows again.
4. Press the crossed-out eye to leave a widget out on phones. It's then listed at the end, where **Show** brings it back.

It's saved as you go. As long as you haven't moved anything, the order keeps following the wide screen. Once you have, it stays as you set it, and a widget you add later is shown at the end. **Back to automatic** undoes all of it.

A widget's own settings are the same everywhere. Its height on a phone, and whether it's left out there, can also be set on its settings page under **Place and size**.

## Graph

A graph shows one or more measurements over time. **X-Axis Duration** sets how much time it covers, from a minute to ten years, and it always ends now. New values appear by themselves.

Measurements with the same unit share an axis, and others get their own. The first is on the left, the second on the right, and further ones next to those. A graph with four different units is possible, but two graphs of two units each are usually easier to read. Turn on **Axis Titles** to have what's measured written beside each axis.

How a measurement is drawn depends on what it is, unless you decide otherwise with **Drawn as**:

- __On or off__, such as a relay, is a strip along the bottom that's filled while it was on. You can see right away what the temperature did while the heater was running.
- __A value that holds until it changes__, such as a duty cycle, is drawn as steps.
- __Everything else__ is a line.

### Looking closer

| To | Do this |
| --- | --- |
| see the values at a moment | Point at it. The values are shown under the graph, and the other graphs on the page point at the same moment. |
| zoom in | Drag across the part you want to see. You can also hold Ctrl and use the mouse wheel, or use two fingers on a touchscreen. |
| zoom out | Double-click the graph, or press **Back to now**. |
| go back in time | Press the arrows at the top of the graph. |
| hide a line | Press its name under the graph. With three lines or more, **Hide all** hides them together, so you can pick the ones you want. |
| save a picture | Press the button at the top right of the graph. |

**Slider under the graph** adds a small version of the whole graph below it, with two handles for selecting the part that's shown. If a dashboard has graphs, **Graphs show** at the top sets all of them to the same length of time. That only applies to what you're looking at, and isn't saved.

### Setpoints and ranges

Under **Marked values** you can add a line at a value, such as the setpoint of a PID, or shade a range, such as 20 to 24 °C. Select the measurement whose axis it belongs to, and enter one value for a line or two for a range.

### Averages, and what they hide

A sensor that's read every 15 seconds stores over 40,000 values in a week, and a screen is only a few thousand pixels wide. When there are more values than there's room for, each point of the line is the average of a short period.

A value that's stored when it changes, such as that of a relay, is averaged by how long it lasted: a relay that was on for 6 minutes of an hour is shown as on for 10 % of it. With more than 30,000 changes in the time shown, Mycodo looks at 30,000 moments instead of every change, so these averages are estimates.

An average hides peaks. If a freezer was open for two minutes, that barely moves the average of half an hour. For this reason the line has a band around it, which reaches from the lowest to the highest value in each period. When you see a spike in the band, zoom in, and you'll get the individual values. You can turn it off with **Show the lowest and highest values**, or have a measurement drawn without averages with **Every value**, up to 20,000 of them.

### Gaps

Where a sensor missed at least three measurements, the line is broken. Connecting the two ends would suggest you know what happened in between. If you'd rather have an uninterrupted line, turn off **Leave gaps**.

### Small graphs

A graph that isn't high enough for everything shows the most important part. Below six rows of the usual height it leaves out the names and values under it, below five the times as well, and with one or two rows only the line remains. That's enough to see at a glance whether something is rising or falling.

## Measurement

This widget shows the newest value of one or more measurements. The numbers are as large as the widget has room for, so to make them larger, make the widget larger. If you'd rather choose a size yourself, turn off **Fit the value to the widget**. A value that's gray and marked as old hasn't been updated when it should have been, because the sensor stopped responding, for example. Mycodo derives when that is from how often the sensor is read. Set **Max Age** if you want to decide it yourself.

Lengths of time and amounts of data are written the way you'd say them: "1 d 1 h 36 min" instead of 92,160 seconds, and "4.34 GB" instead of 4,342 MB. If you'd rather have one particular unit, [select it for the measurement](measurements.md).

In a low widget the values are written on one line, with their names in front of them. If it's too narrow for both, the names are shortened or left out, since the values matter more.

## Gauge

A gauge shows one value on a scale, so you can tell from a distance whether it's low or high without reading the number. **Style** decides how: **A needle** that points at the value, or **An arc that fills**.

**Minimum** and **Maximum** are the ends of the scale. If you leave them empty, Mycodo picks ends that suit what's measured, such as 0 to 100 for a humidity in percent.

The end of the scale can be a measurement as well. Select one under **Maximum from a measurement** for anything that has a limit which isn't the same everywhere: the used and the total size of a disk, or the weight of a keg and what it weighed when it was full. It has to measure the same kind of thing as the gauge. With **Show the maximum beside the value** the gauge then reads "24 of 30 GB".

To see where the value is supposed to be, select what holds it under **Show the setpoint of**: a PID, a Bang-Bang Control, or a Run a Program. The setpoint is then marked on the scale and written below it, and it follows when it changes, for instance with the next step of a program. For a program, Mycodo finds out by itself which of its values the gauge is about, because Run a Program knows what measures each of them. If nothing holds the value, **Or a setpoint of your own** marks a number you enter.

Under **Color ranges** you define which values are good and which aren't, with as many ranges as you need. For a tent, that could be blue up to 18 °C, green from 18 to 26 °C, and red from 26 °C. If you give a range a name, such as "Too warm", it's shown whenever the value is in that range. Where two ranges meet, the value belongs to the later one in the list. A range can also go by **How full the gauge is, in %**, so that "from 90" is right for a disk of any size.

## Indicator

An indicator is a light that's on or off, or a whole panel of them if you add several. What a light goes by is up to you:

- __The value of a measurement__. With **On from** and **On up to** you set for which values the light is on, such as from 26 °C. If both are empty, it's on for anything but 0, which is right for a float switch, or for the measurement of an Output that records whether it's on.
- __Whether a device is running__. The light is on while the device is running, off while it's inactive, and always red if it has an error.

A light that's on is filled, and one that's off is a ring, so you don't have to rely on the colors. You can choose both of them: green and red are the default, but gray is often better for something that's off most of the time, like a pump. **Invert Colors** swaps them for a single light. Use it when off is the good state, such as for a leak sensor.

A yellow light means that Mycodo doesn't know, because the newest value is too old or there isn't any.

## On/Off History

An indicator tells you what's the case right now. For many things that isn't the interesting part: you want to know how often your pump ran, how long the door of the fridge was open, or whether the heater is on more than it used to be. This widget looks back over the last hours, days, or weeks, and tells you.

For each thing you add, it shows whether it's on and since when, a strip in which you can see when it was on, how often that was, and for how long in total. The share of the time and the longest time can be added, and anything you don't need can be turned off.

A thing is a measurement. As with an indicator, **On from** and **On up to** set for which values it counts as on, and if both are empty, that's anything but 0. The state of an Output works without setting anything, and "over 60 °C" works just as well. You can also write your own words for the two states, such as "Running" and "Standing still", and choose their colors.

Where the strip is faint, Mycodo doesn't know, because it wasn't running or the sensor didn't respond. That time doesn't count toward the share, and the widget says how much is known: "3 times in the last 5 d" if you only added the sensor five days ago, or "3 times in the known 25 d of 30 d" if there are gaps. If it was no more than 10 minutes, as during an update, and the thing was on both before and after it, it counts as having been on once.

How exactly it can be told depends on the measurement. The state of an Output is recorded whenever it changes, so its times are right to the second. A temperature that's measured once a minute can't tell you about the seconds in between.

## Output

This widget shows what an Output is at, since when, and what switched it. It has the buttons to switch it, too: **On** and **Off**, a field for how many seconds it should stay on, and a slider if it has a duty cycle. The duty cycle is set when you let go of the slider, not while you're dragging it.

If a Function controls the Output, the buttons are a manual override, just like on the Output's own page: you decide for how long yours applies, and then the Function takes over again. If something keeps the Output off, you're asked before it's switched on anyway.

To only see the state, turn off **Enable Output Controls**. If you make the widget very small, only what fits stays: the slider and the fields are the first to go.

## Control

This widget is for operating a PID or a Bang-Bang Control. It shows the current value and the setpoint, and below them a small drawing of the last half hour: what was measured, the setpoint as a dashed line, and shaded around it the range that's close enough. A glance at it tells you what two numbers can't, which is whether it's still heating up, holding steady, or drifting away.

If the setpoint is a number, you can change it right there. Type a new one, or use the − and + beside it, and then press **Set Setpoint**. Nothing changes until you do, so pressing + five times doesn't send the PID to five different setpoints. If you change your mind, leave it, and after a minute the field shows the present setpoint again. If the setpoint comes from a method, its name and the step it's in are shown in place of the field.

There are four ways it can go, and the button of the present one is marked:

| Button | What it does |
| --- | --- |
| **Auto** | It regulates, as it does when you activate it. |
| **Hold** | The output stays as it is, whatever is measured. |
| **By hand** | You [set the output yourself](holding.md#setting-the-output-by-hand), in percent, or on and off for a relay of a Bang-Bang Control. |
| **Pause** | It lets go of the output, which then goes to its default state. |

If it [holds the setpoint for a set time](holding.md#holding-it-for-a-set-time), the widget shows what's left, and has a button for 5 minutes more.

Every part can be turned off, and there's more to choose: how much − and + change the setpoint by, how far back the drawing goes, and how many minutes the button adds. **Show PID Info** shows how much is asked of each output, along with the P, I, and D values if you've turned on their recording. A widget that's too small for everything keeps the values and the buttons the longest.

## A program and its steps

Three widgets show a [program](methods.md#programs) that's run by [Run a Program](../reference/functions/run_program.md). Put them next to each other for a brew or a firing, or use only the one you need.

**Program** draws the whole program from its beginning to its end, with the names of the steps above it. The step it's in is shaded, and a vertical line shows where it is right now. The measurement is drawn over it, so you can see how closely it follows, and the band around the line of the program is what's [close enough](methods.md#steps-that-wait-for-the-measurement) in the steps that wait for it. Small triangles at the bottom mark when there's something to do. Move the mouse over them to read what.

Above the drawing are the step, the time that's left, what it's waiting for, and when the program ends. If a step to come can take longer than planned, it says "at the earliest", since nobody can know how long your kettle takes to heat up. If one can also be over sooner, because it ends when you press **Done**, it says "Ends about". The program's [other values](methods.md#several-values-in-one-program), such as a pump, are listed below the step, but not drawn. What's measured for them is, if it's of the same kind, such as the temperatures of three vessels. Turn off **Draw the other measurements, too** if that's more than you want to see. **You're needed** says when you have to do something next, and what. The part that's still to come is drawn as if everything goes on without waiting, and moves along for as long as it does wait.

The buttons are for [taking over](methods.md#taking-over-while-it-runs): they freeze the program or stop it, go back or ahead a step, add 5 minutes, set one of its values for the rest of the step, and begin another program. A value that you've set has "by hand" beside it. Before a step is left, you're asked whether you mean it, which you can turn off with **Ask before a step is left**. If the display is somewhere others can reach it, **Values can be set** and **Another program can be picked** take those two buttons away.

A program that lasts for months is hard to read in one drawing: set **The drawing shows** to **The step it's in** or **Some time before and after now**.

**Steps** lists all steps, with a check mark for those that are over, how much of the current one is left, and how long the others last.

**To Do** lists what [you have to do yourself](methods.md#steps-with-something-for-you-to-do): what's due now with the button **Done**, and whether a sensor can tick it off, what you missed, and what's coming up. This is the one to have on the tablet in the brewery.

## Device

This one tells you how any Input, Output, or Function is doing: whether it's running, what it's doing, and what's wrong if it has an error. The button beside it activates or deactivates it. Turn on **Show its values** to list the newest value of each of its measurements.

## Text

Text can be a heading for a group of widgets, or a note about what to do when the reservoir is empty. Turn off **Frame and background** to have it stand on its own, and leave the text empty to use it as a spacer. **Where it stands** and **At what height** determine its place in the widget.

## Switching between them

Press **Dashboards** in the menu to see a list of your dashboards, on whichever page you are, and select the one you want to open. You'll find the same list by pressing the name at the top of a dashboard.

At the end of the list, **Manage dashboards** opens the page where you can add, rename, duplicate, and delete dashboards, and drag them into the order you want them listed in.

On the page of your account, **Opens after login** determines what you see first: a certain dashboard, the first one in the list, or the **Overview**. Each user has their own setting.

## On a display on the wall

Press **Full screen** at the top of a dashboard to see only its widgets, without the menu and the bar. Move the mouse or touch the screen to bring up **Leave full screen**, or press Escape. As long as it's shown this way, the display stays on, if the browser is able to do that. Browsers only allow this over HTTPS.

The address of the page then ends with `?full=1`. If you set that address as the start page of the browser on your display, the dashboard opens this way by itself.

Log in there as a user with the role Kiosk. That user can look at the dashboards, but can't change them, or anything else: the widgets have no buttons then, and say "by a user" in place of the name of whoever switched something. If you do want to switch your lights at that display, it takes the role Editor, which can change the settings as well.

## When a device is deleted or changed

A dashboard doesn't keep you from deleting a device, though you're told beforehand which dashboards show it. Its widgets stay, along with the rest of their settings, and ask you to choose another one. If you replaced a broken sensor by adding a new Input, that's all you have to do.

If you rescale a measurement to another unit, such as from volts to pH, its marked values, its color ranges, and the ends of its axis or gauge are emptied, since 1.65 V isn't a pH of 1.65. The page on which you rescale it lists the widgets this applies to.
