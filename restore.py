"""Check a private backup, then optionally restore SQLite with rotation off."""

import argparse
import fcntl
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from uuid import UUID

from backup import snapshot


def restore(root, folder, apply=False):
    source = (folder / "sync.db").resolve(strict=True)
    state = root / "state"
    if source == (state / "sync.db").resolve():
        raise ValueError("Choose a backup directory, not the live state directory")
    state.mkdir(mode=0o700, exist_ok=True)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("SQLite integrity check failed")
        albums = set()
        for key, data in db.execute("SELECT key, data FROM records"):
            albums.add(str(UUID(key[:36])))
            if not isinstance(json.loads(data), dict):
                raise ValueError("Unexpected record format")
        if not albums:
            raise ValueError("Backup is empty")
        if not apply:
            return len(albums)
        config = (root / ".env").read_text().splitlines()
        (album,) = [
            line.split("=", 1)[1].strip().strip("\"'")
            for line in config
            if line.startswith("IMMICH_ALBUM=")
        ]
        if str(UUID(album)) not in albums:
            raise ValueError("Backup does not contain the configured Immich album")
        with (state / "sync.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            dest = state / "sync.db"
            if list(state.glob("sync.db-*")):
                raise RuntimeError(
                    "SQLite sidecar files found. Check the service and database first"
                )
            if dest.exists():
                print("Previous state saved in", snapshot(root))
            with tempfile.TemporaryDirectory(dir=state) as temp:
                staged = Path(temp) / "sync.db"
                with closing(sqlite3.connect(staged)) as copy:
                    db.backup(copy)
                    for uid in albums:
                        key = uid + "settings"
                        row = copy.execute(
                            "SELECT data FROM records WHERE key=?", (key,)
                        ).fetchone()
                        if row:
                            settings = json.loads(row[0])
                            settings["enabled"] = "OFF"
                            copy.execute(
                                "UPDATE records SET data=? WHERE key=?", (json.dumps(settings), key)
                            )
                    copy.commit()
                staged.chmod(0o600)
                staged.replace(dest)
    return len(albums)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--apply", action="store_true", help="Replace the live database after taking a snapshot"
    )
    args = parser.parse_args()
    count = restore(Path(__file__).resolve().parent, args.folder, args.apply)
    print(
        "Restored with rotation off." if args.apply else "Backup checked. Live database unchanged.",
        "Albums:",
        count,
    )
