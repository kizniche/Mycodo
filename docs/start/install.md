# Install Mycodo

!!! warning "Not for a system you depend on yet"
    Mycodo 9 is still in development. There hasn't been a release, and a configuration you create now may not carry over to the first one. These instructions are for trying it out and for helping to test it. If you need a system to rely on today, use [Mycodo 8](https://kizniche.github.io/Mycodo/8/). If you already do, [Coming from Mycodo 8](from-mycodo-8.md) says what's different and what isn't there yet.

## Requirements

- A computer with 64-bit Debian 12 or 13, or the version of Raspberry Pi OS that's based on one of them. Mycodo knows the pins of the Raspberry Pi 3, 4, 5, Zero 2 W, and Compute Module 4. Other computers work as well, but without GPIO pins, or with pins that go by whatever names the system gives them.
- An internet connection and about 1 GB of free space.
- A terminal, and a user who may use `sudo`.

Mycodo 9 can be installed on a computer that already runs Mycodo 8, and doesn't change it. Keep in mind that a pin can only be used by one of the two at a time.

## 1. Install the prerequisites

Mycodo relies on two other programs: InfluxDB, a time-series database that stores the measurements, and nginx, which serves the web interface.

```bash
sudo apt update
sudo apt install git nginx python3-venv
```

Next, install __InfluxDB 2__ by following [InfluxData's instructions for Debian](https://docs.influxdata.com/influxdb/v2/install/?t=Linux), up to the point where the service has been started. Skip the part that sets it up, because the Mycodo installer does that. If you already use InfluxDB 2 for something else, read [the section below](#an-influxdb-you-already-use) first.

## 2. Download Mycodo

Besides Mycodo itself, this installs uv, the tool that builds Mycodo's Python environment.

```bash
git clone https://github.com/kizniche/Mycodo.git ~/mycodo-source
python3 -m venv ~/mycodo-uv
~/mycodo-uv/bin/pip install uv
```

## 3. Run the installer

```bash
cd ~/mycodo-source
sudo python3 -B -m mycodo.admin install --from-source . --uv ~/mycodo-uv/bin/uv
```

The first install takes several minutes. The installer reports each step as it goes, asks before it disables the "Welcome" page that comes with nginx, and finishes by showing the address of the web interface.

Mycodo sends [anonymous statistics](../system/statistics.md) once a day, and you can turn this off on the **System** page.

## 4. Create the first user

Open that address in a browser. Mycodo creates its own certificate for the encrypted connection, which no browser can verify, so you'll be warned about it on the first visit. That's expected, and you can proceed. You'll then be asked for a username and a password for the first user, who is the Admin and has permission to do everything.

## 5. Check that it's running

```bash
sudo mycodo-admin status
```

The top of every page of the web interface should also say **Daemon is running**. If it does, Mycodo is ready.

Next: [the pages](pages.md) of the web interface.

## Other situations

### An InfluxDB you already use

If InfluxDB has already been set up, the installer needs a way to be let in. Add one of these options to the command in step 3:

- `--influxdb-recover` uses InfluxDB's recovery command to create what's needed. InfluxDB is stopped for a moment while this happens.
- `--influxdb-token-file FILE` uses a token of yours, stored in a file, that has permission to create buckets and tokens.

In both cases Mycodo ends up with its own bucket and a token that can't access anything else.

### Ports that are in use

The web interface uses ports 80 and 443, or 8080 and 8443 if Mycodo 8 or another program already occupies them. You can select others with `--http-port` and `--https-port`.

### Updating

From then on, Mycodo is updated from its **System** page, or with `sudo mycodo-admin update`. You no longer need the source from step 2 for that. [What happens during an update](../system/updating.md).

### Uninstalling

`sudo mycodo-admin uninstall` removes Mycodo but keeps your configuration, in case you want to install it again later. Add `--purge` to delete that too. The measurements remain in InfluxDB in either case.

All of the options are described under [the mycodo-admin command](../reference/mycodo-admin.md).
