import os
import sqlite3
from collections.abc import Generator
from contextlib import closing
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage


def _unique_column_names(columns: list[str]) -> list[str]:
    """Keep the first occurrence and reserve all explicit names before suffixing."""
    reserved = set(columns)
    next_suffix = {}
    names = []
    for name in columns:
        if name not in next_suffix:
            next_suffix[name] = 2
            names.append(name)
            continue
        suffix = next_suffix[name]
        while f"{name}_{suffix}" in reserved:
            suffix += 1
        next_suffix[name] = suffix + 1
        alias = f"{name}_{suffix}"
        reserved.add(alias)
        names.append(alias)
    return names


class SelectSQLTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        # Get the SQL statement
        select_sql = tool_parameters.get("select_sql", "").strip()
        if not select_sql:
            msg = "SELECT SQL statement is required."
            yield self.create_text_message(msg)
            yield self.create_json_message({"status": "error", "error": msg})
            return
        sql_upper = select_sql.upper()
        if not sql_upper.startswith("SELECT"):
            msg = "Only SELECT statements are allowed."
            yield self.create_text_message(msg)
            yield self.create_json_message({"status": "error", "error": msg})
            return
        # Get database path from credentials
        database_path = self.runtime.credentials.get("database_path")
        if not database_path:
            msg = "Database file path is required in credentials."
            yield self.create_text_message(msg)
            yield self.create_json_message({"status": "error", "error": msg})
            return
        if not os.path.isfile(database_path):
            msg = f"Database file does not exist: {database_path}"
            yield self.create_text_message(msg)
            yield self.create_json_message({"status": "error", "error": msg})
            return
        try:
            with (
                closing(sqlite3.connect(database_path)) as conn,
                closing(conn.execute(select_sql)) as cursor,
            ):
                columns = _unique_column_names([desc[0] for desc in cursor.description or []])
                rows = [dict(zip(columns, row, strict=True)) for row in cursor]

            # Keep the existing best-effort table label for the summary.
            table_name = "unknown"
            parts = select_sql.split()
            for index, word in enumerate(parts[:-1]):
                if word.lower() == "from":
                    table_name = parts[index + 1]
                    break

            sql_result = {
                "query": select_sql,
                "table": table_name,
                "columns": columns,
                "data": rows,
                "row_count": len(rows),
                "status": "success",
            }
            text_output = (
                f"Table: {table_name}\nColumns: {', '.join(columns)}\n"
                f"Rows: {len(rows)}\nData: {rows}"
            )
            yield self.create_text_message(text_output)
            yield self.create_json_message(sql_result)
        except sqlite3.OperationalError as e:
            msg = f"SQL error: {e}"
            yield self.create_text_message(msg)
            yield self.create_json_message({"status": "error", "error": str(e)})
        except Exception as e:
            msg = f"Failed to execute select operation: {e}"
            yield self.create_text_message(msg)
            yield self.create_json_message({"status": "error", "error": str(e)})
