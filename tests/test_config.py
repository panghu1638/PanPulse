import os
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"


class ConfigPathTests(unittest.TestCase):
    def run_config(self, db_path=None):
        env = os.environ.copy()
        env.pop("DB_PATH", None)
        if db_path is not None:
            env["DB_PATH"] = db_path
        return Path(subprocess.check_output(
            [sys.executable, "-c", "import config; print(config.DB_PATH)"],
            cwd=ROOT,
            env={**env, "PYTHONPATH": str(BACKEND)},
            text=True,
        ).strip())

    def test_default_database_path_is_backend_scoped(self):
        self.assertEqual(self.run_config(), BACKEND / "reviews.db")

    def test_relative_database_path_is_backend_scoped(self):
        self.assertEqual(self.run_config("data/test.db"), BACKEND / "data" / "test.db")


if __name__ == "__main__":
    unittest.main()
