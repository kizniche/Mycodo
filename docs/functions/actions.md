# Actions

An Action is a single thing that's done, such as switching an output, waiting, or sending a message. It isn't a device of its own, but belongs to the Function or the Input that runs it, and you add it on the page of that device, under **Actions**.

At Set Times, Timer, Run Actions, Run a Program, and Rule determine *when* something happens, and the Actions you add to them determine *what*. They run in order, each one waiting for the one before it to finish. To run two pumps with a pause in between, you'd add three Actions: turn on the first pump for 60 seconds, wait 300 seconds, and turn on the second pump for 60 seconds.

An Action is inactive when it's added, just like a device, so that it can't run before it's been configured. Activate each of the Actions, and then the Function they belong to.

Inputs can have Actions as well, which run each time a measurement is stored.

An Action doesn't have to switch anything. It can also write a line to the log or [send you a message](../notifications.md#a-message-from-a-function).

--8<-- "actions.md"
