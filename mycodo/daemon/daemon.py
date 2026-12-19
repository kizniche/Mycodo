"""The daemon: runs the devices that are active and stores what they measure.

It starts each active Input, restarts one when its settings change (the web server says so
through the control API), and tells whoever listens what's happening: new values, and devices
starting, failing and stopping.
"""

import asyncio
import contextlib
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mycodo import __version__
from mycodo.config import Config
from mycodo.daemon.context import DeviceContext
from mycodo.daemon.runner import ERROR, STOPPED, InputRunner, Status
from mycodo.db import Database, DeviceKind, current_revision, head_revision, upgrade
from mycodo.measurements import InfluxDBStore, MeasurementStore, MeasurementWriter, Point
from mycodo.registry import Registry
from mycodo.services import DeviceInfo, DeviceService, NotFound
from mycodo.units import load_units

logger = logging.getLogger(__name__)

# Events a listener that doesn't keep up can fall behind before the oldest are dropped
EVENT_BACKLOG = 1000
# Module methods that are plain functions run in these threads
THREADS = 32
_LAG_INTERVAL = 1.0


class DaemonError(Exception):
    """The daemon can't start, with the reason."""


class Daemon:
    def __init__(
        self,
        database: Database,
        registry: Registry,
        store: MeasurementStore,
        pending_file: Path | None = None,
        write_interval: float = 5.0,
    ) -> None:
        self.database = database
        self.registry = registry
        self.store = store
        self.devices = DeviceService(database, registry)
        self.writer = MeasurementWriter(store, pending_file, interval=write_interval)
        self.started_at: datetime | None = None
        # How late the loop last ran a timer, in seconds: near zero when the daemon keeps up
        self.loop_delay = 0.0
        self._runners: dict[str, InputRunner] = {}
        # Devices that are active but couldn't be started, with the reason
        self._not_running: dict[str, Status] = {}
        self._measurements: dict[str, tuple[str, ...]] = {}
        self._listeners: set[asyncio.Queue[dict[str, Any]]] = set()
        self._executor = ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="module")
        self._lag_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    @classmethod
    def from_config(cls, config: Config) -> "Daemon":
        """The daemon of an installation: its database, its modules and its InfluxDB."""
        database = Database(config.database)
        if current_revision(database) is None:
            upgrade(database)
        with database.read() as session:
            units = load_units(session)
        registry = Registry.with_builtin(units, custom=config.custom_modules)
        for where, problems in registry.problems.items():
            logger.warning("A module can't be used: %s: %s", where, "; ".join(str(problem) for problem in problems))
        store = InfluxDBStore(config.influxdb_url, config.influxdb_token, config.influxdb_org, config.influxdb_bucket)
        return cls(database, registry, store, pending_file=config.pending_measurements)

    async def start(self) -> None:
        """Start every active device. Raises DaemonError when the database isn't this version's."""
        current, needed = current_revision(self.database), head_revision()
        if current != needed:
            raise DaemonError(
                f"The settings database is at revision {current} and this version of Mycodo needs {needed}. "
                "Bring it up to date first (mycodo-admin upgrade)"
            )
        for device_id, problem in self.devices.upgrade_options().items():
            if problem is not None:
                logger.warning("The options of device %s couldn't be converted: %s", device_id, problem)
        self.started_at = datetime.now(UTC)
        self.writer.start()
        self._lag_task = asyncio.create_task(self._watch_the_loop(), name="loop-delay")
        for device in self.devices.all(secrets=True):
            # An Action is run by its Function or Input, not on its own
            if device.enabled and device.kind != DeviceKind.ACTION:
                self._start(device)
        logger.info("Mycodo %s is running %s devices", __version__, len(self._runners))

    async def stop(self) -> None:
        """Stop every device, write what's waiting, and close the store."""
        if self._lag_task is not None:
            self._lag_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._lag_task
        await asyncio.gather(*(runner.stop() for runner in self._runners.values()))
        self._runners.clear()
        await self.writer.stop()
        await self.store.close()
        self._executor.shutdown(wait=False, cancel_futures=True)
        self.database.close()

    async def reload(self, device_id: str) -> Status | None:
        """Take up a device's settings as they are now: called after it's added, changed or deleted.

        Stops it if it's running and starts it again if it's active. Returns its status, or None
        when it isn't active or doesn't exist any more.
        """
        async with self._lock:
            runner = self._runners.pop(device_id, None)
            if runner is not None:
                await runner.stop()
                self._publish_status(device_id, runner.status)
            self._not_running.pop(device_id, None)
            try:
                device = self.devices.get(device_id, secrets=True)
            except NotFound:
                for measurement_id in self._measurements.pop(device_id, ()):
                    self.writer.forget(measurement_id)
                return None
            if not device.enabled or device.kind == DeviceKind.ACTION:
                return None
            self._start(device)
            return self.status_of(device_id)

    async def measure(self, device_id: str) -> dict[int, float]:
        """Have a running Input measure now. Raises LookupError when it isn't running."""
        runner = self._runners.get(device_id)
        if runner is None:
            raise LookupError("The device isn't running")
        return await runner.measure_now()

    def status_of(self, device_id: str) -> Status | None:
        """How an active device is doing, or None for one that isn't active."""
        runner = self._runners.get(device_id)
        return runner.status if runner is not None else self._not_running.get(device_id)

    def statuses(self) -> dict[str, Status]:
        return {device_id: runner.status for device_id, runner in self._runners.items()} | self._not_running

    def status(self) -> dict[str, Any]:
        """How the daemon is doing, for the System page."""
        states = [status.state for status in self.statuses().values()]
        return {
            "version": __version__,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "devices": {state: states.count(state) for state in sorted(set(states))},
            "loop_delay": round(self.loop_delay, 4),
            "measurements": {
                "waiting": self.writer.pending,
                "store_reachable": self.writer.store_reachable,
                "dropped": self.writer.dropped,
                "refused": self.writer.refused,
            },
        }

    def latest(self, measurement_ids: list[str]) -> dict[str, Point]:
        """The newest value of each measurement that has reported since the daemon started."""
        found = {measurement_id: self.writer.latest(measurement_id) for measurement_id in measurement_ids}
        return {measurement_id: point for measurement_id, point in found.items() if point is not None}

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        """A queue that gets every event from now on. Give it back to unsubscribe()."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=EVENT_BACKLOG)
        self._listeners.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._listeners.discard(queue)

    def _start(self, device: DeviceInfo) -> None:
        self._measurements[device.id] = tuple(measurement.id for measurement in device.measurements)
        module = self.registry.find(device.kind, device.module)
        problem = None
        if module is None:
            problem = f"The module {device.module} isn't installed"
        elif not device.options_valid:
            problem = "Its saved options don't fit the module any more: save the device's options again"
        elif device.kind != DeviceKind.INPUT:
            problem = f"Devices of kind {device.kind} aren't run by this version of Mycodo yet"
        if problem is not None or module is None:
            self._not_running[device.id] = Status(state=ERROR, message=problem or "", errors=1)
            logger.warning("%s isn't running: %s", device.name, problem)
            self._publish_status(device.id, self._not_running[device.id])
            return
        try:
            context = DeviceContext(
                device,
                module,
                self.database,
                self.writer,
                self.store,
                self.registry.units,
                asyncio.get_running_loop(),
                on_stored=lambda points, device_id=device.id: self._publish_points(device_id, points),  # type: ignore[misc]
            )
        except Exception as error:
            self._not_running[device.id] = Status(state=ERROR, message=f"{type(error).__name__}: {error}", errors=1)
            logger.warning("%s isn't running: %s", device.name, error)
            self._publish_status(device.id, self._not_running[device.id])
            return
        runner = InputRunner(module, context, self._executor, on_change=self._publish_status)
        self._runners[device.id] = runner
        runner.start()
        self._publish_status(device.id, runner.status)

    def _publish_status(self, device_id: str, status: Status) -> None:
        if status.state == STOPPED and device_id in self._runners:
            return
        self._publish({"type": "status", "device": device_id} | status.as_dict())

    def _publish_points(self, device_id: str, points: list[Point]) -> None:
        self._publish(
            {
                "type": "measurements",
                "device": device_id,
                "points": [
                    {"measurement": point.measurement_id, "time": point.time.isoformat(), "value": point.value}
                    for point in points
                ],
            }
        )

    def _publish(self, event: dict[str, Any]) -> None:
        for queue in self._listeners:
            if queue.full():
                # A listener that fell behind loses the oldest, and the daemon doesn't wait for it
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(event)

    async def _watch_the_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            due = loop.time() + _LAG_INTERVAL
            await asyncio.sleep(_LAG_INTERVAL)
            self.loop_delay = max(0.0, loop.time() - due)
