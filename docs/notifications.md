# Notifications

A pump that stopped working on Friday evening is easy to deal with if you know about it on Friday evening. Mycodo can send a message to your phone or your email address when a device has a problem, and your Functions can send messages of their own.

Nothing is sent until you've set it up on the **Notifications** page, for which your role has to allow changing the settings.

## To your phone, with ntfy

[ntfy](https://ntfy.sh) is an app for Android and iPhone that displays whatever is sent to a *topic*. It's free, open source, and works without an account.

1. Install ntfy from Google Play, F-Droid, or the App Store.
2. On the **Notifications** page, turn on **Send with ntfy**. Mycodo makes up a long, random **Topic**.
3. In the app, subscribe to exactly that topic.
4. Press **Save and send a test**. The message should arrive within seconds.

A topic on ntfy.sh isn't protected by anything other than its name. Anyone who knows it can read what's sent to it, and can send messages to it as well, which is why it should be long and random instead of `greenhouse`. Treat it like a password. The messages also pass through a server that isn't yours. If the names of your devices are nobody else's business, turn off **With the device's name and what's wrong**, and the message only says that a device has a problem. What an Action sends is always sent the way you wrote it.

You can also run a server of your own. Enter its address under **Server**, and an **Access token** if it requires one. Its topics can then be protected with a login.

## By email

Turn on **Send by email** and enter the settings that your email provider lists for sending mail, usually under the name SMTP. The **Encryption** determines the port, so you only have to enter a **Port** if yours is an unusual one.

Many providers, Gmail among them, don't accept your normal password from a program. They let you create an *app password* in the settings of your account, which only works for this and can be revoked at any time. That's also preferable where it isn't required, since Mycodo has to store the password in order to use it. It's kept in Mycodo's settings on your computer, and isn't shown again on any page.

If you change the server, you have to enter the password again. Otherwise, someone who's allowed to change the settings could have it sent to a server of their own.

## What you're told about

With **Tell me when a device has a problem** turned on, this covers every active Input, Output, and Function, including those you add later:

- __A device that stops working.__ You receive one message when the problem begins, not one for each failed measurement, and another one when it's over. A problem is over once the device has worked for a minute, so a loose wire doesn't fill your phone with messages.
- __Mycodo itself.__ If it crashed or the power went out, you're told once it's running again. After a power outage the message says when Mycodo was last running, so you know how long everything was off. If it happens repeatedly, you're told once an hour.

How long a problem has to last before you're told is up to you. The default for an Output is 0 seconds, because a heater that can't be turned off is urgent. For Inputs and Functions it's 5 minutes, since most sensors miss a reading now and then. With **Remind me while it lasts, every** you're told again at an interval, until it's fixed.

Several problems that begin at about the same time are combined in one message. If your network fails and takes twenty devices with it, you don't get twenty messages: the first problem is sent right away, and whatever follows within a minute is sent together. **Messages in an hour, at most** limits what's left. Problems beyond it are added to the next message, and nothing is lost.

If you know that a device is going to fail, such as a sensor that's unplugged for the winter, deactivate it. If it should remain active without you hearing about it, turn on **Leave this one out of notifications** on its page, under **More**.

## A message from a Function

The Action **Send a message** sends any text you like. Add it to a Timer to be reminded to refill the reservoir every Sunday, or to a program under **When a step begins** to be told that the lights have switched to flowering. The text can contain values in curly braces, which are filled in when it's sent: `{name}` is the name of the Function and `{message}` is what it says about this run. [All its settings](reference/actions/message.md) are in the reference.

To be told when something happens, such as a freezer getting warmer than -10 °C, add it to the Function Rule. [Rules](functions/rules.md#a-freezer-thats-been-left-open) has this very example. Added to an Input instead, it runs with every measurement that's stored. In [a module of your own](develop/modules.md), a message is sent with `self.send_message("The freezer is too warm")`.

Two limits prevent a mistake from turning into hundreds of messages. **Shortest time between two messages** applies to each Action, and is 5 minutes by default. The maximum number per hour applies to all messages from Actions and modules together. When that number is reached, further ones aren't sent, and the log of the device says so. They're counted separately from messages about problems, so a chatty Function can't prevent you from hearing about a broken heater.

What there is to do in a [program](methods/to-do.md#being-told-in-time) is an exception to both. You asked to be told in time, so these messages don't wait for the 5 minutes, and have a limit of their own: 60 in an hour. After 40 of them, nothing is repeated any more, which leaves room for what comes up for the first time.

With **Address of this Mycodo** filled in, tapping a message in ntfy opens the page of the device it's about, and an email contains the link. Enter it the way you open Mycodo in your browser, such as `https://192.168.1.20`. An address like that only works while your phone is on the same network. It's part of the message, so the servers the message passes through can see it.

## When a message can't be sent

If the internet connection is down, messages are kept, and sent within five minutes of its return. A message that arrives late says when it was from. After a day a message is given up, but not what it was about: as soon as one can be sent, you get a new message that says how the device is by then.

If your mail server refuses a message for good, for example because an address is wrong, it's tried three times. The **Notifications** page shows when the last message was sent, and why one couldn't be.

On rare occasions a message arrives twice. This happens when Mycodo can't tell whether the server accepted it, or was restarted at that very moment. It then sends the message again, since twice is better than not at all.

## What it can't tell you

A message can only be sent by a computer that's running and connected. If the power goes out, or your router does, you'll hear nothing until it's back, and silence isn't proof that all is well. If the contents of that freezer are valuable, have something outside your home check that Mycodo can be reached, or use an alarm that doesn't depend on the same power outlet.
