"""Проверки FirefoxHistory через Run.py на синтетических базах Places."""

import shutil
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


FRAMEWORK = Path(__file__).resolve().parents[1]
SCHEMA = '''
    CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER);
    CREATE TABLE moz_historyvisits (
        id INTEGER PRIMARY KEY, from_visit INTEGER, place_id INTEGER,
        visit_date INTEGER, visit_type INTEGER
    );
'''


class FirefoxHistoryTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix='test-firefox-history-')
        self.addCleanup(temp.cleanup)
        self.case = Path(temp.name)
        self.source = self.case / 'Test Source'
        self.source.mkdir()
        (self.case / 'Logs').mkdir()
        shutil.copyfile(FRAMEWORK / 'Settings.json', self.case / 'Settings.json')
        module = Path('Modules/FirefoxHistory/Parser.py')
        (self.case / module).parent.mkdir(parents=True)
        shutil.copyfile(FRAMEWORK / module, self.case / module)

    def run_framework(self):
        process = subprocess.run(
            [sys.executable, str(FRAMEWORK / 'Run.py'), '--source_folder', self.source.name,
             '--output_name', 'history.sqlite'],
            cwd=self.case, capture_output=True, check=True, timeout=30,
        )
        log = next((self.case / 'Logs').glob('*.log')).read_text(errors='replace')
        return sorted((self.case / 'Cases').glob('*/FirefoxHistory_history.sqlite')), process.stdout, log

    def test_reads_wal_and_preserves_input(self):
        places = self.case / 'places.sqlite'
        profile = self.source / 'profile #2'
        profile.mkdir()
        damaged = self.source / 'damaged'
        damaged.mkdir()
        (damaged / 'places.sqlite').write_bytes(b'damaged database')
        with closing(sqlite3.connect(self.source / 'places.sqlite')) as db:
            db.executescript(SCHEMA)
            db.execute('INSERT INTO moz_places VALUES (4, ?, ?, 1)', ('https://root.test/', 'Root'))
            db.execute('INSERT INTO moz_historyvisits VALUES (1, 0, 4, 1700000000000000, 99)')
            db.commit()

        with closing(sqlite3.connect(places)) as db:
            db.executescript(SCHEMA)
            db.execute('PRAGMA journal_mode = WAL')
            db.execute('PRAGMA wal_autocheckpoint = 0')
            db.execute('INSERT INTO moz_places VALUES (4, ?, ?, 2)', ('https://example.test/', 'A'))
            db.execute('INSERT INTO moz_historyvisits VALUES (1, 0, 4, 1700000000000001, 2)')
            db.commit()
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            db.execute('INSERT INTO moz_historyvisits VALUES (2, 1, 4, 1700000000000042, 9)')
            db.commit()
            for name in ('places.sqlite', 'places.sqlite-wal'):
                shutil.copyfile(self.case / name, profile / name)

        before = {path.name: path.read_bytes() for path in profile.iterdir()}
        outputs, stdout, log = self.run_framework()
        self.assertIn(b'FirefoxHistory_history.sqlite', stdout, log)
        self.assertIn('damaged/places.sqlite', log)
        self.assertIn('profile #2/places.sqlite', log)
        self.assertEqual(len(outputs), 1, log)
        with closing(sqlite3.connect(outputs[0])) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(db.execute('SELECT Profile, VisitId FROM Data ORDER BY ID').fetchall(),
                             [('.', 1), ('profile #2', 1), ('profile #2', 2)])
            self.assertEqual(db.execute('SELECT VisitType, Transition FROM Data WHERE Profile = ?', ('.',)).fetchone(),
                             (99, 'UNKNOWN'))
            event = db.execute('''
                SELECT Profile, DataSource, Timestamp_UTC, DateTime_UTC, DateTime_Local,
                       TimeZoneOffset, URL, Transition, ReferrerURL
                FROM Data WHERE VisitId = 2
            ''').fetchone()
            self.assertEqual(event, (
                'profile #2', 'profile #2/places.sqlite', 1700000000000042,
                '2023-11-14 22:13:20.000042+00:00', '2023-11-15 03:13:20.000042+05:00',
                300, 'https://example.test/', 'RELOAD', 'https://example.test/',
            ))
            self.assertEqual(db.execute('SELECT Value FROM Info WHERE Key = ?', ('Name',)).fetchone(),
                             ('FirefoxHistory',))
        self.assertEqual({path.name: path.read_bytes() for path in profile.iterdir()}, before)

    def test_creates_output_for_empty_places_database(self):
        with closing(sqlite3.connect(self.source / 'places.sqlite')) as db:
            db.executescript(SCHEMA)
        outputs, _, log = self.run_framework()
        self.assertEqual(len(outputs), 1, log)
        with closing(sqlite3.connect(outputs[0])) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM Data').fetchone(), (0,))
            self.assertIn(('VisitId',), db.execute('SELECT Name FROM Headers').fetchall())

    def test_skips_source_without_places(self):
        outputs, _, log = self.run_framework()
        self.assertEqual(outputs, [])
        self.assertIn('WARNING', log)

    def test_launcher_reads_exclusively_locked_wal(self):
        for name in ('Common', 'Interfaces'):
            shutil.copytree(FRAMEWORK / name, self.case / name, ignore=shutil.ignore_patterns('__pycache__'))
        for name in ('Run.py', 'run_firefox_history.py'):
            shutil.copyfile(FRAMEWORK / name, self.case / name)
        unrelated = self.case / 'Modules' / 'Unrelated'
        unrelated.mkdir()
        (unrelated / 'Parser.py').write_text("raise AssertionError('unexpected module')")

        with closing(sqlite3.connect(self.source / 'places.sqlite')) as writer:
            writer.execute('PRAGMA locking_mode=EXCLUSIVE')
            writer.execute('PRAGMA journal_mode=WAL')
            writer.executescript(SCHEMA)
            writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            writer.execute("INSERT INTO moz_places VALUES (1, 'https://test.invalid/', 'Test', 1)")
            writer.execute('INSERT INTO moz_historyvisits VALUES (1, 0, 1, 1700000000000042, 1)')
            writer.commit()
            writer.execute('INSERT INTO moz_historyvisits VALUES (2, 1, 1, 1700000000000050, 9)')
            proc = subprocess.run(
                [sys.executable, str(self.case / 'run_firefox_history.py'), '--profile', str(self.source)],
                cwd=self.case, capture_output=True, timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
        output, = (self.case / 'Cases').glob('*/FirefoxHistory_history-*.sqlite')
        with closing(sqlite3.connect(output)) as db:
            self.assertEqual(db.execute('SELECT VisitId FROM Data').fetchall(), [(1,)])
