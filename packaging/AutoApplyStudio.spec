# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for AutoApply Studio 0.2.0. From the project folder:
#
#     python -m PyInstaller --noconfirm --clean packaging/AutoApplyStudio.spec
#
# Result: dist/AutoApplyStudio/AutoApplyStudio.exe plus its _internal folder.
import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import (collect_all, collect_data_files, collect_submodules,
                                     copy_metadata)

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 (SPECPATH comes from PyInstaller)
NAME = "AutoApplyStudio"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]

datas = [(str(path), "samples") for path in sorted((ROOT / "samples").glob("*.json"))]
binaries = []
hiddenimports = []

# The app's own code. Listed from disk, so lazily imported modules are never missed; any
# non-Python file next to it (template, sample adapter) is shipped at the same place.
for path in sorted((ROOT / "packages").rglob("*")):
    relative = path.relative_to(ROOT)
    if not path.is_file() or "__pycache__" in relative.parts:
        continue
    if path.suffix == ".py":
        parts = relative.with_suffix("").parts
        hiddenimports.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    elif path.suffix != ".pyc":
        datas.append((str(path), str(relative.parent)))

# Playwright: its driver (node.exe and the cli) is package data.
extra_datas, extra_binaries, extra_imports = collect_all("playwright")
datas += extra_datas
binaries += extra_binaries
hiddenimports += extra_imports

# PySide6: every Qt library and plugin, because a missing plugin only shows as a crash on
# start. Left out are the parts a widgets app cannot use: the second Chromium inside
# QtWebEngine, QML and the developer tools. They would add several hundred MB.
UNUSED_FOLDERS = {"qml", "qmltooling", "qmllint", "designer", "examples", "typesystems", "glue",
                  "include", "metatypes", "doc", "resources", "scripts"}
UNUSED_SUFFIXES = {".exe", ".lib", ".pyi", ".py"}


def wanted(entry):
    inside = Path(entry[0].replace("\\", "/").lower().rsplit("/pyside6/", 1)[-1])
    return ("webengine" not in str(inside) and inside.suffix not in UNUSED_SUFFIXES
            and not UNUSED_FOLDERS & set(inside.parts))


extra_datas, extra_binaries, _ = collect_all("PySide6")
datas += filter(wanted, extra_datas)
binaries += filter(wanted, extra_binaries)
hiddenimports += ["PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets", "PySide6.QtNetwork",
                  "PySide6.QtSvg"]

# Resume readers and the key store. keyring finds its backends through package metadata.
hiddenimports += ["pypdf", "docx", "keyring", *collect_submodules("keyring.backends")]
datas += collect_data_files("docx")
datas += copy_metadata("keyring")
if sys.platform == "win32":
    hiddenimports += collect_submodules("win32ctypes")

# Shown under Properties > Details of the .exe.
version_file = None
if sys.platform == "win32":
    numbers = tuple(int(part) for part in VERSION.split(".")) + (0,)
    version_file = Path(WORKPATH) / "version_info.txt"  # noqa: F821
    version_file.parent.mkdir(parents=True, exist_ok=True)
    version_file.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0,
                    OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'AutoApply Studio project'),
      StringStruct('FileDescription', 'AutoApply Studio'),
      StringStruct('FileVersion', '{VERSION}'),
      StringStruct('InternalName', '{NAME}'),
      StringStruct('OriginalFilename', '{NAME}.exe'),
      StringStruct('ProductName', 'AutoApply Studio'),
      StringStruct('ProductVersion', '{VERSION}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding="utf-8")

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT)],
    datas=datas,
    binaries=binaries,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest"],
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,
    upx=False,
    version=str(version_file) if version_file else None,
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)  # noqa: F821
