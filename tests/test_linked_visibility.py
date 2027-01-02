import sqlite3
import unittest

from session_graph import MOST_SESSIONS, linked


class LinkedVisibilityTests(unittest.TestCase):
    def test_automation_only_affects_frequency_when_requested(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE rows(rid INTEGER PRIMARY KEY, session, path, source, title, ts);
            CREATE TABLE files(path, auto);
            CREATE VIRTUAL TABLE fts USING fts5(text);
        """)
        for index in range(MOST_SESSIONS + 1):
            key = str(index)
            db.execute("INSERT INTO files VALUES (?, ?)", (key, index >= 2))
            db.execute("INSERT INTO rows VALUES (?, ?, ?, 'claude', 'demo', ?)",
                       (index + 1, key, key, index))
            db.execute("INSERT INTO fts(rowid, text) VALUES (?, 'ledger_export.py')",
                       (index + 1,))

        def results(include_auto):
            hits, _ = linked(db, [(1, "0")], {"0"}, everything=include_auto)
            return [hit["session"] for hit in hits]

        self.assertEqual(results(False), ["1"])
        self.assertEqual(results(True), [])
        self.assertEqual(results(False), ["1"])
