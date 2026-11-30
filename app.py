"""Windows entry point for Табель."""

import argparse
from contextlib import closing, contextmanager
import ctypes
import os
from pathlib import Path
import sqlite3
import sys
import traceback

from storage import Store


def default_data_dir(portable=False, seeded=False):
    if portable:
        executable = sys.executable if getattr(sys, "frozen", False) else __file__
        directory = "Tabel-data-archive" if seeded else "Tabel-data"
        return Path(executable).resolve().parent / directory
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Tabel" / "data"


@contextmanager
def instance_lock(path):
    if os.name != "nt":
        yield
        return
    import msvcrt

    with path.open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError("Табель уже открыт. Переключитесь на его окно на панели задач.") from None
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def error_dialog(message):
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(0, message, "Табель", 0x10)
    else:
        print(message)


def main(*, portable=False, archive_seed=None):
    parser = argparse.ArgumentParser(description="Табель учёта рабочего времени")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir(portable, archive_seed is not None))
    parser.add_argument("--initialize-archive-from", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    data_dir = args.data_dir.resolve()
    if args.initialize_archive_from is not None:
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            with instance_lock(data_dir / "window.lock"):
                Store.copy_archive(args.initialize_archive_from, data_dir / "archive.sqlite3")
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            return 1
        return 0
    if os.name == "nt":
        try:
            app_id = "Local.Tabel.Portable" if portable else "Local.Tabel.Desktop"
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        with instance_lock(data_dir / "window.lock"):
            archive = data_dir / "archive.sqlite3"
            if archive_seed is not None and not archive.exists():
                with closing(Store(archive_seed)) as bundled:
                    bundled.backup(archive)
            store = Store(archive)
            try:
                from ui import run

                run(store)
            finally:
                store.close()
    except RuntimeError as error:
        error_dialog(str(error))
        return 1
    except Exception:
        try:
            (data_dir / "startup-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        error_dialog("Не удалось запустить приложение. Диагностика сохранена в файле startup-error.log в папке базы данных.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
