# Anonymous statistics

Mycodo can be installed by anyone, and nobody has to register for it, so its developer has no way of knowing how many people use it unless installations report it themselves. Mycodo does that once a day. The reports show how many installations there are, which versions they run and on which computers, and that helps decide what to support and test.

This is turned on when Mycodo is installed for the first time, which the installer tells you, and you can turn it off at any time. The first report is sent about a minute after Mycodo has started, so usually before you can turn it off.

## What is sent

A report consists of four values and an ID:

- the version of Mycodo
- the version of the operating system, such as 12.0 for Debian 12
- the model code of the Raspberry Pi, which is the same for every board of that model, or `0000` on any other computer
- the number of outputs, where a board with several relays counts as one
- an ID of 10 characters

The names of your devices, your measurements, your settings and your users are never part of it. **View collected statistics** on the **System** page opens the last report exactly as it was sent, or the one that would be sent if there hasn't been any.

## The ID

The ID is calculated from the Raspberry Pi's serial number and the address of its network card. On other computers, only the address of a network card is used. Neither of them is sent, but the ID isn't a secret code: someone who has it, and puts enough effort into it, could work out the serial number of some models.

This means the ID stays the same when Mycodo is installed again, so one computer isn't counted several times. It's usually also the ID that Mycodo 8 uses on the same computer, which shows how many people move from Mycodo 8 to Mycodo 9, and how many run both. If there's nothing to calculate it from, a random ID is made up instead, which is kept until you turn the statistics off or install Mycodo anew.

## How it is sent

A report is sent to the same server that receives the statistics of Mycodo 8, and like those it isn't encrypted. Someone who can read your network traffic could therefore read the values listed above. As with any connection, the server sees the internet address that a report comes from, but the address isn't part of the report.

If the server can't be reached, Mycodo tries again a few hours later. Nothing else depends on it.

## Turning it on or off

An Admin can change it at any time with **Send anonymous statistics once a day** on the **System** page. Mycodo stops sending immediately. Reports that have already been sent stay on the server.

A copy of Mycodo that's run from its source code, rather than installed with `mycodo-admin`, never sends any.
