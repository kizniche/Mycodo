# coding=utf-8
"""Tests for the built-in widgets' page code."""
import re

import pytest

from mycodo.utils.widgets import parse_widget_information

# Widgets whose buttons send commands when clicked
BUTTON_WIDGETS = ['widget_output', 'widget_output_pwm_slider', 'widget_pid',
                  'widget_controller_activate_deactivate']


@pytest.mark.parametrize('widget', BUTTON_WIDGETS)
def test_buttons_are_bound_once(widget):
    """
    #1486: the handlers bind only this widget's buttons, and remove an earlier
    binding of the same code first, so a custom widget made from a copy of
    this one doesn't make every click send its command twice.
    """
    information = parse_widget_information(exclude_custom=True)[widget]
    ready = information['widget_dashboard_js_ready']
    body = information['widget_dashboard_body']

    handlers = re.findall(r"\$\('\.([A-Za-z0-9_\-]+)'\)\.(\w+)\(", ready)
    assert handlers, "no click handlers found"
    for css_class, method in handlers:
        assert css_class.startswith(f'{widget}_'), f"{css_class}: binds a class other widgets may use"
        assert method == 'off', f"{css_class}: binds without removing an earlier binding (.{method})"
        assert re.search(rf'class="[^"]*\b{re.escape(css_class)}\b', body), f"{css_class}: no button has it"
    for each in re.findall(r"\.off\('click\.([\w]+)'\)\.on\('click\.([\w]+)'", ready):
        assert each == (widget, widget)


@pytest.mark.parametrize('widget', ['widget_gauge_angular', 'widget_gauge_solid'])
@pytest.mark.parametrize('device', ['input', 'function', 'pid'])
def test_gauge_series_name_and_unit(widget, device):
    """#1317: gauges name Function and PID measurements like Input measurements."""
    from types import SimpleNamespace

    from jinja2 import Environment

    code = parse_widget_information(exclude_custom=True)[widget]['widget_dashboard_js_ready_end']
    # The series name and unit templates, up to their closing quotes after the last endfor
    name_start = code.index("name: '", code.index("series: [{")) + len("name: '")
    name_template = code[name_start:code.index("-%})'", name_start) + len("-%})")]
    unit_start = code.index("valueSuffix: '", name_start) + len("valueSuffix: '")
    unit_template = code[unit_start:code.index("-%}'", unit_start) + len("-%}")]

    controller = SimpleNamespace(unique_id='device-1', name='Mix Tank')
    context = {
        'device_id': 'device-1', 'measurement_id': 'meas-1',
        'input': [controller] if device == 'input' else [],
        'function': [controller] if device == 'function' else [],
        'pid': [controller] if device == 'pid' else [],
        'device_measurements_dict': {'meas-1': SimpleNamespace(
            single_channel=False, channel=2, measurement='temperature', unit='C')},
        'dict_measurements': {'temperature': {'name': 'Temperature'}},
        'dict_units': {'C': {'unit': '°C'}},
    }
    environment = Environment(extensions=['jinja2.ext.do'])
    assert environment.from_string(name_template).render(**context) == 'Mix Tank (CH2, Temperature)'
    assert environment.from_string(unit_template).render(**context).strip() == '°C'
