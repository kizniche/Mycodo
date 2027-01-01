# Contributing to Mycodo

Thanks for helping. This page covers where to report things, the two branches, how to work on Mycodo 9, and what a pull request should look like.

## Where to start

- **Bugs:** open an [issue](https://github.com/kizniche/Mycodo/issues/new/choose) with the bug report template.
- **Ideas and new hardware:** post in [Discussions, Ideas](https://github.com/kizniche/Mycodo/discussions/categories/ideas).
- **Questions and setup help:** [Discussions, Q&A](https://github.com/kizniche/Mycodo/discussions/categories/q-a) or the [forum](https://forum.radicaldiy.com).
- **Security issues:** report them privately, as described in [SECURITY.md](SECURITY.md).
- **Translations:** use [Weblate](https://translate.kylegabriel.com/engage/mycodo/), not pull requests.

## Branches

- **`8.x`** is Mycodo 8, the current release (8.20.x fix releases). Fixes for Mycodo 8, and new Inputs, Outputs and Functions for it, go there as pull requests into `8.x`. Its [CONTRIBUTING.md](https://github.com/kizniche/Mycodo/blob/8.x/CONTRIBUTING.md) explains its layout and tests.
- **`master`** is Mycodo 9, in early development. It isn't usable yet: it's being built from a new layout, and Mycodo 8's modules are ported to it over time. Don't install it.

## Working on Mycodo 9

Mycodo 9 uses [uv](https://docs.astral.sh/uv/) for its environment and Python 3.11 or newer.

```bash
git clone https://github.com/kizniche/Mycodo.git
cd Mycodo
uv sync            # creates .venv with Mycodo and the development tools from uv.lock
uv run pytest      # tests
uv run ruff check  # lint
uv run mypy        # type check
```

These are the checks CI runs.

The measurement store's tests also run against a real InfluxDB 2.x when one is given, as CI does with a throwaway one. Without it they're skipped, and the same tests still run on the in-memory store. To run them, point these at an InfluxDB you can write test data to:

```bash
export MYCODO_TEST_INFLUXDB_URL=http://localhost:8086
export MYCODO_TEST_INFLUXDB_TOKEN=...
export MYCODO_TEST_INFLUXDB_ORG=...
export MYCODO_TEST_INFLUXDB_BUCKET=...
```

### Installing it as a service

To run Mycodo 9 the way it runs on a Raspberry Pi, install it from your checkout. This needs Debian 12 or 13 (or Raspberry Pi OS) with systemd, Python 3.11 or newer, uv, nginx, and InfluxDB 2 running:

```bash
sudo python3 -B -m mycodo.admin install --from-source .
mycodo-admin status
```

- It builds a release in `/opt/mycodo/releases/` from `uv.lock`, creates the `mycodo` user, writes `/etc/mycodo/mycodo.toml`, and starts `mycodo-daemon.service` and `mycodo-web.service` as that user. Settings and data are in `/var/lib/mycodo`.
- The web interface is served by nginx, as a site of its own (`/etc/nginx/sites-available/mycodo`) beside whatever else nginx serves: on ports 80 and 443, and on 8080 and 8443 where Mycodo 8 is installed or another program has those. On port 80 the site nginx was installed with (its "Welcome to nginx" page) would answer in place of Mycodo: the installer asks whether to turn it off when it's still as Debian installed it (`--disable-nginx-default` and `--keep-nginx-default` answer for a script, which is otherwise told how), and `mycodo-admin uninstall` turns it on again. `--http-port` and `--https-port` choose others, and the ports are kept in `/etc/mycodo/mycodo.toml`. The certificate in `/etc/mycodo/ssl/` is signed by itself; one of your own at the same two paths is kept. `--no-nginx-site` leaves nginx alone and prints what to put into a site of your own. The installer ends with the address; the first page creates the Admin.
- An InfluxDB that was never set up is set up for Mycodo. For one that's in use already, give `--influxdb-token-file FILE` (a token that may create buckets and tokens) or `--influxdb-recover`, or leave it out with `--no-influxdb`. Mycodo gets its own bucket and a token for that bucket only.
- Run the same command again after changing the code: it builds a new release beside the running one and switches to it, and puts the old one back if the daemon or the web server doesn't come up. `--new-database` starts with empty settings, which is needed when the tables changed.
- Modules of your own (files in `/var/lib/mycodo/custom`) never run in the daemon or the web server: `mycodo-modules.service` runs each device's in a process of its own, as a user ID of its own (70000 to 75999), and is started through `mycodo-modules.socket` when the daemon first has one to run. It runs as the `mycodo-modules` user, and what a module keeps for itself is in `/var/lib/mycodo-modules`. The installer refuses when a user, a group or a range in `/etc/subuid` or `/etc/subgid` has one of those IDs: `--modules-first-id ID` chooses another range of 6000, which is kept in `/etc/mycodo/mycodo.toml`. Its log: `sudo journalctl -u mycodo-modules`.
- It can be installed next to Mycodo 8, which it leaves alone.
- `sudo mycodo-admin user reset-password NAME` gives a user who can't log in a new password, and `sudo mycodo-admin user list` shows the users.
- `sudo mycodo-admin service restart`, `sudo journalctl -u mycodo-daemon` and `-u mycodo-web` for their logs, and `sudo mycodo-admin uninstall` (add `--purge` to remove the settings and data too).

### Layout

- `mycodo/`: the Mycodo 9 package.
- `mycodo/admin/`: the `mycodo-admin` command. Installing (`install.py`), Mycodo's place in InfluxDB (`influxdb.py`), the web server's units and its site in nginx (`web.py`), and `status` and `service` (`status.py`) use only Python's own library, because the first install runs them with the system's Python. Everything they do to the system goes through `system.py`, which the tests replace. `users.py` (`mycodo-admin user`) runs in Mycodo's own environment. `hardware.py` (`mycodo-admin hardware`) adds and removes Mycodo's own lines in the Raspberry Pi firmware's config.txt, for PWM on a pin and a pin's level at boot: under `[all]`, after asking, with a copy of the file kept. It's the only part of Mycodo that writes that file.
- `mycodo/db/`: the settings database (SQLite): the tables in `models.py`, opening it in `engine.py`, the built-in roles in `defaults.py`, and its migrations. Until Mycodo 9.0.0 is released there is one migration, changed together with the models; `tests/db/test_migration.py` checks they match.
- `mycodo/units/`: the units and kinds of measurement that come with Mycodo, the unit each is stored in, and conversions. `mycodo/expressions.py` works out arithmetic a user types.
- `mycodo/measurements/`: storing and reading measurement values (InfluxDB 2.x, or memory for tests), and the writer the daemon hands values to.
- `mycodo/module/`: the module API, everything a module file imports from Mycodo: the classes to subclass (Input, Output, Function, Action), what a running module can use, and helpers for testing a module without hardware (`mycodo.module.testing`).
- `mycodo/builtin/`: the modules that come with Mycodo, one file each. A sensor's module talks to its sensor through `self.bus`, and its tests in `tests/builtin/` play the sensor with the bytes from its datasheet.
- `mycodo/hardware/`: what's behind `self.bus`. `i2c.py` opens I2C buses, keeps two devices on one bus from talking at once, and knows a bus by where it is in the system as well as by its number. `gpio.py` is the system's pins: lines through libgpiod's own bindings (`gpiod`, Linux only), PWM through `/sys/class/pwm` (the hardware PWM and the kernel's software PWM look the same there), and who has which pin, since one device has a pin at a time. Both are tested against played chips; the layer under them only runs on a real system.
- `mycodo/boards/`: a TOML file per board: how it's recognized (its device tree's `compatible`), the label of its GPIO chip, and its pins (name, line, number on the header, what else the pin is for, which pins the hardware PWM comes out of). `tested = false` marks a file written from documentation. A system no file describes gets the lines as the kernel names them. `[hardware] board` in `/etc/mycodo/mycodo.toml` names one when the system isn't recognized right.
- `mycodo/registry/`: loads and checks module files and checks the options users give them. `mycodo-admin module check <file>` runs the same check on a file.
- `mycodo/services/`: what Mycodo does with its settings (adding, changing and deleting devices; users, passwords and logins), used by the pages, the API and the daemon alike.
- `mycodo/daemon/`: the daemon (`mycodo-daemon`), which runs the active devices and stores what they measure, and its control API on a Unix socket for the web server. It keeps each device's newest log lines in memory (`devicelog.py`) for the device's page. `mycodo/config.py` reads an installation's settings file. Inputs run in `runner.py`, Outputs in `outputs.py`, both on one `Runner` (a module's setup and teardown, one call at a time in the device's own thread). For an Output, Mycodo does what every output needs, so a module only switches hardware: what a channel starts and stops as, timers on the loop's clock, the shortest and longest times on and off, holds, channels never on together (checked by the daemon, which knows every device), what the hardware reports beside what was asked, and the record of each channel's state when it changes (1 and 0, the duty cycle, -1 for not known). A pin keeps its level when the process that drove it ends: the daemon keeps a file in the data folder while it runs, and systemd runs `mycodo-daemon --stop-outputs` after it has ended, which sets every Output to what it stops as if the daemon didn't.
- `mycodo/web/`: the web interface (`mycodo-web`): a FastAPI app whose pages are Jinja2 templates in `templates/`, with hand-written CSS and JavaScript in `static/` and no build step. Parts of a page that keep themselves up to date use htmx, kept as a file in `static/vendor/` with its version, source and hash in the README beside it. Settings come from the service layer and anything live from the daemon over its socket; the web server never touches hardware. It listens on a Unix socket that systemd makes for it (`mycodo-web.socket`), which only nginx's group may open. A folder of templates can't be called `parts`: `.gitignore` has that name. Inputs and Outputs share the device pages (`devices.py`, one entry each in `KINDS`); an Output's page adds its channels (`partials/channels.html`: what each is at, switching and holding, kept up to date by the daemon's channel events) and Mycodo's own settings of each channel (`partials/channel_settings.html`).
- `mycodo/web/api.py`: the REST API under `/api/v1`, an application of its own inside the web server: JSON, the same service layer and permissions as the pages, and a key in place of a login (`Authorization: Bearer <key>`; a user makes keys on their account page, `account.py`, and only a key's hash is stored). It never reads cookies. Its description is `/api/v1/openapi.json`, and the page that documents it (`/account/api`) is drawn from that description, so an address added to `api.py` with a summary and field descriptions documents itself.
  - `devices.py` has the pages for devices (Inputs for now; a kind of device is one entry in its `KINDS`): the list, adding one from a module, and a device's own page. `forms.py` draws a field for each option a module declares and reads the posted form back, so a module needs no page of its own.
  - A part of a page that shows a device asks for itself again when the daemon says something happened to that device: `/live/events` passes the daemon's events on (which device, what kind of news), `static/app.js` listens and has htmx fetch the part (`data-device`, `data-on`). A part with `data-every` also asks every so many seconds while the page is looked at.
  - The pages send a content security policy without inline code or `eval`, so htmx's `hx-on`, trigger filters (`[...]`) and `js:` values can't be used. An answer that's an error is never swapped into a page (`noSwap` in `base.html`).
- `mycodo/scripts/upgrade_install.sh`: refuses to upgrade Mycodo 8.19 and older to Mycodo 9. Those versions download master (and later the 9.x releases) and run this file from the download, so it must stay at this path, unchanged in what it does. `tests/test_refuse_upgrade.py` checks it.
- `tests/`: the tests.
- `tools/deploy_docs.py`: publishes the manual (the Deploy docs workflow).
- `docs/`: the manual, in plain Markdown, with its menu in `mkdocs.yml`. A change to what a user sees or does changes the manual in the same pull request.
  - Its sections have the names of Mycodo's own menu. Each begins with a page that says what it's about, how one is added and which to choose.
  - `docs/reference/` isn't in the repository: `tools/manual_reference.py` writes it from the modules, the units, the boards, `mycodo-admin`, the settings file and the API. What a module, an option or a setting says of itself is changed where it's declared. A line such as `--8<-- "inputs.md"` in a written page takes in a list it wrote.
  - A new module's page is added to the menu in `mkdocs.yml`, and a new Blueprint gets a written page (`BLUEPRINT_PAGES` in `tools/manual_reference.py`). `tests/tools/test_manual.py` says so if one is missing.
  - In the other pages, `**bold**` is for a name on Mycodo's pages, such as a button or a setting, written exactly as it's there: `tests/tools/test_manual.py` checks each one. For emphasis write `__so__`, which looks the same.
  - To see it: `uv run python tools/manual_reference.py`, then `pip install -r docs/requirements.txt` in an environment of its own, and `mkdocs serve`. CI runs `mkdocs build --strict`, which stops at a link that leads nowhere.

## Pull requests

- Keep each pull request to one change. Small pull requests are reviewed faster.
- Say what changed and how you tested it. If it needs hardware, say which.
- CI must pass.
- The changelog is updated by the maintainer, so there's no need to edit `CHANGELOG.md`.
