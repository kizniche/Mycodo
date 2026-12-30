# Dashboards

A device's page tells you everything about one device. A dashboard shows you what you want to see at a glance, from as many devices as you like: the temperature of the tent over the last day, whether the lights came on, and the humidity in large digits you can read from across the room.

You can create as many as you need, such as one for each tent and another one for the computer itself. All users share the same dashboards, but each user decides which one opens after logging in.

## Creating one

1. Open **Dashboards** in the menu, and **Manage dashboards** if you already have one. Enter a name, and press **Add dashboard**.
2. Press **Add widget** and select what to add. A widget is one of the boxes on a dashboard.
3. Choose the measurement it should show. Press **Add measurement** for each further one, and then **Save**.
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

This widget shows the newest value of one or more measurements, as large as you like. A value that's gray and marked as old hasn't been updated when it should have been, because the sensor stopped responding, for example. Mycodo derives when that is from how often the sensor is read. Set **Max Age** if you want to decide it yourself.

In a low widget the values are written on one line, with their names in front of them. If it's too narrow for both, the names are shortened or left out, since the values matter more.

## Text

Text can be a heading for a group of widgets, or a note about what to do when the reservoir is empty. Turn off **Frame and background** to have it stand on its own, and leave the text empty to use it as a spacer. **Where it stands** and **At what height** determine its place in the widget.

## Switching between them

Press **Dashboards** in the menu to see a list of your dashboards, on whichever page you are, and select the one you want to open. You'll find the same list by pressing the name at the top of a dashboard.

At the end of the list, **Manage dashboards** opens the page where you can add, rename, duplicate, and delete dashboards, and drag them into the order you want them listed in.

On the page of your account, **Opens after login** determines what you see first: a certain dashboard, the first one in the list, or the **Overview**. Each user has their own setting.

A user with the role Kiosk can look at the dashboards, but can't change them, or anything else. That makes it the right one for a tablet on the wall.

## When a device is deleted or changed

A dashboard doesn't keep you from deleting a device, though you're told beforehand which dashboards show it. Its widgets stay, along with the rest of their settings, and ask you to choose another measurement. If you replaced a broken sensor by adding a new Input, that's all you have to do.

If you rescale a measurement to another unit, such as from volts to pH, its marked values and the ends of its axis are emptied, since 1.65 V isn't a pH of 1.65. The page on which you rescale it lists the widgets this applies to.
