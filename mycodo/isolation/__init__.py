"""Running code that isn't Mycodo's own in processes of its own.

A module a user added can hang, crash, fill the memory or end its process. So none of it runs in the
daemon or the web server, not even to read its declaration:

- ``wire``: the messages between the daemon and a module's process.
- ``guest``: the program in that process. It loads one module, runs its methods, and asks the daemon
  for everything ``self`` offers.
"""
