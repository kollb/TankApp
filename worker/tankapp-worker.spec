# PyInstaller-Spec: EIN Binary (.exe auf Windows), Engine bereits eingebaut.
#
# Aufruf (CI wie lokal):  python -m PyInstaller worker/tankapp-worker.spec
# Ergebnis:               dist/tankapp-worker[.exe]   (onefile)
#
# Der Worker braucht auf dem Zielrechner weder Python noch Repo noch Docker.
# ``app``/``engine`` werden als Module analysiert und zusätzlich als Daten
# mitgenommen, damit der Engine-Hash zur Laufzeit dieselben Dateien hasht,
# die der NAS beim Bundle-Vergleich zugrunde legt. ``polling_plan`` /
# ``export_influx`` sind Top-Level-Module aus data-tools (Import-Schreibweise
# des Bestands) und werden alslose Dateien ins Bundle gelegt.
import sys
from pathlib import Path

root = Path(SPECPATH).resolve().parent
for candidate in (str(root), str(root / "data-tools")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_submodules,
)

hidden = collect_submodules("engine") + collect_submodules("app")
hidden += ["polling_plan", "export_influx"]

# Zeitzonen-/Feiertagsdaten explizit mitpacken (QA B3): ``ZoneInfo`` wird in
# app/feedback.py auf Modulebene instanziiert — Windows hat keine
# System-DB, und PyInstaller sammelt ``tzdata`` nicht von selbst ein.
# ``holidays`` wird von engine/holidays.py nur lazy importiert; ohne
# Submodule-Sammlung fehlen einzelne Länder-Module zur Laufzeit.
try:
    hidden += collect_submodules("holidays")
except Exception:
    pass

try:
    extra_datas = collect_data_files("tzdata") + collect_data_files("holidays")
except Exception:
    extra_datas = []

datas = [
    (str(root / "engine"), "engine"),
    (str(root / "app"), "app"),
    (str(root / "data-tools" / "polling_plan.py"), "."),
    (str(root / "data-tools" / "export_influx.py"), "."),
] + extra_datas

a = Analysis(
    [str(root / "worker" / "tankapp_worker.py")],
    pathex=[str(root), str(root / "data-tools")],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="tankapp-worker",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    # onefile ergibt sich daraus, dass ``binaries``/``datas`` hier direkt an
    # EXE gehen (kein COLLECT) — so baut PyInstaller eine einzelne Datei.
)
