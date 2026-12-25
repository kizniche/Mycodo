## Upgrading

Page\: `[Gear Icon] -> Upgrade`

If you already have Mycodo installed, you can perform an upgrade to the latest [Mycodo Release](https://github.com/kizniche/Mycodo/releases) of your major version (for example the newest 8.x release) by either using the Upgrade option in the web interface (recommended) or by issuing the following command in a terminal. A log of the upgrade process is created at ``/var/log/mycodo/mycodoupgrade.log`` and is also available from the `[Gear Icon] -> Mycodo Logs` page.

```bash
sudo mycodo-commands upgrade-mycodo
```

What happens during an upgrade:

- The upgrade first downloads everything it needs. If a download fails, nothing is changed.
- The backend then stops for several minutes, longer on older Pis. Inputs, Functions and Outputs don't run, and each Output goes to its shutdown state. The web interface stays available and shows the progress.
- The current version is kept in /var/Mycodo-backups. If the upgrade fails while installing the new version, the previous version is put back automatically.
- If an upgrade fails, the Upgrade page says what to do. To try again, clear the error with `[Gear Icon] -> Configure -> Diagnostics -> Delete File: .upgrade`.

A new major version (for example Mycodo 9 for an 8.x install) is a new install, not an upgrade. The Upgrade page links to it, and its release notes explain how to install it.

8.x keeps getting fix releases (8.20.x) until 12 months after Mycodo 9.0.0 is released, and the Upgrade page offers them as usual.

### Web Interface Ports

nginx serves the web interface on ports 80 (HTTP) and 443 (HTTPS). To use other ports, for example when other websites on the same computer use 80 and 443, change the `listen` lines in `/etc/nginx/mycodoflask_ports.conf`:

```
listen 8099;
listen 8443 ssl;
```

Then restart nginx with `sudo service nginx restart`. Upgrades don't replace this file, so the ports are kept.

Before 8.20.1, the ports were in `/opt/Mycodo/install/mycodoflask_nginx.conf`, which upgrades replace. The upgrade to 8.20.1 copies the ports from there into `/etc/nginx/mycodoflask_ports.conf`.

## Backup-Restore

Page\: `[Gear Icon] -> Backup Restore`

A backup is made to /var/Mycodo-backups when the system is upgraded or instructed to do so from the web interface on the ``[Gear Icon] -> Backup Restore`` page. Downloading and restoring a backup need the Edit Users permission as well as Edit Settings, because a backup includes every user account.

If you need to restore a backup, this can be done on the ``[Gear Icon] -> Backup  Restore`` page (recommended). Find the backup
you would like restored and press the Restore button beside it. If you're unable to access the web interface, a restore can also be initialized through the command line. Use the following command to initialize a restore. The \[backup_location\] must be the full path to the backup to be restored (e.g. "/var/Mycodo-backups/Mycodo-backup-2018-03-11\_21-19-15-5.6.4/" without quotes).

```bash
sudo mycodo-commands backup-restore [backup_location]
```
