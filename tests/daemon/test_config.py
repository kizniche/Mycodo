"""The settings file."""

from pathlib import Path

import pytest

from mycodo.config import Config, ConfigError, load


def test_without_a_file_everything_has_its_default(monkeypatch, tmp_path):
    monkeypatch.delenv("MYCODO_CONFIG", raising=False)
    monkeypatch.setattr("mycodo.config.DEFAULT_FILE", tmp_path / "mycodo.toml")
    config = load()
    assert config == Config()
    assert config.database == Path("/var/lib/mycodo/mycodo.db")
    assert config.custom_modules == Path("/var/lib/mycodo/custom")
    assert config.daemon_socket == Path("/run/mycodo/daemon.sock")
    assert config.pending_measurements == Path("/var/lib/mycodo/pending-measurements.jsonl")
    assert config.influxdb_url == "http://127.0.0.1:8086"
    assert (config.influxdb_org, config.influxdb_bucket) == ("mycodo", "mycodo")


def test_a_file_sets_what_it_names_and_leaves_the_rest(tmp_path, monkeypatch):
    file = tmp_path / "mycodo.toml"
    file.write_text('[paths]\ndata = "/srv/mycodo"\n\n[influxdb]\ntoken = "abc"\nbucket = "tent"\n', encoding="utf-8")
    config = load(file)
    assert (config.data_dir, config.run_dir) == (Path("/srv/mycodo"), Path("/run/mycodo"))
    assert (config.influxdb_token, config.influxdb_bucket, config.influxdb_org) == ("abc", "tent", "mycodo")
    assert config.database == Path("/srv/mycodo/mycodo.db")
    # The same file, named by the environment
    monkeypatch.setenv("MYCODO_CONFIG", str(file))
    assert load() == config


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[paths\n", "can't be read"),
        ('[path]\ndata = "/srv"\n', "unknown section [path]"),
        ('[paths]\ndatabase = "/srv"\n', "unknown setting database in [paths]"),
        ("[influxdb]\ntoken = 5\n", "token in [influxdb] is text"),
        ('[influxdb]\nurl = ""\n', "url in [influxdb] is text"),
        ('paths = "/srv"\n', "paths is a section: write [paths] on a line"),
    ],
)
def test_a_file_that_cant_be_used_says_what_to_change(tmp_path, text, message):
    file = tmp_path / "mycodo.toml"
    file.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        load(file)
    assert message in str(error.value) and str(file) in str(error.value)


def test_a_file_that_was_asked_for_has_to_exist(tmp_path, monkeypatch):
    with pytest.raises(ConfigError, match="doesn't exist"):
        load(tmp_path / "missing.toml")
    monkeypatch.setenv("MYCODO_CONFIG", str(tmp_path / "missing.toml"))
    with pytest.raises(ConfigError, match="doesn't exist"):
        load()


def test_the_web_interfaces_ports_and_socket(tmp_path):
    from pathlib import Path

    from mycodo.config import Config, ConfigError, load

    default = Config()
    assert (default.web_http_port, default.web_https_port) == (80, 443)
    # In a folder of its own, beside the daemon's: nginx reaches this one and not the daemon's
    assert default.web_socket == Path("/run/mycodo-web/web.sock")
    file = tmp_path / "mycodo.toml"
    file.write_text("[web]\nhttp_port = 8080\nhttps_port = 8443\n", encoding="utf-8")
    config = load(file)
    assert (config.web_http_port, config.web_https_port) == (8080, 8443)
    for wrong in ('"8443"', "0", "70000", "true"):
        file.write_text(f"[web]\nhttps_port = {wrong}\n", encoding="utf-8")
        with pytest.raises(ConfigError, match=r"https_port in \[web\] is a port number, such as https_port = 8443"):
            load(file)


def test_the_web_command_says_what_is_wrong_and_fails(tmp_path, caplog):
    from mycodo.web.cli import main

    assert main(["--config", str(tmp_path / "missing.toml")]) == 1
    assert "doesn't exist" in caplog.text


def test_whether_mycodo_puts_its_site_into_nginx(tmp_path):
    from mycodo.config import Config

    assert Config().web_nginx_site
    file = tmp_path / "mycodo.toml"
    file.write_text("[web]\nnginx_site = false\n", encoding="utf-8")
    assert not load(file).web_nginx_site
    file.write_text('[web]\nnginx_site = "no"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match=r"nginx_site in \[web\] is true or false, such as nginx_site = false"):
        load(file)


def test_the_web_command_takes_the_socket_systemd_made_for_it(monkeypatch):
    import os

    from mycodo.web import cli

    monkeypatch.delenv("LISTEN_PID", raising=False)
    monkeypatch.delenv("LISTEN_FDS", raising=False)
    assert cli._socket_from_systemd() is None
    monkeypatch.setenv("LISTEN_FDS", "1")
    # A socket that was meant for another process, which this one was started by
    monkeypatch.setenv("LISTEN_PID", str(os.getpid() + 1))
    assert cli._socket_from_systemd() is None
    monkeypatch.setenv("LISTEN_PID", str(os.getpid()))
    assert cli._socket_from_systemd() == 3


def test_a_default_site_of_nginx_that_the_user_keeps_is_remembered(tmp_path):
    from mycodo.config import Config

    assert not Config().web_keep_nginx_default
    file = tmp_path / "mycodo.toml"
    file.write_text("[web]\nkeep_nginx_default = true\n", encoding="utf-8")
    assert load(file).web_keep_nginx_default


def test_the_settings_can_name_the_board(tmp_path):
    from mycodo.config import Config

    assert Config().board is None
    file = tmp_path / "mycodo.toml"
    file.write_text('[hardware]\nboard = "raspberry_pi_4"\n', encoding="utf-8")
    assert load(file).board == "raspberry_pi_4"
    file.write_text("[hardware]\npins = 40\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown setting pins in \\[hardware\\]. Its settings: board"):
        load(file)
