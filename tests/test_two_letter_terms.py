import datetime
import importlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOTMEM = Path(__file__).resolve().parent.parent / 'hotmem.py'


def write_session(root, name, text, ts):
    line = {'type': 'user', 'sessionId': name, 'timestamp': ts, 'message': {'role': 'user', 'content': text}}
    (root / (name + '.jsonl')).write_text(json.dumps(line) + '\n', encoding='utf-8')


class TwoLetterTermTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        (tmp / 'roots').mkdir()
        (tmp / 'db').mkdir()
        now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        write_session(tmp / 'roots', 'kube', 'how do we deploy the kubernetes cluster with CI', now)
        write_session(tmp / 'roots', 'form', 'please fix the contact form validation', now)
        write_session(tmp / 'roots', 'city', 'the city council meeting notes', now)
        self.env = dict(os.environ, HOTMEM_DB=str(tmp / 'db' / 'hotmem.db'), HOTMEM_ROOTS=str(tmp / 'roots'),
                        HOME=str(tmp), USERPROFILE=str(tmp))
        self.run_cli('ingest')

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, str(HOTMEM), *args], input=stdin, env=self.env,
                              capture_output=True, text=True).stdout

    def test_search_ci_finds_the_session_that_mentions_it(self):
        # the reproduction from issue #4: search "CI" found nothing on main
        out = self.run_cli('search', 'CI')
        self.assertIn('kubernetes', out)
        self.assertNotIn('contact form', out)

    def test_search_ci_does_not_match_longer_words(self):
        # exact token, not a prefix: "CI" must not match the session about the city
        out = self.run_cli('search', 'CI')
        self.assertNotIn('city council', out)

    def test_search_stopword_plus_acronym_does_not_fall_back_to_stopword(self):
        # "the CI" used to fall back to searching "the" and match every session
        out = self.run_cli('search', 'the CI')
        self.assertIn('kubernetes', out)
        self.assertNotIn('contact form', out)
        self.assertNotIn('city council', out)

    def test_search_ci_mixed_with_other_words(self):
        out = self.run_cli('search', 'deploy CI')
        self.assertIn('kubernetes', out)
        self.assertNotIn('contact form', out)

    def test_lowercase_ci_is_still_dropped(self):
        # only upper-case two-letter words are acronyms; "ci" keeps the old behaviour
        out = self.run_cli('search', 'ci')
        self.assertIn('nothing found', out)

    def test_fts_query_keeps_uppercase_two_letter_words_exact(self):
        sys.path.insert(0, str(HOTMEM.parent))
        hotmem = importlib.import_module('hotmem')
        self.assertEqual(hotmem._fts_query('CI'), '"ci"')
        self.assertEqual(hotmem._fts_query('ci'), '')
        self.assertEqual(hotmem._fts_query('Ci'), '')
        self.assertIn('"ci"', hotmem._fts_query('deploy CI cluster'))
        self.assertNotIn('"ci"*', hotmem._fts_query('deploy CI cluster'))
        self.assertIn('"db"', hotmem._fts_query('fix the DB'))
        self.assertEqual(hotmem._fts_query('the CI'), '"ci"')
        self.assertEqual(hotmem._fts_query('the'), '"the"*')


if __name__ == '__main__':
    unittest.main()
