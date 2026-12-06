# -*- coding: utf-8 -*-
import asyncio
import json
import os
import sqlite3
import struct
import sys
from pathlib import Path

import pytest

# Чтобы импорты Common / Interfaces / Modules работали при запуске pytest из любого каталога
LAB_DIR = Path(__file__).resolve().parents[1]
if str(LAB_DIR) not in sys.path:
    sys.path.insert(0, str(LAB_DIR))

import types

for _pkg, _attrs in (
    ('regipy', {'registry': types.SimpleNamespace(RegistryHive=object)}),
    ('construct', {'core': object}),
):
    try:
        __import__(_pkg)
    except ImportError:
        sys.modules[_pkg] = types.SimpleNamespace(**_attrs)

from Common.Routines import FileContentReader, SQLiteDatabaseInterface
from Interfaces.OutputInterface import SQLiteDBOutputWriter
from Modules.FirefoxBookmarks.Parser import Parser, _decompress_mozlz4


class _DummyLog:
    def Info(self, *args, **kwargs):
        pass

    def Warn(self, *args, **kwargs):
        pass

    def Error(self, *args, **kwargs):
        pass


def _pack_mozlz4_literals(payload: bytes) -> bytes:
    """Упаковывает байты в валидный формат mozLz40 (raw LZ4 literal block)."""
    n = len(payload)
    out = bytearray(b'mozLz40\x00')
    out.extend(struct.pack('<I', n))
    if n < 15:
        out.append(n << 4)
    else:
        out.append(0xF0)
        rem = n - 15
        while rem >= 255:
            out.append(255)
            rem -= 255
        out.append(rem)
    out.extend(payload)
    return bytes(out)


def _create_sample_profile(profile_dir: Path) -> None:
    """Создаёт синтетический профиль Firefox с places.sqlite и bookmarkbackups/*.jsonlz4."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / 'places.sqlite'

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE moz_places (
            id INTEGER PRIMARY KEY,
            url TEXT,
            title TEXT,
            visit_count INTEGER DEFAULT 0
        );
        CREATE TABLE moz_bookmarks (
            id INTEGER PRIMARY KEY,
            type INTEGER,
            fk INTEGER,
            parent INTEGER,
            position INTEGER,
            title TEXT,
            dateAdded INTEGER,
            lastModified INTEGER,
            guid TEXT
        );
        CREATE TABLE moz_keywords (
            id INTEGER PRIMARY KEY,
            keyword TEXT,
            place_id INTEGER
        );
        CREATE TABLE moz_bookmarks_deleted (
            guid TEXT PRIMARY KEY,
            dateRemoved INTEGER
        );
        """
    )

    # 1700000000000000 мкс = 2023-11-14 22:13:20 UTC
    ts_added = 1700000000000000
    ts_mod = 1700000100000000
    ts_del = 1700000200000000

    cur.execute(
        "INSERT INTO moz_places (id, url, title, visit_count) VALUES (?, ?, ?, ?)",
        (10, 'https://github.com/python', 'Python on GitHub', 7),
    )
    cur.execute(
        "INSERT INTO moz_keywords (id, keyword, place_id) VALUES (?, ?, ?)",
        (1, 'ghpy', 10),
    )

    bookmarks = [
        (1, 2, None, 0, 0, '', ts_added, ts_mod, 'root________'),
        (2, 2, None, 1, 0, 'menu', ts_added, ts_mod, 'menu________'),
        (3, 2, None, 1, 1, 'toolbar', ts_added, ts_mod, 'toolbar_____'),
        (4, 2, None, 1, 2, 'tags', ts_added, ts_mod, 'tags________'),
        (5, 2, None, 3, 0, 'Work', ts_added, ts_mod, 'workfolder01'),
        (6, 1, 10, 5, 0, 'GitHub Python', ts_added, ts_mod, 'bmitem000001'),
        (7, 3, None, 5, 1, '', ts_added, ts_mod, 'sepitem00001'),
        # Тег 'dev' для place_id=10 внутри корня tags________
        (8, 2, None, 4, 0, 'dev', ts_added, ts_mod, 'tagfolder001'),
        (9, 1, 10, 8, 0, None, ts_added, ts_mod, 'taglink00001'),
    ]
    cur.executemany(
        "INSERT INTO moz_bookmarks (id, type, fk, parent, position, title, dateAdded, lastModified, guid) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        bookmarks,
    )
    cur.execute(
        "INSERT INTO moz_bookmarks_deleted (guid, dateRemoved) VALUES (?, ?)",
        ('deleted00001', ts_del),
    )
    conn.commit()
    conn.close()

    # Резервная копия jsonlz4 с одной дополнительной (ранее удалённой) закладкой
    backups_dir = profile_dir / 'bookmarkbackups'
    backups_dir.mkdir(exist_ok=True)
    backup_tree = {
        'guid': 'root________',
        'typeCode': 2,
        'title': '',
        'children': [
            {
                'guid': 'menu________',
                'typeCode': 2,
                'title': 'menu',
                'children': [
                    {
                        'guid': 'backupbm0001',
                        'typeCode': 1,
                        'title': 'Old Docs',
                        'uri': 'https://docs.python.org/3/',
                        'dateAdded': ts_added,
                        'lastModified': ts_mod,
                        'tags': 'docs,python',
                        'keyword': 'pydocs',
                    }
                ],
            }
        ],
    }
    raw_json = json.dumps(backup_tree).encode('utf-8')
    (backups_dir / 'bookmarks-2026-12-06.jsonlz4').write_bytes(
        _pack_mozlz4_literals(raw_json)
    )


def test_decompress_mozlz4_roundtrip():
    sample = b'{"hello": "world", "count": 42}'
    packed = _pack_mozlz4_literals(sample)
    assert _decompress_mozlz4(packed) == sample

    with pytest.raises(ValueError):
        _decompress_mozlz4(b'badheader')


def test_firefox_bookmarks_parser_end_to_end(tmp_path: Path):
    storage_dir = tmp_path / 'Source'
    profile_dir = storage_dir / 'test_profile.default'
    _create_sample_profile(profile_dir)

    temp_dir = tmp_path / 'Temp'
    temp_dir.mkdir()
    case_dir = tmp_path / 'Cases'
    out_db_path = case_dir / 'test_case' / 'FirefoxBookmarks_out.sqlite'

    log = _DummyLog()
    db_conn = SQLiteDatabaseInterface(
        str(out_db_path), log, 'FirefoxBookmarks', True
    )
    wr = SQLiteDBOutputWriter(
        {
            'DBNAME': 'FirefoxBookmarks_out.sqlite',
            'CASENAME': 'test_case',
            'CASEFOLDER': str(case_dir),
            'MODULENAME': 'FirefoxBookmarks',
        }
    )
    wr.SetDBConnection(db_conn)

    params = {
        'STORAGE': str(storage_dir),
        'TEMP': str(temp_dir),
        'LOG': log,
        'CASEFOLDER': str(case_dir),
        'CASENAME': 'test_case',
        'MODULENAME': 'FirefoxBookmarks',
        'FILECONTENTREADER': FileContentReader(),
        'DBCONNECTION': db_conn,
        'OUTPUTWRITER': wr,
        'UIREDRAW': None,
    }

    result = asyncio.run(Parser(params).Start())
    assert result == {'FirefoxBookmarks': 'FirefoxBookmarks_out.sqlite'}
    assert out_db_path.is_file()

    conn = sqlite3.connect(out_db_path)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT * FROM Data ORDER BY ID;").fetchall()]
    headers = [r[0] for r in conn.execute("SELECT Name FROM Headers;").fetchall()]
    conn.close()

    assert 'FolderPath' in headers
    assert 'Tags' in headers

    # Узлы из tags________ и root________ не должны попадать в Data отдельными строками
    guids = {r['GUID'] for r in rows}
    assert 'taglink00001' not in guids
    assert 'root________' not in guids

    bm = next(r for r in rows if r['GUID'] == 'bmitem000001')
    assert bm['ItemType'] == 'Bookmark'
    assert bm['FolderPath'] == 'Панель закладок / Work'
    assert bm['Title'] == 'GitHub Python'
    assert bm['URL'] == 'https://github.com/python'
    assert bm['Domain'] == 'github.com'
    assert bm['Tags'] == 'dev'
    assert bm['Keyword'] == 'ghpy'
    assert bm['VisitCount'] == 7
    assert bm['Status'] == 'Active'
    assert bm['DateTime_UTC'].startswith('2023.11.14 22:13:20')

    deleted = next(r for r in rows if r['GUID'] == 'deleted00001')
    assert deleted['Status'] == 'Deleted'

    backup_bm = next(r for r in rows if r['GUID'] == 'backupbm0001')
    assert backup_bm['Status'] == 'BackupOnly'
    assert backup_bm['FolderPath'] == 'Меню закладок'
    assert backup_bm['Domain'] == 'docs.python.org'
    assert backup_bm['Keyword'] == 'pydocs'