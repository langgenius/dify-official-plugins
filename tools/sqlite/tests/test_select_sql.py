import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.select_sql import SelectSQLTool


class SelectColumnTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "test.db"
        self.db = sqlite3.connect(path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
                CREATE TABLE users (id INTEGER);
                CREATE TABLE orders (id INTEGER, user_id INTEGER);
                INSERT INTO users VALUES (1);
                INSERT INTO orders VALUES (10, 1), (11, 1);
            """)
        self.tool = SelectSQLTool.from_credentials({"database_path": str(path)})

    def query(self, sql):
        with patch("tools.select_sql.sqlite3.connect", return_value=self.db):
            text, result = self.tool.invoke({"select_sql": sql})
        data = result.message.json_object
        self.assertEqual(data["status"], "success")
        self.assertIn("Columns: " + ", ".join(data["columns"]), text.message.text)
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
