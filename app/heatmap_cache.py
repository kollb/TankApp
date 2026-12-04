"""Persistent, stale-while-revalidate cache for the expensive heatmap read.

The lock is advisory and shared by all web/worker processes using this runtime
volume. Atomic replacement keeps the last good payload on failed refreshes.
"""

import datetime as dt
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from collections import OrderedDict
import errno

logger = logging.getLogger("tankapp.heatmap_cache")
TTL = 15 * 60
_MEMORY = OrderedDict()
_MEMORY_LOCK = threading.Lock()


def _lock_file(handle, *, blocking=False):
    """Lock one byte on Windows, flock on POSIX; closing releases either."""
    if os.name == "nt":
        import msvcrt

        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(
                handle.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1
            )
            return True
        except OSError as exc:
            if not blocking and exc.errno in (
                errno.EACCES,
                errno.EAGAIN,
                errno.EDEADLK,
            ):
                return False
            raise
    import fcntl

    try:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return True
    except BlockingIOError:
        return False


def _key(settings, args):
    try:
        stat = settings.polling.stat()
        polling = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        polling = None
    try:
        config_stat = settings.influx_env.stat()
        influx_config = (
            str(settings.influx_env),
            config_stat.st_mtime_ns,
            config_stat.st_size,
        )
    except (AttributeError, OSError):
        influx_config = None
    config = [
        args,
        polling,
        influx_config,
        settings.law_floor,
        settings.price_law_local,
    ]
    return hashlib.sha256(json.dumps(config, default=str).encode()).hexdigest()


def _read(path):
    try:
        stat = path.stat()
        signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        with _MEMORY_LOCK:
            entry = _MEMORY.get(path)
            if entry and entry[0] == signature:
                _MEMORY.move_to_end(path)
                return entry[1]
        data = json.loads(path.read_text(encoding="utf-8"))
        if (
            isinstance(data, dict)
            and isinstance(data.get("computed_epoch"), (int, float))
            and isinstance(data.get("payload"), dict)
            and isinstance(data["payload"].get("matrix"), list)
            and (
                data.get("trigger_watermark") is None
                or type(data["trigger_watermark"]) is int
            )
        ):
            with _MEMORY_LOCK:
                _MEMORY[path] = (signature, data)
                _MEMORY.move_to_end(path)
                while len(_MEMORY) > 64:
                    _MEMORY.popitem(last=False)
            return data
    except (OSError, ValueError):
        pass
    return None


def _trigger_watermark(settings):
    # Hints are independent of the latest observation timestamp in the result.
    values = []
    for path in (
        settings.runtime / "jobs" / "models.json",
        settings.runtime / "cache" / "heatmap_watermark.json",
    ):
        try:
            value = json.loads(path.read_text()).get("data_watermark")
            if value is not None:
                values.append(int(value))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return max(values) if values else None


def note_watermark(settings, watermark):
    """Record an authenticated uploader hint immediately, monotonically."""
    if watermark is None:
        return
    try:
        directory = settings.runtime / "cache"
        directory.mkdir(parents=True, exist_ok=True)
        with open(directory / "heatmap_watermark.lock", "a+b") as lock:
            _lock_file(lock, blocking=True)
            current = _trigger_watermark(settings)
            if current is None or watermark > current:
                _write(
                    directory / "heatmap_watermark.json", {"data_watermark": watermark}
                )
    except (OSError, ValueError, TypeError):
        logger.warning("Could not record heatmap watermark", exc_info=True)


def _fresh(cached, trigger):
    previous = cached.get("trigger_watermark")
    newer = trigger is not None and (previous is None or trigger > previous)
    return not newer and 0 <= time.time() - cached["computed_epoch"] < TTL


def _write(path, value):
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as file:
            name = file.name
            json.dump(value, file, ensure_ascii=False, allow_nan=False)
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def cached_heatmap(
    live,
    city,
    fuel="e10",
    kind="level",
    weeks=6,
    station_id=None,
    basis="overall",
    *,
    background=True,
):
    args = (city, fuel, kind, weeks, station_id, basis)
    directory = live.settings.runtime / "cache"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"heatmap_{_key(live.settings, args)}.json"
        lock_path = path.with_suffix(".lock")
        retry_path = path.with_suffix(".retry")
        cached = _read(path)
    except OSError:
        logger.warning("Heatmap cache unavailable", exc_info=True)
        return live.heatmap(*args)

    def calculate():
        trigger_at_start = _trigger_watermark(live.settings)
        result = live.heatmap(*args)
        if result.get("error_code") is None:
            epoch = time.time()
            result = {
                **result,
                "computed_at": dt.datetime.fromtimestamp(
                    epoch, dt.timezone.utc
                ).isoformat(),
                "data_watermark": result.get("data_watermark", result.get("range_to")),
                "window_days": weeks * 7,
            }
            try:
                _write(
                    path,
                    {
                        "computed_epoch": epoch,
                        "payload": result,
                        "trigger_watermark": trigger_at_start,
                    },
                )
            except (OSError, ValueError):
                logger.warning("Heatmap cache write failed", exc_info=True)
        return result

    if cached and _fresh(cached, _trigger_watermark(live.settings)):
        return {**cached["payload"], "stale": False, "refreshing": False}
    if cached:
        try:
            if 0 <= time.time() - retry_path.stat().st_mtime < 60:
                return {**cached["payload"], "stale": True, "refreshing": False}
        except OSError:
            pass

    lock = None
    try:
        lock = open(lock_path, "a+b")
        if not _lock_file(lock):
            if cached:
                lock.close()
                return {**cached["payload"], "stale": True, "refreshing": True}
            lock.close()
            return {
                "days": [],
                "hours": [],
                "matrix": [],
                "error_code": None,
                "stale": False,
                "refreshing": True,
            }
    except OSError:
        if lock is not None:
            lock.close()
        logger.warning("Heatmap cache lock unavailable", exc_info=True)
        return (
            {**cached["payload"], "stale": True, "refreshing": False}
            if cached
            else live.heatmap(*args)
        )

    # Another process may have completed between the read and locking.
    current = _read(path)
    if current and _fresh(current, _trigger_watermark(live.settings)):
        lock.close()
        return {**current["payload"], "stale": False, "refreshing": False}

    if cached and not background:
        try:
            result = calculate()
            return (
                result
                if result.get("error_code") is None
                else {**cached["payload"], "stale": True, "refreshing": False}
            )
        finally:
            lock.close()

    if cached:

        def refresh():
            try:
                result = calculate()
                if result.get("error_code") is not None:
                    retry_path.touch()
                else:
                    retry_path.unlink(missing_ok=True)
            except Exception:
                logger.exception("Heatmap refresh failed")
                try:
                    retry_path.touch()
                except OSError:
                    pass
            finally:
                lock.close()

        threading.Thread(target=refresh, daemon=True, name="heatmap-refresh").start()
        return {**cached["payload"], "stale": True, "refreshing": True}
    try:
        return {**calculate(), "stale": False, "refreshing": False}
    finally:
        lock.close()
