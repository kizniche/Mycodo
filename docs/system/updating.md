# Updating Mycodo, and going back

An update stops the thing that runs your greenhouse. It's usually over in less than a minute, but which outputs are on during that minute is worth knowing beforehand, so Mycodo tells you and never updates by itself.

## Updating from the web interface

The **System** page has a section called **Updates**. Once a day Mycodo asks GitHub whether there's a newer version, and **Look now** asks right away. If there is one, you see which commit you'd get, which one you have, and what changed in between. You can turn off the daily check, in which case nothing is asked until you do. GitHub is asked what's new since the version you have, so it learns your address and which version that is.

Until Mycodo 9 is released, "newer version" means the newest state of its development that passed all of the automated tests, which includes a complete installation on a fresh system. That isn't always the head of master. The tests take a while, and now and then they fail. If master is further than the commit you're offered, the page says so, whether the tests of its newest commit are still running or failed, and which changes you wouldn't get yet. An update installs exactly the commit that's shown, with everything that came before it.

**Update…** opens a page to read first. It shows:

- the commit you'd update to and the one that runs now
- what's new: the 10 newest changes, with the rest folded below them
- which outputs are on now, what each of them does while Mycodo is stopped, and what it does once Mycodo runs again
- whether your settings have to be changed for the new version

Only an Admin can start an update, or more precisely, someone whose role allows adding code, because that's what an update does.

## What happens during an update

1. The new version is downloaded and built next to the one that's running. This takes the most time, a minute on a Raspberry Pi 5 and several on an older one, and Mycodo keeps working throughout.
2. Mycodo is stopped. Functions no longer run, nothing is measured, and each output is set to what's selected under **When Mycodo stops**.
3. Your settings are copied, and changed if the new version needs it.
4. The new version is started, and each output goes to its **Default state** until a Function controls it again.

Steps 2 to 4 usually take 10 to 40 seconds. The page follows along, and continues by itself after the web interface has been restarted. When the update is done, it keeps checking until every device that ran before the update is running again, and shows the reason for any that isn't. You can also close it: the update is carried out by a service of its own and doesn't need a browser.

A light that shouldn't go off for this can be set to **Left as it is** under both **When Mycodo stops** and **Default state**. [More about that](../outputs/control.md#left-as-it-is). If it was switched on for a certain time, it still goes off when that time is over, or as soon as Mycodo runs again if that happens during the update.

An output that you hold off or have overridden to *off* stays off throughout, whatever is set for it.

## If something goes wrong

If the new version can't be downloaded or built, nothing has been changed yet, and Mycodo has been running the whole time. If it was installed but doesn't start, the previous version is put back together with the settings as they were, and started again. The page then tells you the reason and shows everything that was done, which is what to include if you report the problem.

The same is true if the power goes out in the middle of an update, or the computer is restarted. The next time it starts, the previous version is put back before Mycodo is started.

An update can also succeed and still not suit one of your devices. Any device that was running before and isn't afterwards is listed on the page.

## Going back

The previous version is kept until the next update, so you can return to it with **Go back…** on the **System** page. This is possible for one version, not several.

What happens to your settings depends on the update. If they didn't have to be changed for it, you keep them as they are now. If they did, the previous version can't use them, and you get the copy that was made just before the update, which means that everything you've changed since is undone. The page tells you which of the two it is before you confirm. Measurements aren't affected in either case.

The three newest copies of your settings are kept in `/var/lib/mycodo`, with names that begin with `mycodo.db.before-`.

## From the command line

```bash
sudo mycodo-admin update
```

This asks GitHub, tells you what's new, and updates once you agree. `sudo mycodo-admin update --back` goes back. Both are useful when the web interface can't be reached. They're described with the other [mycodo-admin commands](../reference/mycodo-admin.md).

## What an update doesn't do

It doesn't keep changes that you've made to Mycodo's own code. Modules you've added yourself aren't part of that code, and stay.

It doesn't update the operating system, InfluxDB, or modules you've added yourself. If a new version needs a program from Debian that isn't installed, the update stops before anything is changed and shows you the command that installs it.
