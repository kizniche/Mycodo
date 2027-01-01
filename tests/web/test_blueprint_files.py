"""The pages for the files of Blueprints, and changing the hardware of what was set up with one."""

import html
import re

from mycodo.db import Permission
from mycodo.registry.blueprints import FILE_MOST, Blueprints, read

from ..services.test_changing import CLIMATE, measured, switched
from ..services.test_devices import TELL
from .test_blueprints import HTMX, begin, client, daemon, send  # noqa: F401
from .test_devices import as_role, custom_role, log_in

MINE = {
    "id": "mine",
    "name": "Mine <b>",
    "version": "1.0",
    "description": "For the tests.",
    "add": [{"as": "air", "input": "test_sensor", "name": "Air", "options": {"city": "Ghent"}},
            {"as": "gone", "input": "not_there", "name": "Something else"}],
}  # fmt: skip


def file_of(**changes):
    return f"BLUEPRINT = {MINE | changes!r}\n"


def with_own(client, tmp_path):  # noqa: F811
    """The Blueprints' own folder: the client's have none."""
    found = client.blueprints
    found._own = tmp_path / "blueprints"
    return found


def text(response):
    return html.unescape(response.text)


def upload(client, content, name="mine.py", **form):  # noqa: F811
    files = {"file": (name, content, "text/x-python")}
    return client.post("/blueprints/import", data={"csrf": client.csrf} | form, files=files)


def test_importing_a_file_looking_at_it_and_taking_it_along(client, tmp_path):  # noqa: F811
    with_own(client, tmp_path)
    assert 'enctype="multipart/form-data"' in client.get("/blueprints/import").text
    saved = upload(client, file_of().encode())
    assert (saved.status_code, saved.headers["location"]) == (303, "/blueprints/files/mine?saved=1")
    page = client.get(saved.headers["location"])
    assert "Mine &lt;b&gt;" in page.text and "It's saved." in text(page)
    assert "It uses modules that aren't installed: not_there" in text(page)
    assert "Edit the file" in page.text and "Delete…" in page.text
    assert "Mine &lt;b&gt;" in client.get("/blueprints").text
    kept = client.get("/blueprints/files/mine/download")
    assert kept.text == file_of() and kept.headers["content-disposition"] == 'attachment; filename="mine.py"'
    assert kept.headers["content-type"].startswith("text/x-python")
    # It's one like any other
    assert send(client, "/blueprints/mine/begin").status_code == 303


def test_pasting_one_that_is_there_already(client, tmp_path):  # noqa: F811
    blueprints = with_own(client, tmp_path)
    assert send(client, "/blueprints/import", text=file_of()).status_code == 303
    again = send(client, "/blueprints/import", text=file_of(version="2.0").replace("\n", "\r\n"))
    assert again.status_code == 409 and "You have a Blueprint with this id already" in text(again)
    # What was typed is still there
    assert "'version': '2.0'" in text(again) and blueprints.find("mine").version == "1.0"
    done = send(client, "/blueprints/import", text=file_of(version="2.0").replace("\n", "\r\n"), replace="1")
    assert done.status_code == 303 and blueprints.find("mine").version == "2.0"
    assert (tmp_path / "blueprints" / "mine.py").read_bytes() == file_of(version="2.0").encode()


def test_a_file_that_isnt_one(client, tmp_path):  # noqa: F811
    blueprints = with_own(client, tmp_path)
    for content, said in (
        (b"", "Choose a file, or paste its text"),
        (b"\xff\xfe\x00", "isn't text"),
        (b"import os\nBLUEPRINT = {}", "It isn't saved"),
        (file_of(add=[{"as": "x", "input": "a", "name": 3}]).encode(), "It isn't saved"),
        (file_of(id="system_measurements").encode(), "comes with Mycodo"),
        (b"#" * (FILE_MOST + 10), "It isn't saved"),
    ):
        refused = upload(client, content)
        assert refused.status_code == 400 and said in text(refused), said
    assert [one.id for one in blueprints.all()] == [
        "all_grain_brewing",
        "brewing",
        "keep_temperature",
        "system_measurements",
    ]
    assert not (tmp_path / "blueprints").exists()


def test_changing_and_deleting_one(client, tmp_path):  # noqa: F811
    blueprints = with_own(client, tmp_path)
    send(client, "/blueprints/import", text=file_of())
    page = client.get("/blueprints/files/mine/edit")
    assert "BLUEPRINT = " in page.text
    wrong = send(client, "/blueprints/files/mine/edit", text="BLUEPRINT = {")
    assert wrong.status_code == 400 and "BLUEPRINT = {" in wrong.text and blueprints.find("mine") is not None
    assert send(client, "/blueprints/files/mine/edit", text=file_of(name="Other")).status_code == 303
    assert blueprints.find("mine").name == "Other"
    # Another id makes another one
    other = send(client, "/blueprints/files/mine/edit", text=file_of(id="other"))
    assert other.headers["location"] == "/blueprints/files/other?saved=1&beside=mine"
    assert blueprints.find("mine") is not None
    said = text(client.get(other.headers["location"]))
    assert "saved as a Blueprint of its own" in said and "Other is still there" in said
    asked = client.get("/blueprints/files/mine/delete")
    assert "Delete Other?" in text(asked)
    assert send(client, "/blueprints/files/mine/delete").status_code == 303
    assert blueprints.find("mine") is None and client.get("/blueprints/files/mine").status_code == 404
    for there in ("edit", "delete"):
        assert client.get(f"/blueprints/files/system_measurements/{there}").status_code == 400
        assert send(client, f"/blueprints/files/system_measurements/{there}", text=file_of()).status_code == 400


def test_who_may_do_what_with_files(client, database, tmp_path):  # noqa: F811
    with_own(client, tmp_path)
    send(client, "/blueprints/import", text=file_of())
    custom_role(client, database, "Reader", Permission.VIEW_SETTINGS)
    page = client.get("/blueprints/files/mine")
    assert page.status_code == 200 and "Edit the file" not in page.text and "Set up</button>" not in page.text
    assert client.get("/blueprints/files/mine/download").status_code == 200
    for address in ("/blueprints/import", "/blueprints/make", "/blueprints/files/mine/edit"):
        assert client.get(address).status_code == 403 and send(client, address, text=file_of()).status_code == 403
    assert send(client, "/blueprints/files/mine/delete").status_code == 403
    as_role(client, "kiosk")
    assert client.get("/blueprints/files/mine").status_code == 403
    assert client.get("/blueprints/files/mine/download").status_code == 403


def tent(client):  # noqa: F811
    group = client.devices.add_group("Tent")
    probe = client.devices.add("input", "test_sensor", name="Probe", options={"city": "Lier"}, group_id=group.id)
    control = client.devices.add(
        "function", "test_regulator", name="Keeper", options={"measurement": measured(probe, 0)}, group_id=group.id
    )
    other = client.devices.add("input", "test_sensor", name="Elsewhere", options={"city": "Lier"})
    board = client.boards.add("Tent view")
    client.boards.add_widget(board.id, "gauge", "Warm", {"measurement": measured(probe, 0)}, (0, 0, 24, 6))
    client.boards.add("Another view")
    return group, probe, control, other, board


def test_saving_a_group_as_a_blueprint(client, tmp_path):  # noqa: F811
    blueprints = with_own(client, tmp_path)
    group, probe, control, other, board = tent(client)
    assert f"/blueprints/make?group={group.id}" in client.get("/devices?arrange=1").text
    page = client.get(f"/blueprints/make?group={group.id}")
    ticked = set(re.findall(r'value="([^"]+)" checked', page.text))
    # The group's devices, and the dashboard that shows them
    assert ticked == {probe.id, control.id, board.id} and 'name="name" value="Tent"' in page.text
    form = {"name": "Tent", "description": "Keeps it warm.", "device": [probe.id, control.id], "dashboard": [board.id]}
    made = send(client, "/blueprints/make", **form | {f"how-{probe.id}": "ask"})
    assert made.status_code == 200 and "Before you give it to others" in made.text
    content = html.unescape(re.search(r'<textarea name="text"[^>]*>(.*?)</textarea>', made.text, re.DOTALL)[1])
    assert [one["type"] for one in read(content, "made").declaration["questions"]] == ["measurement"]
    # Nothing is saved until it's looked at
    assert blueprints.find("tent") is None
    assert send(client, "/blueprints/import", text=content).status_code == 303
    assert blueprints.find("tent").name == "Tent"
    same = send(client, "/blueprints/make", **form | {f"how-{probe.id}": "same"})
    assert "Which" not in same.text and "&#34;questions&#34;" not in same.text
    empty = send(client, "/blueprints/make", name="Tent", description="Keeps it warm.", **{f"how-{probe.id}": "same"})
    assert empty.status_code == 400 and "Choose what's to be in it" in text(empty) and "Keeps it warm." in empty.text


def test_another_channel_of_a_new_one_is_for_the_other_questions(client):  # noqa: F811
    at = begin(client, "keep_temperature")
    shown = {f"shown.{one}": "1" for one in ("probe", "direction", "heater", "cooler")}
    form = shown | {"option.probe": "", "option.direction": "both", "option.cooler": ""}
    page = send(client, f"{at}/questions/form", **form | {"option.heater": "new:test_relays:0"}).text
    heater, cooler = page.split('name="option.heater"')[1].split('name="option.cooler"')
    assert "with:heater:1" in cooler and "with:heater" not in heater


def climate(client):  # noqa: F811
    """What was set up with new devices, and its address."""
    client.blueprints._add(read(f"BLUEPRINT = {CLIMATE!r}", "climate.py"), "climate.py")
    at = begin(client, "climate")
    form = {"name": "Climate", "shown.warm": "1", "option.warm": "new:test_sensor:0", "shown.damp": "1",
            "option.damp": "", "shown.heater": "1", "option.heater": "new:test_relays:0"}  # fmt: skip
    again = send(client, f"{at}/questions/form", **form)
    # The sensor that was just chosen has the humidity too
    assert 'value="with:warm:1"' in again.text and "Of the new one for: Temperature" in again.text
    form |= {"option.damp": "with:warm:1", "shown.target": "1", "option.target": "23.5"}
    assert send(client, f"{at}/questions", **form).headers["location"] == f"{at}/review"
    options = {"shown.i2c": "1", "option.i2c.bus": "1", "option.i2c.address": "0x76"}
    options |= {"shown.city": "1", "option.city": "Lier"}
    assert send(client, f"{at}/devices/warm", name="Kettle", **options).status_code == 303
    assert send(client, f"{at}/add").headers["location"] == f"{at}?added=1"
    return at


def of(client, module):  # noqa: F811
    return next(one for one in client.devices.all() if one.module == module)


def test_the_value_of_a_question_is_in_the_unit_of_what_was_chosen(client):  # noqa: F811
    climate(client)
    # The sensor's values are stored in degrees Celsius, whatever it reports in
    assert of(client, "test_regulator").options["setpoint"] == 23.5


def test_a_value_keeps_its_default_while_the_rest_is_answered(client):  # noqa: F811
    """The form is drawn again after each choice, as a browser with a script has it."""
    at = begin(client, "keep_temperature")

    def fields(page):
        found = dict(re.findall(r'<input[^>]* name="([^"]+)" value="([^"]*)"', page.text))
        for name, listed in re.findall(r'<select name="([^"]+)".*?>(.*?)</select>', page.text, re.DOTALL):
            chosen = re.search(r'value="([^"]*)" selected', listed)
            found[name] = chosen[1] if chosen else ""
        return found

    form = fields(client.get(f"{at}/questions"))
    assert "shown.target" not in form
    for name, value in (("probe", "new:test_sensor:0"), ("direction", "both"), ("heater", "new:test_relays:0")):
        form = fields(send(client, f"{at}/questions/form", **form | {f"option.{name}": value}))
        assert (form["option.target"], form["option.apart"]) == ("21", "0.5"), name
    # Emptied, it stays empty
    form = fields(send(client, f"{at}/questions/form", **form | {"option.target": ""}))
    assert (form["option.target"], form["option.apart"]) == ("", "0.5")


def test_changing_the_sensor_on_its_page(client, daemon):  # noqa: F811
    at = climate(client)
    before, control = of(client, "test_sensor"), of(client, "test_regulator")
    other = client.devices.add("input", "test_sensor", name="Better one", options={"city": "Lier"})
    page = client.get(at)
    assert "Hardware" in page.text and 'name="question" value="warm"' in page.text
    assert send(client, f"{at}/swap", question="target").status_code == 400
    assert send(client, f"{at}/swap", question="warm").headers["location"] == f"{at}/questions"
    asked = client.get(f"{at}/questions")
    assert "Another one for: Temperature" in asked.text and "It's Kettle now." in text(asked)
    assert "option.damp" not in asked.text
    form = {"shown.warm": "1", "option.warm": measured(before, 0)["measurement"]}
    refused = send(client, f"{at}/questions", **form)
    assert refused.status_code == 400 and "This is the one it uses now" in refused.text
    form["option.warm"] = measured(other, 0)["measurement"]
    assert send(client, f"{at}/questions", **form).headers["location"] == f"{at}/review"
    review = client.get(f"{at}/review")
    assert re.search("Kettle.* is replaced by Better one", text(review)) and "Change it</button>" in review.text
    assert re.search(r"<li>Control <span class=\"muted\">\(Function\)", review.text)
    # The humidity still comes from the one before, so it stays
    assert "go on using Kettle, as they aren't part of this setup or use something else of it" in text(review)
    assert "nothing else uses it" not in review.text
    daemon.reloaded = []
    done = send(client, f"{at}/add")
    assert done.headers["location"] == f"{at}?changed=1"
    assert client.devices.get(control.id).options["measurement"] == measured(other, 0)
    assert "It's changed." in text(client.get(done.headers["location"]))


def test_changing_the_output_and_deleting_the_one_before(client):  # noqa: F811
    at = climate(client)
    before = client.devices.get(switched_by(client))
    plug = client.devices.add("output", "test_relays", name="Plug")
    send(client, f"{at}/swap", question="heater")
    form = {"shown.heater": "1", "option.heater": switched(plug)["channel"]}
    send(client, f"{at}/questions", **form)
    review = client.get(f"{at}/review")
    assert f"Delete {before.name}: nothing else uses it" in text(review)
    ticked = send(client, f"{at}/goes", HTMX, goes="1")
    assert re.search(r'name="goes" value="1" checked', ticked.text)
    assert send(client, f"{at}/add").status_code == 303
    assert before.id not in {one.id for one in client.devices.all()}
    assert switched_by(client) == plug.id


def test_what_the_page_of_a_change_says(client, write_module):  # noqa: F811
    at = climate(client)
    before = client.devices.get(switched_by(client))
    client.registry.add_file(write_module(TELL, "tell.py"), "builtin")
    client.devices.add("action", "tell", name="My own", parent_id=of(client, "test_sensor").id)
    plug, cooler = (client.devices.add("output", "test_relays", name=name) for name in ("Plug", "Cooler"))
    client.devices.update_channel(
        before.channels[0].id, settings={"interlocks": [{"channel": cooler.channels[0].id, "wait": 0}]}
    )
    send(client, f"{at}/swap", question="heater")
    send(client, f"{at}/questions", **{"shown.heater": "1", "option.heater": switched(plug)["channel"]})
    said = text(client.get(f"{at}/review"))
    assert "is never on together with these" in said and "Cooler" in said
    assert "nothing else uses it" not in said
    send(client, f"{at}/forget")
    new = client.devices.add("input", "test_sensor", name="New one", options={"city": "Lier"})
    send(client, f"{at}/swap", question="warm")
    send(client, f"{at}/questions", **{"shown.warm": "1", "option.warm": measured(new, 0)["measurement"]})
    said = text(client.get(f"{at}/review"))
    assert "has Actions of its own" in said and "My own" in said and "nothing else uses it" not in said
    send(client, f"{at}/forget")
    client.devices.delete(of(client, "test_sensor").id, clear_uses=True)
    send(client, f"{at}/swap", question="warm")
    send(client, f"{at}/questions", **{"shown.warm": "1", "option.warm": measured(new, 0)["measurement"]})
    said = text(client.get(f"{at}/review"))
    assert "Something may be missing in these" in said and "Gauge (dashboard Climate)" in said


def switched_by(client):  # noqa: F811
    """The output that the control switches, by its id."""
    channel = of(client, "test_regulator").options["raise_output"]["channel"]
    return client.devices.device_of_channel(channel).id


def test_giving_a_change_up(client):  # noqa: F811
    at = climate(client)
    send(client, f"{at}/swap", question="warm")
    assert "Another piece of hardware is being chosen for it." in client.get(at).text
    assert "A change of its hardware was begun" in client.get("/blueprints").text
    assert send(client, f"{at}/forget").headers["location"] == at
    assert "is being chosen" not in client.get(at).text
    log_in(client, "kyle", "correct horse")
    as_role(client, "monitor")
    assert "Change…" not in client.get(at).text and send(client, f"{at}/swap", question="warm").status_code == 403


def test_the_folder_of_ones_own_is_in_mycodos_data(tmp_path):
    assert Blueprints.with_builtin(tmp_path / "none").all() == Blueprints.with_builtin().all()
