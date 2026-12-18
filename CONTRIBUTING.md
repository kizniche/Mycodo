# Contributing to Mycodo

Thanks for helping. This page covers where to report things, how the code is laid out, how to run the tests, and what a pull request should look like.

## Where to start

- **Bugs:** open an [issue](https://github.com/kizniche/Mycodo/issues/new/choose) with the bug report template.
- **Ideas and new hardware:** post in [Discussions, Ideas](https://github.com/kizniche/Mycodo/discussions/categories/ideas).
- **Questions and setup help:** [Discussions, Q&A](https://github.com/kizniche/Mycodo/discussions/categories/q-a) or the [forum](https://forum.radicaldiy.com).
- **Security issues:** report them privately, as described in [SECURITY.md](SECURITY.md).
- **Translations:** use [Weblate](https://translate.kylegabriel.com/engage/mycodo/), not pull requests.

## Adding an Input, Output, Function, Action or Widget

Each module is one Python file in `mycodo/inputs`, `mycodo/outputs`, `mycodo/functions`, `mycodo/actions` or `mycodo/widgets`.

- Start from a similar built-in module, or from the examples in `mycodo/inputs/examples` and `mycodo/functions/examples`. The manual explains the format: [Custom Inputs](https://kizniche.github.io/Mycodo/8/Inputs/#custom-inputs), [Custom Outputs](https://kizniche.github.io/Mycodo/8/Outputs/#custom-outputs), [Custom Functions](https://kizniche.github.io/Mycodo/8/Functions/#custom-functions), [Custom Actions](https://kizniche.github.io/Mycodo/8/Actions/#custom-actions) and [Custom Widgets](https://kizniche.github.io/Mycodo/8/Data-Viewing/#custom-widgets).
- List the packages the module needs in `dependencies_module`. Import them inside `initialize()` (or the method that uses them), not at the top of the file, so Mycodo can load the module before they're installed.
- The module tests (`mycodo/tests/software_tests/test_modules.py`) load every built-in module and check its information dictionary: a unique name, the class, the dependency format, option ids, and that an Input's measurements and units exist. Run them after adding a module.
- Modules that don't fit the built-in set can go in [kizniche/Mycodo-custom](https://github.com/kizniche/Mycodo-custom) instead.

## How Mycodo is put together

- **Daemon** (`mycodo/mycodo_daemon.py`): runs every active Input, Output, Function and PID as a thread (`mycodo/controllers/`). Module code runs here.
- **Web interface** (`mycodo/mycodo_flask/`): Flask, run by gunicorn behind nginx. The REST API is in `mycodo_flask/api/`.
- **Settings** are in a SQLite database that both use. The models are in `mycodo/databases/models/`, and schema changes are Alembic migrations in `alembic_db/alembic/versions/`.
- **Measurements** are stored in InfluxDB (`mycodo/utils/influx.py`).
- The web interface sends commands to the daemon with `DaemonControl` (`mycodo/mycodo_client.py`), over Pyro5 on localhost.
- Install and upgrade scripts are in `install/` and `mycodo/scripts/`.

## Running the tests

Use a clone of the repository, not a live install in `/opt/Mycodo`. These are the same steps CI runs. Python 3.11 or newer is needed.

```bash
git clone -b 8.x https://github.com/kizniche/Mycodo.git
cd Mycodo
python3 -m venv env
env/bin/pip install -r install/requirements.txt -r install/requirements-testing.txt

# The app expects a mycodo user (skip if it already exists)
sudo useradd -M mycodo

# Create the database and generated files once
env/bin/python -c "from mycodo.mycodo_flask.app import create_app; create_app()"
```

The InfluxDB tests need InfluxDB 2.x with Mycodo's default settings. With Docker:

```bash
docker run -d --name mycodo-test-influxdb -p 8086:8086 \
  -e DOCKER_INFLUXDB_INIT_MODE=setup \
  -e DOCKER_INFLUXDB_INIT_USERNAME=mycodo \
  -e DOCKER_INFLUXDB_INIT_PASSWORD=mmdu77sj3nIoiajjs \
  -e DOCKER_INFLUXDB_INIT_ORG=mycodo \
  -e DOCKER_INFLUXDB_INIT_BUCKET=mycodo_db \
  influxdb:2.7.12
```

Then run the tests from the `mycodo` directory:

```bash
cd mycodo
../env/bin/pytest -n auto --dist loadgroup tests/software_tests
```

CI also runs ruff from the repository root. These checks must pass:

```bash
env/bin/ruff check --select E9,F63,F7,F82 .
```

## Writing tests

- **No real hardware.** Tests run on CI machines without sensors or GPIO.
  - To fake a library that a module imports in `initialize()`, use the `fake_libraries` fixture: `fake_libraries('RPi.GPIO')` returns the fakes and removes them after the test.
  - `make_module()` in `tests/software_tests/hardware.py` builds a module with a fake device and no database. See `test_inputs/test_ds18b20.py` and `test_outputs/test_relay_boards.py`.
- **Database changes** need a migration. From `alembic_db/`, run `../env/bin/alembic revision -m "describe the change"`, fill in `upgrade()` and `downgrade()`, and set `ALEMBIC_VERSION` in `mycodo/config.py` to the new revision. `test_alembic.py` checks both, and that an older database upgrades to match the current models.
- **PID behavior** is recorded in `tests/software_tests/fixtures/pid_golden.json`. A change to the PID that changes its results fails `test_pid.py`. If the change is intended, regenerate the file from the repository root with `env/bin/python -m mycodo.tests.software_tests.test_pid` and include it in the pull request.

## Branches

- `8.x` is Mycodo 8: the 8.20.x fix releases, for at least 12 months after Mycodo 9.0.0 is released. Send fixes and new modules for Mycodo 8 as pull requests into 8.x.
- `master` is Mycodo 9, in early development with a new layout, so Mycodo 8 fixes don't go there. Clone with `-b 8.x` to work on Mycodo 8, since a plain clone gets master.

## Pull requests

- Keep each pull request to one change. Small pull requests are reviewed faster.
- Say what changed and how you tested it. If it needs hardware, say which.
- CI must pass.
- **Don't break existing setups in 8.x.** Changes that could break custom modules, or users' own scripts that use Mycodo's code, `DaemonControl` or the API, wait for Mycodo 9.
- Text shown in the web interface should be translatable. Use `gettext()` or `lazy_gettext()` with `.format()`, not f-strings, which can't be translated.
- The changelog is updated when a release is made, so there's no need to edit `CHANGELOG.md`.
