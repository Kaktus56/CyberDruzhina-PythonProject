# -*- coding: utf-8 -*-
"""
Общие утилиты для модулей Firefox (History / Cookies / Downloads / Bookmarks / Cache).

Новый файл в Common/ — существующие файлы ядра не изменяются.
Базовый класс внутреннего парсера FirefoxBaseParser: поиск профилей в Source/,
безопасное копирование SQLite вместе с -wal/-shm во временный каталог,
конвертация времени Firefox (PRTime) и запись в таблицу Data через OUTPUTWRITER.

Внутренний парсер модуля наследует FirefoxBaseParser. Тонкая обёртка Parser
в Modules/<Name>/Parser.py остаётся владельцем обвязки БД
(SetFields / CreateDatabaseTables / ... / CloseOutput).
"""
import os
import shutil
from contextlib import contextmanager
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
    def _copy_sqlite_to_temp(self, profilePath: str, fileName: str) -> Optional[str]:
        """Копирует БД и её -wal/-shm (если есть) в Temp под уникальным именем."""
        src = os.path.join(profilePath, fileName)
        if not os.path.isfile(src):
            return None
        base = f'{self._moduleName}_{os.path.basename(profilePath)}_{fileName}'
        base = base.replace(os.sep, '_')
        dst = os.path.join(self._temp, base)
        shutil.copyfile(src, dst)
        for suffix in ('-wal', '-shm'):
            s = src + suffix
            if os.path.isfile(s):
                shutil.copyfile(s, dst + suffix)
        return dst

    @contextmanager
    def open_sqlite_copy(self, profilePath: str, fileName: str):
        """
        Контекстный менеджер: копия БД (+wal/shm) в Temp, read-only чтение, очистка.
        WAL читается прозрачно, т.к. -wal/-shm скопированы рядом с копией.
        Args:
            profilePath (str): путь к папке профиля.
            fileName (str): имя БД, например 'places.sqlite'.
        Yields:
            SQLiteDatabaseInterfaceReader или None, если файла нет.
        """
        dst = self._copy_sqlite_to_temp(profilePath, fileName)
        reader = None
        try:
            if dst is not None:
                reader = SQLiteDatabaseInterfaceReader(dst, self._log)
                if not reader.IsConnected():
                    reader = None
            yield reader
        finally:
            if reader is not None:
                reader.CloseConnection()
            if dst is not None:
                for p in (dst, dst + '-wal', dst + '-shm'):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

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