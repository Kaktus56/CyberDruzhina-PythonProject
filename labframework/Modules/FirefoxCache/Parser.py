# -*- coding: utf-8 -*-
"""Модуль обработки Firefox Cache (cache2/entries) для Windows и Linux."""

import os
from pathlib import Path
from typing import Dict, Iterator, Tuple

from Common.FirefoxRoutines import FirefoxBaseParser, profile_candidates
from Modules.FirefoxCache.Cache2Format import is_cache2_entry_name, parse_cache2_entry


def _windows_cache_roots() -> Tuple[Path, ...]:
    home = Path.home()
    local_app_data = Path(os.environ.get('LOCALAPPDATA') or (home / 'AppData/Local'))
    app_data = Path(os.environ.get('APPDATA') or (home / 'AppData/Roaming'))
    return (
        local_app_data / 'Mozilla/Firefox/Profiles',
        app_data / 'Mozilla/Firefox/Profiles',
    )


def _linux_cache_roots() -> Tuple[Path, ...]:
    home = Path.home()
    xdg_config = Path(os.environ.get('XDG_CONFIG_HOME') or (home / '.config'))
    xdg_cache = Path(os.environ.get('XDG_CACHE_HOME') or (home / '.cache'))
    return (
        xdg_cache / 'mozilla/firefox',
        home / '.mozilla/firefox',
        xdg_config / 'mozilla/firefox',
        home / '.var/app/org.mozilla.firefox/.mozilla/firefox',
        home / '.var/app/org.mozilla.firefox/.cache/mozilla/firefox',
        home / 'snap/firefox/common/.mozilla/firefox',
        home / 'snap/firefox/common/.cache/mozilla/firefox',
    )


def iter_platform_cache_profiles() -> Iterator[Tuple[str, Path]]:
    """Ищет профили с cache2 на Linux и Windows."""
    roots = _windows_cache_roots() if os.name == 'nt' else _linux_cache_roots()
    seen = set()
    for root in roots:
        if not root.is_dir():
            continue
        for directory, _priority in profile_candidates(root, 'cache2'):
            resolved = directory.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            if (resolved / 'cache2').is_dir():
                yield resolved.name, resolved


class FirefoxCacheParser(FirefoxBaseParser):
    """Внутренний парсер кэша Firefox поверх FirefoxBaseParser."""

    def _fmt_unix(self, ts: int) -> Tuple[str, str]:
        dt = self.unixsec_to_datetime(ts)
        return self.fmt_utc_text(dt), self.fmt_local_text(dt)

    def _iter_targets(self) -> Iterator[Tuple[str, Path]]:
        storage = self._storage
        if storage:
            storage_path = Path(storage)
            if storage_path.is_dir():
                found = False
                for profile_name, profile_path in self.iter_profiles():
                    cache_dir = Path(profile_path) / 'cache2'
                    if cache_dir.is_dir():
                        found = True
                        yield profile_name, cache_dir
                if found:
                    return
                if (storage_path / 'cache2').is_dir():
                    yield storage_path.name, storage_path / 'cache2'
                    return
                if (storage_path / 'entries').is_dir():
                    yield storage_path.parent.name or storage_path.name, storage_path
                    return

        for profile_name, profile_path in iter_platform_cache_profiles():
            yield profile_name, profile_path / 'cache2'

    async def Start(self) -> None:
        targets = list(self._iter_targets())
        if not targets:
            self._warn('Каталоги cache2 профилей Firefox не найдены.')
            return

        total = len(targets)
        for idx, (profile_name, cache_dir) in enumerate(targets, start=1):
            entries_dir = cache_dir / 'entries'
            if not entries_dir.is_dir():
                continue

            await self._progress(f'Обработка кэша {profile_name}...', int((idx - 1) / total * 100))

            try:
                names = sorted(self._fcr.ListDir(str(entries_dir)))
            except Exception as exc:
                self._warn(f'Не удалось прочитать {entries_dir}: {exc}')
                continue

            storage_root = Path(self._storage).resolve() if self._storage else None
            for name in names:
                if not is_cache2_entry_name(name):
                    continue
                entry_path = entries_dir / name
                if not entry_path.is_file():
                    continue

                parsed = parse_cache2_entry(entry_path)
                if not parsed:
                    self._warn(f'Пропущена повреждённая запись кэша: {entry_path}')
                    continue

                fetched_utc, fetched_local = self._fmt_unix(int(parsed['LastFetchedTs']))
                modified_utc, _ = self._fmt_unix(int(parsed['LastModifiedTs']))
                expires_utc, _ = self._fmt_unix(int(parsed['ExpirationTs']))

                try:
                    data_source = entry_path.resolve().relative_to(storage_root).as_posix() if storage_root else entry_path.as_posix()
                except ValueError:
                    data_source = entry_path.as_posix()

                self._reset_record()
                self._record['DataSource'] = data_source
                self._record['Profile'] = profile_name
                self._record['EntryHash'] = parsed['EntryHash']
                self._record['Url'] = parsed['Url']
                self._record['Key'] = parsed['Key']
                self._record['BodySize'] = parsed['BodySize']
                self._record['FetchCount'] = parsed['FetchCount']
                self._record['LastFetched_UTC'] = fetched_utc
                self._record['LastFetched_Local'] = fetched_local
                self._record['LastModified_UTC'] = modified_utc
                self._record['Expiration_UTC'] = expires_utc
                await self._emit()

        await self._progress('Завершено', 100)


class Parser:
    def __init__(self, parameters: dict):
        self.__p = parameters
        self.__recordFields = {
            'DataSource': 'TEXT',
            'Profile': 'TEXT',
            'EntryHash': 'TEXT',
            'Url': 'TEXT',
            'Key': 'TEXT',
            'BodySize': 'INTEGER',
            'FetchCount': 'INTEGER',
            'LastFetched_UTC': 'TEXT',
            'LastFetched_Local': 'TEXT',
            'LastModified_UTC': 'TEXT',
            'Expiration_UTC': 'TEXT',
        }

    async def Start(self) -> Dict:
        wr = self.__p['OUTPUTWRITER']
        if not self.__p['DBCONNECTION'].IsConnected():
            return {}

        fields = {
            'DataSource': ('Источник данных', 240, 'string', 'Путь к файлу записи кэша'),
            'Profile': ('Профиль', 120, 'string', 'Имя профиля Firefox'),
            'EntryHash': ('SHA-1 хэш', 90, 'string', 'Имя файла в cache2/entries'),
            'Url': ('URL', 320, 'string', 'Извлечённый URL записи'),
            'Key': ('Ключ кэша', 320, 'string', 'Полный ключ из метаданных cache2'),
            'BodySize': ('Размер тела', 80, 'integer', 'Размер тела в байтах'),
            'FetchCount': ('Обращений', 80, 'integer', 'Счётчик обращений'),
            'LastFetched_UTC': ('Доступ (UTC)', 140, 'string', 'Время доступа (UTC)'),
            'LastFetched_Local': ('Доступ (Local)', 140, 'string', 'Время доступа (Local)'),
            'LastModified_UTC': ('Изменён (UTC)', 140, 'string', 'Время изменения (UTC)'),
            'Expiration_UTC': ('Истекает (UTC)', 140, 'string', 'Время истечения (UTC)'),
        }
        info = {
            'Name': self.__p['MODULENAME'],
            'Help': 'Парсер кэша Firefox (cache2)',
            'Timestamp': self.__p['CASENAME'],
            'Vendor': 'LabFramework',
        }

        wr.SetFields(fields, self.__recordFields)
        wr.CreateDatabaseTables()
        try:
            inner = FirefoxCacheParser(self.__p, self.__recordFields)
            await inner.Start()
        finally:
            wr.RemoveTempTables()
            await wr.CreateDatabaseIndexes(self.__p['MODULENAME'])
            wr.SetInfo(info)
            wr.WriteMeta()
            await wr.CloseOutput()

        return {self.__p['MODULENAME']: wr.GetDBName()}