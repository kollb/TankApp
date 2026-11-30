"""Test-Helfer für `app/model_jobs.py`: Ein-Wellen-Aufruf über `ModelTaskPool`.

Bis 0.82.0 stand diese Hülle als `run_tasks()` im Produktionsmodul; sie war
seit der Zwei-Wellen-Umstellung von `app/refresh.py` nur noch von Tests
genutzt (Legacy-Audit, Phase 2). Der Produktionspfad öffnet den Pool selbst;
die Tests behalten ihre kurze Signatur über diesen Helfer.
"""

from __future__ import annotations

from app.model_jobs import ModelTaskPool


def run_tasks(
    tasks: list[tuple],
    series_map: dict,
    cfg,
    origin,
    workers: int = 1,
    on_done=None,
    cache_dir=None,
    shared_draws: bool = True,
    model_kind: str = "profile_ar2",
    day_pair: bool = True,
) -> list[dict]:
    if not tasks:
        return []
    effective_workers = min(max(1, int(workers)), len(tasks))
    with ModelTaskPool(
        series_map,
        cfg,
        origin,
        effective_workers,
        cache_dir,
        shared_draws,
        model_kind,
        day_pair,
    ) as pool:
        return pool.run(tasks, on_done=on_done)
