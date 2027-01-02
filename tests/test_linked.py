"""search --linked: a session about the same work in other words is found through a file, a code name or a session id."""
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest

import helpers
from helpers import HotmemTest

sys.path.insert(0, str(helpers.HOTMEM.parent))
import session_graph  # noqa: E402

HEAD = 'linked sessions ('
ID_A, ID_B = '11111111-aaaa-4bbb-8ccc-000000000001', '22222222-aaaa-4bbb-8ccc-000000000002'


class LinkedTest(HotmemTest):
    def make(self, seed='The quokka report breaks in src/pdf_layout.py on page two.', other='I moved the margins in pdf_layout.py.'):
        """One session that holds the search word and one that does not."""
        self.session('seed', ('user', seed), age_hours=2)
        self.session('other', ('user', other), age_hours=30)

    def linked(self, *args, rc=0):
        """Ingest, search with --linked and return only the added part."""
        self.run_cli('ingest')
        out = self.run_cli('search', '--linked', *args, rc=rc)
        self.assertIn(HEAD, out)
        return out[out.index(HEAD):]

    def test_a_shared_file_finds_a_session_without_the_search_word(self):
        """The point of the option. The folder is written in one session only, so the name must match without it."""
        self.make()
        self.run_cli('ingest')
        plain = self.run_cli('search', 'quokka')
        self.assertNotIn('other.jsonl', plain)
        out = self.run_cli('search', '--linked', 'quokka')
        self.assertTrue(out.startswith(plain.rstrip('\n') + '\n' + HEAD), out)       # everything above is unchanged
        self.assertIn('shares pdf_layout.py with result 1', out)
        self.assertTrue(out.rstrip().endswith('other.jsonl'))                         # the path stays the last field

    def test_a_code_name_links_and_a_similar_text_does_not(self):
        """The index stores retry_budget as two words, so the found text must be checked for the real name."""
        self.make('quokka needs retry_budget', 'raise retry_budget to 5')
        self.session('prose', ('user', 'we have a retry budget for this'))
        out = self.linked('quokka')
        self.assertIn('other.jsonl', out)
        self.assertNotIn('prose.jsonl', out)

    def test_a_session_id_links_in_both_directions(self):
        self.session(ID_A, ('user', 'quokka, continue from ' + ID_B))
        self.session(ID_B, ('user', 'the first plan'))
        self.session('later', ('user', 'see also ' + ID_A))
        out = self.linked('quokka')
        self.assertIn('its session id is in result 1', out)
        self.assertIn('holds the session id of result 1', out)

    def test_a_name_in_more_than_six_sessions_links_nothing(self):
        for i in range(5):
            self.session('more%d' % i, ('user', 'again pdf_layout.py'))
        self.make()                                                                   # seven sessions with the name
        out = self.linked('quokka')
        self.assertIn('none outside the results above', out)
        self.assertIn('! 1 shared name was skipped, it is in more than 6 sessions', out)
        (self.sessions / 'more0.jsonl').unlink()                                      # six
        out = self.linked('quokka')
        self.assertIn('shares pdf_layout.py', out)
        self.assertNotIn('shared name was skipped', out)

    def test_common_names_are_counted_once_across_results(self):
        for i in range(5):
            self.session('more%d' % i, ('user', 'pdf_layout.py retry_budget'))
        self.session('first', ('user', 'quokka pdf_layout.py pdf_layout.py retry_budget'))
        self.session('second', ('user', 'quokka pdf_layout.py retry_budget'))
        out = self.linked('quokka')
        self.assertIn('none outside the results above', out)
        self.assertEqual(1, out.count('! 2 shared names were skipped, each is in more than 6 sessions'))

    def test_common_names_do_not_change_a_successful_link(self):
        self.make('quokka pdf_layout.py rare_margin.py', 'rare_margin.py')
        for i in range(6):
            self.session('more%d' % i, ('user', 'pdf_layout.py'))
        out = self.linked('quokka')
        self.assertIn('shares rare_margin.py with result 1', out)
        self.assertNotIn('shared name', out)

    def test_generic_names_link_nothing(self):
        self.make('quokka: update README.md and package.json', 'read README.md and package.json')
        out = self.linked('quokka')
        self.assertIn('none outside the results above', out)
        self.assertNotIn('shared name', out)

    def test_automated_runs_neither_link_nor_make_a_name_common(self):
        for i in range(8):
            self.session('job%d' % i, ('user', 'check pdf_layout.py'), first={'entrypoint': 'sdk-cli', 'turnOrigin': 'sdk'})
        self.make()
        out = self.linked('quokka')
        self.assertIn('other.jsonl', out)
        self.assertNotIn('job', out)
        out = self.linked('--all', 'quokka')                                          # --all counts them: ten sessions
        self.assertIn('none outside', out)
        self.assertIn('! 1 shared name was skipped, it is in more than 6 sessions', out)

    def test_a_result_above_is_not_repeated(self):
        self.make(other='quokka margins in pdf_layout.py')
        self.assertIn('none outside the results above', self.linked('quokka'))

    def test_raw_evidence_starts_no_link_and_is_not_offered(self):
        raw = self.home / 'exports'
        raw.mkdir()
        (raw / 'wombat chat.txt').write_text('wombat talk about pdf_layout.py', encoding='utf-8')
        self.env['HOTMEM_RAW'] = str(raw)
        self.make()
        self.assertNotIn('wombat', self.linked('quokka'))
        self.assertIn('none: every result above is raw or automated', self.linked('wombat'))

    def test_more_shared_and_rarer_names_come_first_and_three_are_shown(self):
        self.session('seed', ('user', 'quokka a_one.py b_two.py common_one.py'))
        self.session('best', ('user', 'a_one.py b_two.py'), age_hours=90)
        for i in range(4):
            self.session('weak%d' % i, ('user', 'common_one.py'), age_hours=i + 1)
        lines = self.linked('quokka').strip().splitlines()[1:]
        self.assertEqual(['best', 'weak0', 'weak1'], [ln.rsplit('sessions', 1)[1].strip('/\\')[:-6] for ln in lines])
        self.assertIn('shares a_one.py, b_two.py with result 1', lines[0])

    def test_a_link_from_the_best_result_counts_more(self):
        """The session linked to result 2 is newer, so without the weight it would come first."""
        self.session('first', ('user', 'quokka wombat in top_file.py'))
        self.session('second', ('user', 'quokka in low_file.py'))
        self.session('from_first', ('user', 'top_file.py'), age_hours=50)
        self.session('from_second', ('user', 'low_file.py'), age_hours=1)
        out = self.linked('quokka wombat')
        self.assertLess(out.index('from_first.jsonl'), out.index('from_second.jsonl'))

    def test_names_left_out_are_counted_and_said(self):
        """A session with a huge list of files is cut; the reader must learn that."""
        self.make('quokka ' + ' '.join('part_%d.py' % i for i in range(session_graph.MOST_NAMES + 4))
                  + ' zz_last.py zz_last.py', 'zz_last.py')
        out = self.linked('quokka')
        self.assertIn('! result 1 holds 305 names, only the 300 it mentions most were followed', out)
        self.assertIn('shares zz_last.py', out)                                       # mentioned twice, so it is kept

    def test_result_numbers_are_the_printed_ones(self):
        """An automated run on top starts no link, but it still is result 1 for the reader."""
        self.session('job', ('user', 'quokka ' * 30 + 'nightly_one.py'), first={'entrypoint': 'sdk-cli', 'turnOrigin': 'sdk'})
        self.session('unrelated', ('user', 'nightly_one.py'))
        self.make('quokka in pdf_layout.py ' + 'and other words ' * 200)
        self.run_cli('ingest')
        out = self.run_cli('search', '--linked', 'quokka')
        self.assertLess(out.index('job.jsonl'), out.index('seed.jsonl'))
        self.assertIn('with result 2', out)
        self.assertNotIn('unrelated.jsonl', out)

    def test_an_unread_file_is_named_and_nothing_found_stays_4(self):
        self.make()
        (self.sessions / 'chat.json').write_text('{broken', encoding='utf-8')
        self.env['HOTMEM_ROOTS'] += helpers.os.pathsep + str(self.home / 'gone')
        self.run_cli('ingest')
        out = self.run_cli('search', '--linked', 'quokka')
        self.assertIn('gone', out)
        self.assertIn('chat.json', out)
        out = self.run_cli('search', '--linked', 'zebra', rc=4)
        self.assertIn('cannot prove absence', out)

    def test_the_printed_path_is_the_file_that_holds_the_name(self):
        """Helper runs are files of their own under the parent's session id. The reader opens the printed path, so it
        must be the file with the shared name; for a cited session id it is the main transcript."""
        self.session('seed', ('user', 'quokka in pdf_layout.py, continue from ' + ID_B))
        self.session('parent', ('user', 'plan the work'), age_hours=5)
        for i, text in enumerate(('nothing here', 'I moved the margins in pdf_layout.py', 'nothing there')):
            self.session('agent-%d' % i, ('user', text), folder=self.sessions / 'parent' / 'subagents',
                         first={'sessionId': 'parent'}, age_hours=4 - i)
        self.session(ID_B, ('user', 'the first plan'), age_hours=5)
        self.session('agent-9', ('user', 'a helper'), folder=self.sessions / ID_B / 'subagents', first={'sessionId': ID_B})
        lines = self.linked('quokka').strip().splitlines()[1:]
        self.assertEqual(['agent-1.jsonl', ID_B + '.jsonl'], sorted((helpers.os.path.basename(ln) for ln in lines), reverse=True))
        self.assertIn('I moved the margins', '\n'.join(lines))                        # the title is from the same file

    def test_the_file_with_most_shared_names_is_printed_and_the_rest_counted(self):
        """The parent run is a person's, the helper run is automated: one session, and a human one."""
        self.session('seed', ('user', 'quokka a_one.py b_two.py c_three.py d_four.py e_five.py'))
        self.session('p', ('user', 'about a_one.py'))
        self.session('long-helper-name', ('user', 'b_two.py c_three.py d_four.py e_five.py'), folder=self.sessions / 'p',
                     first={'sessionId': 'p', 'entrypoint': 'sdk-cli', 'turnOrigin': 'sdk'})
        out = self.linked('quokka')
        self.assertIn('shares a_one.py, b_two.py, c_three.py and 2 more with result 1', out)
        self.assertTrue(out.rstrip().endswith('long-helper-name.jsonl'), out)

    def test_a_codex_file_name_counts_as_a_session_id(self):
        """Codex puts a dash before the id: rollout-DATE-ID.jsonl. That is what people paste."""
        self.make('quokka, see rollout-2026-01-02T03-04-05-%s.jsonl' % ID_B, 'nothing')
        self.session(ID_B, ('user', 'the first plan'))
        self.assertIn('its session id is in result 1', self.linked('quokka'))

    def test_a_long_run_of_underscores_is_read_in_linear_time(self):
        """A chunk of 4,000 characters used to take about 20 ms, so a long log could hold a search for minutes."""
        start = time.perf_counter()
        self.assertEqual([], session_graph.names_in('a_' * 20000 + '/'))
        self.assertEqual([], session_graph.names_in('a_' * 2000))                      # looking this one up took seconds
        self.assertLess(time.perf_counter() - start, 1.0)

    def test_it_works_with_recent(self):
        self.make()
        self.session('old', ('user', 'quokka from before'), age_hours=300)
        self.run_cli('ingest')
        out = self.run_cli('search', '--recent', '3', '--linked', 'quokka')
        self.assertLess(out.index('other.jsonl'), out.index('not shown, but matching'))

    def test_without_the_second_file_only_the_option_fails(self):
        """Someone may have copied hotmem.py alone."""
        self.make()
        alone = self.home / 'alone'
        alone.mkdir()
        shutil.copy(str(helpers.HOTMEM), str(alone))
        for args, rc in ((['ingest'], 0), (['search', 'quokka'], 0), (['search', '--linked', 'quokka'], 2)):
            p = subprocess.run([sys.executable, str(alone / 'hotmem.py')] + args, env=self.env, capture_output=True,
                               text=True, encoding='utf-8', timeout=60)
            self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
        self.assertIn('needs session_graph.py', p.stdout)
        self.assertIn('seed.jsonl', p.stdout)                                         # the normal results are still there

    def test_a_broken_or_locked_second_file_is_named(self):
        """It must not end in a traceback with exit code 1, which means "nothing found", nor blame the index."""
        self.make()
        self.run_cli('ingest')
        folder = self.home / 'copy'
        folder.mkdir()
        shutil.copy(str(helpers.HOTMEM), str(folder))
        second = folder / 'session_graph.py'
        for text in ('def (', '', None):
            second.write_text(text or '', encoding='utf-8')
            if text is None:
                if not hasattr(helpers.os, 'geteuid') or helpers.os.geteuid() == 0:
                    continue                                                          # permission bits stop nobody here
                second.chmod(0)
            p = subprocess.run([sys.executable, str(folder / 'hotmem.py'), 'search', '--linked', 'quokka'], env=self.env,
                               capture_output=True, text=True, encoding='utf-8', timeout=60)
            self.assertEqual((2, ''), (p.returncode, p.stderr), text)
            self.assertIn('--linked cannot load session_graph.py', p.stdout)
            self.assertIn('seed.jsonl', p.stdout)

    def test_a_failure_in_the_link_step_keeps_the_normal_results(self):
        """The links are an extra. A database or program error in them must not cost the reader the search itself, and
        must not blame the index (exit code 3) or look like "nothing found" (1)."""
        self.make()
        self.session('old', ('user', 'quokka from before'), age_hours=300)
        self.run_cli('ingest')
        for error in ("sqlite3.DatabaseError('disk image is malformed')", "KeyError('x')"):
            code = ('import sqlite3, sys, hotmem, session_graph\n'
                    'def bad(*a):\n    raise %s\n'
                    'session_graph.linked = bad\n'
                    'sys.exit(hotmem.main(sys.argv))' % error)
            for options in ([], ['--recent', '3']):
                plain = self.run_cli('search', *options, 'quokka')
                self.assertIn('seed.jsonl', plain)
                out = self.run_cli('search', '--linked', *options, 'quokka', rc=2, code=code)
                self.assertTrue(out.startswith(plain), out)                           # also the line about older sessions
                last = out[len(plain):]
                self.assertIn(error.split('(')[0].split('.')[-1], last)
                self.assertIn('without --linked', last)

    def test_automated_results_do_not_use_up_the_three_starts(self):
        """docs/linked-sessions.md promises the best three of what is left, not what is left of the best three."""
        for word in ('alpha', 'bravo', 'delta'):                                      # equal runs would be folded into one
            self.session('job-' + word, ('user', word + ' quokka' * 30),
                         first={'entrypoint': 'sdk-cli', 'turnOrigin': 'sdk'})
        self.make('quokka in pdf_layout.py ' + 'and other words ' * 200)
        self.assertIn('shares pdf_layout.py with result 4', self.linked('quokka'))

    def test_the_header_names_the_second_file_and_functions_say_what_they_do(self):
        """`hotmem.py help` prints the header, so "one file" there must carry its exception."""
        head = ' '.join(self.run_cli('help').split())
        self.assertIn('One file, except that search --linked also needs session_graph.py', head)
        self.assertIn('same rare file, code name or session id', head)
        self.assertTrue(session_graph._ids.__doc__)
        self.run_cli(code='import hotmem; assert hotmem.search_cli.__doc__')

    @unittest.skipIf(sys.platform == 'win32', 'links need extra rights on Windows')
    def test_it_works_through_a_link_to_hotmem(self):
        self.make()
        self.run_cli('ingest')
        link = self.home / 'hot.py'
        link.symlink_to(helpers.HOTMEM)
        p = subprocess.run([sys.executable, str(link), 'search', '--linked', 'quokka'], env=self.env, capture_output=True,
                           text=True, encoding='utf-8', timeout=60)
        self.assertIn('shares pdf_layout.py', p.stdout)

    def test_a_search_writes_nothing(self):
        self.make()
        self.run_cli('ingest')
        def dump():
            con = sqlite3.connect(str(self.db))
            try:
                return list(con.iterdump())
            finally:
                con.close()
        before = dump()
        self.run_cli('search', '--linked', 'quokka')
        self.assertEqual(before, dump())

    def test_what_counts_as_a_name(self):
        for text, want in (('see ./src/Pdf_Layout.py.', ['pdf_layout.py']), (r'C:\work\old_app\step.sql', ['step.sql']),
                           ('INVOICE_DIR=1 and a_b', ['invoice_dir']), ('a.py', ['a.py']), ('data.py.bak', []), ('version 3.9, example.com, e.g. this', []),
                           ('/home/jane_example/notes', []), ('_private_name()', ['_private_name'])):
            self.assertEqual(want, session_graph.names_in(text), text)


if __name__ == '__main__':
    unittest.main()
