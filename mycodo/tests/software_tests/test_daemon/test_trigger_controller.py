# coding=utf-8
"""
Tests for the Trigger controller's timer Triggers.

A timer Trigger has no measurement, so its Actions must run without any
Input, Function, Output or PID in the database.
"""
import threading

import pytest
from mock import MagicMock, patch
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import mycodo.databases.models  # noqa: F401 (registers the models)
from mycodo.controllers import controller_trigger
from mycodo.databases.models import Trigger
from mycodo.mycodo_flask.extensions import db

TRIGGER_ID = "5e6f7a8b-0000-0000-0000-000000000000"


@pytest.fixture()
def database(tmp_path, monkeypatch):
    """A database with every table, holding nothing but what the test adds."""
    uri = f"sqlite:///{tmp_path / 'mycodo.db'}"
    engine = create_engine(uri)
    db.metadata.create_all(engine)
    monkeypatch.setattr('mycodo.utils.database.MYCODO_DB_PATH', uri)
    yield engine
    engine.dispose()


@pytest.mark.parametrize('trigger_type', [
    'trigger_timer_daily_time_point',
    'trigger_timer_daily_time_span',
    'trigger_timer_duration',
    'trigger_sunrise_sunset',
])
def test_timer_trigger_runs_its_actions(database, trigger_type, caplog):
    with Session(database) as session:
        session.add(Trigger(unique_id=TRIGGER_ID, trigger_type=trigger_type, name='Timer'))
        session.commit()

    actions = {'actions': 'parsed'}
    run_actions = MagicMock()
    with patch.object(controller_trigger, 'DaemonControl'), \
            patch.object(controller_trigger, 'parse_action_information', return_value=actions), \
            patch.object(controller_trigger, 'trigger_controller_actions', run_actions), \
            patch.object(controller_trigger, 'suntime_calculate_next_sunrise_sunset_epoch', return_value=0):
        controller = controller_trigger.TriggerController(threading.Event(), TRIGGER_ID)
        controller.trigger_name = 'Timer'
        controller.check_triggers()

    run_actions.assert_called_once()
    assert run_actions.call_args.args[:2] == (actions, TRIGGER_ID)
    assert not [record for record in caplog.records if record.levelname == 'ERROR']
