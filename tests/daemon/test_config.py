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
