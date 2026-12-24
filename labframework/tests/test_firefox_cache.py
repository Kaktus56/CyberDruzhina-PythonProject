"""Проверки FirefoxCache через Run.py на синтетических записях cache2/entries."""

import hashlib
import json
import shutil
import sqlite3
import struct
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

FRAMEWORK = Path(__file__).resolve().parents[1]


def build_cache2_entry(
    body: bytes,
    key: str,
    *,
    fetch_count: int = 1,
    last_fetched: int = 1700000000,
    last_modified: int = 1699999000,
    expiration: int = 1700086400,
) -> tuple[str, bytes]:
    key_bytes = key.encode('utf-8') + b'\x00'
    header = struct.pack(
        '>IIIIIIII',
        2,
        fetch_count,
        last_fetched,
        last_modified,
        100,
        expiration,
        len(key_bytes),
        0,
    )
    meta_blob = header + key_bytes
    meta_offset = len(body)
    payload = body + meta_blob + struct.pack('>I', meta_offset)
    entry_hash = hashlib.sha1(key.encode('utf-8')).hexdigest()
    return entry_hash, payload


class FirefoxCacheTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix='test-firefox-cache-')
        self.addCleanup(temp.cleanup)
        self.case = Path(temp.name)
        self.source = self.case / 'Test Source'
        self.source.mkdir()
        (self.case / 'Logs').mkdir()
        shutil.copyfile(FRAMEWORK / 'Settings.json', self.case / 'Settings.json')

        module_dir = Path('Modules/FirefoxCache')
        (self.case / module_dir).mkdir(parents=True)
        for fname in ('Parser.py', 'Cache2Format.py'):
            shutil.copyfile(FRAMEWORK / module_dir / fname, self.case / module_dir / fname)

    def run_framework(self, *extra_args: str):
        cmd = [
            sys.executable,
            str(FRAMEWORK / 'Run.py'),
            '--source_folder',
            self.source.name,
            '--output_name',
            'cache.sqlite',
            *extra_args,
        ]
        process = subprocess.run(cmd, cwd=self.case, capture_output=True, check=True, timeout=30)
        log = next((self.case / 'Logs').glob('*.log')).read_text(errors='replace')
        outputs = sorted((self.case / 'Cases').glob('*/FirefoxCache_cache.sqlite'))
        return outputs, process.stdout, log

    def test_parses_entries_and_preserves_input(self):
        profile = self.source / 'profile #1'
        entries = profile / 'cache2' / 'entries'
        entries.mkdir(parents=True)

        entry_hash, payload = build_cache2_entry(
            b'{"ok":true}',
            ':https://example.test/api',
            fetch_count=3,
        )
        (entries / entry_hash).write_bytes(payload)
        (entries / '0000').write_bytes(b'short')
        (entries / 'not_a_hash_file.txt').write_bytes(b'ignored')

        before = {p.name: p.read_bytes() for p in entries.iterdir()}
        outputs, stdout, log = self.run_framework()
        self.assertIn(b'FirefoxCache_cache.sqlite', stdout, log)
        self.assertEqual(len(outputs), 1, log)

        with closing(sqlite3.connect(outputs[0])) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            rows = db.execute(
                'SELECT Profile, EntryHash, Url, BodySize, FetchCount FROM Data'
            ).fetchall()
            self.assertEqual(
                rows,
                [('profile #1', entry_hash.upper(), 'https://example.test/api', len(b'{"ok":true}'), 3)],
            )
        self.assertEqual({p.name: p.read_bytes() for p in entries.iterdir()}, before)

    def test_selected_module_without_site_packages(self):
        profile = self.source / 'empty.default'
        (profile / 'cache2' / 'entries').mkdir(parents=True)
        proc = subprocess.run(
            [
                sys.executable,
                '-S',
                str(FRAMEWORK / 'Run.py'),
                '--module',
                'FirefoxCache',
                '--source_folder',
                self.source.name,
                '--output_name',
                'case.sqlite',
            ],
            cwd=self.case,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output, = (self.case / 'Cases').glob('*/FirefoxCache_case.sqlite')
        with closing(sqlite3.connect(output)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM Data').fetchone(), (0,))

    def test_default_module_uses_synthetic_home_without_site_packages(self):
        config = self.case / 'Settings.json'
        settings = json.loads(config.read_text(encoding='utf-8'))
        settings['DefaultModule'] = 'FirefoxCache'
        config.write_text(json.dumps(settings), encoding='utf-8')

        entries = self.case / '.cache' / 'mozilla' / 'firefox' / 'test.default' / 'cache2' / 'entries'
        entries.mkdir(parents=True)
        entry_hash, payload = build_cache2_entry(b'body', 'https://home.test/')
        (entries / entry_hash).write_bytes(payload)

        runner = """
import os, runpy, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(sys.argv[1]).parent))
sys.argv = sys.argv[1:]
os.environ.pop('XDG_CACHE_HOME', None)
os.environ.pop('LOCALAPPDATA', None)
with patch.object(Path, 'home', return_value=Path.cwd()):
    runpy.run_path(sys.argv[0], run_name='__main__')
"""
        proc = subprocess.run(
            [sys.executable, '-S', '-c', runner, str(FRAMEWORK / 'Run.py')],
            cwd=self.case,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output, = (self.case / 'Cases').glob('*/FirefoxCache_cache-*.sqlite')
        with closing(sqlite3.connect(output)) as db:
            self.assertEqual(db.execute('SELECT Url FROM Data').fetchall(), [('https://home.test/',)])