# Dashboards

A device's page tells you everything about one device. A dashboard shows you what you want to see at a glance, from as many devices as you like: the temperature of the tent over the last day, whether the lights came on, and the humidity in large digits you can read from across the room. It can also have the buttons to switch your outputs, and to change what a PID holds.

You can create as many as you need, such as one for each tent and another one for the computer itself. All users share the same dashboards, but each user decides which one opens after logging in.

If you'd like to have one right away, the [System Measurements Blueprint](../blueprints/system-measurements.md) creates a dashboard for the computer Mycodo runs on.

## Creating one

1. Open **Dashboards** in the menu, and **Manage dashboards** if you already have one. Enter a name, and press **Add dashboard**.
2. Press **Add widget** and select what to add. A widget is one of the boxes on a dashboard, and [Widgets](widgets.md) describes what each of them can do.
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

## Switching between them

Press **Dashboards** in the menu to see a list of your dashboards, on whichever page you are, and select the one you want to open. You'll find the same list by pressing the name at the top of a dashboard.

At the end of the list, **Manage dashboards** opens the page where you can add, rename, duplicate, and delete dashboards, and drag them into the order you want them listed in.

On the page of your account, **Opens after login** determines what you see first: a certain dashboard, the first one in the list, or the **Overview**. Each user has their own setting.

## On a display on the wall

Press **Full screen** at the top of a dashboard to see only its widgets, without the menu and the bar. Move the mouse or touch the screen to bring up **Leave full screen**, or press Escape. As long as it's shown this way, the display stays on, if the browser is able to do that. Browsers only allow this over HTTPS.

The address of the page then ends with `?full=1`. If you set that address as the start page of the browser on your display, the dashboard opens this way by itself.

The role Kiosk is meant for such a display. Mycodo doesn't have a page for adding users yet, though, so for now you have to log in there as yourself. A user with the role Kiosk can look at the dashboards, but can't change them, or anything else: the widgets have no buttons then, and say "by a user" in place of the name of whoever switched something. If you do want to switch your lights at that display, it takes the role Editor, which can change the settings as well.

## When a device is deleted or changed

A dashboard doesn't keep you from deleting a device, though you're told beforehand which dashboards show it. Its widgets stay, along with the rest of their settings, and ask you to choose another one. If you replaced a broken sensor by adding a new Input, that's all you have to do.

If you rescale a measurement to another unit, such as from volts to pH, its marked values, its color ranges, and the ends of its axis or gauge are emptied, since 1.65 V isn't a pH of 1.65. The page on which you rescale it lists the widgets this applies to.
