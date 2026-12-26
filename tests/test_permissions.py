import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hotmem


@unittest.skipUnless(os.name == 'posix', 'POSIX permission semantics only')
class TestDatabasePermissions(unittest.TestCase):
    def _run_ingest_under_umask022(self, db_path, roots_dir):
        old_umask = os.umask(0o022)
        try:
            with mock.patch.object(hotmem, 'DB', db_path), \
                 mock.patch.object(hotmem, 'DEFAULT_ROOTS', [('extra', roots_dir)]), \
                 mock.patch.dict(os.environ, {'HOTMEM_ROOTS': ''}):
                rc = hotmem.ingest(quiet=True)
                self.assertEqual(rc, 0)
        finally:
            os.umask(old_umask)

    def test_fresh_default_dir_and_db_are_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / 'home'
            fake_home.mkdir()
            roots_dir = Path(tmp) / 'sessions'
            roots_dir.mkdir()
            db_path = fake_home / '.hotmem' / 'hotmem.db'

            with mock.patch.object(hotmem, 'HOME', fake_home):
                self._run_ingest_under_umask022(db_path, roots_dir)

            dir_mode = stat.S_IMODE(db_path.parent.stat().st_mode)
            db_mode = stat.S_IMODE(db_path.stat().st_mode)

            self.assertEqual(dir_mode & 0o077, 0, f'.hotmem mode too open: {oct(dir_mode)}')
            self.assertEqual(db_mode & 0o077, 0, f'hotmem.db mode too open: {oct(db_mode)}')

            for suffix in ('-wal', '-shm', '-journal'):
                sidecar = Path(str(db_path) + suffix)
                if sidecar.exists():
                    side_mode = stat.S_IMODE(sidecar.stat().st_mode)
                    self.assertEqual(side_mode & 0o077, 0, f'{sidecar.name} mode too open: {oct(side_mode)}')

    def test_existing_world_readable_db_is_tightened(self):
        with tempfile.TemporaryDirectory() as tmp:
            shared_dir = Path(tmp) / 'shared'
            shared_dir.mkdir(mode=0o755)
            os.chmod(shared_dir, 0o755)
            db_path = shared_dir / 'hotmem.db'
            db_path.touch()
            os.chmod(db_path, 0o644)

            roots_dir = Path(tmp) / 'sessions'
            roots_dir.mkdir()

            self._run_ingest_under_umask022(db_path, roots_dir)

            db_mode = stat.S_IMODE(db_path.stat().st_mode)
            dir_mode = stat.S_IMODE(shared_dir.stat().st_mode)

            self.assertEqual(db_mode & 0o077, 0, f'existing db was not tightened: {oct(db_mode)}')
            self.assertEqual(dir_mode, 0o755, 'custom HOTMEM_DB parent directory permissions must not change')

    def test_search_works_when_chmod_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            roots_dir = Path(tmp) / 'sessions'
            roots_dir.mkdir()
            db_path = Path(tmp) / 'hotmem.db'
            self._run_ingest_under_umask022(db_path, roots_dir)
            with mock.patch.object(hotmem, 'DB', db_path), \
                 mock.patch.object(hotmem.os, 'chmod', side_effect=PermissionError):
                hits, last = hotmem.search('kubernetes')
            self.assertEqual(hits, [])
            self.assertIsNotNone(last)

    def test_db_is_private_before_sqlite_opens_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            roots_dir = Path(tmp) / 'sessions'
            roots_dir.mkdir()
            db_path = Path(tmp) / 'hotmem.db'
            seen = []
            real = hotmem.sqlite3.connect

            def spy(path, *args, **kwargs):
                seen.append(stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None)
                return real(path, *args, **kwargs)

            with mock.patch.object(hotmem.sqlite3, 'connect', spy):
                self._run_ingest_under_umask022(db_path, roots_dir)
            self.assertEqual(seen, [0o600])


if __name__ == '__main__':
    unittest.main()