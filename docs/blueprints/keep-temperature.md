# Keep a Temperature

This is a small Blueprint for something you'd actually build: a terrarium, a fermenter, a germination mat, a fridge. You tell it what measures the temperature, what heats or cools, and which temperature you want, and it adds the Function that connects them and a dashboard.

It asks how closely the temperature should be held. A thermostat switches when it's too far off, needs no tuning, and is the right choice for most things. A PID gets closer, but you'll have to tune it. [Holding a setpoint](../functions/holding.md) explains the difference.

If you're cooling with a compressor, open the page of that Output afterwards and set **Shortest time off** to a few minutes, because a compressor doesn't like to be switched on again right after it stopped.

--8<-- "blueprint_keep_temperature.md"
