"""Entry point for the single-file Windows distribution."""

from pathlib import Path

from app import main


if __name__ == "__main__":
    seed = Path(__file__).with_name("initial-archive.sqlite3")
    raise SystemExit(main(portable=True, archive_seed=seed if seed.is_file() else None))
