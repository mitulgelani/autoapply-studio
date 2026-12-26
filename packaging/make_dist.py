"""Build the source zip and fill landing/downloads/ with every artefact that exists.

    python packaging/make_dist.py

The primary download is the Windows installer, which CI builds (see
.github/workflows/build-windows.yml). Put AutoApplyStudio-Setup.exe in dist/ before running
this. The source zip built here is the secondary download.

Only files matched below go into the zip, so a database, a key file or a browser session lying
around can never end up in it. The same sources always give the same bytes.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = "AutoApplyStudio-Setup.exe"
PORTABLE = "AutoApplyStudio-Portable.zip"
SOURCE = "AutoApplyStudio-Source.zip"
ARTEFACTS = (INSTALLER, PORTABLE, SOURCE)
OLD_SOURCE = "AutoApplyStudio-win.zip"  # the name up to the first 0.2.0 builds
UNKNOWN_SIZE = "size not known yet"
TOP = "AutoApplyStudio"
PATTERNS = (
    "packages/**/*.py", "packaging/*.bat", "packaging/launcher.py",
    "packaging/AutoApplyStudio.spec", "packaging/installer.iss",
    "packaging/INSTALLER_README.txt", "packaging/requirements-windows.txt", "samples/*.json",
    "pyproject.toml", "README.md",
)
EPOCH = (2026, 1, 1, 0, 0, 0)


def contents(root: Path = ROOT) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for pattern in PATTERNS:
        matches = [p for p in sorted(root.glob(pattern)) if p.is_file()]
        if not matches:
            raise SystemExit(f"nothing matches {pattern}: refusing to build an incomplete zip")
        for path in matches:
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    files["README.txt"] = (root / "packaging" / "README.txt").read_bytes()
    # cmd.exe misreads batch files with bare line feeds, and Notepad likes CRLF too.
    for name, data in files.items():
        if name.endswith((".bat", ".txt")):
            files[name] = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    return files


def build(target: Path, root: Path = ROOT) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w") as archive:
        for name, data in sorted(contents(root).items()):
            info = zipfile.ZipInfo(f"{TOP}/{name}", EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
    return target


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def publish(dist: Path, downloads: Path) -> list[Path]:
    """Copy what exists in dist/, then list everything downloadable in SHA256SUMS.txt.

    A file that is only in downloads/ stays there and is listed too.
    """
    downloads.mkdir(parents=True, exist_ok=True)
    for name in ARTEFACTS:
        if (dist / name).is_file():
            shutil.copyfile(dist / name, downloads / name)
    present = [downloads / name for name in ARTEFACTS if (downloads / name).is_file()]
    sums = "".join(f"{sha256(path)}  {path.name}\n" for path in present)
    (downloads / "SHA256SUMS.txt").write_bytes(sums.encode("ascii"))
    return present


def size_text(path: Path) -> str:
    if not path.is_file():
        return UNKNOWN_SIZE
    size = path.stat().st_size
    return f"{size / 1024**2:.0f} MB" if size >= 1024**2 else f"{size / 1024:.0f} KB"


def stamp_landing(page: Path, downloads: Path) -> None:
    """Write the real file sizes into the download section."""
    html = page.read_text(encoding="utf-8")
    for key, name in (("installer", INSTALLER), ("source", SOURCE)):
        html, count = re.subn(rf'(<span data-size="{key}">)[^<]*(</span>)',
                              rf"\g<1>{size_text(downloads / name)}\g<2>", html)
        if count == 0:
            raise SystemExit(f'{page} has no data-size="{key}" element')
    page.write_text(html, encoding="utf-8")


def main() -> int:
    dist, downloads = ROOT / "dist", ROOT / "landing" / "downloads"
    build(dist / SOURCE)
    present = publish(dist, downloads)
    (downloads / OLD_SOURCE).unlink(missing_ok=True)
    stamp_landing(ROOT / "landing" / "index.html", downloads)
    print(f"in {downloads}:")
    for path in present:
        print(f"  {path.name}: {path.stat().st_size} bytes, sha256 {sha256(path)}")
    if not (downloads / INSTALLER).is_file():
        print(f"warning: {INSTALLER} is missing, so the page's main download button is dead. "
              "Download it from the 'Build Windows installer' run into dist/ and run this again.",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
