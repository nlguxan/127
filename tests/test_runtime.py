import runpy
import unittest
from pathlib import Path
from unittest.mock import patch


class RuntimeTest(unittest.TestCase):
    def test_platform_matrix(self):
        checker = Path(__file__).resolve().parents[1] / "tools/check_runtime.py"
        for version, platform, expected in [
            ((3, 12), "win-amd64", 0),
            ((3, 15), "win-amd64", 1),
            ((3, 12), "win-arm64", 1),
            ((3, 12), "win32", 1),
        ]:
            with (
                self.subTest(version=version, platform=platform),
                patch("sys.version_info", version),
                patch("sysconfig.get_platform", return_value=platform),
                self.assertRaises(SystemExit) as result,
            ):
                runpy.run_path(str(checker), run_name="__main__")
            self.assertEqual(result.exception.code, expected)
