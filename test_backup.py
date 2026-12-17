import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from backup import snapshot


class BackupTest(unittest.TestCase):
    def test_backup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("private")
            state = root / "state"
            state.mkdir()
            (state / "marcos.json").write_text('{"views":[{}]}')
            with closing(sqlite3.connect(state / "sync.db")) as db:
                db.execute("CREATE TABLE records (data TEXT)")
                db.execute("INSERT INTO records VALUES ('ok')")
                db.commit()
                saved = snapshot(root)
            self.assertEqual({p.name for p in saved.iterdir()}, {"marcos.json", "sync.db"})
            with closing(sqlite3.connect(saved / "sync.db")) as db:
                self.assertEqual(db.execute("SELECT data FROM records").fetchone(), ("ok",))

    def test_no_empty_backup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(sqlite3.OperationalError):
                snapshot(root)
            self.assertEqual(list((root / "backups").iterdir()), [])

    def test_restore_safely(self):
        import fcntl
        import json
        from uuid import uuid4
        from restore import restore

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            uid = str(uuid4())
            with closing(sqlite3.connect(state / "sync.db")) as db:
                db.execute("CREATE TABLE records (key TEXT PRIMARY KEY, data TEXT)")
                db.execute(
                    "INSERT INTO records VALUES (?,?)",
                    (uid + "settings", json.dumps({"enabled": "ON", "interval": "6"})),
                )
                db.commit()
            saved = snapshot(root)
            self.assertEqual(restore(root, saved), 1)
            (root / ".env").write_text("IMMICH_ALBUM=" + str(uuid4()))
            with self.assertRaises(ValueError):
                restore(root, saved, True)
            (root / ".env").write_text("IMMICH_ALBUM=" + uid)
            with (state / "sync.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    restore(root, saved, True)
            restore(root, saved, True)
            with closing(sqlite3.connect(state / "sync.db")) as db:
                self.assertEqual(
                    json.loads(db.execute("SELECT data FROM records").fetchone()[0]),
                    {"enabled": "OFF", "interval": "6"},
                )
            self.assertEqual(len(list((root / "backups").iterdir())), 2)
