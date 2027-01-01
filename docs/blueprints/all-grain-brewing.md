# All-Grain Brewing

Brewing beer is a long list of temperatures and times with a few moments in between when somebody has to do something. That makes it a good example of what Mycodo can do when its parts work together, and the [Blueprint](index.md) __All-Grain Brewing__ sets all of it up at once. It heats the water, holds the mash, moves the wort, watches over the boil, and cools it down at the end. When it needs you, it tells you.

If you don't brew, this page may still be of use. Nothing in this Blueprint was made only for brewing. It's a program, two PIDs, a few Functions that follow the program, and Rules that prevent the worst, and the same parts will run a kiln, a dye bath, or a batch of cheese.

## What you need

It works with two kinds of breweries:

- __Three vessels__: one for the hot water, one for the mash, and a kettle for the boil. The mash is heated by the hot water, with the wort flowing through a coil in it, which brewers call a HERMS. You need a temperature sensor in each vessel, and an output for the heater of the hot water and the one of the kettle.
- __One kettle__, with a basket or a bag for the grain. One sensor and one output are enough.

Everything else is used if you have it: a pump for the water, a pump for the wort, a valve that leads the wort to the kettle, something that turns the cooling water on, level switches, and a buzzer or a lamp. What you don't have becomes your job. Without a level switch in the mash, for example, the program asks you to say when there's enough water in it. You can start with very little, and add a pump next year.

If you buy only one level switch, make it the one that tells when the heater of the kettle is under water. The heater is kept off while it isn't, and that also helps when a hose comes off.

With three vessels and no pump for the wort, nothing can heat the mash once it's in, so it's left to stand for its time and there's no mash out.

## Setting it up

1. Add your sensors and outputs first, and give them names you'll recognize, such as "Kettle element". You can also add them while answering the questions, but with this many it's easier to have them ready.
2. Open **Blueprints**, press **Set up** at All-Grain Brewing, and answer its questions. The last group is your first recipe. It's filled in with common values, and you can change all of it later.
3. Look over what would be added. The steps of the program are listed under **Its steps**, and they already fit what you have.
4. Press **Add all of it**.
5. [Try the outputs](index.md#trying-the-outputs) before you activate the rest. A pump and a heating element that got mixed up are much easier to find now than with 30 liters of wort in between. Put water on the heaters first.
6. Press **Activate all of it**. The program begins with its first step, which waits for you. Nothing heats or pumps until you've said that it's filled.

If you want messages on your phone, set them up under [Notifications](../notifications.md). Until that's done, no messages are sent, and the setup's page reminds you of it.

## Try it with water first

One of the parts you can add is a trial with plain water. It heats a little, runs each pump and the valve for as long as you watch it, and in the end asks you to press **Stop**, so that you know what this does before you need it. Select it on the dashboard under **Another program**, and go back to your recipe the same way.

After that, I'd run the whole recipe with water once. It costs an afternoon, and it's where you'll find out how long your kettle really takes, whether a hose is too short, and how much colder the mash is than the water that heats it.

## The day

This is what happens with three vessels. With one kettle, the steps that move liquid from one to another are left out, and you lift the grain out instead.

| Step | What Mycodo does | What you do |
| --- | --- | --- |
| Get ready | Waits | Fill the hot water tank and connect the hoses |
| Heat the water | Heats it to the temperature for the grain | Nothing. You're called when it's there |
| Water to the mash | Runs the pump until the level switch or you say that it's enough | Watch |
| Add the grain | Waits, with everything off | Add the grain, and fill up the hot water |
| Let it settle | Waits at least 5 minutes, and until the hot water is warm enough again | Nothing |
| Mash | Pumps the wort in a circle and holds its temperature. Its time counts while the mash is where it should be | Nothing |
| Mash out | The same, warmer | Be there at its end |
| Sparge | Runs both pumps. Once the heater of the kettle is covered, it heats to 85 °C, so that little is left to do for the boil | Watch, and say when enough water went over the grain |
| Drain the mash | Runs the pump until the kettle is full, or you say so | Watch |
| Heat it to the boil | Heats with full power, for 2 hours at most | Be there when it boils |
| Foam | Goes down to the power for the boil, for an hour at most | Watch the foam, and say when it has settled |
| Boil | Counts the time, and calls you for the hops | Add the hops |
| Connect the cooling | Waits, with everything off | Connect it |
| Cool it down | Runs the cooling water until it's cold enough | Nothing |
| Empty the kettle | Runs the pump after you've said that the hose is where it should be | Watch, and say when it's empty |

If you asked for a hop stand, it comes after the boil: the wort is cooled to that temperature and held there for its time.

Mycodo never begins to move anything from one vessel to another without you. Before the water goes to the mash, before the sparge, and before the kettle is emptied, there's something you have to confirm, even if the temperature was reached long ago. While liquid moves, there's also a longest time for the step. If a level switch never reports anything, the pump is turned off after that time, and you're asked what to do.

## When something goes differently

- __You need a moment.__ **Freeze** stops the clock and goes on holding the temperatures, but the pumps are turned off in a step that you should watch. **Stop** turns off everything the program controls, heaters included, until you press **Resume**.
- __The step isn't what you need.__ **Next step** and **Previous step** take you anywhere. **Set a value** changes a temperature for this step only, and [taking over](../methods/running.md) explains the rest.
- __The power goes out.__ After less than half an hour, it goes on by itself where it was, and a mash first has to be at its temperature again before its time counts. In a step you should watch, and after a longer time, everything stays off until you say that it goes on.
- __The mash doesn't get to its temperature.__ It loses heat on the way, and how much depends on your hoses, your pump, and the weather. You're told after 45 minutes. Change "Hot water" with **Set a value** for now, and in the steps of the program for next time. If the mash gets too warm, do the opposite.
- __It never boils.__ Water boils at 95 °C at an altitude of about 1,500 meters, and at less if your sensor shows too little. The step then waits for a temperature that won't come. Press **Next step** when you see it boil, and change the value in the program. You're told after an hour, and after 2 hours the heater is turned off and the program waits for you, so the kettle doesn't boil dry.
- __Nobody comes, or a sensor slips out of the water.__ A sensor in the air reads cold, so the heater stays on, however hot the water is. That's why every step that heats and waits for something has a longest time. After that, the heater is turned off and the program waits for you. It's 4 hours for heating the water and 2 hours more than the mash takes. These times were chosen for about 30 liters and a heater of 3,500 watts. If yours is much stronger for the amount you brew, make them shorter in the steps of the program. And fasten your sensors well.

## Your own recipes

The recipe you entered is an ordinary [program](../methods/programs.md) under **Methods**. To brew something else, copy it, change the steps, and select it on the dashboard under **Another program**. A second mash temperature is a second step: copy "Mash" and change its values. The pumps, the heaters, and the dashboards stay as they are, because they follow whichever program is running. Keep what's listed under **More values** when you copy it, since that's how they're connected.

What happened in each brew is kept under **Runs** on the page of the Function "Brew": when each step began and ended, and what you changed.

## Tuning

Both heaters are controlled by a PID with starting values that suit most kettles. If yours overshoots or takes too long for the last degrees, open the second dashboard, "Vessels", where you can see both and the graph of all temperatures. [Holding a setpoint](../functions/holding.md) explains which number does what. It's best done with water, and with as much of it as you'll brew with.

With a relay, the heater is turned on for a part of every 10 seconds. That's fine for a solid state relay. A mechanical relay or a contactor wears out quickly this way, so set the period on the pages of "Kettle" and "Hot water" to a minute or more if you have one of these.

--8<-- "blueprint_all_grain_brewing.md"
