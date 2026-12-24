"""The public page: complete in every language, no outside resources, nothing personal."""
import json
import re
import unittest
from pathlib import Path

SITE = Path(__file__).resolve().parents[1] / 'site'
PAGE = (SITE / 'index.html').read_text(encoding='utf-8')
REPO = 'https://github.com/hero-999-dev/ClaWus-Claude-Usage-Widget'


class SiteTests(unittest.TestCase):
    def test_only_the_page_is_published(self):
        self.assertEqual([p.name for p in SITE.iterdir()], ['index.html'])

    def test_every_language_is_complete(self):
        keys = json.loads(re.search(r'var KEYS = (\[.*?\]);', PAGE).group(1))
        text = json.loads(re.search(r'var TEXT = (\{.*?\});\n', PAGE, re.S).group(1))
        self.assertEqual(set(text), set(re.findall(r'<option value="(\w+)"', PAGE)))
        self.assertLessEqual(set(re.findall(r'data-k="(\w+)"', PAGE)), set(keys))
        for lang, lines in text.items():
            self.assertEqual(len(lines), len(keys), lang)
            self.assertTrue(all(lines), lang)
            for key, mark in (('n1', '{u}'), ('n2', '{t}'), ('out', '{h}')):
                self.assertIn(mark, lines[keys.index(key)], lang)

    def test_links(self):
        for url in re.findall(r'(?:href|src)="([^"]+)"', PAGE):
            if url.startswith('#'):
                self.assertIn(f'id="{url[1:]}"', PAGE)
            elif not url.startswith('data:image/png;base64,'):
                self.assertIn(url, (REPO, REPO + '/issues', REPO + '/releases/latest'))

    def test_nothing_personal(self):
        plain = re.sub(r'data:image/png;base64,[\w+/=]+', '', PAGE)
        self.assertIsNone(re.search(r'[a-z]:[\\/]{1,2}(?!/)\w|/(?:Users|home)/|[\w.+-]+@[\w-]+\.\w{2,}|gh[pousr]_\w{15}',
                                    plain.replace('https://', ''), re.I))


if __name__ == '__main__':
    unittest.main()
