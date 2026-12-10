# -*- coding: utf-8 -*-
"""
Модуль обработки Firefox Cookies
================================

Находит базу cookie-файлов Mozilla Firefox (cookies.sqlite) — по явному пути
к файлу, по каталогу профиля или по каталогу установки Firefox — читает таблицу moz_cookies и сохраняет каждую
cookie отдельной записью в выходную базу через OUTPUTWRITER.

Типичные расположения cookies.sqlite:
    Windows: %APPDATA%\\Mozilla\\Firefox\\Profiles\\<профиль>\\cookies.sqlite
    Linux:   ~/.mozilla/firefox/<профиль>/cookies.sqlite
    macOS:   ~/Library/Application Support/Firefox/Profiles/<профиль>/cookies.sqlite

Особенности формата:
  * lastAccessed и creationTime хранятся в МИКРОСЕКУНДАХ от 01.01.1970 UTC,
    expiry — в секундах. Все три переводятся в ISO-строку (UTC).
  * Браузер держит базу открытой, поэтому перед чтением файл копируется
    во временную папку вместе с cookies.sqlite-wal — так читаются
    и незачищенные транзакции.
  * Значения cookie в cookies.sqlite хранятся открытым текстом.
  * Столбцы sameSite / originAttributes появились в новых версиях схемы;
    при их отсутствии подставляются значения по умолчанию.
"""

import configparser
import datetime
import os
import shutil
import sqlite3
import tempfile
from typing import Dict, Iterator, List, Optional, Tuple

from Common.FirefoxRoutines import FirefoxBaseParser

COOKIES_DB_NAME = 'cookies.sqlite'

# Схема выходной записи: имя поля -> SQL-тип (порядок = порядок колонок в кортеже)
RECORD_FIELDS: Dict[str, str] = {
    'DataSource':       'TEXT',
    'ProfileName':      'TEXT',
    'Host':             'TEXT',
    'Name':             'TEXT',
    'Value':            'TEXT',
    'Path':             'TEXT',
    'IsSecure':         'INTEGER',
    'IsHttpOnly':       'INTEGER',
    'SameSite':         'TEXT',
    'ExpiryTime':       'TEXT',
    'LastAccessed':     'TEXT',
    'CreationTime':     'TEXT',
    'OriginAttributes': 'TEXT',
}

# Человекочитаемые подписи полей: имя -> (подпись, длина, тип, описание)
FIELD_CAPTIONS: Dict[str, tuple] = {
    'DataSource':       ('Источник данных',      230, 'string', 'Путь к разобранному файлу cookies.sqlite'),
    'ProfileName':      ('Профиль Firefox',      100, 'string', 'Имя каталога профиля'),
    'Host':             ('Домен',                255, 'string', 'Хост, установивший cookie'),
    'Name':             ('Имя',                  255, 'string', 'Имя cookie'),
    'Value':            ('Значение',            1024, 'string', 'Значение cookie'),
    'Path':             ('Путь',                 255, 'string', 'Path cookie'),
    'IsSecure':         ('Secure',                 3, 'int',    'Требует защищённого соединения'),
    'IsHttpOnly':       ('HttpOnly',               3, 'int',    'Недоступна из скриптов'),
    'SameSite':         ('SameSite',              12, 'string', 'Unspecified / Lax / Strict / None'),
    'ExpiryTime':       ('Истекает',              25, 'string', 'Срок действия (UTC)'),
    'LastAccessed':     ('Последнее обращение',   25, 'string', 'Время последнего обращения (UTC)'),
    'CreationTime':     ('Создано',               25, 'string', 'Время создания (UTC)'),
    'OriginAttributes': ('OriginAttributes',     128, 'string', 'Контейнер / userContextId Firefox'),
}

# Колонки moz_cookies: имя -> выражение-подстановка, если колонки нет в схеме
_EXPECTED_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ('host',             "''"),
    ('name',             "''"),
    ('value',            "''"),
    ('path',             "''"),
    ('isSecure',         '0'),
    ('isHttpOnly',       '0'),
    ('expiry',           '0'),
    ('lastAccessed',     '0'),
    ('creationTime',     '0'),
    ('sameSite',         '0'),
    ('originAttributes', "''"),
)

# sameSite: 0 = Unspecified, 1 = Lax, 2 = Strict, 3 = None (мэппинг может
# отличаться между версиями схемы Firefox — см. документацию модуля)
_SAMESITE = {0: 'Unspecified', 1: 'Lax', 2: 'Strict', 3: 'None'}


def _seconds_to_iso(seconds) -> Optional[str]:
    """Unix-время в секундах -> ISO-строка UTC (expiry)."""
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return datetime.datetime.fromtimestamp(
        seconds, tz=datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def _micros_to_iso(micros) -> Optional[str]:
    """Unix-время в микросекундах -> ISO-строка UTC (lastAccessed / creationTime)."""
    try:
        micros = int(micros)
    except (TypeError, ValueError):
        return None
    if micros <= 0:
        return None
    seconds, rem = divmod(micros, 1_000_000)
    text = datetime.datetime.fromtimestamp(
        seconds, tz=datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    return f'{text}.{rem:06d}' if rem else text


def _samesite_to_str(value) -> str:
    if value is None:
        return 'Unspecified'
    try:
        return _SAMESITE.get(int(value), str(int(value)))
    except (TypeError, ValueError):
        return 'Unspecified'


def _find_cookie_databases(input_path: str) -> List[str]:
    """Возвращает список путей к cookies.sqlite.

    Поддерживает три варианта INPUT:
      1) путь к самому файлу cookies.sqlite;
      2) каталог отдельного профиля (файл лежит прямо в нём);
      3) каталог установки Firefox с profiles.ini — тогда перебираются
         все профили, перечисленные в ini (после этого расширяется через
         FirefoxBaseParser, если он предоставляет свой поиск профилей).
    Если profiles.ini не найден — рекурсивный поиск по каталогу.
    """
    result: List[str] = []
    if not input_path or not os.path.exists(input_path):
        return result
    if os.path.isfile(input_path):
        if os.path.basename(input_path).lower() == COOKIES_DB_NAME:
            return [input_path]
        return result

    ini = os.path.join(input_path, 'profiles.ini')
    if os.path.isfile(ini):
        cp = configparser.ConfigParser()
        cp.read(ini, encoding='utf-8')
        for section in cp.sections():
            if not section.lower().startswith('profile'):
                continue
            rel = cp.get(section, 'Path', fallback=None)
            if not rel:
                continue
            profile_dir = rel if os.path.isabs(rel) else os.path.join(input_path, rel)
            db = os.path.join(profile_dir, COOKIES_DB_NAME)
            if os.path.isfile(db):
                result.append(db)
        if result:
            return result

    for root, _dirs, files in os.walk(input_path):
        if COOKIES_DB_NAME in files:
            result.append(os.path.join(root, COOKIES_DB_NAME))
    return result


def _copy_database(path: str) -> Tuple[str, str]:
    """Копирует базу (и её -wal/-shm) во временную папку, чтобы читать её,
    даже пока браузер держит файл открытым. Возвращает (временная_папка, копия)."""
    tmp_dir = tempfile.mkdtemp(prefix='ff_cookies_')
    tmp_db = os.path.join(tmp_dir, COOKIES_DB_NAME)
    shutil.copy2(path, tmp_db)
    for suffix in ('-wal', '-shm'):
        side = path + suffix
        if os.path.isfile(side):
            shutil.copy2(side, tmp_db + suffix)
    return tmp_dir, tmp_db


def _select_sql(available_columns: set) -> str:
    """Собирает SELECT под фактическую схему moz_cookies: отсутствующие
    колонки заменяются значениями по умолчанию."""
    parts = []
    for column, default in _EXPECTED_COLUMNS:
        if column in available_columns:
            parts.append(f'COALESCE({column}, {default}) AS {column}')
        else:
            parts.append(f'{default} AS {column}')
    return 'SELECT ' + ', '.join(parts) + ' FROM moz_cookies'


def _build_record(row: sqlite3.Row, data_source: str, profile_name: str) -> tuple:
    return (
        data_source,
        profile_name,
        row['host'] or '',
        row['name'] or '',
        row['value'] or '',
        row['path'] or '',
        int(row['isSecure'] or 0),
        int(row['isHttpOnly'] or 0),
        _samesite_to_str(row['sameSite']),
        _seconds_to_iso(row['expiry']),
        _micros_to_iso(row['lastAccessed']),
        _micros_to_iso(row['creationTime']),
        row['originAttributes'] or '',
    )


def _read_records(db_path: str) -> Iterator[tuple]:
    """Разбирает один cookies.sqlite и порождает записи."""
    data_source = os.path.abspath(db_path)
    profile_name = os.path.basename(os.path.dirname(db_path))
    tmp_dir, tmp_db = _copy_database(db_path)
    try:
        con = sqlite3.connect(tmp_db)
        con.row_factory = sqlite3.Row
        try:
            available = {r[1].lower() for r in con.execute('PRAGMA table_info(moz_cookies)')}
            for row in con.execute(_select_sql(available)):
                yield _build_record(row, data_source, profile_name)
        finally:
            con.close()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


class Parser:
    def __init__(self, parameters: dict):
        self.__p = parameters
        self.__recordFields = dict(RECORD_FIELDS)

    async def Start(self) -> Dict:
        wr = self.__p['OUTPUTWRITER']
        if not self.__p['DBCONNECTION'].IsConnected():
            return {}
        databases = _find_cookie_databases(self.__p.get('INPUT', ''))
        if not databases:
            return {}
        fields = dict(FIELD_CAPTIONS)
        info = {'Name': self.__p['MODULENAME'],
                'Help': 'Разбор cookie-файлов Mozilla Firefox (cookies.sqlite)',
                'Timestamp': self.__p['CASENAME'], 'Vendor': 'LabFramework'}
        wr.SetFields(fields, self.__recordFields)
        wr.CreateDatabaseTables()