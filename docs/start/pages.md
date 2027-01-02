# The pages of Mycodo

The web interface has a menu at the side, which on a phone is opened with the button at the top left.

| Page | What's on it |
| --- | --- |
| **Dashboards** | Graphs, values, and the buttons to switch your outputs, selected and arranged by you. [More](../dashboards/index.md) |
| **Overview** | All your devices in their groups, with the state of each and its latest measurements. |
| **Inputs**, **Outputs**, **Functions** | The same, for one kind of device at a time. More about [Inputs](../inputs/index.md), [Outputs](../outputs/index.md), and [Functions](../functions/index.md) |
| **Methods** | Schedules and programs, which change a value over time for a Function to follow. [More](../methods/index.md) |
| **Blueprints** | Sets up several devices and a dashboard that belong together, from a few questions. [More](../blueprints/index.md) |
| **Notifications** | Messages to your phone or by email when a device has a problem. [More](../notifications.md) |
| **System** | The state of Mycodo and of the computer it runs on, with its pins and I2C devices. [More](../system/computer.md) |

If you have more than one Mycodo, their tabs in the browser look the same. Under **Title of the browser tab** on the **System** page you can have each title begin with the name of the computer or one you choose, such as "Greenhouse · Overview".

After you log in, the first dashboard opens, or the **Overview** as long as there are no dashboards. You can choose another one on the page of your account.

The top right shows whether the daemon is running, which is the part of Mycodo that measures and regulates, and your username. Open the menu under your username to change the theme, the spacing, and the position of the menu, or to go to **Your account**.

## The page of a device

Every Input, Output, and Function you add is called a *device*, even though it may stand for a sensor, a pin, or nothing more than a rule. All of them have a page that's arranged in the same way, so once you've configured one you'll find your way around the others:

1. **What it does** describes the device and how to configure it. It's shown open until the device is active.
2. **Settings** are specific to the kind of device. The ones marked with a `*` are required.
3. **Measurements** lists everything the device can record. Each can be turned on or off under **Recorded**, given a **Name**, and displayed in the unit you select under **Shown in**.
4. **Used by** lists the other devices that depend on this one, which is worth checking before you delete it.
5. **Log** contains the most recent messages, including any errors.

An Output has its **Channels** at the top of the page, with the buttons to switch them. A Function may also have **Commands**, which can be used while it's running, and **Actions**, which it executes.

## Active and inactive

A device is inactive when it's added, and does nothing until it's activated. This is deliberate: a misconfigured output that starts working the moment it's added can do real damage. **Save and activate** does both in one step once the settings are right, and **Deactivate** stops a device without losing its settings.

| State | Meaning |
| --- | --- |
| **Inactive** | It isn't doing anything. |
| **Starting** | It's being set up, for example by connecting to a plug on the network. |
| **Running** | It's working. |
| **Error** | Something went wrong. The line below the state says what, and Mycodo keeps trying. |

## Groups and order

**Arrange**, which is on every list of devices, sorts them into groups, such as one for each tent, and changes their order. The arrangement is shared by all the pages and has no effect on what the devices do.

Next: [your first sensor](first-sensor.md).
