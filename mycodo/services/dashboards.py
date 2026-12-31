"""Dashboards: the ones there are, in their order, and the widgets on each.

What a widget can be set to is declared in ``mycodo.widgets``. Its settings are checked as a device's are, and
what they use of a device is in the same index: so a device that's deleted says which dashboards show it, and
the widget says afterwards what it misses.
"""

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from mycodo.db import Dashboard, Database, Measurement, User, Widget
from mycodo.registry import InvalidOptions, Registry
from mycodo.registry import options as option_tools
from mycodo.services.devices import (
    NAME_MAX,
    UNSET,
    NotFound,
    ServiceError,
    _before,
    _put,
    _Unset,
    check_target,
    give_item_ids,
    index_uses,
)
from mycodo.widgets import COLUMNS, ROWS_MOST, WIDGETS, WidgetKind

DASHBOARDS_MOST, WIDGETS_MOST = 100, 200
# How high one row of the grid is, in pixels
ROW_HEIGHT, ROW_HEIGHTS = 28, (10, 100)
# How high a widget can be made on a phone, in pixels
PHONE_HEIGHTS = (50, 2000)


@dataclass(frozen=True, slots=True)
class WidgetInfo:
    id: str
    dashboard_id: str
    # Its kind: a key of mycodo.widgets.WIDGETS
    kind: str
    name: str
    # Its place and size on the grid
    x: int
    y: int
    width: int
    height: int
    options: dict[str, Any]
    # On a phone the widgets are one below the other. Its place among them (None: where the grid has it, after
    # those that have one), its height in pixels (None: as high as what's in it), and whether it's left out there.
    phone_position: int | None = None
    phone_height: int | None = None
    phone_hidden: bool = False


@dataclass(frozen=True, slots=True)
class DashboardInfo:
    id: str
    name: str
    # Pixels of one row of its grid
    row_height: int
    # From the top, and from left to right
    widgets: tuple[WidgetInfo, ...] = field(default=())

    @property
    def phone_order(self) -> list[str]:
        """The IDs of all widgets in the order a phone has them, also of those that are left out there."""
        found = sorted(self.widgets, key=lambda one: (one.phone_position is None, one.phone_position or 0))
        return [one.id for one in found]

    @property
    def phone_own(self) -> bool:
        """Whether anything was arranged for a phone. Otherwise all of it follows from the grid."""
        return any(
            one.phone_position is not None or one.phone_height is not None or one.phone_hidden for one in self.widgets
        )


@dataclass(frozen=True, slots=True)
class DashboardMoved:
    """A dashboard in its new place, and the one it came after before (None: it was the first)."""

    dashboard: DashboardInfo
    after: str | None


class DashboardService:
    def __init__(self, database: Database, registry: Registry) -> None:
        self._database = database
        self._registry = registry

    # The dashboards

    def all(self) -> list[DashboardInfo]:
        """The dashboards in their order, without their widgets."""
        with self._database.read() as session:
            return [_info(row, widgets=False) for row in self._rows(session)]

    def get(self, dashboard_id: str) -> DashboardInfo:
        with self._database.read() as session:
            return _info(self._row(session, dashboard_id))

    def add(self, name: str) -> DashboardInfo:
        with self._database.write() as session:
            rows = self._rows(session)
            _room(rows)
            made = Dashboard(name=_name(name), position=len(rows))
            session.add(made)
            session.flush()
            return _info(made)

    def update(
        self, dashboard_id: str, *, name: str | _Unset = UNSET, row_height: int | _Unset = UNSET
    ) -> DashboardInfo:
        """Change what's given and leave the rest."""
        with self._database.write() as session:
            row = self._row(session, dashboard_id)
            if not isinstance(name, _Unset):
                row.name = _name(name)
            if not isinstance(row_height, _Unset):
                least, most = ROW_HEIGHTS
                if isinstance(row_height, bool) or not isinstance(row_height, int) or not least <= row_height <= most:
                    raise ServiceError(f"A row of the grid is {least} to {most} pixels high")
                row.options = {**(row.options or {}), "row_height": row_height}
            session.flush()
            return _info(row)

    def copy(self, dashboard_id: str, name: str | None = None) -> DashboardInfo:
        """A copy with its widgets, right after it."""
        with self._database.write() as session:
            rows = self._rows(session)
            _room(rows)
            row = self._row(session, dashboard_id)
            made = Dashboard(name=_name(name or f"{row.name} (copy)"[:NAME_MAX]), options=copy.deepcopy(row.options))
            session.add(made)
            for widget in row.widgets:
                self._put_copy(made, widget, (widget.x, widget.y)).phone = copy.deepcopy(widget.phone)
            _arrange(_put(rows, made, row.id))
            session.flush()
            return _info(made)

    def move(self, dashboard_id: str, after: str | None | _Unset = UNSET) -> DashboardMoved:
        """Put a dashboard after another one. None: first. Not given, or one that isn't there any more: last."""
        with self._database.write() as session:
            row, rows = self._row(session, dashboard_id), self._rows(session)
            was = _before(rows, row)
            _arrange(_put(rows, row, after))
            session.flush()
            return DashboardMoved(_info(row), was)

    def delete(self, dashboard_id: str) -> None:
        """Delete a dashboard with its widgets. A login that opened it opens the first one from then on."""
        with self._database.write() as session:
            row = self._row(session, dashboard_id)
            for user in session.scalars(select(User).where(User.landing_page == row.id)):
                user.landing_page = None
            session.delete(row)
            session.flush()
            _arrange(self._rows(session))

    # The widgets

    def widget(self, widget_id: str) -> WidgetInfo:
        with self._database.read() as session:
            return _widget_info(self._widget(session, widget_id))

    def add_widget(
        self,
        dashboard_id: str,
        kind: str,
        name: str = "",
        options: Mapping[str, Any] | None = None,
        place: Sequence[int] | None = None,
        phone: Mapping[str, Any] | None = None,
    ) -> WidgetInfo:
        """Add a widget. Raises InvalidOptions.

        :param place: x, y, width and height on the grid. Not given: below the others, as large as its kind is
        :param phone: its position, height and hidden on a phone. Not given: below the others there too
        """
        declared = _declared(kind)
        with self._database.write() as session:
            row = self._row(session, dashboard_id)
            _room_for_a_widget(row)
            below = _below(row)
            x, y, width, height = _placed(place if place is not None else (0, below, declared.width, declared.height))
            made = Widget(module=kind, name=_widget_name(name), x=x, y=y, width=width, height=height, options={})
            wanted = dict(phone or {})
            if not any(_widget_info(one).phone_position is not None for one in row.widgets):
                # The order there follows the grid, and one widget with a place of its own would make it another
                wanted.pop("position", None)
            _set_phone(made, **wanted | {"height": _phone_height(wanted.get("height"))})
            row.widgets.append(made)
            session.flush()
            self._set_options(session, made, declared, options or {})
            session.flush()
            return _widget_info(made)

    def update_widget(
        self,
        widget_id: str,
        *,
        name: str | _Unset = UNSET,
        options: Mapping[str, Any] | _Unset = UNSET,
        place: Sequence[int] | _Unset = UNSET,
        phone_height: int | None | _Unset = UNSET,
        phone_hidden: bool | _Unset = UNSET,
        may_lack: bool = False,
    ) -> WidgetInfo:
        """Change its name, its options (all of them: one that isn't given has its default), its place and size, or
        its height on a phone and whether it's left out there. Either all that's given is changed or nothing.
        Raises InvalidOptions.

        :param may_lack: what's needed and has nothing chosen, since that was deleted, is no error
        """
        with self._database.write() as session:
            row = self._widget(session, widget_id)
            if not isinstance(name, _Unset):
                row.name = _widget_name(name)
            if not isinstance(options, _Unset):
                self._set_options(session, row, _declared(row.module), options, may_lack)
            if not isinstance(place, _Unset):
                row.x, row.y, row.width, row.height = _placed(place)
            if not isinstance(phone_height, _Unset):
                _set_phone(row, height=_phone_height(phone_height))
            if not isinstance(phone_hidden, _Unset):
                _set_phone(row, hidden=phone_hidden)
            session.flush()
            return _widget_info(row)

    def copy_widget(self, widget_id: str) -> WidgetInfo:
        """A copy of it, below everything on its dashboard, also on a phone."""
        with self._database.write() as session:
            row = self._widget(session, widget_id)
            _room_for_a_widget(row.dashboard)
            made = self._put_copy(row.dashboard, row, (row.x, _below(row.dashboard)))
            _set_phone(made, height=_widget_info(row).phone_height)
            session.flush()
            return _widget_info(made)

    def delete_widget(self, widget_id: str) -> WidgetInfo:
        """Delete it. Gives it as it was, with which it can be added again."""
        with self._database.write() as session:
            row = self._widget(session, widget_id)
            was = _widget_info(row)
            session.delete(row)
            return was

    def put_back(self, was: WidgetInfo) -> WidgetInfo:
        """Add a deleted widget again, as ``delete_widget`` gave it. A measurement that was deleted since is empty in
        it, as it would be had the widget been there. Raises InvalidOptions."""
        place = (was.x, was.y, was.width, was.height)
        phone = {"position": was.phone_position, "height": was.phone_height, "hidden": was.phone_hidden}
        try:
            return self.add_widget(was.dashboard_id, was.kind, was.name, was.options, place, phone)
        except InvalidOptions as error:
            declared, options = _declared(was.kind).options, copy.deepcopy(was.options)
            for path in error.errors:
                option = option_tools.option_at(declared, path)
                if option is not None and option["type"] == "measurement":
                    option_tools.set_path(options, path, None)
            return self.add_widget(was.dashboard_id, was.kind, was.name, options, place, phone)

    def arrange(self, dashboard_id: str, places: Mapping[str, Sequence[int]]) -> DashboardInfo:
        """Give widgets their places and sizes: x, y, width and height, by the widget's ID. One that isn't on the
        dashboard any more is passed over: someone else took it off meanwhile."""
        checked = {widget_id: _placed(place) for widget_id, place in places.items()}
        with self._database.write() as session:
            row = self._row(session, dashboard_id)
            for widget in row.widgets:
                if widget.id in checked:
                    widget.x, widget.y, widget.width, widget.height = checked[widget.id]
            session.flush()
            return _info(row)

    def arrange_phone(
        self,
        dashboard_id: str,
        *,
        order: Sequence[str] | _Unset = UNSET,
        hidden: Mapping[str, bool] | _Unset = UNSET,
        heights: Mapping[str, int | None] | _Unset = UNSET,
    ) -> DashboardInfo:
        """Change what a phone shows of a dashboard, and leave what isn't given.

        :param order: IDs of widgets, from the top. Those that aren't named come after them, as the grid has them
        :param hidden: which are left out, by the widget's ID
        :param heights: their heights in pixels, by the widget's ID. None: as high as what's in it
        """
        checked = {} if isinstance(heights, _Unset) else {key: _phone_height(one) for key, one in heights.items()}
        with self._database.write() as session:
            row = self._row(session, dashboard_id)
            for widget in row.widgets:
                if not isinstance(order, _Unset):
                    _set_phone(widget, position=order.index(widget.id) if widget.id in order else None)
                if not isinstance(hidden, _Unset) and widget.id in hidden:
                    _set_phone(widget, hidden=hidden[widget.id])
                if widget.id in checked:
                    _set_phone(widget, height=checked[widget.id])
            session.flush()
            return _info(row)

    def phone_automatic(self, dashboard_id: str) -> DashboardInfo:
        """All of a phone's order follows from the grid again. Gives the dashboard as it was before."""
        with self._database.write() as session:
            row = self._row(session, dashboard_id)
            was = _info(row)
            for widget in row.widgets:
                widget.phone = None
            return was

    def put_back_phone(self, was: DashboardInfo) -> DashboardInfo:
        """What a phone showed of a dashboard, as ``phone_automatic`` gave it. A widget that's new since is last."""
        before = {one.id: one for one in was.widgets}
        with self._database.write() as session:
            row = self._row(session, was.id)
            for widget in row.widgets:
                if (one := before.get(widget.id)) is not None:
                    _set_phone(widget, position=one.phone_position, height=one.phone_height, hidden=one.phone_hidden)
            session.flush()
            return _info(row)

    # What the methods above are made of

    @staticmethod
    def _rows(session: Session) -> list[Dashboard]:
        return list(session.scalars(select(Dashboard).order_by(Dashboard.position, Dashboard.name)))

    @staticmethod
    def _row(session: Session, dashboard_id: str) -> Dashboard:
        row = session.scalar(
            select(Dashboard).where(Dashboard.id == dashboard_id).options(selectinload(Dashboard.widgets))
        )
        if row is None:
            raise NotFound("There's no such dashboard")
        return row

    @staticmethod
    def _widget(session: Session, widget_id: str) -> Widget:
        row = session.get(Widget, widget_id)
        if row is None:
            raise NotFound("There's no such widget")
        return row

    @staticmethod
    def _put_copy(dashboard: Dashboard, widget: Widget, at: tuple[int, int]) -> Widget:
        made = Widget(
            module=widget.module,
            module_options_version=widget.module_options_version,
            name=widget.name,
            x=at[0],
            y=at[1],
            width=widget.width,
            height=widget.height,
            options=copy.deepcopy(widget.options),
        )
        dashboard.widgets.append(made)
        declared = WIDGETS.get(widget.module)
        if declared is not None:
            index_uses(made, option_tools.references(declared.options, made.options))
        return made

    def _set_options(
        self, session: Session, row: Widget, kind: WidgetKind, given: Mapping[str, Any], may_lack: bool = False
    ) -> None:
        if not isinstance(given, Mapping):
            raise InvalidOptions({"options": "The options are given by name"})
        stored = option_tools.to_stored(option_tools.validate(kind.model, copy.deepcopy(dict(given))))
        give_item_ids(kind.options, row.options or {}, stored)
        found = option_tools.references(kind.options, stored)
        errors = {}
        for path in [] if may_lack else option_tools.missing_required(kind.options, stored):
            errors[path] = "A value is needed"
        for reference in found:
            declared = option_tools.option_at(kind.options, reference.option) or {}
            if problem := check_target(session, self._registry, reference.target, reference.id, declared):
                errors[reference.option] = problem
        if not errors and not may_lack and "maximum_of" in stored:
            errors |= self._same_kind(session, stored, "measurement", "maximum_of")
        if errors:
            raise InvalidOptions(errors)
        row.options, row.module_options_version = stored, kind.options_version
        index_uses(row, found)

    def _same_kind(self, session: Session, stored: Mapping[str, Any], *names: str) -> dict[str, str]:
        """What's wrong with a gauge whose maximum measures something else than it shows, such as liters and percent."""
        ids = [(stored.get(name) or {}).get("measurement") for name in names]
        both = [session.get(Measurement, id) if id else None for id in ids]
        if None in both:
            return {}
        units = self._registry.units
        shown, most = (units.storage_unit(one.kind, one.source_unit) for one in both if one is not None)
        if units.convertible(most, shown):
            return {}
        return {names[1]: f"This is measured in {most}, and the gauge shows {shown}: they can't be compared"}


def _arrange(rows: Sequence[Dashboard]) -> None:
    for position, row in enumerate(rows):
        row.position = position


def _room(rows: Sequence[Dashboard]) -> None:
    if len(rows) >= DASHBOARDS_MOST:
        raise ServiceError(f"There can be {DASHBOARDS_MOST} dashboards at most")


def _room_for_a_widget(row: Dashboard) -> None:
    if len(row.widgets) >= WIDGETS_MOST:
        raise ServiceError(f"A dashboard can have {WIDGETS_MOST} widgets at most")


def _below(row: Dashboard) -> int:
    """The first row under all widgets of a dashboard. A page moves those apart that are in one place."""
    return min(ROWS_MOST, max((one.y + one.height for one in row.widgets), default=0))


def _declared(kind: str) -> WidgetKind:
    found = WIDGETS.get(kind)
    if found is None:
        raise NotFound(f"There's no widget of the kind {kind}")
    return found


def _placed(place: Sequence[int]) -> tuple[int, int, int, int]:
    """A place and a size that fit the grid."""
    if len(place) != 4 or any(isinstance(one, bool) or not isinstance(one, int) for one in place):
        raise ServiceError("A widget's place is four whole numbers: x, y, width and height")
    x, y, width, height = place
    if width < 1 or height < 1 or x < 0 or y < 0 or y > ROWS_MOST or height > ROWS_MOST or x + width > COLUMNS:
        raise ServiceError(f"A widget is at least 1 wide and high, and stays within the {COLUMNS} columns of the grid")
    return x, y, width, height


def _phone_height(height: int | None) -> int | None:
    least, most = PHONE_HEIGHTS
    if height is not None and (isinstance(height, bool) or not isinstance(height, int) or not least <= height <= most):
        raise ServiceError(f"On a phone a widget is {least} to {most} pixels high")
    return height


def _set_phone(row: Widget, **changes: Any) -> None:
    """Change what a widget has of its own on a phone: its position, height and hidden. Nothing is kept of what's
    automatic."""
    phone = (row.phone or {}) | changes
    row.phone = {key: one for key, one in phone.items() if one is not None and one is not False} or None


def _name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ServiceError("A dashboard needs a name")
    if len(name) > NAME_MAX:
        raise ServiceError(f"A dashboard's name has at most {NAME_MAX} characters")
    return name


def _widget_name(name: str) -> str:
    name = name.strip()
    if len(name) > NAME_MAX:
        raise ServiceError(f"A widget's name has at most {NAME_MAX} characters")
    return name


def _info(row: Dashboard, widgets: bool = True) -> DashboardInfo:
    height = (row.options or {}).get("row_height")
    found = sorted(row.widgets, key=lambda one: (one.y, one.x, one.id)) if widgets else ()
    return DashboardInfo(
        row.id, row.name, height if isinstance(height, int) else ROW_HEIGHT, tuple(_widget_info(one) for one in found)
    )


def _widget_info(row: Widget) -> WidgetInfo:
    phone = row.phone or {}
    return WidgetInfo(
        id=row.id,
        dashboard_id=row.dashboard_id,
        kind=row.module,
        name=row.name,
        x=row.x,
        y=row.y,
        width=row.width,
        height=row.height,
        options=copy.deepcopy(row.options),
        phone_position=phone.get("position"),
        phone_height=phone.get("height"),
        phone_hidden=bool(phone.get("hidden")),
    )
