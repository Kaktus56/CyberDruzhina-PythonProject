# -*- coding: utf-8 -*-
"""
Модуль обработки Firefox Cache

"""

import os
from typing import Dict
from Common.FirefoxRoutines import FirefoxBaseParser
from Modules.FirefoxCache.Cache2Format import parse_cache2_entry


class FirefoxCacheParser(FirefoxBaseParser):
    """Внутренний парсер дискового кэша Firefox (cache2)."""

    def _to_utc_str(self, unix_sec: int) -> str:
        dt = self.unixsec_to_datetime(unix_sec)
        return self.fmt_utc_text(dt)

    def _to_local_str(self, unix_sec: int) -> str:
        dt = self.unixsec_to_datetime(unix_sec)
        return self.fmt_local_text(dt)

    async def Start(self) -> None:
        profiles = list(self.iter_profiles())
        if not profiles:
            self._warn("Профили Firefox не найдены.")
            return

        total_profiles = len(profiles)
        for idx, (profile_name, profile_path) in enumerate(profiles, start=1):
            entries_dir = os.path.join(profile_path, "cache2", "entries")
            if not os.path.isdir(entries_dir):
                continue

            pct = int((idx - 1) / total_profiles * 100)
            await self._progress(f"Обработка кэша профиля {profile_name}...", pct)

            try:
                names = sorted(self._fcr.ListDir(entries_dir))
            except Exception as exc:
                self._warn(f"Не удалось прочитать {entries_dir}: {exc}")
                continue

            for fname in names:
                if len(fname) != 40:
                    continue
                entry_path = os.path.join(entries_dir, fname)
                if not os.path.isfile(entry_path):
                    continue

                try:
                    parsed = parse_cache2_entry(entry_path)
                    if not parsed:
                        continue

                    self._reset_record()
                    self._record["DataSource"] = entry_path
                    self._record["Profile"] = profile_name
                    self._record["EntryHash"] = parsed["EntryHash"]
                    self._record["Url"] = parsed["Url"]
                    self._record["Key"] = parsed["Key"]
                    self._record["BodySize"] = parsed["BodySize"]
                    self._record["FetchCount"] = parsed["FetchCount"]
                    self._record["LastFetched_UTC"] = self._to_utc_str(parsed["LastFetchedTs"])
                    self._record["LastFetched_Local"] = self._to_local_str(parsed["LastFetchedTs"])
                    self._record["LastModified_UTC"] = self._to_utc_str(parsed["LastModifiedTs"])
                    self._record["Expiration_UTC"] = self._to_utc_str(parsed["ExpirationTs"])

                    await self._emit()
                except OSError as exc:
                    self._warn(f"Ошибка чтения файла кэша {entry_path}: {exc}")
                    continue

        await self._progress("Завершено", 100)

#----------------------------------------------------------------------
class Parser:
    def __init__(self, parameters: dict):
        self.__p = parameters
        self.__recordFields = {'DataSource': 'TEXT'}  # TODO: схема после утверждения

    async def Start(self) -> Dict:
        wr = self.__p['OUTPUTWRITER']
        if not self.__p['DBCONNECTION'].IsConnected():
            return {}
        fields = {'DataSource': ('Источник данных', 230, 'string', 'Путь к файлу')}
        info = {'Name': self.__p['MODULENAME'], 'Help': 'TODO',
                'Timestamp': self.__p['CASENAME'], 'Vendor': 'LabFramework'}
        wr.SetFields(fields, self.__recordFields)
        wr.CreateDatabaseTables()
        try:
            await wr.WriteRecord(('stub',))  # TODO: заменить парсингом
        finally:
            wr.RemoveTempTables()
            await wr.CreateDatabaseIndexes(self.__p['MODULENAME'])
            wr.SetInfo(info); wr.WriteMeta()
            await wr.CloseOutput()
        return {self.__p['MODULENAME']: wr.GetDBName()}

