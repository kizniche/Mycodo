# While a program runs

A program is a plan, and plans meet reality: a hose comes off, the malt needs longer, the pump has to run for a moment to clear the pipe. You can step in at any time, on the page of Run a Program or in the [Program widget](../dashboards/widgets.md#a-program-and-its-steps), without changing the program itself.

## Taking over

- **Stop** is for when something is wrong. Everything that goes by the run is off at once, and so is whatever its Actions turned on, including outputs that are otherwise left as they are. An Action that's in the middle of something, such as waiting, is ended. A Function that an Action activated stays active, so if one of them heats something, have it go by the run instead, or deactivate it yourself. The program keeps its place. You aren't asked whether you're sure, because the question would cost time when there is none.
- **Freeze** is for when you need a moment. The time stops, and a temperature is still held.
- **Resume** goes on from there, after either of them. If something is about to come on, you're told what, and asked first. What the Actions turned on doesn't come on again by itself, since only you know whether it should: add Actions for that to the list **When it goes on after that**.
- **Set a value** changes one of the program's values for the rest of the step, or for a few seconds: the mash at 68 °C instead of 66 °C, or the pump on for 5 seconds. After those seconds it's back to what it was before. The next step has its own values again. A value that changes in a line or follows a schedule in this step can't be changed.
- **Next step**, **Previous step**, and **More time** move it along, back, or keep it where it is.

These only reach what goes by the run and what its Actions switched. If you turned on an output yourself, or another Function did, it stays on.

## Stopping the program, or one heater

There are two places where you can step in, and they do different things:

| | Where | What happens |
| --- | --- | --- |
| **Freeze** | Run a Program | The time stands still. Temperatures are still held. |
| **Stop** | Run a Program | Everything that goes by the program is off, until you press **Resume**. |
| **Hold** | The PID or Bang-Bang Control | Its output stays as it is, whatever is measured. The program goes on. |
| **Set by hand** | The PID or Bang-Bang Control | You say how much the output gives. The program goes on. |
| **Pause** | The PID or Bang-Bang Control | It lets go of its output, which goes to its default state. The program goes on. |

If something is wrong with the whole thing, press **Stop** in Run a Program. If only one heater or pump is the problem, take it over on its own and leave the rest running.

## Running another program

A run isn't tied to one program. Keep a program for each recipe, one for cleaning, and one for a trial with plain water, and start whichever you need with **Another program** in the widget. The one that's running ends, and the new one begins with its first step, right away, whatever the date under **Starts on** is.

The PIDs and Follows that go by the run and had the same program get the new one too, so you don't have to change each of them. For this the programs have to have the same values: if a PID goes by "Hot water" and the new program has nothing of that name, it's refused, and nothing changes. The simplest way to get there is to copy a program that works and change its steps. What Run a Program has under **Measurements for more values** stays there, even if the new program has no use for it, so your brew still finds its level switch after you've run the one for cleaning.

## What happened in a run

A brew that turned out well is worth repeating, and one that didn't is worth understanding. Run a Program keeps a log of every run. You'll find the newest ones under **Runs** on its page.

Select one to see each step it went through: when it began, how long it was meant to last and how long it did, what ended it, and the lowest, average, and highest value of everything the run measured. Below each step is what happened in it, with the time. That includes what you ticked off and what you didn't, every value you set by hand, a freeze, and how long Mycodo was off.

If you select another program in the settings and the run goes on with it, the run keeps the name it began with, and the log says from when on it went by the other one. **Another program** in the widget begins a new run instead.

There's room for a **Note** as well, such as "Missed the mash temperature by 2 °C, next time heat the water to 74 °C".

A run is over when the program has finished, when you begin another one, or when you deactivate the Function. The 50 newest are kept, which you can change under **Runs kept in the log**. Deleting a run only deletes its log and its note, not what was measured. If you delete the Function, its log is deleted with it.
