# -*- coding: utf-8 -*-
"""
Модульные и интеграционные тесты для модуля FirefoxDownloads.
"""

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

# Добавляем корень labframework в sys.path при запуске из любой директории
_LAB_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _LAB_ROOT not in sys.path:
    sys.path.insert(0, _LAB_ROOT)

import Common.FirefoxRoutines as ff_routines
from Common.Routines import FileContentReader, SQLiteDatabaseInterface
from Interfaces.OutputInterface import SQLiteDBOutputWriter
from Modules.FirefoxDownloads.Parser import Parser, _FirefoxDownloadsParser


class _DummyLog:
    """Заглушка логгера для тестов без записи в Logs/."""

    def __init__(self):
        self.messages = []

    def Info(self, source: str, msg: str) -> None:
        self.messages.append(('INFO', source, msg))

    def Warn(self, source: str, msg: str) -> None:
        self.messages.append(('WARN', source, msg))

    def Error(self, source: str, msg: str) -> None:
        self.messages.append(('ERROR', source, msg))


def _create_empty_places_db(db_path: str) -> None:
    """Создаёт корректную схему places.sqlite без единой загрузки."""
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE moz_places (
            id INTEGER PRIMARY KEY,
            url LONGVARCHAR,
            title LONGVARCHAR,
            rev_host LONGVARCHAR,
            visit_count INTEGER DEFAULT 0,
            hidden INTEGER DEFAULT 0,
            typed INTEGER DEFAULT 0,
            frecency INTEGER DEFAULT -1,
            last_visit_date INTEGER
        );
        CREATE TABLE moz_anno_attributes (
            id INTEGER PRIMARY KEY,
            name VARCHAR(32) UNIQUE NOT NULL
        );
        CREATE TABLE moz_annos (
            id INTEGER PRIMARY KEY,
            place_id INTEGER NOT NULL,
            anno_attribute_id INTEGER,
            content LONGVARCHAR,
            flags INTEGER DEFAULT 0,
            expiration INTEGER DEFAULT 4,
            type INTEGER DEFAULT 3,
            dateAdded INTEGER DEFAULT 0,
            lastModified INTEGER DEFAULT 0
        );
        CREATE TABLE moz_historyvisits (
            id INTEGER PRIMARY KEY,
            from_visit INTEGER,
            place_id INTEGER,
            visit_date INTEGER,
            visit_type INTEGER,
            session INTEGER
        );
        """
    )
    conn.commit()
    conn.close()


def _create_places_db(db_path: str, *, with_wal: bool = False) -> None:
    """Создаёт минимальную синтетическую places.sqlite со всеми сценариями загрузок."""
    _create_empty_places_db(db_path)
    conn = sqlite3.connect(db_path)
    if with_wal:
        conn.execute('PRAGMA journal_mode=WAL;')
    cur = conn.cursor()

    cur.execute("INSERT INTO moz_anno_attributes (id, name) VALUES (1, 'downloads/destinationFileURI');")
    cur.execute("INSERT INTO moz_anno_attributes (id, name) VALUES (2, 'downloads/metaData');")

    # Страница-реферер
    cur.execute(
        "INSERT INTO moz_places (id, url, title) VALUES (10, 'https://example.org/releases', 'Releases');"
    )
    cur.execute(
        "INSERT INTO moz_historyvisits (id, from_visit, place_id, visit_date, visit_type, session) "
        "VALUES (100, 0, 10, 1700000000000000, 1, 1);"
    )

    # 1. Завершённая загрузка (2 строки в moz_annos -> должна собраться в 1 запись!)
    cur.execute(
        "INSERT INTO moz_places (id, url, title) VALUES (1, 'https://cdn.example.org/files/app.tar.gz', 'app.tar.gz');"
    )
    cur.execute(
        "INSERT INTO moz_annos (place_id, anno_attribute_id, content, dateAdded, lastModified) "
        "VALUES (1, 1, 'file:///home/user/Downloads/%D0%BE%D1%82%D1%87%D1%91%D1%82%20(1).tar.gz', 1700000001000000, 1700000005000000);"
    )
    cur.execute(
        "INSERT INTO moz_annos (place_id, anno_attribute_id, content, dateAdded, lastModified) "
        "VALUES (1, 2, ?, 1700000001000000, 1700000005000000);",
        (json.dumps({'state': 1, 'endTime': 1700000005123, 'fileSize': 204800, 'deleted': False}),),
    )
    cur.execute(
        "INSERT INTO moz_historyvisits (id, from_visit, place_id, visit_date, visit_type, session) "
        "VALUES (101, 100, 1, 1700000001000000, 7, 1);"
    )

    # 2. Загрузка с ошибкой / блокировкой
    cur.execute(
        "INSERT INTO moz_places (id, url, title) VALUES (2, 'https://bad.example.com/payload.exe', '');"
    )
    cur.execute(
        "INSERT INTO moz_annos (place_id, anno_attribute_id, content, dateAdded, lastModified) "
        "VALUES (2, 1, 'file:///C:/Users/Ivan/Downloads/payload.exe', 1700000010000000, 1700000012000000);"
    )
    cur.execute(
        "INSERT INTO moz_annos (place_id, anno_attribute_id, content, dateAdded, lastModified) "
        "VALUES (2, 2, ?, 1700000010000000, 1700000012000000);",
        (json.dumps({
            'state': 8,
            'endTime': 1700000012500,
            'fileSize': 0,
            'error': {'becauseBlockedByReputationCheck': True, 'reputationCheckVerdict': 'Malware'},
        }),),
    )

    # 3. Загрузка, удалённая из списка (осталась только в moz_historyvisits с visit_type=7)
    cur.execute(
        "INSERT INTO moz_places (id, url, title) VALUES (3, 'https://example.org/old_archive.zip', 'old_archive.zip');"
    )
    cur.execute(
        "INSERT INTO moz_historyvisits (id, from_visit, place_id, visit_date, visit_type, session) "
        "VALUES (102, 100, 3, 1700000020000000, 7, 1);"
    )

    conn.commit()
    conn.close()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


class TestFirefoxDownloadsNormalization(unittest.TestCase):
    """Unit-тесты функций нормализации."""

    def test_parse_destination_uri_linux_cyrillic(self):
        path, name = _FirefoxDownloadsParser.parse_destination_uri(
            'file:///home/ivan/Downloads/%D1%82%D0%B5%D1%81%D1%82%20%D1%84%D0%B0%D0%B9%D0%BB%20(1).txt'
        )
        self.assertEqual(path, '/home/ivan/Downloads/тест файл (1).txt')
        self.assertEqual(name, 'тест файл (1).txt')

    def test_parse_destination_uri_windows_and_unc(self):
        path, name = _FirefoxDownloadsParser.parse_destination_uri(
            'file:///C:/Users/Ivan/Downloads/setup%20(1).exe'
        )
        self.assertEqual(path, r'C:\Users\Ivan\Downloads\setup (1).exe')
        self.assertEqual(name, 'setup (1).exe')

        unc_path, unc_name = _FirefoxDownloadsParser.parse_destination_uri(
            'file://fileserver/share/report.pdf'
        )
        self.assertEqual(unc_path, '//fileserver/share/report.pdf')
        self.assertEqual(unc_name, 'report.pdf')

    def test_parse_destination_uri_fallback_name(self):
        path, name = _FirefoxDownloadsParser.parse_destination_uri('', 'archive.zip')
        self.assertEqual(path, 'archive.zip')
        self.assertEqual(name, 'archive.zip')

    def test_extract_domain_including_blob(self):
        self.assertEqual(
            _FirefoxDownloadsParser.extract_domain('https://cdn.example.org:8443/a.zip'),
            'cdn.example.org:8443',
        )
        self.assertEqual(
            _FirefoxDownloadsParser.extract_domain('blob:https://app.example.com/1234-5678'),
            'app.example.com',
        )

    def test_unixms_to_datetime(self):
        dt = _FirefoxDownloadsParser.unixms_to_datetime(1700000005123)
        self.assertIsNotNone(dt)
        self.assertEqual(dt.microsecond, 123000)
        self.assertIsNone(_FirefoxDownloadsParser.unixms_to_datetime(0))
        self.assertIsNone(_FirefoxDownloadsParser.unixms_to_datetime('bad'))

    def test_parse_metadata_and_state(self):
        self.assertEqual(_FirefoxDownloadsParser.parse_metadata('not-json'), {})
        self.assertEqual(_FirefoxDownloadsParser.normalize_state(1), (1, 'Finished'))
        self.assertEqual(_FirefoxDownloadsParser.normalize_state(3), (3, 'Canceled'))
        self.assertEqual(
            _FirefoxDownloadsParser.normalize_state(None, from_history_only=True),
            (-1, 'Unknown (History visit only)'),
        )


class TestFirefoxDownloadsIntegration(unittest.TestCase):
    """Интеграционные тесты через SQLiteDatabaseInterface и SQLiteDBOutputWriter."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix='ff_dl_test_')
        self.source_dir = os.path.join(self.test_dir, 'Source')
        self.temp_dir = os.path.join(self.test_dir, 'Temp')
        self.case_dir = os.path.join(self.test_dir, 'Cases')
        os.makedirs(self.source_dir, exist_ok=True)
        os.makedirs(self.temp_dir, exist_ok=True)
        os.makedirs(self.case_dir, exist_ok=True)
        self.log = _DummyLog()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _run_parser(self, storage_dir: str, out_name: str = 'FirefoxDownloads_test.sqlite') -> str:
        case_name = '2026_test_case'
        db_path = os.path.join(self.case_dir, case_name, out_name)
        os.makedirs(os.path.dirname(db_path), exist_ok=True)

        db_conn = SQLiteDatabaseInterface(db_path, self.log, 'FirefoxDownloads', True)
        writer = SQLiteDBOutputWriter(
            {
                'DBNAME': out_name,
                'CASENAME': case_name,
                'CASEFOLDER': self.case_dir,
                'MODULENAME': 'FirefoxDownloads',
            }
        )
        writer.SetDBConnection(db_conn)

        params = {
            'TEMP': self.temp_dir,
            'LOG': self.log,
            'CASEFOLDER': self.case_dir,
            'CASENAME': case_name,
            'STORAGE': storage_dir,
            'MODULENAME': 'FirefoxDownloads',
            'FILECONTENTREADER': FileContentReader(),
            'DBCONNECTION': db_conn,
            'OUTPUTWRITER': writer,
            'UIREDRAW': None,
        }

        parser = Parser(params)
        result = asyncio.run(parser.Start())
        self.assertEqual(result, {'FirefoxDownloads': out_name})
        return db_path

    def test_synthetic_multi_profile_and_cleared_history(self):
        p1 = os.path.join(self.source_dir, 'profile_alpha')
        p2 = os.path.join(self.source_dir, 'profile_beta')
        os.makedirs(p1)
        os.makedirs(p2)
        _create_places_db(os.path.join(p1, 'places.sqlite'), with_wal=False)
        _create_places_db(os.path.join(p2, 'places.sqlite'), with_wal=True)

        out_db = self._run_parser(self.source_dir)
        self.assertTrue(os.path.isfile(out_db))

        conn = sqlite3.connect(out_db)
        rows = conn.execute(
            'SELECT Profile, FileName, TargetPath, Domain, ReferrerURL, FileSize, State, Deleted, Error, ArtifactSource '
            'FROM Data ORDER BY ID ASC;'
        ).fetchall()
        headers_count = conn.execute('SELECT count(*) FROM Headers;').fetchone()[0]
        info_dict = dict(conn.execute('SELECT Key, Value FROM Info;').fetchall())
        conn.close()

        # По 3 записи на каждый из 2 профилей = 6 записей (без дублей из-за 2 строк moz_annos)
        self.assertEqual(len(rows), 6)
        self.assertEqual(headers_count, 20)
        self.assertEqual(info_dict.get('Name'), 'FirefoxDownloads')

        first = rows[0]
        self.assertEqual(first[0], 'profile_alpha')
        self.assertEqual(first[1], 'отчёт (1).tar.gz')
        self.assertEqual(first[2], '/home/user/Downloads/отчёт (1).tar.gz')
        self.assertEqual(first[3], 'cdn.example.org')
        self.assertEqual(first[4], 'https://example.org/releases')
        self.assertEqual(first[5], 204800)
        self.assertEqual(first[6], 'Finished')
        self.assertEqual(first[7], 'False')
        self.assertEqual(first[9], 'moz_annos')

        second = rows[1]
        self.assertEqual(second[6], 'Blocked (Dirty/Malware)')
        self.assertIn('Malware', second[8])

        third = rows[2]
        self.assertEqual(third[6], 'Unknown (History visit only)')
        self.assertEqual(third[9], 'moz_historyvisits')

    def test_copy_error_on_changing_db_continues_other_profiles(self):
        p_locked = os.path.join(self.source_dir, 'profile_a_locked')
        p_valid = os.path.join(self.source_dir, 'profile_b_valid')
        os.makedirs(p_locked)
        os.makedirs(p_valid)
        _create_places_db(os.path.join(p_locked, 'places.sqlite'))
        _create_places_db(os.path.join(p_valid, 'places.sqlite'))

        orig_copy = ff_routines._copy_stable_database

        def flaky_copy(database, directory):
            if database.parent.name == 'profile_a_locked':
                raise OSError('База менялась при копировании. Закройте Firefox и повторите запуск.')
            return orig_copy(database, directory)

        with patch('Common.FirefoxRoutines._copy_stable_database', side_effect=flaky_copy):
            out_db = self._run_parser(self.source_dir)

        self.assertTrue(os.path.isfile(out_db))
        conn = sqlite3.connect(out_db)
        rows = conn.execute('SELECT Profile, FileName FROM Data ORDER BY ID ASC;').fetchall()
        conn.close()

        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r[0] == 'profile_b_valid' for r in rows))
        self.assertTrue(any(level == 'WARN' for level, _, _ in self.log.messages))

    def test_corrupted_db_in_one_profile_continues_other_profiles(self):
        p_corrupt = os.path.join(self.source_dir, 'profile_a_corrupt')
        p_valid = os.path.join(self.source_dir, 'profile_b_valid')
        os.makedirs(p_corrupt)
        os.makedirs(p_valid)
        with open(os.path.join(p_corrupt, 'places.sqlite'), 'wb') as f:
            f.write(b'not a valid sqlite database')
        _create_places_db(os.path.join(p_valid, 'places.sqlite'))

        out_db = self._run_parser(self.source_dir)
        self.assertTrue(os.path.isfile(out_db))

        conn = sqlite3.connect(out_db)
        rows = conn.execute('SELECT Profile FROM Data ORDER BY ID ASC;').fetchall()
        conn.close()

        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r[0] == 'profile_b_valid' for r in rows))
        self.assertTrue(any(level == 'WARN' for level, _, _ in self.log.messages))

    def test_missing_places_and_empty_places_do_not_fail(self):
        p_cookies_only = os.path.join(self.source_dir, 'profile_a_cookies_only')
        p_empty = os.path.join(self.source_dir, 'profile_b_empty')
        p_valid = os.path.join(self.source_dir, 'profile_c_valid')
        os.makedirs(p_cookies_only)
        os.makedirs(p_empty)
        os.makedirs(p_valid)

        with open(os.path.join(p_cookies_only, 'cookies.sqlite'), 'wb') as f:
            f.write(b'')
        _create_empty_places_db(os.path.join(p_empty, 'places.sqlite'))
        _create_places_db(os.path.join(p_valid, 'places.sqlite'))

        out_db = self._run_parser(self.source_dir)
        self.assertTrue(os.path.isfile(out_db))

        conn = sqlite3.connect(out_db)
        rows = conn.execute('SELECT Profile FROM Data ORDER BY ID ASC;').fetchall()
        conn.close()

        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r[0] == 'profile_c_valid' for r in rows))

    def test_source_files_unchanged_after_processing(self):
        p_imm = os.path.join(self.source_dir, 'profile_immutable')
        os.makedirs(p_imm)
        places_file = os.path.join(p_imm, 'places.sqlite')
        _create_places_db(places_file, with_wal=True)

        before_files = sorted(os.listdir(p_imm))
        before_hashes = {name: _sha256_file(os.path.join(p_imm, name)) for name in before_files}

        self._run_parser(self.source_dir)

        after_files = sorted(os.listdir(p_imm))
        after_hashes = {name: _sha256_file(os.path.join(p_imm, name)) for name in after_files}

        self.assertEqual(before_files, after_files)
        self.assertEqual(before_hashes, after_hashes)

    def test_real_fixture_profile_if_present(self):
        fixtures_dir = os.path.join(_LAB_ROOT, 'tests', 'fixtures')
        real_places = os.path.join(fixtures_dir, 'profile_test', 'places.sqlite')
        if not os.path.isfile(real_places):
            self.skipTest('Фикстура tests/fixtures/profile_test/places.sqlite не найдена')

        out_db = self._run_parser(fixtures_dir, 'FirefoxDownloads_real.sqlite')
        self.assertTrue(os.path.isfile(out_db))

        conn = sqlite3.connect(out_db)
        rows = conn.execute(
            'SELECT Profile, FileName, TargetPath, URL, FileSize, State, StateCode, DateTime_UTC, EndDateTime_UTC, ArtifactSource '
            'FROM Data ORDER BY ID ASC;'
        ).fetchall()
        conn.close()

        print(f'\n[REAL FIXTURE] Извлечено записей: {len(rows)}')
        for r in rows:
            print(' ', r)

        self.assertGreater(len(rows), 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)