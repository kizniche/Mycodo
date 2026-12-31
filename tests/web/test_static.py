"""The files the pages load: Mycodo's own, and the ones kept from other projects."""

import hashlib
import re
from pathlib import Path

from mycodo.web.files import OwnFiles
from tests.web.test_pages import client, daemon, set_up  # noqa: F401

TEMPLATES = Path(__file__).parents[2] / "mycodo/web/templates"
VENDOR = Path(__file__).parents[2] / "mycodo/web/static/vendor"


def test_files_from_other_projects_are_as_they_were_published():
    """Each one is listed with its version, where it's from and its hash, and hasn't been changed since."""
    listed = dict(
        re.findall(r"^\| `([^`]+)` \|.*\| `([0-9a-f]{64})` \|$", (VENDOR / "README.md").read_text("utf-8"), re.M)
    )
    files = sorted(file.name for file in VENDOR.iterdir() if file.name != "README.md")
    assert files == sorted(listed) and files
    for name, expected in listed.items():
        assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == expected, name


def test_a_file_that_changed_has_another_address_and_only_that_address_is_kept(client, tmp_path):  # noqa: F811
    """A browser that kept the last install's stylesheet doesn't show this one's pages with it."""
    set_up(client)
    page = client.get("/system").text
    addresses = re.findall(r'(?:href|src)="(/static/[^"]+)"', page)
    assert len(addresses) == 4 and all(re.search(r"\?v=[0-9a-f]{16}$", address) for address in addresses)
    for address in addresses:
        answer = client.get(address)
        assert answer.status_code == 200 and "immutable" in answer.headers["cache-control"]
        # Without the mark, or with another one, it's asked about every time
        name = address.split("?")[0]
        for other in (name, name + "?v=", name + "?v=9.0.0.dev0"):
            assert client.get(other).headers["cache-control"] == "no-cache"
    assert "immutable" not in client.get("/static/none.css?v=None").headers.get("cache-control", "")

    (tmp_path / "app.css").write_text("a { color: red }", encoding="utf-8")
    files = OwnFiles(tmp_path, "/static")
    first = files.address("app.css")
    assert files.address("app.css") == first
    (tmp_path / "app.css").write_text("a { color: green }", encoding="utf-8")
    assert files.address("app.css") != first


def test_buttons_that_do_the_same_have_the_same_colour():
    """Green adds, saves or activates, red deletes for good, and the rest are plain."""
    # What isn't named for what it does, and a group's deletion, which Undo takes back
    green = {"Log in", "Create the Admin", "Change password", "Make a key", "Make a copy", "Lay it over"}
    green |= {"Update…", "Update Mycodo", "Go back", "Change it", "Set that up, and save"}
    # And what only leads to the page that saves
    plain = {"Delete group", "Save as a Blueprint"}
    seen = 0
    for file in sorted(TEMPLATES.rglob("*.html")):
        text = file.read_text("utf-8")
        for button in re.findall(r'<button\b.*?</button>|<a class="button.*?</a>', text, re.S):
            if 'class="unseen"' in button:
                continue
            look = next((one for one in ("primary", "danger") if re.search(rf'class="[^"]*\b{one}\b', button)), "plain")
            # What it says is in double quotes, what only its title says in single ones
            for label in re.findall(r'_\("([^"]+)"', button):
                # Something that's to do is ticked off with a green one. After arranging, it only leads back
                if label in ("On", "Off") or (file.name, label) == ("to_do.html", "Done"):
                    continue
                wanted = "plain"
                if label in green or (label not in plain and label.split()[0] in ("Add", "Save", "Activate")):
                    wanted = "primary"
                elif label not in plain and label.startswith("Delete"):
                    wanted = "danger"
                assert look == wanted, f"{file.name}: {label}"
                seen += 1
    assert seen > 40
