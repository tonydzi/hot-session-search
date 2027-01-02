import json
import socket
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import hotmem


class LockOwnerTest(unittest.TestCase):
    def test_invalid_owner_waits_for_timeout(self):
        with TemporaryDirectory() as directory:
            lock = Path(directory) / "lock"
            for pid in (10**100, "Infinity", 0, -1):
                with self.subTest(pid=pid):
                    lock.write_text(json.dumps({"pid": pid, "host": socket.gethostname()}),
                                    encoding="utf-8")
                    with patch.object(hotmem.os, "kill", side_effect=OverflowError) as probe:
                        self.assertFalse(hotmem._lock_is_dead(lock))
                        if pid in (0, -1):
                            probe.assert_not_called()
                    with patch.object(hotmem.time, "time", return_value=lock.stat().st_mtime
                                      + hotmem.LOCK_TIMEOUT + 1):
                        self.assertTrue(hotmem._lock_is_dead(lock))
