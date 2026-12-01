import os
import unittest
from unittest.mock import patch

from backend.app.database import get_engine


class DatabaseConfigurationTests(unittest.TestCase):
    def test_neon_postgresql_url_uses_psycopg_driver(self):
        engine = get_engine("postgresql://user:password@localhost/penny")

        self.assertEqual(engine.dialect.name, "postgresql")
        self.assertEqual(engine.dialect.driver, "psycopg")

    def test_missing_database_url_fails_with_setup_guidance(self):
        with patch.dict(os.environ, {"DATABASE_URL": ""}):
            with self.assertRaisesRegex(RuntimeError, "Neon PostgreSQL connection string"):
                get_engine()


if __name__ == "__main__":
    unittest.main()
