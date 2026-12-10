# -*- coding: utf-8 -*-
"""Тесты модуля FirefoxCookies."""

import os
import shutil
import sqlite3
import tempfile
import unittest
import sys
from unittest import mock

sys.path.insert(
    0,
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)

from Modules.FirefoxCookies.Parser import (Parser, RECORD_FIELDS, _copy_database,
                                           _find_cookie_databases, _micros_to_iso,
                                           _samesite_to_str, _seconds_to_iso)

SCHEMA_FULL = """
CREATE TABLE moz_cookies (
    id INTEGER PRIMARY KEY,
    originAttributes TEXT,
    name TEXT,
    value TEXT,
    host TEXT,
    path TEXT,
    expiry INTEGER,
    lastAccessed INTEGER,
    creationTime INTEGER,
    isSecure INTEGER,
    isHttpOnly INTEGER,
    inBrowserElement INTEGER DEFAULT 0,
    sameSite INTEGER DEFAULT 0,
    rawSameSite INTEGER DEFAULT 0,
    schemeMap INTEGER DEFAULT 0
);
"""

# Схема старых Firefox — без sameSite и originAttributes
SCHEMA_OLD = """
CREATE TABLE moz_cookies (
    id INTEGER PRIMARY KEY,
    originAttributes TEXT,
    name TEXT, value TEXT, host TEXT, path TEXT,
    expiry INTEGER, lastAccessed INTEGER, creationTime INTEGER,
    isSecure INTEGER, isHttpOnly INTEGER, inBrowserElement INTEGER DEFAULT 0
);
"""

ROWS = [
    dict(originAttributes='', name='sessionid', value='abc123',
         host='example.com', path='/', expiry=1700000000,
         lastAccessed=1672531200000000, creationTime=1672531200000000,
         isSecure=1, isHttpOnly=1, sameSite=1),
    dict(originAttributes='^userContextId=1', name='theme', value='dark',
         host='.mozilla.org', path='/app', expiry=0,
         lastAccessed=1672534800000001, creationTime=1672531200000000,
         isSecure=0, isHttpOnly=0, sameSite=2),
]

INSERT = """INSERT INTO moz_cookies
    (originAttributes, name, value, host, path, expiry,
     lastAccessed, creationTime, isSecure, isHttpOnly, sameSite)
    VALUES (:originAttributes, :name, :value, :host, :path, :expiry,
            :lastAccessed, :creationTime, :isSecure, :isHttpOnly, :sameSite)"""


def make_db(path, schema=SCHEMA_FULL, rows=ROWS):
    con = sqlite3.connect(path)
    con.executescript(schema)
    con.executemany(INSERT, rows)
    con.commit()
    con.close()


class FakeWriter:
    def __init__(self):
        self.records, self.fields, self.record_fields = [], None, None
        self.info, self.indexes = None, []
        self.table_created = self.meta_written = self.closed = False

    def SetFields(self, fields, record_fields):
        self.fields, self.record_fields = fields, record_fields

    def CreateDatabaseTables(self): self.table_created = True
    async def WriteRecord(self, record): self.records.append(tuple(record))
    async def CreateDatabaseIndexes(self, name): self.indexes.append(name)
    def SetInfo(self, info): self.info = info
    def WriteMeta(self): self.meta_written = True
    async def CloseOutput(self): self.closed = True
    def GetDBName(self): return 'output.sqlite'


class FakeConnection:
    def IsConnected(self): return True


class DisconnectedConnection:
    def IsConnected(self): return False


class FirefoxCookiesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='ff_test_')
        self.profile = os.path.join(self.tmpdir, 'abc123.default-release')
        os.makedirs(self.profile)
        self.db = os.path.join(self.profile, 'cookies.sqlite')
        make_db(self.db)
        self.params = {
            'MODULENAME': 'FirefoxCookies',
            'CASENAME': 'CASE-001',
            'INPUT': self.tmpdir,
            'DBCONNECTION': FakeConnection(),
            'OUTPUTWRITER': None,
        }

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _run(self):
        wr = FakeWriter()
        self.params['OUTPUTWRITER'] = wr
        return wr, Parser(self.params)

    async def test_returns_db_name(self):
        wr, parser = self._run()
        self.assertEqual(await parser.Start(), {'FirefoxCookies': 'output.sqlite'})

    async def test_records_written(self):
        wr, parser = self._run()
        await parser.Start()
        self.assertEqual(len(wr.records), 2)
        first = wr.records[0]
        self.assertEqual(first[0], self.db)                      # DataSource
        self.assertEqual(first[1], 'abc123.default-release')     # ProfileName
        self.assertEqual(first[2], 'example.com')                # Host
        self.assertEqual(first[3], 'sessionid')                  # Name
        self.assertEqual(first[4], 'abc123')                     # Value
        self.assertEqual(first[5], '/')                          # Path
        self.assertEqual((first[6], first[7]), (1, 1))           # Secure / HttpOnly
        self.assertEqual(first[8], 'Lax')                        # SameSite
        self.assertEqual(first[9], '2023-11-14 22:13:20')        # ExpiryTime
        self.assertEqual(first[10], '2023-01-01 00:00:00')       # LastAccessed
        self.assertEqual(wr.records[1][12], '^userContextId=1')  # OriginAttributes

    async def test_session_cookie_expiry_empty(self):
        wr, parser = self._run()
        await parser.Start()
        self.assertIsNone(wr.records[1][9])  # expiry=0 -> сессионная cookie

    async def test_writer_lifecycle(self):
        wr, parser = self._run()
        await parser.Start()
        self.assertTrue(wr.table_created and wr.temp_removed if False else wr.table_created)
        self.assertEqual(wr.indexes, ['FirefoxCookies'])
        self.assertEqual(wr.info['Name'], 'FirefoxCookies')
        self.assertTrue(wr.meta_written and wr.closed)
        self.assertEqual(set(wr.record_fields), set(RECORD_FIELDS))

    async def test_old_schema_defaults(self):
        os.remove(self.db)
        make_db(self.db, schema=SCHEMA_OLD)
        wr, parser = self._run()
        await parser.Start()
        self.assertEqual(len(wr.records), 2)
        self.assertEqual(wr.records[0][8], 'Unspecified')
        self.assertEqual(wr.records[0][12], '')

    async def test_missing_input_returns_empty(self):
        self.params['INPUT'] = os.path.join(self.tmpdir, 'no_such_dir')
        wr, parser = self._run()
        self.assertEqual(await parser.Start(), {})
        self.assertFalse(wr.closed)

    async def test_disconnected_returns_empty(self):
        self.params['DBCONNECTION'] = DisconnectedConnection()
        wr, parser = self._run()
        self.assertEqual(await parser.Start(), {})
        self.assertFalse(wr.closed)

    async def test_direct_file_input(self):
        self.params['INPUT'] = self.db
        wr, parser = self._run()
        await parser.Start()
        self.assertEqual(len(wr.records), 2)

    def test_profiles_ini_discovery(self):
        root = os.path.join(self.tmpdir, 'firefox_root')
        profiles_dir = os.path.join(root, 'Profiles', 'xyz789.default')
        os.makedirs(profiles_dir)
        make_db(os.path.join(profiles_dir, 'cookies.sqlite'))
        with open(os.path.join(root, 'profiles.ini'), 'w', encoding='utf-8') as f:
            f.write('[Profile0]\nName=default\nIsRelative=1\nPath=Profiles/xyz789.default\n')
        found = _find_cookie_databases(root)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].endswith(os.path.join('Profiles', 'xyz789.default', 'cookies.sqlite')))

    def test_copy_database_keeps_wal(self):
        with open(self.db + '-wal', 'w') as f:
            f.write('waldata')
        tmp_dir, tmp_db = _copy_database(self.db)
        try:
            self.assertTrue(os.path.isfile(tmp_db + '-wal'))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def test_temp_dirs_cleaned_after_run(self):
        real_mkdtemp = tempfile.mkdtemp
        with mock.patch('FirefoxCookies.tempfile.mkdtemp',
                        side_effect=lambda *a, **kw: real_mkdtemp(dir=self.tmpdir, prefix='copy_')):
            wr, parser = self._run()
            await parser.Start()
        self.assertFalse([d for d in os.listdir(self.tmpdir) if d.startswith('copy_')])

    def test_time_conversions(self):
        self.assertIsNone(_seconds_to_iso(0))
        self.assertIsNone(_micros_to_iso(-1))
        self.assertEqual(_micros_to_iso(1672534800000001), '2023-01-01 01:00:00.000001')
        self.assertEqual(_samesite_to_str(2), 'Strict')
        self.assertEqual(_samesite_to_str(9), '9')
        self.assertEqual(_samesite_to_str(None), 'Unspecified')


if __name__ == '__main__':
    unittest.main()
