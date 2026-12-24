# -*- coding: utf-8 -*-
"""
Модуль обработки истории загрузок браузера Mozilla Firefox (places.sqlite).
"""

import json
import os
import re
import shutil
import sqlite3
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from Common.FirefoxRoutines import FirefoxBaseParser
from Common.Routines import TimeConverter


# Коды состояний загрузки Mozilla Firefox
_DOWNLOAD_STATES: Dict[int, str] = {
    0: 'Downloading',
    1: 'Finished',
    2: 'Failed',
    3: 'Canceled',
    4: 'Paused',
    5: 'Queued',
    6: 'Blocked (Parental)',
    7: 'Scanning',
    8: 'Blocked (Dirty/Malware)',
    9: 'Blocked (Policy)',
}

_DEFAULT_TZ_OFFSET_MINUTES = 300


class _FirefoxDownloadsParser(FirefoxBaseParser):
    """
    Внутренний парсер загрузок Firefox из places.sqlite (moz_annos и moz_historyvisits).
    """

    def __init__(self, parameters: dict, recordFields: dict):
        super().__init__(parameters, recordFields)

    @staticmethod
    def unixms_to_datetime(ms_val: Any):
        """Преобразование Unix-времени в миллисекундах (metaData.endTime) в UTC datetime."""
        try:
            ms_int = int(ms_val)
        except (TypeError, ValueError):
            return None
        if ms_int <= 0:
            return None
        sec, ms_rem = divmod(ms_int, 1000)
        try:
            return TimeConverter.UnixTimestampToDatetime(sec).replace(
                microsecond=ms_rem * 1000
            )
        except (OSError, OverflowError, ValueError):
            return None

    @staticmethod
    def parse_destination_uri(dest_uri: Optional[str], dest_name: Optional[str] = '') -> Tuple[str, str]:
        """
        Нормализация URI назначения (file:///...) в локальный путь и имя файла.
        Поддерживает UTF-8 percent-encoding, пути Linux/macOS, Windows (file:///C:/...) и UNC.
        """
        raw_uri = (dest_uri or '').strip()
        fallback_name = (dest_name or '').strip()

        if not raw_uri:
            if not fallback_name:
                return ('', '')
            clean_name = fallback_name.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]
            return (fallback_name, clean_name)

        parsed = urlparse(raw_uri)
        if parsed.scheme.lower() == 'file':
            path = unquote(parsed.path or '')
            netloc = unquote(parsed.netloc or '')

            if netloc and netloc.lower() != 'localhost':
                # UNC-путь вида file://server/share/file.exe
                target_path = f'//{netloc}{path}'
            elif re.match(r'^/[A-Za-z]:[/\\]', path):
                # Windows-путь вида file:///C:/Users/...
                target_path = path[1:].replace('/', '\\')
            else:
                target_path = path
        else:
            target_path = unquote(raw_uri)

        file_name = target_path.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]
        if not file_name and fallback_name:
            file_name = fallback_name

        return (target_path, file_name)

    @staticmethod
    def extract_domain(url: Optional[str]) -> str:
        """Извлечение хоста/домена из URL (включая blob:https://...)."""
        if not url:
            return ''
        parsed = urlparse(url.strip())
        if parsed.scheme.lower() == 'blob' and parsed.path:
            parsed = urlparse(parsed.path)
        return parsed.netloc or ''

    @staticmethod
    def parse_metadata(meta_json: Optional[str]) -> Dict[str, Any]:
        """Безопасный разбор JSON из moz_annos (downloads/metaData)."""
        if not meta_json:
            return {}
        try:
            data = json.loads(meta_json)
            return data if isinstance(data, dict) else {}
        except (TypeError, ValueError):
            return {}

    @staticmethod
    def normalize_state(state_code: Any, from_history_only: bool = False) -> Tuple[int, str]:
        """Преобразование числового кода состояния в читаемый статус."""
        if from_history_only and state_code is None:
            return (-1, 'Unknown (History visit only)')
        if state_code is None:
            return (-1, 'Unknown')
        try:
            code = int(state_code)
        except (TypeError, ValueError):
            return (-1, f'Unknown ({state_code})')
        return (code, _DOWNLOAD_STATES.get(code, f'Unknown ({code})'))

    @staticmethod
    def normalize_error(error_val: Any) -> str:
        """Нормализация поля error из metaData, если загрузка завершилась с ошибкой/блокировкой."""
        if not error_val:
            return ''
        if isinstance(error_val, str):
            return error_val
        if isinstance(error_val, dict):
            parts: List[str] = []
            for key in ('message', 'reputationCheckVerdict'):
                if error_val.get(key):
                    parts.append(f'{key}={error_val[key]}')
            for flag in (
                'becauseBlocked',
                'becauseBlockedByParentalControls',
                'becauseBlockedByReputationCheck',
                'becauseBlockedByContentAnalysis',
            ):
                if error_val.get(flag):
                    parts.append(flag)
            return '; '.join(parts) if parts else json.dumps(error_val, ensure_ascii=False)
        return str(error_val)

    def _to_filetime_int(self, dt) -> int:
        ft = self.fmt_filetime(dt)
        return ft if isinstance(ft, int) else 0

    def _get_existing_tables(self, reader) -> set:
        rows = reader.Fetch(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view');"
        )
        return {row[0] for row in rows if row and row[0]}

    def _fetch_download_annos(self, reader) -> List[tuple]:
        query = """
            SELECT
                p.id,
                p.url,
                COALESCE(p.title, ''),
                MAX(CASE WHEN a.name = 'downloads/destinationFileURI' THEN ma.content END) AS dest_uri,
                MAX(CASE WHEN a.name = 'downloads/destinationFileName' THEN ma.content END) AS dest_name,
                MAX(CASE WHEN a.name = 'downloads/metaData' THEN ma.content END) AS meta_json,
                MIN(ma.dateAdded) AS date_added,
                MAX(ma.lastModified) AS last_modified
            FROM moz_annos ma
            JOIN moz_anno_attributes a ON ma.anno_attribute_id = a.id
            JOIN moz_places p ON ma.place_id = p.id
            WHERE a.name LIKE 'downloads/%'
            GROUP BY p.id, p.url, p.title
            ORDER BY date_added ASC;
        """
        return reader.Fetch(query)

    def _fetch_download_visits(self, reader) -> Dict[int, List[tuple]]:
        query = """
            SELECT
                hv.id,
                hv.place_id,
                p.url,
                COALESCE(p.title, ''),
                hv.visit_date,
                COALESCE(p_from.url, '')
            FROM moz_historyvisits hv
            JOIN moz_places p ON hv.place_id = p.id
            LEFT JOIN moz_historyvisits hv_from ON hv.from_visit = hv_from.id
            LEFT JOIN moz_places p_from ON hv_from.place_id = p_from.id
            WHERE hv.visit_type = 7
            ORDER BY hv.visit_date ASC;
        """
        visits_by_place: Dict[int, List[tuple]] = {}
        for row in reader.Fetch(query):
            place_id = row[1]
            visits_by_place.setdefault(place_id, []).append(row)
        return visits_by_place

    async def _process_profile(self, profile_name: str, profile_path: str) -> None:
        places_path = os.path.join(profile_path, 'places.sqlite')
        if not os.path.isfile(places_path):
            return

        try:
            with self.open_sqlite_copy(profile_path, 'places.sqlite') as reader:
                if reader is None:
                    self._warn(f'Не удалось открыть копию БД: {places_path}')
                    return

                tables = self._get_existing_tables(reader)
                if not {'moz_places', 'moz_annos', 'moz_anno_attributes'}.issubset(tables):
                    self._warn(f'В БД {places_path} отсутствуют таблицы загрузок')
                    return

                annos_rows = self._fetch_download_annos(reader)
                visits_by_place: Dict[int, List[tuple]] = {}
                if 'moz_historyvisits' in tables:
                    visits_by_place = self._fetch_download_visits(reader)

                # 1. Записи из moz_annos (обогащённые последним visit_type=7 ради ReferrerURL)
                for (
                    place_id,
                    url,
                    title,
                    dest_uri,
                    dest_name,
                    meta_json,
                    date_added,
                    last_modified,
                ) in annos_rows:
                    referrer_url = ''
                    visit_date = None
                    place_visits = visits_by_place.get(place_id)
                    if place_visits:
                        _, _, _, _, visit_date, referrer_url = place_visits.pop()

                    meta = self.parse_metadata(meta_json)
                    target_path, file_name = self.parse_destination_uri(dest_uri, dest_name)

                    start_dt = self.prtime_to_datetime(date_added) or self.prtime_to_datetime(visit_date)
                    end_dt = self.unixms_to_datetime(meta.get('endTime'))
                    if end_dt is None and last_modified:
                        end_dt = self.prtime_to_datetime(last_modified)

                    state_code, state_label = self.normalize_state(meta.get('state'))

                    try:
                        file_size = int(meta.get('fileSize')) if meta.get('fileSize') is not None else 0
                    except (TypeError, ValueError):
                        file_size = 0

                    deleted_raw = meta.get('deleted')
                    deleted_str = '' if deleted_raw is None else ('True' if bool(deleted_raw) else 'False')

                    self._record['DateTime_UTC'] = self.fmt_utc_text(start_dt)
                    self._record['Timestamp_UTC'] = self._to_filetime_int(start_dt)
                    self._record['DateTime_Local'] = self.fmt_local_text(start_dt)
                    self._record['TimeZoneOffset'] = _DEFAULT_TZ_OFFSET_MINUTES
                    self._record['EndDateTime_UTC'] = self.fmt_utc_text(end_dt)
                    self._record['EndDateTime_Local'] = self.fmt_local_text(end_dt)
                    self._record['Profile'] = profile_name
                    self._record['FileName'] = file_name
                    self._record['TargetPath'] = target_path
                    self._record['URL'] = url or ''
                    self._record['Domain'] = self.extract_domain(url)
                    self._record['ReferrerURL'] = referrer_url or ''
                    self._record['Title'] = title or ''
                    self._record['FileSize'] = file_size
                    self._record['State'] = state_label
                    self._record['StateCode'] = state_code
                    self._record['Deleted'] = deleted_str
                    self._record['Error'] = self.normalize_error(meta.get('error'))
                    self._record['ArtifactSource'] = 'moz_annos'
                    self._record['DataSource'] = places_path

                    await self._emit()

                # 2. Оставшиеся visit_type=7 (очищенные из списка загрузок или ранние повторы URL)
                for place_visits in visits_by_place.values():
                    for _, _, url, title, visit_date, referrer_url in place_visits:
                        start_dt = self.prtime_to_datetime(visit_date)
                        state_code, state_label = self.normalize_state(None, from_history_only=True)

                        self._record['DateTime_UTC'] = self.fmt_utc_text(start_dt)
                        self._record['Timestamp_UTC'] = self._to_filetime_int(start_dt)
                        self._record['DateTime_Local'] = self.fmt_local_text(start_dt)
                        self._record['TimeZoneOffset'] = _DEFAULT_TZ_OFFSET_MINUTES
                        self._record['EndDateTime_UTC'] = ''
                        self._record['EndDateTime_Local'] = ''
                        self._record['Profile'] = profile_name
                        self._record['FileName'] = ''
                        self._record['TargetPath'] = ''
                        self._record['URL'] = url or ''
                        self._record['Domain'] = self.extract_domain(url)
                        self._record['ReferrerURL'] = referrer_url or ''
                        self._record['Title'] = title or ''
                        self._record['FileSize'] = 0
                        self._record['State'] = state_label
                        self._record['StateCode'] = state_code
                        self._record['Deleted'] = ''
                        self._record['Error'] = ''
                        self._record['ArtifactSource'] = 'moz_historyvisits'
                        self._record['DataSource'] = places_path

                        await self._emit()

        except (OSError, shutil.Error, sqlite3.Error) as exc:
            self._warn(f'Ошибка при обработке БД {places_path}: {exc}')
        finally:
            self._reset_record()

    async def Start(self) -> None:
        try:
            profiles = list(self.iter_profiles())
        except OSError as exc:
            self._warn(f'Ошибка при поиске профилей в {self._storage}: {exc}')
            return

        if not profiles:
            self._info(f'Профили Firefox не найдены в {self._storage}')
            return

        total = len(profiles)
        for idx, (profile_name, profile_path) in enumerate(profiles, start=1):
            await self._progress(
                f'FirefoxDownloads: обработка профиля {profile_name}',
                int((idx - 1) * 100 / total),
            )
            await self._process_profile(profile_name, profile_path)

        await self._progress('FirefoxDownloads: обработка завершена', 100)


class Parser:
    """
    Интерфейсный класс модуля анализа загрузок Mozilla Firefox.
    """

    def __init__(self, parameters: dict):
        self.__parameters: dict = parameters
        self.__recordFields: dict = {
            'DateTime_UTC': 'TEXT',
            'Timestamp_UTC': 'INTEGER',
            'DateTime_Local': 'TEXT',
            'TimeZoneOffset': 'INTEGER',
            'EndDateTime_UTC': 'TEXT',
            'EndDateTime_Local': 'TEXT',
            'Profile': 'TEXT',
            'FileName': 'TEXT',
            'TargetPath': 'TEXT',
            'URL': 'TEXT',
            'Domain': 'TEXT',
            'ReferrerURL': 'TEXT',
            'Title': 'TEXT',
            'FileSize': 'INTEGER',
            'State': 'TEXT',
            'StateCode': 'INTEGER',
            'Deleted': 'TEXT',
            'Error': 'TEXT',
            'ArtifactSource': 'TEXT',
            'DataSource': 'TEXT',
        }
        self.__downloadsParser = _FirefoxDownloadsParser(parameters, self.__recordFields)

    async def Start(self) -> Dict:
        """
        Точка запуска модуля со стороны Solver.
        """
        outputWriter: Any = self.__parameters.get('OUTPUTWRITER')
        dbConnection: Any = self.__parameters.get('DBCONNECTION')

        if dbConnection is None or not dbConnection.IsConnected():
            return {}

        fields: dict = {
            'DateTime_UTC': ('Дата и время начала (UTC)', 230, 'string', 'Дата и время начала загрузки в UTC'),
            'Timestamp_UTC': ('Врем. метка начала (UTC)', -1, 'integer', 'Временная метка начала загрузки FILETIME (UTC)'),
            'DateTime_Local': ('Дата и время начала', 230, 'string', 'Локальные дата и время начала загрузки'),
            'TimeZoneOffset': ('Смещение часового пояса', 80, 'integer', 'Смещение часового пояса в минутах'),
            'EndDateTime_UTC': ('Дата и время завершения (UTC)', 230, 'string', 'Дата и время завершения загрузки в UTC'),
            'EndDateTime_Local': ('Дата и время завершения', 230, 'string', 'Локальные дата и время завершения загрузки'),
            'Profile': ('Профиль', 150, 'string', 'Имя профиля Firefox'),
            'FileName': ('Имя файла', 220, 'string', 'Имя загруженного файла'),
            'TargetPath': ('Путь сохранения', 350, 'string', 'Локальный путь сохранения файла'),
            'URL': ('URL источника', 350, 'string', 'URL адрес загрузки файла'),
            'Domain': ('Домен', 180, 'string', 'Хост или домен источника загрузки'),
            'ReferrerURL': ('URL перехода (Referrer)', 300, 'string', 'Страница, с которой была инициирована загрузка'),
            'Title': ('Заголовок страницы', 200, 'string', 'Заголовок ресурса в moz_places'),
            'FileSize': ('Размер файла', 110, 'integer', 'Размер загруженного файла в байтах'),
            'State': ('Статус', 140, 'string', 'Нормализованный статус загрузки'),
            'StateCode': ('Код статуса', -1, 'integer', 'Исходный числовой код статуса загрузки в Firefox'),
            'Deleted': ('Удален', 90, 'string', 'Признак удаления загруженного файла'),
            'Error': ('Ошибка/Блокировка', 200, 'string', 'Подробности ошибки или блокировки загрузки'),
            'ArtifactSource': ('Таблица-источник', 140, 'string', 'Источник записи в places.sqlite (moz_annos или moz_historyvisits)'),
            'DataSource': ('Источник данных', 250, 'string', 'Полный путь к файлу places.sqlite'),
        }

        HELP_TEXT: str = self.__parameters.get('MODULENAME') + """:
        Анализ истории загрузок браузера Mozilla Firefox (places.sqlite).
        Извлекаются и нормализуются записи из таблиц moz_annos (downloads/*),
        moz_places и moz_historyvisits (visit_type = 7):
        - Время начала и завершения загрузки (UTC, FILETIME, Local)
        - Имя файла и нормализованный локальный путь сохранения
        - URL загрузки, домен и Referrer (from_visit)
        - Размер файла, статус, признак удаления, ошибки
        - Имя профиля и путь к источнику данных
        """

        infoTableData: dict = {
            'Name': self.__parameters.get('MODULENAME'),
            'Help': HELP_TEXT,
            'Timestamp': self.__parameters.get('CASENAME'),
            'Vendor': 'LabFramework',
        }

        outputWriter.SetFields(fields, self.__recordFields)
        outputWriter.CreateDatabaseTables()

        try:
            await self.__downloadsParser.Start()
        finally:
            outputWriter.RemoveTempTables()
            await outputWriter.CreateDatabaseIndexes(self.__parameters.get('MODULENAME'))
            outputWriter.SetInfo(infoTableData)
            outputWriter.WriteMeta()
            await outputWriter.CloseOutput()

        return {self.__parameters.get('MODULENAME'): outputWriter.GetDBName()}

