from pathlib import Path
from tempfile import TemporaryDirectory
import json
import time
import unittest
from unittest.mock import patch, Mock

import collectors
import office_bridge as bridge


class BundledReaderTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.original = self.root / 'office-usage-v1.json'
        for hook in [patch('office_bridge.target', return_value=self.original),
                     patch('office_bridge.local_codex', return_value=None)]:
            hook.start()
            self.addCleanup(hook.stop)
        self.mocks = []
        for name in ['cursor_usage', 'antigravity_usage', 'mistral_usage']:
            mock = Mock(return_value=None)
            hook = patch.object(collectors, name, mock)
            hook.start()
            self.addCleanup(hook.stop)
            self.mocks.append(mock)

    def test_missing_settings_still_respect_manual_blocked_and_disabled(self):
        providers = {}
        for name in ['cursor', 'google', 'mistral', 'glm', 'grok']:
            providers[name] = {'status': 'blocked' if name == 'cursor' else 'disabled', 'windows': []}
        providers['mistral'] = {'manual': True, 'status': 'ok', 'windows': [{
            'period': 'month', 'scope': 'all', 'source': 'manual', 'used': 25,
            'observed': int(time.time() * 1000) - 370000, 'reset': None}]}
        bridge.publish({'schema': 1, 'providers': providers}, self.original)
        result = bridge.refresh_unmetered(self.root / 'missing')
        self.assertTrue(result['providers']['mistral']['manual'])
        self.assertEqual(result['providers']['mistral']['windows'][0]['used'], 25)
        self.assertEqual(sum(m.call_count for m in self.mocks), 0)

    def test_explicit_folder_supplies_settings_but_no_code(self):
        homes = self.root / 'preferences'
        homes.mkdir()
        (homes / 'settings.json').write_text(json.dumps({'services': {
            n: {'enabled': False} for n in ('antigravity', 'cursor', 'grok', 'mistral', 'glm')}}), 'utf-8')
        (homes / 'office_bridge.py').write_text('raise RuntimeError("untrusted")', 'utf-8')
        result = bridge.refresh_unmetered(homes)
        self.assertEqual(sum(m.call_count for m in self.mocks), 0)
        self.assertTrue(all(result['providers'][n]['status'] == 'disabled'
                            for n in ('google', 'cursor', 'mistral')))
        self.assertTrue({'grok', 'glm'}.isdisjoint(result['providers']))

    def test_claude_snapshot_can_be_read_outside_the_module_directory(self):
        (self.root / 'clawus-claude-snapshot.json').write_text(json.dumps({
            'at': time.time(), 'data': {'week': {'pct': 37}}}), 'utf-8')
        result = bridge.read_for_office(self.root)
        self.assertEqual(result['providers']['claude']['windows'][0]['used'], 37)
        self.assertEqual(sum(m.call_count for m in self.mocks), 0)
