"""A versão registrada do schema é um inteiro ou o banco é incoerente."""

import sqlite3
import unittest
from contextlib import closing

from kairos_state.connection import read_schema_version


class ReadSchemaVersionTests(unittest.TestCase):
    def connection(self, value):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE schema_version(version INTEGER)")
        if value is not None:
            db.execute("INSERT INTO schema_version VALUES (?)", (value,))
        return closing(db)

    def test_integer_version_is_returned(self):
        with self.connection(21) as db:
            self.assertEqual(read_schema_version(db), 21)

    def test_missing_row_is_none(self):
        with self.connection(None) as db:
            self.assertIsNone(read_schema_version(db))

    def test_non_integer_version_is_a_database_error_not_a_value_error(self):
        for value in ("vinte", 2.5, b"20"):
            with (
                self.subTest(value=value),
                self.connection(value) as db,
                self.assertRaises(sqlite3.DatabaseError),
            ):
                read_schema_version(db)
