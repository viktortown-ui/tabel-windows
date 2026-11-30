"""Copy the third-party license texts for the Windows installer."""

from importlib.metadata import distribution
from pathlib import Path
from shutil import copyfile
import sys


def collect(app, nsis):
    destination = app / "third-party-licenses"
    destination.mkdir(exist_ok=True)
    python = Path(sys.base_prefix)
    for name, source in (
        ("Python.txt", python / "LICENSE.txt"),
        ("Tcl-Tk.txt", python / "tcl" / "tk8.6" / "license.terms"),
        ("NSIS.txt", nsis / "COPYING"),
        ("NSIS-Modern-UI.txt", nsis / "Docs" / "Modern UI 2" / "License.txt"),
    ):
        copyfile(source, destination / name)
    for package in ("openpyxl", "et_xmlfile", "reportlab", "Pillow", "charset-normalizer", "PyInstaller"):
        installed = distribution(package)
        licenses = [path for path in installed.files
                    if path.name.lower().startswith(("licen", "copying")) and ".dist-info/" in path.as_posix()]
        if not licenses:
            raise ValueError(f"License text missing in {package} {installed.version}.")
        for license_path in licenses:
            copyfile(installed.locate_file(license_path), destination / f"{package}-{license_path.name}")


if __name__ == "__main__":
    collect(Path(sys.argv[1]), Path(sys.argv[2]))
