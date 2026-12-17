"""Back up SQLite and exported dashboards without credentials."""

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from shutil import copyfile


def snapshot(root):
    source = root / "state"
    backups = root / "backups"
    backups.mkdir(mode=0o700, exist_ok=True)
    tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    with tempfile.TemporaryDirectory(dir=backups) as tmp:
        folder = Path(tmp)
        with (
            closing(sqlite3.connect((source / "sync.db").as_uri() + "?mode=ro", uri=True)) as db,
            closing(sqlite3.connect(folder / "sync.db")) as dest,
        ):
            db.backup(dest)
            if dest.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("SQLite integrity check failed")
            dest.execute("SELECT COUNT(*) FROM records").fetchone()
        for path in source.glob("marcos*.json"):
            if not path.is_symlink():
                copied = folder / path.name
                copyfile(path, copied)
                if not json.loads(copied.read_text()).get("views"):
                    raise ValueError("Dashboard has no views")
        result = backups / tag
        folder.rename(result)
    return result


if __name__ == "__main__":
    os.umask(0o077)
    print(snapshot(Path(__file__).resolve().parent))
