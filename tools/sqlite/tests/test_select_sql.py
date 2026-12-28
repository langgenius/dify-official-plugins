import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tools.select_sql import SelectSQLTool


class SelectColumnTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE users (id INTEGER);
                CREATE TABLE orders (id INTEGER, user_id INTEGER);
                INSERT INTO users VALUES (1);
                INSERT INTO orders VALUES (10, 1), (11, 1);
            """)
        self.tool = SelectSQLTool.from_credentials({"database_path": str(self.path)})

    def query(self, sql):
        text, result = self.tool.invoke({"select_sql": sql})
        data = result.message.json_object
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["row_count"], len(data["data"]))
        self.assertIn("Columns: " + ", ".join(data["columns"]), text.message.text)
        self.assertIn(f"Data: {data['data']}", text.message.text)
        return data

    def test_join_preserves_both_ids_in_each_row(self):
        result = self.query(
            "SELECT users.id, orders.id FROM users JOIN orders ON users.id = orders.user_id ORDER BY orders.id"
        )
        self.assertEqual(result["columns"], ["id", "id_2"])
        self.assertEqual(result["data"], [{"id": 1, "id_2": 10}, {"id": 1, "id_2": 11}])

    def test_existing_alias_is_reserved(self):
        result = self.query("SELECT 1 AS id, 2 AS id, 3 AS id_2, 4 AS id")
        self.assertEqual(result["columns"], ["id", "id_3", "id_2", "id_4"])
        self.assertEqual(result["data"], [{"id": 1, "id_3": 2, "id_2": 3, "id_4": 4}])

    def test_empty_result_keeps_unique_column_names(self):
        result = self.query("SELECT id, id FROM users WHERE 0")
        self.assertEqual(result["columns"], ["id", "id_2"])
        self.assertEqual(result["data"], [])

    def test_unique_names_are_unchanged(self):
        result = self.query("SELECT 1 AS id, NULL AS label")
        self.assertEqual(result["columns"], ["id", "label"])
        self.assertEqual(result["data"], [{"id": 1, "label": None}])

    def test_failed_read_releases_lock_before_first_error_message(self):
        messages = self.tool.invoke({"select_sql": "SELECT CAST(X'80' AS TEXT) FROM users"})
        next(messages)
        # Simulate a second caller writing while the first is still reading messages.
        with closing(sqlite3.connect(self.path, timeout=0)) as writer:
            writer.execute("INSERT INTO users VALUES (2)")
            writer.commit()
        (result,) = messages
        self.assertEqual(result.message.json_object["status"], "error")
