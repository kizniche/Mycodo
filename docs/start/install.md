# Install Mycodo

!!! warning "Not for a system you depend on yet"
    Mycodo 9 is being built. There's no finished release, and settings you make now may not survive until there is one. This page is for trying it out. To run something real today, use [Mycodo 8](https://kizniche.github.io/Mycodo/8/).

## What you need

- A computer with 64-bit Debian 12 or 13, or Raspberry Pi OS made from it. A Raspberry Pi 3, 4, 5, Zero 2 W or Compute Module 4 has its pins described already. Another computer works too, without pins or with the names its system has for them.
- A network connection, and about 1 GB of free space.
- A terminal on it, with a user that may use `sudo`.

Mycodo 9 can be installed beside Mycodo 8, which it leaves as it is. Only one of them can use a pin at a time.

## 1. Install what it builds on

InfluxDB keeps the measurements, and nginx serves the pages.

```bash
sudo apt update
sudo apt install git nginx python3-venv
```

Then install __InfluxDB 2__ as [InfluxData describes it for Debian](https://docs.influxdata.com/influxdb/v2/install/?t=Linux). Stop after it's started: don't set it up, Mycodo does that. If you already use InfluxDB 2 for something else, see [below](#an-influxdb-you-already-use).

## 2. Get Mycodo and the tool that builds it

```bash
git clone https://github.com/kizniche/Mycodo.git ~/mycodo-source
python3 -m venv ~/mycodo-uv
~/mycodo-uv/bin/pip install uv
```

## 3. Install it

```bash
cd ~/mycodo-source
sudo python3 -B -m mycodo.admin install --from-source . --uv ~/mycodo-uv/bin/uv
```

The first time, this takes some minutes. It says what it's doing, asks before it turns off nginx's own "Welcome" page, and ends with the address of the web interface.

## 4. Create the first user

Open that address in a browser. The certificate is one Mycodo made for itself, so the browser warns you once: go on anyway. Then choose a username and a password. This first user is the Admin, who may do everything.

## 5. See that it's well

```bash
sudo mycodo-admin status
```

The top of every page says **Daemon is running**. The daemon is the part that measures and switches, also while no browser is open.

Next: [the pages](pages.md).

## Other cases

### An InfluxDB you already use

Add one of these to the command in step 3:

- `--influxdb-recover`: Mycodo makes itself what it needs with InfluxDB's recovery command. InfluxDB is stopped for a moment.
- `--influxdb-token-file FILE`: you give a file with a token that may create buckets and tokens.

Mycodo gets a bucket of its own, and a token that opens only that one.

### Ports that are in use

Mycodo takes ports 80 and 443, or 8080 and 8443 when Mycodo 8 or another program has those. `--http-port` and `--https-port` choose others.

### Installing a newer state

```bash
cd ~/mycodo-source
git pull
sudo python3 -B -m mycodo.admin install --from-source . --uv ~/mycodo-uv/bin/uv
```

The new one is built beside the one that runs. If it doesn't come up, the old one is put back.

### Removing it

`sudo mycodo-admin uninstall` removes Mycodo and keeps your settings. With `--purge` they go too. The measurements stay in InfluxDB either way.

Every option is in [the mycodo-admin command](../reference/mycodo-admin.md).
