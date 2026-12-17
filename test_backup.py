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
