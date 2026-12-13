# -*- coding: utf-8 -*-
"""
Общие утилиты для модулей Firefox (History / Cookies / Downloads / Bookmarks / Cache).

Здесь собраны поиск профилей, создание временных снимков SQLite с учётом
журналов, преобразование времени Firefox и общие методы FirefoxBaseParser.
Конкретные модули задают схему выходной базы и реализуют метод Start().
"""
import configparser
import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterator, Optional, Tuple

from Common.Routines import (
    TimeConverter,
    FixedOffset,
    FileContentReader,
    SQLiteDatabaseInterfaceReader,
)

# Признаки того, что каталог является профилем Firefox
_PROFILE_MARKERS: Tuple[str, ...] = ('places.sqlite', 'cookies.sqlite', 'cache2')

# Пояс для DateTime_Local по умолчанию (как в примерах каркаса).
# TODO: согласовать с преподавателем — системный пояс Linux или фикс. +300.
_DEFAULT_TZ = FixedOffset(300, 'Asia/Yekaterinburg')


def profile_candidates(root: Path, marker: str) -> Iterator[Tuple[Path, int]]:
    """Вернуть каталоги профилей с приоритетом настроек Firefox."""
    settings = configparser.ConfigParser(interpolation=None)
    try:
        settings.read(root / 'profiles.ini', encoding='utf-8-sig')
    except (configparser.Error, UnicodeError) as error:
        print(f'Не удалось разобрать {root / "profiles.ini"}: {error}', file=sys.stderr)
        settings.clear()

    for name in settings.sections():
        section = settings[name]
        if name.startswith('Install'):
            if path := section.get('Default'):
                yield root / path, 2
        elif name.startswith('Profile'):
            if path := section.get('Path'):
                yield root / path, int(section.get('Default') == '1')

    for artifact in root.glob(f'*/{marker}'):
        yield artifact.parent, 0


def find_places(profile: Optional[Path]) -> Path:
    """Выбрать places.sqlite по пути, настройкам Firefox и дате последней записи."""
    if profile is not None:
        places = profile.expanduser().resolve() / 'places.sqlite'
        if places.is_file():
            return places
        raise FileNotFoundError(f'В выбранном профиле нет базы: {places}')

    candidates = []
    for directory, priority in local_profiles('places.sqlite'):
        places = directory / 'places.sqlite'
        if not places.is_file():
            continue
        modified = places.stat().st_mtime_ns
        try:
            modified = max(modified, places.with_name('places.sqlite-wal').stat().st_mtime_ns)
        except FileNotFoundError:
            pass
        candidates.append((priority, modified, places))
    if not candidates:
        raise FileNotFoundError('Профиль Firefox с places.sqlite не найден. Укажите каталог через --profile.')
    return max(candidates)[2]


def local_profiles(marker: str) -> Iterator[Tuple[Path, int]]:
    """Профили текущего пользователя Linux, включая ESR, Snap и Flatpak."""
    home = Path.home()
    config = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config')
    roots = (
        home / '.mozilla/firefox',
        config / 'mozilla/firefox',
        home / '.var/app/org.mozilla.firefox/.mozilla/firefox',
        home / 'snap/firefox/common/.mozilla/firefox',
    )
    for root in roots:
        for directory, priority in profile_candidates(root, marker):
            yield directory.resolve(), priority


def _file_state(files):
    state = {}
    for path in files:
        try:
            st = path.stat()
        except FileNotFoundError:
            continue
        state[path] = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    return state


def _copy_stable_database(database: Path, directory: Path) -> None:
    """Скопировать базу и журналы в один каталог, повторяя попытку при записи."""
    files = [database, database.with_name(database.name + '-wal'),
             database.with_name(database.name + '-journal')]
    for attempt in range(3):
        before = _file_state(files)
        if database not in before:
            raise FileNotFoundError(f'Нет базы {database}')
        try:
            for path in before:
                shutil.copyfile(path, directory / path.name)
        except FileNotFoundError:
            pass  # Во время копирования журнал может исчезнуть.
        else:
            if _file_state(files) == before:
                return
        for path in files:
            (directory / path.name).unlink(missing_ok=True)
        if attempt < 2:
            time.sleep(0.25)
    raise OSError('База менялась при копировании. Закройте Firefox и повторите запуск.')


@contextmanager
def _sqlite_snapshot(database: Path, live: bool) -> Iterator[Path]:
    """Читать снимок профиля или выгрузки. У выгрузки SQLite открывает только копию."""
    with TemporaryDirectory(prefix='firefox-sqlite-') as name:
        copy = Path(name) / database.name
        if live:
            try:
                with closing(sqlite3.connect(f'{database.as_uri()}?mode=ro', uri=True, timeout=1)) as source:
                    # Фиксируем транзакцию, чтобы новые записи не перезапускали backup.
                    source.execute('BEGIN')
                    source.execute('SELECT count(*) FROM sqlite_master').fetchone()
                    with closing(sqlite3.connect(copy)) as target:
                        source.backup(target, pages=256)
            except sqlite3.OperationalError as error:
                if (error.sqlite_errorcode & 255) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                print('Профиль занят. Создаю временную копию базы и журналов.', flush=True)
                _copy_stable_database(database, copy.parent)
        else:
            _copy_stable_database(database, copy.parent)
        yield copy


@contextmanager
def open_firefox_sqlite(database: Path, *, live: bool) -> Iterator[sqlite3.Connection]:
    """Дать парсеру доступ к снимку через потоковый курсор SQLite."""
    with _sqlite_snapshot(database, live) as copy, closing(sqlite3.connect(copy)) as reader:
        reader.execute('PRAGMA trusted_schema = OFF')
        reader.execute('PRAGMA query_only = ON')
        yield reader


class FirefoxBaseParser:
    """
    Базовый класс внутреннего парсера артефактов Firefox.
    Даёт доступ к параметрам каркаса, поиску профилей, чтению SQLite-копий
    и конвертации времени. Метод Start() реализует каждый модуль.
    """

    def __init__(self, parameters: dict, recordFields: dict):
        """
        Args:
            parameters (dict): параметры модуля от Solver (STORAGE, TEMP, LOG, ...).
            recordFields (dict): схема Data {имя: тип SQLite}; порядок = порядок кортежа.
        """
        self._p = parameters
        self._storage = parameters.get('STORAGE')
        self._temp = parameters.get('TEMP')
        self._wr = parameters.get('OUTPUTWRITER')
        self._db = parameters.get('DBCONNECTION')
        self._log = parameters.get('LOG')
        self._fcr = parameters.get('FILECONTENTREADER') or FileContentReader()
        self._redraw = parameters.get('UIREDRAW')
        self._moduleName = parameters.get('MODULENAME', 'Firefox')
        self._recordFields = recordFields
        self._record = {k: ('' if str(t).upper() == 'TEXT' else 0)
                        for k, t in recordFields.items()}

    async def Start(self) -> None:
        """Точка входа логики модуля. Реализуется в наследнике."""
        raise NotImplementedError

    # ------------------------------------------------------------------ профили
    def iter_profiles(self) -> Iterator[Tuple[str, str]]:
        """
        Перебирает профили Firefox в STORAGE.
        Returns:
            Iterator[Tuple[str, str]]: пары (имя_профиля, полный_путь).
        """
        storage = self._storage
        if not storage or not os.path.isdir(storage):
            return
        # плоская раскладка: артефакты прямо в STORAGE
        if any(os.path.exists(os.path.join(storage, m)) for m in _PROFILE_MARKERS):
            yield (os.path.basename(os.path.normpath(storage)), storage)
        # подпапки-профили
        for name in sorted(self._fcr.ListDir(storage)):
            p = os.path.join(storage, name)
            if os.path.isdir(p) and any(os.path.exists(os.path.join(p, m))
                                        for m in _PROFILE_MARKERS):
                yield (name, p)

    # ------------------------------------------------------- SQLite-копия с WAL
    @contextmanager
    def open_sqlite_copy(self, profilePath: str, fileName: str):
        """Открыть копию через интерфейс чтения каркаса для закладок и загрузок."""
        database = Path(profilePath) / fileName
        if not database.is_file():
            yield None
            return
        with _sqlite_snapshot(database, live=False) as copy:
            reader = SQLiteDatabaseInterfaceReader(str(copy), self._log)
            try:
                yield reader if reader.IsConnected() else None
            finally:
                reader.CloseConnection()

    # -------------------------------------------------------------------- время
    @staticmethod
    def prtime_to_datetime(prtime: Any):
        """
        PRTime (микросекунды с 1970 UTC) -> aware datetime UTC.
        Обходит баг TimeConverter (replace без присваивания). None при 0/пусто.
        """
        try:
            prtime = int(prtime)
        except (TypeError, ValueError):
            return None
        if prtime <= 0:
            return None
        sec, micro = divmod(prtime, 1_000_000)
        try:
            return TimeConverter.UnixTimestampToDatetime(sec).replace(microsecond=micro)
        except (OSError, OverflowError, ValueError):
            return None

    @staticmethod
    def unixsec_to_datetime(sec: Any):
        """Unix-секунды (cookies.expiry) -> aware datetime UTC. None при 0/пусто."""
        try:
            sec = int(sec)
        except (TypeError, ValueError):
            return None
        if sec <= 0:
            return None
        try:
            return TimeConverter.UnixTimestampToDatetime(sec)
        except (OSError, OverflowError, ValueError):
            return None

    @staticmethod
    def fmt_utc_text(dt) -> str:
        """datetime -> TEXT DateTime_UTC (с микросекундами). '' если None."""
        if dt is None:
            return ''
        try:
            return TimeConverter.GetTimeInSoftwareFormat(dt, microseconds=True)
        except (OSError, ValueError):
            return ''

    @staticmethod
    def fmt_filetime(dt):
        """datetime -> INTEGER FILETIME (Timestamp_UTC). '' если None."""
        if dt is None:
            return ''
        try:
            return TimeConverter.DatetimeToFILETIME(dt)
        except (OSError, ValueError, OverflowError):
            return ''

    @staticmethod
    def fmt_local_text(dt, tz=None) -> str:
        """datetime UTC -> TEXT DateTime_Local в поясе tz (по умолчанию +300)."""
        if dt is None:
            return ''
        try:
            return TimeConverter.GetTimeInSoftwareFormat(
                dt.astimezone(tz or _DEFAULT_TZ), microseconds=True)
        except (OSError, ValueError):
            return ''

    # ------------------------------------------------------------------- запись
    def _reset_record(self) -> None:
        """Сбросить self._record к пустым значениям по типам recordFields."""
        for k, t in self._recordFields.items():
            self._record[k] = '' if str(t).upper() == 'TEXT' else 0

    async def _emit(self) -> None:
        """
        Записать self._record в Data кортежем строго в порядке recordFields,
        затем сбросить поля. DataSource задавайте для каждой записи.
        """
        await self._wr.WriteRecord(tuple(self._record[k] for k in self._recordFields))
        self._reset_record()

    # -------------------------------------------------------------- лог/прогресс
    def _info(self, msg: str) -> None:
        if self._log:
            self._log.Info(self._moduleName, msg)

    def _warn(self, msg: str) -> None:
        if self._log:
            self._log.Warn(self._moduleName, msg)

    def _error(self, msg: str) -> None:
        if self._log:
            self._log.Error(self._moduleName, msg)

    async def _progress(self, msg: str, pct: int) -> None:
        if self._redraw:
            await self._redraw(msg, pct)