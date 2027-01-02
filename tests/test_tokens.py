"""Token counts, their chart and the model lists, with made-up logs in temporary folders."""
import itertools
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import tkinter as tk
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sandbox  # noqa: F401
import test_widget
import collectors
import language
import model_list
import office_bridge as bridge
import token_chart
import prices
import token_usage
import widget

NOW = datetime.now(timezone.utc)
TODAY = NOW.astimezone().date().isoformat()


def stamp(at=NOW):
    return at.isoformat().replace('+00:00', 'Z')


def claude(key, given, out, cache=0, at=NOW):
    return json.dumps({'type': 'assistant', 'timestamp': stamp(at), 'message': {'id': key, 'model': 'claude-x-1', 'usage': {
        'input_tokens': given, 'cache_creation_input_tokens': 10, 'cache_read_input_tokens': cache, 'output_tokens': out}}}) + '\n'


def event(total, given, cached, out):
    return json.dumps({'type': 'event_msg', 'timestamp': stamp(), 'payload': {'type': 'token_count', 'info': {
        'last_token_usage': {'input_tokens': given, 'cached_input_tokens': cached, 'output_tokens': out},
        'total_token_usage': {'total_tokens': total}}}}) + '\n'


def record(key, given, cached, out):
    return json.dumps({'type': 'token_usage_record', 'timestamp': stamp(), 'payload': {'response_id': key, 'usage': {
        'input_tokens': given, 'cached_input_tokens': cached, 'output_tokens': out}}}) + '\n'


class Home(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        for what in (patch.object(collectors, 'HOME', self.home),
                     patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': '', 'CODEX_HOME': '', 'APPDATA': '', 'LOCALAPPDATA': '',
                                               'HERMES_HOME': '', 'HERMES_DATA_DIR_SUFFIX': '', 'XDG_DATA_HOME': '', 'OPENCODE_DB': '', 'COPILOT_HOME': ''})):
            what.start()
            self.addCleanup(what.stop)

    def put(self, name, text, mode='w'):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, mode, encoding='utf-8', newline='') as f:
            f.write(text)
        return path


class Counts(Home):
    LOG = '.claude/projects/p/a.jsonl'

    def setUp(self):
        super().setUp()
        self.store = token_usage.Counter(self.home / 't.db')

    def today(self, service='claude'):
        self.store.read()
        return self.store.days.get(TODAY, {}).get(service)

    def test_an_answer_counts_once_with_its_final_numbers(self):
        self.put(self.LOG, claude('m1', 5, 1, 100) + claude('m1', 5, 40, 100) + claude('m2', 1, 2))
        self.put('.claude/projects/p/resumed.jsonl', claude('m1', 5, 40, 100))
        self.assertEqual(self.today(), (5 + 10 + 1 + 10, 100, 42))

    def test_only_new_lines_are_added_and_an_unfinished_one_waits(self):
        half = claude('m2', 7, 7)
        self.put(self.LOG, claude('m1', 1, 1) + half[:60])
        self.assertEqual(self.today(), (11, 0, 1))
        path = self.put(self.LOG, half[60:], 'a')
        os.utime(path, (time.time() + 2,) * 2)
        self.assertEqual(self.today(), (28, 0, 8))

    def test_lines_longer_than_a_chunk(self):
        with patch.object(token_usage, '_CHUNK', 50):
            self.put(self.LOG, 'x' * 900 + '\n' + claude('m1', 1, 1) + '{"usage": broken\n' + claude('m2', 2, 2))
            self.assertEqual(self.today(), (23, 0, 3))

    def test_a_long_log_read_in_parts_and_saved_between_them_counts_once(self):
        self.put(self.LOG, ''.join(claude(f'm{n}', 1, 1) for n in range(40)))
        with patch.object(token_usage, '_CHUNK', 700), patch.object(token_usage, '_COMMIT_EVERY', 0):
            self.assertEqual(self.today(), (440, 0, 40))

    def test_dollars_at_the_api_prices(self):
        million = 1_000_000
        usage = {'input_tokens': 0, 'cache_creation_input_tokens': million, 'cache_read_input_tokens': 0, 'output_tokens': 0,
                 'cache_creation': {'ephemeral_5m_input_tokens': million, 'ephemeral_1h_input_tokens': 0}}
        def line(key, model, **more):
            return json.dumps({'type': 'assistant', 'timestamp': stamp(), 'message':
                               {'id': key, 'model': model, 'usage': {**usage, **more}}}) + '\n'
        hour = {'ephemeral_5m_input_tokens': 0, 'ephemeral_1h_input_tokens': million}
        self.put(self.LOG, line('m1', 'claude-opus-5-5') + line('m2', 'claude-opus-5-5', cache_creation=hour)
                 + line('m3', 'claude-nobody-1'))
        self.today()
        costs = self.store.costs[TODAY]['claude']
        self.assertEqual(list(costs), ['claude-opus-5-5'])                 # no price: not in it, never $0
        want = prices.cost('claude-opus-5-5', 2 * million, million, million, 0, 0)
        self.assertAlmostEqual(costs['claude-opus-5-5'], want)
        self.assertNotAlmostEqual(prices.cost('claude-opus-5-5', million, million, 0, 0, 0), want / 2)     # an hour costs more
        money, bare = token_chart.spent(self.store.days, self.store.models, self.store.costs, [date.fromisoformat(TODAY)], 'claude')
        self.assertAlmostEqual(money, want)
        self.assertEqual(bare, million)

    def test_prices_know_a_model_under_its_other_names(self):
        for name in ('claude-opus-5-5-high', 'claude-opus-5-5', 'zai-glm-5-3', 'glm-5.3', 'mistral-large-4-0'):
            self.assertIsNotNone(prices.cost(name, 1000, 0, 0, 0, 10), name)
        for name in (None, '', 'gpt', 'claude-nobody-1'):
            self.assertIsNone(prices.cost(name, 1000, 0, 0, 0, 10), name)

    def test_a_resumed_copilot_session_counts_its_last_total(self):
        def ended(given, out):
            return json.dumps({'type': 'session.shutdown', 'timestamp': stamp(), 'data': {
                'sessionStartTime': int(NOW.timestamp() * 1000), 'modelMetrics': {'gpt-5.5': {'usage': {
                    'inputTokens': given, 'cacheReadTokens': 30, 'cacheWriteTokens': 0, 'outputTokens': out}}}}}) + '\n'
        self.put('.copilot/session-state/s1/events.jsonl', ended(100, 5) + ended(180, 9))
        self.assertEqual(self.today('copilot'), (150, 30, 9))

    def test_a_shortened_log_is_read_again_without_counting_twice(self):
        self.put(self.LOG, claude('m1', 1, 1) + claude('m2', 1, 1))
        self.today()
        path = self.put(self.LOG, claude('m3', 1, 1))
        os.utime(path, (time.time() + 2,) * 2)
        self.assertEqual(self.today(), (33, 0, 3))

    def test_another_log_under_the_same_name_is_read(self):
        for n, name in enumerate(('m1', 'm2')):                         # the same size to the byte
            os.utime(self.put(self.LOG, claude(name, 10, 5)), (time.time() + n,) * 2)
            self.today()
        self.assertEqual(self.today(), (40, 0, 10))
        path = self.put(self.LOG, claude('m2', 10, 5) + claude('m3', 10, 5))        # and a longer log only goes on
        os.utime(path, (time.time() + 5,) * 2)
        self.assertEqual(self.today(), (60, 0, 15))

    def test_codex_records_do_not_drop_earlier_answers(self):
        path = '.codex/sessions/a.jsonl'
        old = event(100, 90, 40, 10)
        self.put(path, old)
        self.assertEqual(self.today('codex'), (50, 40, 10))
        os.utime(self.put(path, old + record('r2', 10, 0, 10)), (time.time() + 2,) * 2)
        self.assertEqual(self.today('codex'), (60, 40, 20))

    def test_a_codex_record_takes_the_place_of_one_event_only(self):
        path, earlier = '.codex/sessions/a.jsonl', json.loads(event(100, 90, 40, 10))
        earlier['timestamp'] = stamp(NOW - timedelta(seconds=10))
        old = json.dumps(earlier) + '\n' + event(200, 90, 40, 10)           # two answers with the same counts
        self.put(path, old)
        self.assertEqual(self.today('codex'), (100, 80, 20))
        for n in (2, 4):                                                 # the second time it is read from its start again
            os.utime(self.put(path, old + record('r2', 90, 40, 10)), (time.time() + n,) * 2)
            self.assertEqual(self.today('codex'), (100, 80, 20))

    def test_another_log_with_the_same_end_is_read(self):
        def log(key, *more):
            line = json.loads(claude(key, 10, 5))
            line['message']['content'] = 'x' * 400                       # the last 300 bytes are always the same
            return json.dumps(line) + '\n' + ''.join(more)
        for n, (text, want) in enumerate(((log('m1'), (20, 0, 5)), (log('m2'), (40, 0, 10)),
                                          (log('m3', claude('m4', 10, 5)), (80, 0, 20)))):
            os.utime(self.put(self.LOG, text), (time.time() + 2 * n,) * 2)
            self.assertEqual(self.today(), want)

    def test_a_fingerprint_of_an_older_version_is_still_good(self):
        text = ''.join(claude(f'm{n}', 1, 1) for n in range(5))
        path = self.put(self.LOG, text)
        new = self.store._tail
        with patch.object(token_usage.Counter, '_tail', staticmethod(lambda f, end: new(f, end, 0))):
            self.today()
        os.utime(self.put(self.LOG, text + claude('m9', 1, 1)), (time.time() + 2,) * 2)
        starts, real = [], self.store._lines
        with patch.object(self.store, '_lines', side_effect=lambda *a: starts.append(a[3]) or real(*a)):
            self.assertEqual(self.today(), (66, 0, 6))
        self.assertEqual(starts, [len(text)])                            # not read from its start again

    def test_logs_of_a_service_that_is_switched_off_are_not_opened(self):
        work = self.home / 'work'
        self.put(self.LOG, claude('m1', 1, 1))
        self.put('work/projects/p/b.jsonl', claude('m2', 1, 1))
        self.put('.codex/sessions/a.jsonl', event(100, 90, 40, 10))
        with patch.dict(collectors.ACCOUNTS, {'claude-2': str(work)}, clear=True):
            def read(*off):
                with patch.dict(os.environ, token_usage.share_accounts(off)):
                    return [service for service, *_rest in token_usage._files(0)], self.today(), self.today('codex')
            self.assertEqual(read('claude', 'claude-2', 'codex'), ([], None, None))
            self.assertEqual(read('claude', 'codex'), (['claude'], (11, 0, 1), None))        # the other account
            self.assertEqual(read('claude', 'claude-2')[1:], ((11, 0, 1), (50, 40, 10)))     # what was counted stays
            self.assertEqual(read()[1], (22, 0, 2))                      # on again: caught up
            with patch.dict(os.environ, token_usage.share_accounts(['claude'])):
                self.assertFalse(token_usage._whole_off('claude'))
            with patch.dict(os.environ, token_usage.share_accounts(['claude', 'claude-2'])):
                self.assertTrue(token_usage._whole_off('claude'))

    def test_the_accounts_of_a_service_are_also_counted_apart(self):
        work, other = self.home / 'work', self.home / 'work2'
        first = self.put(self.LOG, claude('m1', 1, 1))
        self.assertEqual((self.today(), self.store.accounts), ((11, 0, 1), {}))          # one account: nothing to tell apart
        log = self.put('work/projects/p/b.jsonl', claude('m2', 2, 3, 4))
        self.put('work2/projects/p/c.jsonl', claude('m3', 5, 5))
        self.put('.codex/sessions/a.jsonl', event(100, 90, 40, 10))
        mine = f'claude:{token_usage.home(work)}'
        with patch.dict(collectors.ACCOUNTS, {'claude-2': str(work), 'claude-3': str(other), 'mistral-2': ''}, clear=True):
            self.assertEqual(self.today(), (38, 4, 9))                                   # the sum stays as it was
            days = self.store.accounts['days'][TODAY]
            self.assertEqual(days, {'claude:': (11, 0, 1), mine: (12, 4, 3), f'claude:{token_usage.home(other)}': (15, 0, 5)})
            self.assertEqual(self.store.accounts['models'][TODAY][mine], {'claude-x-1': 15})
            self.assertEqual({k for row in self.store.accounts['hours'].values() for k in row}, set(days))
            shown = token_usage.Store()
            shown._look(self.store.path)
            self.assertEqual((shown.accounts['days'][TODAY][mine], shown.days[TODAY]['claude']), ([12, 4, 3], (38, 4, 9)))
            log.unlink()                                                                 # its account stays known
            self.today()
            self.assertEqual(self.store.accounts['days'][TODAY][mine], (12, 4, 3))
        with patch.dict(collectors.ACCOUNTS, {'claude-2': str(first.parents[2])}, clear=True):      # the folder became another account's
            self.today()
            self.assertEqual(self.store.accounts['days'][TODAY][f'claude:{token_usage.home(first.parents[2])}'], (11, 0, 1))

    def test_a_folder_that_only_begins_alike_is_not_the_account(self):
        with patch.dict(collectors.ACCOUNTS, {'claude-2': str(self.home / 'work')}, clear=True):
            self.assertIsNone(token_usage._home('claude', self.home / 'work2' / 'a'))
            self.assertIsNone(token_usage._home('codex', self.home / 'work' / 'a'))
            self.assertEqual(token_usage._home('claude', self.home / 'work' / 'a'), token_usage.home(self.home / 'work'))

    def test_a_count_stops_when_a_service_is_switched_off(self):
        off, asked = [], []
        def command(_path):
            asked.append(1)
            return [sys.executable, '-c', 'import time; time.sleep(60)' if len(asked) == 1 else '']
        store = token_usage.Store(self.home / 'own.db', lambda: off)
        began = time.time()
        with patch.object(token_usage, 'command', command):
            store.start()
            while not asked:
                time.sleep(.01)
            off.append('claude')
            while store.progress is not None and time.time() < began + 50:
                time.sleep(.02)
        self.assertEqual((len(asked), store.failed, store.progress), (2, False, None))

    def test_days_are_those_of_this_computer(self):
        here = datetime.now().astimezone().replace(hour=0, minute=5, second=0, microsecond=0) - timedelta(days=2)
        self.put(self.LOG, claude('m1', 1, 1, at=here.astimezone(timezone.utc))
                 + claude('m2', 1, 1, at=(here - timedelta(minutes=10)).astimezone(timezone.utc)))
        self.store.read()
        self.assertEqual(sorted(self.store.days), [(here.date() - timedelta(days=n)).isoformat() for n in (1, 0)])

    def test_days_are_also_counted_per_hour(self):
        midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        at = lambda minutes: (midnight + timedelta(minutes=minutes)).astimezone(timezone.utc)
        self.put(self.LOG, claude('m1', 1, 1, at=at(5)) + claude('m2', 2, 2, at=at(59)) + claude('m3', 3, 3, at=at(60))
                 + claude('m4', 4, 4, at=at(-1)))
        self.store.read()
        day = midnight.date().isoformat()
        before = (midnight - timedelta(minutes=1)).strftime('%Y-%m-%dT%H:00:00')
        self.assertEqual(self.store.hours, {before: {'claude': (14, 0, 4)}, day + 'T00:00:00': {'claude': (23, 0, 3)},
                                            day + 'T01:00:00': {'claude': (13, 0, 3)}})
        shown = token_usage.Store()
        shown._look(self.store.path)
        self.assertEqual((shown.days, shown.hours), (self.store.days, self.store.hours))
        db = sqlite3.connect(self.store.path)                    # as an older version left it
        db.executescript('CREATE TABLE r AS SELECT id, progress, days FROM result; DROP TABLE result;'
                         'CREATE TABLE result(id INTEGER PRIMARY KEY, progress REAL, days TEXT);'
                         'INSERT INTO result SELECT * FROM r; DROP TABLE r;')
        db.close()
        old = token_usage.Store()
        old._look(self.store.path)
        self.assertEqual((old.days, old.hours), (self.store.days, {}))
        hours = self.store.hours
        self.store.read()
        self.assertEqual(self.store.hours, hours)

    def test_old_answers_count_and_an_older_database_is_read_again(self):
        old = NOW - timedelta(days=200)
        self.put(self.LOG, claude('m1', 1, 1, at=old) + claude('m2', 2, 2))
        self.today()
        day = old.astimezone().date().isoformat()
        self.assertEqual(self.store.days[day]['claude'], (11, 0, 1))
        db = sqlite3.connect(self.store.path)               # as 2.12.0 left it: the file known, the old answer dropped
        db.execute('DELETE FROM answers WHERE at < ?', (time.time() - 32 * 86400,))
        db.execute('PRAGMA user_version=0')
        db.commit()
        db.close()
        again = token_usage.Counter(self.store.path)
        again.read()
        self.assertEqual((again.days[day]['claude'], again.days[TODAY]['claude']), ((11, 0, 1), (12, 0, 2)))
        (self.home / self.LOG).unlink()                     # the tool deletes its log, the counts stay
        again.read()
        self.assertEqual(again.days[day]['claude'], (11, 0, 1))

    def test_codex_uses_the_records_and_else_the_events(self):
        self.put('.codex/sessions/a.jsonl', event(100, 90, 40, 10) + event(100, 90, 40, 10) + event(130, 20, 0, 10))
        self.assertEqual(self.today('codex'), (70, 40, 20))
        self.put('.codex/sessions/b.jsonl', event(100, 90, 40, 10) + record('r1', 90, 40, 10) + event(190, 90, 40, 10))
        self.assertEqual(self.today('codex'), (120, 80, 30))

    def test_models(self):
        named = lambda text, name: text.replace('claude-x-1', name)
        log = self.put(self.LOG, claude('m1', 1, 1) + named(claude('m2', 2, 2), 'claude-y-20260101') + named(claude('m3', 3, 3), '<synthetic>'))
        turn = json.dumps({'type': 'turn_context', 'payload': {'model': 'gpt-a', 'cwd': 'C:/secret'}}) + '\n'
        codex = '.codex/sessions/a.jsonl'
        self.put(codex, event(9, 9, 0, 1) + turn + event(100, 90, 40, 10))
        self.put('.codex/sessions/b.jsonl', turn + record('r1', 5, 0, 1).replace('"response_id"', '"model": "gpt-b", "response_id"'))
        self.put('.vibe/logs/s/listing-summary.json', json.dumps({'entry': {'metadata': {'active_model': 'some/glm-5'}, 'session': {
            'id': 's1', 'createdAt': NOW.timestamp() * 1000, 'tokenUsage': {'inputTokens': 50, 'outputTokens': 5}}}}))
        self.store.read()
        found = {'claude': {'claude-x-1': 12, 'claude-y': 14}, 'codex': {'gpt-a': 60, 'gpt-b': 6}, 'mistral': {'glm-5': 55}}
        self.assertEqual(self.store.models, {TODAY: found})
        self.assertEqual(token_chart.by_model(self.store.days, self.store.models, [date.fromisoformat(TODAY)], 'claude'),
                         [('claude-y', 14), ('claude-x-1', 12), (None, 16)])
        with open(self.home / codex, 'a', encoding='utf-8') as f:       # the model is still known when the log grows
            f.write(event(130, 20, 0, 10))
        log.unlink()                                                    # and stays when a log is gone
        self.store.read()
        self.assertEqual(self.store.models[TODAY], {**found, 'codex': {'gpt-a': 90, 'gpt-b': 6}})
        self.assertNotIn(b'secret', self.store.path.read_bytes())

    def test_codex_names_the_model_of_a_deleted_log(self):
        named = self.put('.codex/sessions/a.jsonl', json.dumps({'type': 'turn_context', 'payload': {'model': 'gpt-a'}}) + '\n' + record('r0', 1, 0, 1))
        gone, other = self.put('.codex/sessions/b.jsonl', record('r1', 5, 0, 1)), self.put('.codex/sessions/c.jsonl', record('r2', 7, 0, 1))
        self.today('codex')
        self.assertEqual(self.store.models, {TODAY: {'codex': {'gpt-a': 2}}})
        gone.unlink()
        for name, model in (('state_9', 'gpt-old'), ('state_10', 'gpt-b')):             # 10 is newer than 9
            db = sqlite3.connect(self.home / f'.codex/{name}.sqlite')
            db.execute('CREATE TABLE threads(rollout_path TEXT, model TEXT)')
            db.executemany('INSERT INTO threads VALUES(?,?)', [(str(named), 'gpt-z'), ('\\\\?\\' + str(gone), model), (str(other), None), (None, 'x')])
            db.commit()
            db.close()
        self.assertEqual(self.today('codex'), (13, 0, 3))
        self.assertEqual(self.store.models, {TODAY: {'codex': {'gpt-a': 2, 'gpt-b': 6}}})      # the log's own name stays
        self.put('.codex/state_11.sqlite', 'not a database')
        self.put('.codex/sessions/d.jsonl', record('r3', 1, 0, 1))
        self.assertEqual(self.today('codex'), (14, 0, 4))                               # an unreadable list stops nothing

    def test_mistral_model_beside_the_summary(self):
        def summary(name, model=None):
            self.put(f'.vibe/logs/{name}/listing-summary.json', json.dumps({'entry': {'metadata': {'active_model': model}, 'session': {
                'id': name, 'createdAt': NOW.timestamp() * 1000, 'tokenUsage': {'inputTokens': 1, 'outputTokens': 1}}}}))
        def meta(name, config):
            self.put(f'.vibe/logs/{name}/meta.json', json.dumps({'config': config}))
        for name in 'abcd':
            summary(name, 'picked' if name == 'd' else None)
        meta('a', {'active_model': 'glm', 'model_name': 'long-glm'})
        meta('b', None)
        meta('d', {'active_model': 'other'})
        self.assertEqual(self.today('mistral'), (4, 0, 4))
        self.assertEqual(self.store.models, {TODAY: {'mistral': {'long-glm': 2, 'picked': 2}}})
        meta('b', {'active_model': None, 'model_name': 'big'})                # written later, the summary unchanged
        self.put('.vibe/logs/c/meta.json', '[')
        self.today('mistral')
        self.assertEqual(self.store.models, {TODAY: {'mistral': {'long-glm': 2, 'picked': 2, 'big': 2}}})

    def test_mistral_alias_counts_as_its_model(self):
        def session(name, picked, alias=None, model=None):
            self.put(f'.vibe/logs/{name}/meta.json', json.dumps({'config': {'active_model': alias, 'model_name': model}}))
            self.put(f'.vibe/logs/{name}/listing-summary.json', json.dumps({'entry': {'metadata': {'active_model': picked}, 'session': {
                'id': name, 'createdAt': NOW.timestamp() * 1000, 'tokenUsage': {'inputTokens': 1, 'outputTokens': 1}}}}))
        session('a', 'glm')                                                  # an older session: only the alias
        self.today('mistral')
        self.assertEqual(self.store.models, {TODAY: {'mistral': {'glm': 2}}})
        session('b', 'glm', 'glm', 'long-glm')
        session('c', 'long-glm', 'long-glm', 'long-glm')
        self.today('mistral')
        self.assertEqual(self.store.models, {TODAY: {'mistral': {'long-glm': 6}}})
        with sqlite3.connect(self.store.path) as db:                         # counts of a version without aliases
            db.execute('DROP TABLE aliases')
            db.execute("UPDATE names SET model='glm'")
        db.close()
        self.today('mistral')
        self.assertEqual(self.store.models, {TODAY: {'mistral': {'long-glm': 6}}})
        session('d', 'glm', 'glm', 'new-glm')                                # the alias now stands for another model
        self.today('mistral')
        self.assertEqual(self.store.models, {TODAY: {'mistral': {'glm': 2, 'long-glm': 4, 'new-glm': 2}}})

    def test_names_of_models(self):
        for name, kept in (('claude-opus-5-6[1m]', 'claude-opus-5-6'), ('a/b/glm-5.3', 'glm-5.3'), (r'C:\Users\me\m.gguf', 'm.gguf'),
                           ('<synthetic>', None), ('', None), (None, None), (3, None), ('x' * 99, 'x' * 64)):
            self.assertEqual(token_usage._model(name), kept)

    def test_mistral_sessions(self):
        name = '.vibe/logs/s/listing-summary.json'
        def session(out):
            return json.dumps({'entry': {'session': {'id': 's1', 'createdAt': NOW.timestamp() * 1000, 'tokenUsage': {
                'inputTokens': 50, 'cachedInputTokens': 20, 'outputTokens': out}}}})
        self.put(name, session(5))
        self.assertEqual(self.today('mistral'), (30, 20, 5))
        os.utime(self.put(name, session(9)), (time.time() + 2,) * 2)
        self.assertEqual(self.today('mistral'), (30, 20, 9))
        self.put('.vibe/logs/t/listing-summary.json', '{"entry": 3}')
        self.assertEqual(self.today('mistral'), (30, 20, 9))

    def ledger(self, name, rows):
        path = self.put(f'AppData/Roaming/{name}/pixel-office/office.sqlite', '')
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE attempts(id TEXT PRIMARY KEY, mode TEXT, at INTEGER, ended INTEGER, pool TEXT, data TEXT)')
        now = int(NOW.timestamp() * 1000)
        for key, pool, mode, ended, source in rows:
            db.execute('INSERT INTO attempts VALUES(?,?,?,?,?,?)', (key, mode, now, now if ended else None, pool, json.dumps(
                {'label': 'secret', 'meter': {'source': source, 'in': 50, 'cached': 20, 'out': 5}})))
        db.commit()
        db.close()
        return path

    def test_the_calls_orchestra_made(self):
        rows = [('a', 'google', 'live', True, 'reported'), ('b', 'cursor', 'live', True, 'reported'),
                ('c', 'claude', 'live', True, 'reported'), ('d', 'codex', 'live', True, 'reported'),
                ('e', 'mistral', 'live', True, 'reported'),                 # Vibe logs these itself
                ('f', 'google', 'live', True, 'estimated'), ('g', 'google', 'demo', True, 'reported'),
                ('h', 'google', 'live', False, 'reported'), ('i', 'other', 'live', True, 'reported')]
        self.ledger('Test Orchestra', rows)
        self.ledger('Pixel AI Orchestra', [*rows, ('j', 'google', 'live', True, 'reported')])     # copied, then used
        self.put(self.LOG, claude('m1', 1, 1))
        for _ in range(2):
            self.store.read()
            self.assertEqual(self.store.days[TODAY], {'antigravity': (60, 40, 10), 'cursor': (30, 20, 5),
                                                      'claude': (41, 20, 6), 'codex': (30, 20, 5)})
        self.assertNotIn(b'secret', self.store.path.read_bytes())

    def test_orchestra_gets_the_totals_of_every_service(self):
        out = self.home / 'office.json'
        now = int(time.time() * 1000)
        bridge.publish({'schema': 1, 'providers': {k: {'status': 'missing', 'windows': []} for k in bridge.SOURCES}}, out)
        store = token_usage.Store(self.home / 'x.db')
        started = []
        store.start = lambda: started.append(1)
        old = (date.today() - timedelta(days=token_usage.SHARE_DAYS)).isoformat()
        last = (date.today() - timedelta(days=token_usage.SHARE_DAYS - 1)).isoformat()
        store.whole = time.time(), {TODAY: {'antigravity': (1, 2, 3), 'claude': (4, 5, 6)}, last: {'codex': (1, 1, 1)},
                                    old: {'codex': (7, 0, 1)}, '2024-01-01': {'codex': (1, 0, 1)}}
        self.assertIsNone(token_usage.share(store, out))             # no Orchestra here: no counting for it
        self.assertEqual(started, [])
        self.ledger('Pixel AI Orchestra', [])
        for _ in range(2):
            token_usage.share(store, out)
        self.assertEqual(started, [1])                               # not again with every scan
        store.asked -= token_usage.COUNT_EVERY
        token_usage.share(store, out)
        self.assertEqual(started, [1, 1])
        tokens = bridge.read_json(out)['tokens']
        self.assertEqual(tokens['days'], {last: {'codex': [1, 1, 1]}, TODAY: {'claude': [4, 5, 6], 'google': [1, 2, 3]}})
        self.assertEqual((tokens['before'], tokens['since']), ({'codex': [8, 0, 2]}, last))
        bridge.publish({'schema': 1, 'providers': {'claude': {'status': 'disabled', 'windows': []}}}, out)
        self.assertEqual(bridge.read_json(out)['tokens']['days'][TODAY], {'google': [1, 2, 3]})   # limits keep the rest
        self.assertLessEqual(abs(tokens['at'] - now), 60_000)

    def test_only_token_numbers_cross_the_bridge(self):
        now = int(time.time() * 1000)
        good = {'at': now, 'since': '2026-01-01', 'days': {'2026-01-02': {'claude': [1, 2, 3]}}, 'before': {}}
        self.assertEqual(bridge.token_days(good, now), good)
        messy = {**good, 'title': 'secret', 'days': {'2026-01-02': {'claude': [1, 2, 3], 'other': [1, 1, 1], 'codex': [1, 2],
                 'mistral': [True, 1, 1], 'cursor': [-1, 1, 1], 'google': ['1', 1, 1]}, '2025-12-31': {'claude': [1, 1, 1]},
                 '2026-1-3': {'claude': [1, 1, 1]}, 'secret': {'claude': [1, 1, 1]}, '2026-01-04': {'claude': [0, 0, 0]}}}
        self.assertEqual(bridge.token_days(messy, now), good)
        for wrong in (None, [], {**good, 'days': []}, {**good, 'since': 'x'}, {**good, 'at': now + 10**7}, {**good, 'at': 5}):
            self.assertIsNone(bridge.token_days(wrong, now))
        everyone = {k: [1, 2, 3] for k in bridge.SOURCES}            # these two are counted from Orchestra's own calls
        self.assertEqual(set(bridge.token_days({**good, 'before': everyone}, now, ('claude', 'codex', 'mistral', 'copilot'))['before']),
                         {'cursor', 'google'})
        full = {**good, 'since': '2025-01-01', 'days': {(date(2025, 1, 1) + timedelta(days=n)).isoformat():
                {k: [10**9 + 7] * 3 for k in bridge.SOURCES} for n in range(500)}}
        kept = bridge.token_days(full, now)
        self.assertEqual((len(kept['days']), max(kept['days'])), (400, max(full['days'])))
        self.assertLess(len(json.dumps(kept)), 200 * 1024)           # the file may have 256 KB

    def test_a_ledger_that_cannot_be_read(self):
        self.put(self.LOG, claude('m1', 1, 1))
        path = self.put('AppData/Roaming/Test Orchestra/pixel-office/office.sqlite', 'not a database' * 100)
        self.assertEqual(self.today(), (11, 0, 1))
        path.unlink()
        sqlite3.connect(path).close()                        # another version's: no such table
        self.assertEqual(self.today(), (11, 0, 1))

    def test_no_logs_and_a_damaged_file(self):
        self.store.read()
        self.assertEqual(self.store.days, {})
        self.put(self.LOG, claude('m1', 1, 1))
        self.store.path.write_bytes(b'not a database' * 100)
        self.assertEqual(token_usage.work(self.store.path), 0)
        self.assertEqual(self.today(), (11, 0, 1))

    def test_a_damaged_database_is_set_aside(self):
        self.put(self.LOG, claude('m1', 1, 1))
        path = self.home / 'clawus-tokens.db'
        old = self.put('clawus-tokens-damaged-20260101-000000.db', 'old')
        old_journal = self.put(old.name + '-journal', 'old')
        path.write_bytes(b'not a database' * 100)
        logged = []
        with patch.object(collectors, '_dbg', logged.append):
            self.assertEqual(token_usage.work(str(path)), 0)
        [copy] = self.home.glob('clawus-tokens-damaged-*')
        self.assertRegex(copy.name, r'^clawus-tokens-damaged-\d{8}-\d{6}\.db$')
        self.assertEqual(copy.read_bytes(), b'not a database' * 100)
        self.assertFalse(old.exists() or old_journal.exists())
        self.assertEqual(logged, [f'tokens: damaged database kept as {copy.name}'])
        self.store.path = path
        self.assertEqual(self.today(), (11, 0, 1))

    def test_a_database_damaged_in_the_middle_is_set_aside_with_its_journal(self):
        self.put(self.LOG, ''.join(claude(f'm{i}', 1, 1) for i in range(3000)))
        path = self.store.path
        self.assertEqual(token_usage.work(path), 0)
        with open(path, 'r+b') as f:                         # the header stays right
            f.seek(4096 * 4)
            f.write(b'\xff' * (path.stat().st_size - 4096 * 4))
        broken = path.read_bytes()
        rename = Path.rename

        def with_journal(old, new):                          # SQLite itself clears a stray one while it reads
            if old == path:
                self.put('t.db-journal', 'half')
            return rename(old, new)
        with patch.object(Path, 'rename', with_journal):
            self.assertEqual(token_usage.work(path), 0)
        copy, journal = sorted(self.home.glob('t-damaged-*'))
        self.assertEqual((copy.read_bytes(), journal.name, journal.read_text()), (broken, copy.name + '-journal', 'half'))
        self.assertFalse(Path(f'{path}-journal').exists())
        self.assertEqual(self.today(), (33000, 0, 3000))

    def test_a_damaged_database_that_cannot_be_renamed_stays(self):
        old = self.put('t-damaged-20260101-000000.db', 'old')
        self.store.path.write_bytes(b'not a database' * 100)
        logged = []
        with patch.object(Path, 'rename', side_effect=PermissionError(13, 'in use')), \
                patch.object(collectors, '_dbg', logged.append):
            self.assertEqual(token_usage.work(self.store.path), 1)
        self.assertEqual(logged, ['tokens failed: PermissionError'])
        self.assertEqual(self.store.path.read_bytes(), b'not a database' * 100)
        self.assertTrue(old.exists())

    def test_the_counting_process(self):
        self.put(self.LOG, claude('m1', 1, 1))
        store = token_usage.Store(self.home / 'own.db')
        with patch.dict(os.environ, {'USERPROFILE': str(self.home), 'HOME': str(self.home)}):
            store.start()
            store.start()                                    # one at a time
            end = time.time() + 180                          # a busy computer starts the process slowly
            while store.progress is not None and time.time() < end:
                time.sleep(.02)
        self.assertFalse(store.failed)
        self.assertEqual((store.days[TODAY]['claude'], store.version), ((11, 0, 1), 1))
        again = token_usage.Store(store.path)                # after a restart the last result is there at once
        again._look(store.path)
        self.assertEqual(again.days, store.days)

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_no_count_when_clawus_has_ended_already(self):
        gone = subprocess.Popen([sys.executable, '-c', ''])
        gone.wait()
        with patch.object(token_usage, 'Counter') as counter, patch.object(collectors, '_dbg') as logged, \
                patch.object(os, '_exit') as end:            # it would end the tests too
            for pid in (gone.pid, 0x7FFFFFFC):               # still known to Windows by our handle; not known
                self.assertEqual(token_usage.work(self.store.path, pid), 1)
        end.assert_not_called()
        counter.assert_not_called()
        logged.assert_not_called()

    def test_a_process_that_cannot_start(self):
        store = token_usage.Store(self.home / 'own.db')
        with patch.object(token_usage, 'command', return_value=[str(self.home / 'nothing.exe')]):
            store.start()
            while store.progress is not None:
                time.sleep(.01)
        self.assertTrue(store.failed)

    def test_only_numbers_are_kept(self):
        self.put(self.LOG, claude('secret-id', 1, 1))
        self.store.read()
        self.assertNotIn(b'secret', self.store.path.read_bytes())
        self.assertNotIn(b'jsonl', self.store.path.read_bytes())


class Spans(unittest.TestCase):
    def test_long_times_get_a_bar_per_week_or_four_weeks(self):
        self.assertEqual([token_chart.bar_days(n) for n in (7, 60, 92, 93, 644, 645)], [1, 1, 1, 7, 7, 28])
        self.assertEqual(token_chart.together([(1, 2)] * 5, 2), [(2, 4), (2, 4), (1, 2)])


class Models(Home):
    def test_lists_kept_in_files(self):
        self.put('.codex/models_cache.json', json.dumps({'models': [{'slug': 'gpt-a'}, {'slug': 'b', 'visibility': 'hide'}]}))
        self.put('.vibe/model_catalog_cache.json', json.dumps({
            'x': {'stored_at_timestamp': 1, 'payload': {'models': [{'id': 'old'}]}},
            'y': {'stored_at_timestamp': 2, 'payload': {'models': [{'id': 'new'}]}}}))
        self.put('.claude/projects/p/a.jsonl', claude('m', 1, 1).replace('"model": ', '"model":'))
        self.assertEqual((model_list.codex(), model_list.mistral(), model_list.claude()), (['gpt-a'], ['new'], ['claude-x-1']))

    def test_lists_a_program_prints(self):
        with patch.object(model_list, '_ask', return_value='gemini-a\tGemini A\nNote: text\n'):
            self.assertEqual(model_list.google(), ['gemini-a'])
        text = 'logged in with cursor.com\n  - default\n  * grok-1 (current)\n'
        with patch.object(model_list, '_ask', return_value=text):
            self.assertEqual(model_list.cursor(), ['grok-1'])
        with patch.object(model_list, '_ask', return_value='  - other\n'):
            self.assertEqual(model_list.cursor(), [])

    def test_reading_is_spaced_out_and_leaves_out_what_is_off(self):
        calls = []
        readers = {'google': lambda: calls.append('g') or ['a'], 'codex': lambda: 1 / 0 if False else ['c']}
        with patch.object(model_list, 'READERS', readers), patch.object(model_list, '_known', {}), \
                patch.object(model_list, '_asked', {}):
            self.assertEqual(set(model_list.read({})), {'google', 'codex'})
            self.assertEqual(set(model_list.read({'google': False})), {'codex'})
            self.assertEqual(calls, ['g'])

    def test_the_feed_carries_names_only_and_keeps_the_limits(self):
        path = self.home / 'o.json'
        now = int(time.time() * 1000)
        limits = {'claude_remote': {'week': {'pct': 20, 'period': 'week', 'label': 'Fable'}}}
        self.assertIsNone(bridge.publish_models({'claude': {}}, path))
        bridge.publish(bridge.make_snapshot(limits), path)
        before = bridge.read_json(path)['providers']
        bridge.publish_models({k: {'at': now, 'from': 'list', 'ids': ['ok-1', 'ok-1', 'C:/x y', 3]}
                               for k in ('claude', 'codex')}, path)
        after = bridge.read_json(path)['providers']
        self.assertEqual(after['claude']['models'], {'at': now, 'from': 'list', 'ids': ['ok-1']})
        self.assertEqual(after['claude']['windows'], before['claude']['windows'])
        bridge.publish(bridge.make_snapshot(limits), path)              # the next limits do not drop them
        self.assertEqual(bridge.read_json(path)['providers']['claude']['models']['ids'], ['ok-1'])
        for status, kept in (('disabled', False), ('signed_out', False), ('managed_login', True)):
            clean = bridge.sanitize(dict(bridge.read_json(path), providers={
                'cursor': {'status': status, 'windows': [], 'models': after['claude']['models']}}))
            self.assertEqual('models' in clean['providers']['cursor'], kept, status)


class Chart(unittest.TestCase):
    def test_numbers(self):
        self.addCleanup(language.use, 'en')
        for n, text in ((0, '0'), (999, '999'), (1250, '1.2K'), (999_499, '999K'), (999_500, '1M'), (12_345_678, '12.3M'),
                        (999_499_999, '999M'), (1_142_933_651, '1.1B'),
                        (115_715_000_000, '116B')):
            self.assertEqual(token_chart.number(n), text)
        language.use('tr')
        self.assertEqual(token_chart.number(12_345_678), '12,3M')

    def test_axis_has_two_to_five_lines(self):
        for top in (1, 7, 99, 101, 26_000, 62_804_862, 3_999_999_999):
            step = token_chart.axis_step(top)
            self.assertLessEqual(top // step, 5)
            self.assertTrue(top < 3 or top // step >= 2, top)

    def test_the_colours_stay_apart_in_every_theme_and_filter(self):
        eye = test_widget.Colors()
        for theme in widget.THEMES:
            for cf in widget.FILTERS:
                C = widget.theme_colors(theme, cf)
                colors = widget.chart_colors(C, cf)
                self.assertEqual(list(colors), list(token_chart.NAMES))
                for a, b in colors.values():                                   # input and output of one service
                    for x, y in ((a, b), (b, C['card'])):
                        self.assertGreaterEqual(widget.contrast(x, y), 1.7, (theme, cf))
                    self.assertGreaterEqual(widget.contrast(a, C['card']), 2.6, (theme, cf))
                inks = [pair[0] for pair in colors.values()]
                weak = {'Weak green': 'deutan', 'Weak red': 'protan', 'Weak blue': 'tritan'}
                kinds, least = (((None,), 8) if cf == 'Grayscale' else ((None, weak[cf]), 16) if cf in weak else
                                ((None, 'deutan', 'protan', 'tritan'), 16 if cf == 'High contrast' else 8))
                for kind in kinds:
                    seen = [eye._seen(c, kind) for c in inks]
                    for x, y in itertools.combinations(range(len(inks)), 2):
                        gap = sum((p - q) ** 2 for p, q in zip(seen[x], seen[y])) ** .5
                        # eight colours are too many for a weak eye: the last three may come a little closer
                        self.assertGreaterEqual(gap, least if y < 5 else {'Grayscale': 4.4}.get(cf, 12.5 if cf in weak else 13 if y == 7 and least == 16 else least), (theme, cf, kind, inks[x], inks[y]))

    def test_every_filter_shows_in_the_chart(self):
        for theme in widget.THEMES:
            looks = {cf: tuple(widget.chart_colors(widget.theme_colors(theme, cf), cf).values()) for cf in widget.FILTERS}
            self.assertEqual(len(set(looks.values())), len(looks), theme)
            for cf in widget.FILTERS:
                if cf != 'Off':
                    self.assertGreaterEqual(sum(a != b for a, b in zip(looks[cf], looks['Off'])), 4, (theme, cf))

    def test_parts_of_a_bar(self):
        days = {'2026-01-02': {'codex': (10, 20, 30), 'claude': (1, 2, 3)}}
        dates = [date(2026, 1, 1), date(2026, 1, 2)]
        self.assertEqual(token_chart.parts(days, dates, 'all'), [(0,) * 8, (4, 40, 0, 0, 0, 0, 0, 0)])
        self.assertEqual(token_chart.parts(days, dates, 'codex'), [(0, 0), (10, 30)])

    def test_totals(self):
        days = {'2026-01-02': {'claude': (1, 2, 3), 'codex': (10, 20, 30)}}
        dates = [date(2026, 1, 1), date(2026, 1, 2)]
        self.assertEqual(token_chart.totals(days, dates, 'all'), [(0, 0, 0), (11, 22, 33)])
        self.assertEqual(token_chart.totals(days, dates, 'codex')[1], (10, 20, 30))
