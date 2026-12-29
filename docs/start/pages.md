# The pages

The menu is at the side. On a phone it opens from the button at the top left.

| Page | What it's for |
| --- | --- |
| **Overview** | Everything you've set up, in your groups: what each is doing now, and its newest values. |
| **Inputs**, **Outputs**, **Functions** | The same, one kind at a time. |
| **Methods** | Values that change over time, for a Function to follow: schedules and programs. |
| **System** | How Mycodo and the computer are doing, and where Mycodo is, for sunrise and sunset. |

At the top right you see whether the daemon runs, and your name. Under your name are the theme, how close together things stand, where the menu is, and **Your account**.

## A device's page

Mycodo calls each Input, Output and Function you add a *device*, though it may be a sensor, a pin or only a rule. Every device has a page of its own, built the same way:

1. **What it does** explains it. It's open until the device is active.
2. **Settings** are what it needs to know. A `*` marks what it can't do without.
3. **Measurements** are what it records. For each you can choose whether it's **Recorded**, a **Name**, and the unit it's **Shown in**.
4. **Used by** lists what else depends on it. Look here before you delete it.
5. **Log** says what it did last, and what went wrong.

An Output's page has its **Channels** at the top, with the buttons that switch them. A Function's page can have **Commands** and **Actions**.

## Active and inactive

A device you add is inactive: it does nothing until you've set it up and activated it. **Save and activate** does both at once. **Deactivate** stops it and keeps its settings.

| State | What it means |
| --- | --- |
| **Inactive** | It does nothing. |
| **Starting** | It's getting ready, such as connecting to a plug. |
| **Running** | All is well. |
| **Error** | Something went wrong. The line below says what, and Mycodo keeps trying. |

## Groups and order

**Arrange**, on any of the lists, lets you put devices in groups and in order, such as one group for each tent. It's one arrangement for every page, and changes nothing in what the devices do.

Next: [your first sensor](first-sensor.md).
