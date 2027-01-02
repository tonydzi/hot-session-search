import unittest
from unittest.mock import patch

import hotmem


class IgnoreListTest(unittest.TestCase):
    def test_missing_name_is_a_usage_error_before_index_access(self):
        with patch.object(hotmem, "DB") as database:
            for value in ("", " ", "cursor,", ",codex", "cursor, ,codex", "--all"):
                with self.subTest(value=value):
                    self.assertEqual(hotmem.coverage(["--ignore", value]), hotmem.USAGE)
            database.exists.assert_not_called()
            database.exists.return_value = False
            self.assertEqual(hotmem.coverage(["--ignore", "cursor, codex"]), hotmem.NO_INDEX)
