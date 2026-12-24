# -*- coding: utf-8 -*-
"""
@file Parser.py
@brief Модуль анализа закладок браузера Mozilla Firefox (places.sqlite и bookmarkbackups/*.jsonlz4).
"""

import json
import os
import sqlite3
import struct
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from Common.FirefoxRoutines import FirefoxBaseParser, _DEFAULT_TZ

# Сигнатуры корневых папок в moz_bookmarks (современный Firefox)
_ROOT_TITLES: Dict[str, str] = {
    'root________': '',
    'menu________': 'Меню закладок',
    'toolbar_____': 'Панель закладок',
    'unfiled_____': 'Другие закладки',
    'mobile______': 'Мобильные закладки',
}

_TAGS_ROOT_GUID = 'tags________'
_MOZLZ4_MAGIC = b'mozLz40\x00'

_BOOKMARK_TYPES: Dict[int, str] = {
    1: 'Bookmark',
    2: 'Folder',
    3: 'Separator',
}


def _decompress_mozlz4(raw: bytes) -> bytes:
    """
    Распаковывает формат Mozilla LZ4 (mozLz40\\x00 + uint32 LE + raw LZ4 block)
    на чистом Python без внешних зависимостей.

    Args:
        raw (bytes): содержимое .jsonlz4 файла.

    Returns:
        bytes: распакованные байты JSON.

    Raises:
        ValueError: если заголовок или поток данных некорректны.
    """
    if len(raw) < 12 or raw[:8] != _MOZLZ4_MAGIC:
        raise ValueError('Некорректный заголовок mozLz40')

    uncompressed_size = struct.unpack('<I', raw[8:12])[0]
    src = raw[12:]
    pos = 0
    src_len = len(src)
    out = bytearray()

    while pos < src_len:
        token = src[pos]
        pos += 1

        lit_len = token >> 4
        if lit_len == 15:
            while pos < src_len:
                ext = src[pos]
                pos += 1
                lit_len += ext
                if ext != 255:
                    break

        if pos + lit_len > src_len:
            raise ValueError('Поврежден блок литералов LZ4')
        out.extend(src[pos:pos + lit_len])
        pos += lit_len

        if pos >= src_len:
            break

        if pos + 2 > src_len:
            raise ValueError('Неожиданный конец потока LZ4 при чтении смещения')
        offset = struct.unpack_from('<H', src, pos)[0]
        pos += 2
        if offset == 0 or offset > len(out):
            raise ValueError(f'Некорректное смещение LZ4: {offset}')

        match_len = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while pos < src_len:
                ext = src[pos]
                pos += 1
                match_len += ext
                if ext != 255:
                    break

        if offset >= match_len:
            start = len(out) - offset
            out.extend(out[start:start + match_len])
        else:
            for _ in range(match_len):
                out.append(out[-offset])

    if len(out) != uncompressed_size:
        raise ValueError(
            f'Размер после распаковки ({len(out)}) не совпадает с заголовком ({uncompressed_size})'
        )
    return bytes(out)


class _FirefoxBookmarksParser(FirefoxBaseParser):
    """
    Внутренний парсер закладок Firefox.
    Извлекает закладки, папки, разделители, теги, ключевые слова и удалённые записи
    из places.sqlite, а также отсутствующие в БД закладки из bookmarkbackups/*.jsonlz4.
    """

    def __init__(self, parameters: dict, recordFields: dict):
        """
        Инициализация парсера закладок.

        Args:
            parameters (dict): параметры от Solver.
            recordFields (dict): схема столбцов таблицы Data.
        """
        super().__init__(parameters, recordFields)
        self._tz_offset_min: int = self._calc_tz_offset_minutes()

    @staticmethod
    def _calc_tz_offset_minutes() -> int:
        """Возвращает смещение часового пояса по умолчанию в минутах."""
        try:
            return int(_DEFAULT_TZ.utcoffset(None).total_seconds() // 60)
        except Exception:
            return 0

    @staticmethod
    def _extract_domain(url: str) -> str:
        """Извлекает домен (netloc) из URL."""
        if not url:
            return ''
        try:
            return urlsplit(url).netloc
        except ValueError:
            return ''

    def _fill_timestamps(self, prtime_primary: Any, prtime_modified: Any = None) -> None:
        """
        Заполняет поля DateTime_UTC, Timestamp_UTC, DateTime_Local,
        TimeZoneOffset и LastModified_UTC в self._record.
        """
        dt = self.prtime_to_datetime(prtime_primary)
        if dt is not None:
            self._record['DateTime_UTC'] = self.fmt_utc_text(dt)
            ft = self.fmt_filetime(dt)
            self._record['Timestamp_UTC'] = ft if isinstance(ft, int) else 0
            self._record['DateTime_Local'] = self.fmt_local_text(dt)
            self._record['TimeZoneOffset'] = self._tz_offset_min
        else:
            self._record['DateTime_UTC'] = ''
            self._record['Timestamp_UTC'] = 0
            self._record['DateTime_Local'] = ''
            self._record['TimeZoneOffset'] = 0

        dt_mod = self.prtime_to_datetime(prtime_modified)
        self._record['LastModified_UTC'] = self.fmt_utc_text(dt_mod)

    @staticmethod
    def _get_table_names(reader: Any) -> Set[str]:
        """Возвращает множество имён таблиц в открытой SQLite БД."""
        rows = reader.Fetch("SELECT name FROM sqlite_master WHERE type='table';")
        return {r[0] for r in rows if r}

    @staticmethod
    def _build_folder_path(
        parent_id: Optional[int],
        nodes: Dict[int, dict],
    ) -> str:
        """
        Восстанавливает полный путь папок от корня до родителя элемента
        с защитой от циклов.
        """
        parts: List[str] = []
        visited: Set[int] = set()
        cur_id = parent_id

        while cur_id is not None and cur_id in nodes and cur_id not in visited:
            visited.add(cur_id)
            node = nodes[cur_id]
            guid = node.get('guid') or ''
            if guid in _ROOT_TITLES:
                root_label = _ROOT_TITLES[guid]
                if root_label:
                    parts.append(root_label)
                break
            title = (node.get('title') or '').strip()
            parts.append(title if title else f'Folder_{cur_id}')
            cur_id = node.get('parent')

        parts.reverse()
        return ' / '.join(parts)

    async def Start(self) -> None:
        """Точка входа обработки всех профилей Firefox в STORAGE."""
        profiles = list(self.iter_profiles())
        if not profiles:
            self._warn('Профили Firefox не найдены в STORAGE')
            return

        if self._temp:
            os.makedirs(self._temp, exist_ok=True)

        total = len(profiles)
        for idx, (profile_name, profile_path) in enumerate(profiles, start=1):
            seen_guids: Set[str] = set()
            try:
                await self._parse_places_db(profile_name, profile_path, seen_guids)
                await self._parse_bookmark_backups(profile_name, profile_path, seen_guids)
            except (OSError, sqlite3.Error, ValueError) as exc:
                self._warn(f'Ошибка при обработке профиля {profile_name}: {exc}')
            await self._progress(
                f'{self._moduleName}: обработан профиль {profile_name}',
                int(idx * 100 / total),
            )

    async def _parse_places_db(
        self,
        profile_name: str,
        profile_path: str,
        seen_guids: Set[str],
    ) -> None:
        """Разбор закладок, тегов, ключевых слов и удалённых закладок из places.sqlite."""
        db_src_path = os.path.join(profile_path, 'places.sqlite')
        try:
            with self.open_sqlite_copy(profile_path, 'places.sqlite') as reader:
                if reader is None:
                    self._info(
                        f'Файл places.sqlite не найден или не может быть открыт в профиле {profile_name}'
                    )
                    return

                tables = self._get_table_names(reader)
                if 'moz_bookmarks' not in tables:
                    self._warn(f'Таблица moz_bookmarks отсутствует в {db_src_path}')
                    return

                # 1. Загрузка всех узлов moz_bookmarks
                bm_rows = reader.Fetch(
                    'SELECT id, type, fk, parent, position, title, '
                    'dateAdded, lastModified, guid '
                    'FROM moz_bookmarks ORDER BY parent ASC, position ASC, id ASC;'
                )
                nodes: Dict[int, dict] = {}
                tags_root_id: Optional[int] = None

                for row in bm_rows:
                    bm_id, bm_type, fk, parent, pos, title, date_added, last_mod, guid = row
                    node = {
                        'id': bm_id,
                        'type': bm_type,
                        'fk': fk,
                        'parent': parent,
                        'position': pos,
                        'title': title or '',
                        'dateAdded': date_added,
                        'lastModified': last_mod,
                        'guid': guid or '',
                    }
                    nodes[bm_id] = node
                    if guid == _TAGS_ROOT_GUID:
                        tags_root_id = bm_id

                # 2. Сбор тегов: в Firefox теги хранятся как подпапки внутри tags________
                tag_node_ids: Set[int] = set()
                tags_by_fk: Dict[int, List[str]] = {}
                if tags_root_id is not None:
                    tag_node_ids.add(tags_root_id)
                    tag_folders: Dict[int, str] = {}
                    for nid, node in nodes.items():
                        if node['parent'] == tags_root_id and node['type'] == 2:
                            tag_node_ids.add(nid)
                            tag_folders[nid] = (node['title'] or '').strip()

                    for nid, node in nodes.items():
                        if node['parent'] in tag_folders:
                            tag_node_ids.add(nid)
                            fk = node['fk']
                            tname = tag_folders[node['parent']]
                            if fk is not None and tname:
                                tags_by_fk.setdefault(fk, [])
                                if tname not in tags_by_fk[fk]:
                                    tags_by_fk[fk].append(tname)

                # 3. Загрузка moz_places (URL, page title, visit_count)
                places_by_id: Dict[int, Tuple[str, str, int]] = {}
                if 'moz_places' in tables:
                    for p_id, url, p_title, visit_cnt in reader.Fetch(
                        'SELECT id, url, title, visit_count FROM moz_places;'
                    ):
                        places_by_id[p_id] = (url or '', p_title or '', int(visit_cnt or 0))

                # 4. Загрузка ключевых слов из moz_keywords (если таблица существует)
                keywords_by_fk: Dict[int, List[str]] = {}
                if 'moz_keywords' in tables:
                    for place_id, kw in reader.Fetch(
                        'SELECT place_id, keyword FROM moz_keywords;'
                    ):
                        if place_id is not None and kw:
                            keywords_by_fk.setdefault(place_id, [])
                            if kw not in keywords_by_fk[place_id]:
                                keywords_by_fk[place_id].append(kw)

                # 5. Запись актуальных закладок, папок и разделителей
                for nid, node in nodes.items():
                    guid = node['guid']
                    if nid in tag_node_ids or guid == 'root________':
                        continue

                    if guid:
                        seen_guids.add(guid)

                    bm_type = node['type']
                    item_type = _BOOKMARK_TYPES.get(bm_type, f'Type_{bm_type}')

                    if guid in _ROOT_TITLES:
                        folder_path = ''
                        title = _ROOT_TITLES[guid]
                    else:
                        folder_path = self._build_folder_path(node['parent'], nodes)
                        title = node['title']

                    url = ''
                    visit_count = 0
                    fk = node['fk']
                    if fk is not None and fk in places_by_id:
                        url, page_title, visit_count = places_by_id[fk]
                        if not title and bm_type == 1:
                            title = page_title

                    self._fill_timestamps(node['dateAdded'], node['lastModified'])
                    self._record['ProfileName'] = profile_name
                    self._record['ItemType'] = item_type
                    self._record['FolderPath'] = folder_path
                    self._record['Title'] = title
                    self._record['URL'] = url
                    self._record['Domain'] = self._extract_domain(url)
                    self._record['Tags'] = ', '.join(tags_by_fk.get(fk, [])) if fk else ''
                    self._record['Keyword'] = ', '.join(keywords_by_fk.get(fk, [])) if fk else ''
                    self._record['VisitCount'] = visit_count
                    self._record['GUID'] = guid
                    self._record['Status'] = 'Active'
                    self._record['DataSource'] = db_src_path
                    await self._emit()

                # 6. Запись удалённых закладок из moz_bookmarks_deleted (при наличии)
                if 'moz_bookmarks_deleted' in tables:
                    for del_guid, date_removed in reader.Fetch(
                        'SELECT guid, dateRemoved FROM moz_bookmarks_deleted;'
                    ):
                        if del_guid:
                            seen_guids.add(del_guid)
                        self._fill_timestamps(date_removed, None)
                        self._record['ProfileName'] = profile_name
                        self._record['ItemType'] = 'Deleted'
                        self._record['FolderPath'] = ''
                        self._record['Title'] = ''
                        self._record['URL'] = ''
                        self._record['Domain'] = ''
                        self._record['Tags'] = ''
                        self._record['Keyword'] = ''
                        self._record['VisitCount'] = 0
                        self._record['GUID'] = del_guid or ''
                        self._record['Status'] = 'Deleted'
                        self._record['DataSource'] = db_src_path
                        await self._emit()
        except (OSError, sqlite3.Error) as exc:
            self._warn(f'Не удалось прочитать {db_src_path} (профиль {profile_name}): {exc}')
            self._reset_record()

    async def _parse_bookmark_backups(
        self,
        profile_name: str,
        profile_path: str,
        seen_guids: Set[str],
    ) -> None:
        """
        Разбор резервных копий из bookmarkbackups/*.jsonlz4 (и *.json).
        Добавляются только элементы, отсутствующие среди уже обработанных GUID.
        """
        backups_dir = os.path.join(profile_path, 'bookmarkbackups')
        if not os.path.isdir(backups_dir):
            return

        files = sorted(self._fcr.ListDir(backups_dir), reverse=True)
        for fname in files:
            fpath = os.path.join(backups_dir, fname)
            if not os.path.isfile(fpath):
                continue

            lower_name = fname.lower()
            try:
                if lower_name.endswith('.jsonlz4'):
                    with open(fpath, 'rb') as f:
                        json_bytes = _decompress_mozlz4(f.read())
                    tree = json.loads(json_bytes.decode('utf-8', errors='replace'))
                elif lower_name.endswith('.json'):
                    with open(fpath, 'r', encoding='utf-8', errors='replace') as f:
                        tree = json.load(f)
                else:
                    continue
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self._warn(f'Ошибка чтения резервной копии {fpath}: {exc}')
                continue

            await self._walk_backup_tree(tree, [], profile_name, fpath, seen_guids)

    async def _walk_backup_tree(
        self,
        node: Any,
        path_parts: List[str],
        profile_name: str,
        backup_path: str,
        seen_guids: Set[str],
    ) -> None:
        """Рекурсивный обход JSON-дерева резервной копии закладок."""
        if not isinstance(node, dict):
            return

        guid = node.get('guid') or ''
        type_code = node.get('typeCode')
        title = node.get('title') or ''

        if guid in _ROOT_TITLES:
            next_label = _ROOT_TITLES[guid]
            current_path = path_parts
        else:
            next_label = title.strip() or (f'Folder_{guid}' if guid else 'Folder')
            current_path = path_parts

        if guid and guid != 'root________' and guid not in seen_guids:
            seen_guids.add(guid)
            url = node.get('uri') or ''
            raw_tags = node.get('tags') or ''
            if isinstance(raw_tags, list):
                tags_str = ', '.join(str(t) for t in raw_tags if t)
            else:
                tags_str = str(raw_tags)

            item_type = _BOOKMARK_TYPES.get(type_code, f'Type_{type_code}')
            display_title = _ROOT_TITLES.get(guid, title)

            self._fill_timestamps(node.get('dateAdded'), node.get('lastModified'))
            self._record['ProfileName'] = profile_name
            self._record['ItemType'] = item_type
            self._record['FolderPath'] = ' / '.join(current_path)
            self._record['Title'] = display_title
            self._record['URL'] = url
            self._record['Domain'] = self._extract_domain(url)
            self._record['Tags'] = tags_str
            self._record['Keyword'] = node.get('keyword') or ''
            self._record['VisitCount'] = 0
            self._record['GUID'] = guid
            self._record['Status'] = 'BackupOnly'
            self._record['DataSource'] = backup_path
            await self._emit()

        children = node.get('children')
        if isinstance(children, list):
            next_parts = list(path_parts)
            if next_label:
                next_parts.append(next_label)
            for child in children:
                await self._walk_backup_tree(
                    child, next_parts, profile_name, backup_path, seen_guids
                )


class Parser:
    """
    Обёртка модуля FirefoxBookmarks для взаимодействия с Solver и OUTPUTWRITER.
    """

    def __init__(self, parameters: dict):
        """
        Инициализирует схему полей и внутренний парсер закладок.

        Args:
            parameters (dict): параметры запуска модуля от Solver.
        """
        self.__p = parameters
        self.__recordFields: Dict[str, str] = {
            'DateTime_UTC': 'TEXT',
            'Timestamp_UTC': 'INTEGER',
            'DateTime_Local': 'TEXT',
            'TimeZoneOffset': 'INTEGER',
            'LastModified_UTC': 'TEXT',
            'ProfileName': 'TEXT',
            'ItemType': 'TEXT',
            'FolderPath': 'TEXT',
            'Title': 'TEXT',
            'URL': 'TEXT',
            'Domain': 'TEXT',
            'Tags': 'TEXT',
            'Keyword': 'TEXT',
            'VisitCount': 'INTEGER',
            'GUID': 'TEXT',
            'Status': 'TEXT',
            'DataSource': 'TEXT',
        }
        self.__bookmarksParser = _FirefoxBookmarksParser(parameters, self.__recordFields)

    async def Start(self) -> Dict:
        """
        Запускает обработку закладок Firefox и сохраняет результат в выходную БД.

        Returns:
            Dict: словарь вида {имя_модуля: имя_файла_БД} или пустой словарь.
        """
        wr = self.__p['OUTPUTWRITER']
        if not self.__p['DBCONNECTION'].IsConnected():
            return {}

        fields: Dict[str, Tuple[str, int, str, str]] = {
            'DateTime_UTC': ('Дата добавления UTC', 160, 'datetime', 'Дата добавления закладки в UTC'),
            'Timestamp_UTC': ('Врем. метка UTC', 140, 'datetime', 'Метка времени FILETIME UTC'),
            'DateTime_Local': ('Дата добавления (лок.)', 160, 'datetime', 'Локальная дата добавления закладки'),
            'TimeZoneOffset': ('Часовой пояс (мин)', 100, 'integer', 'Смещение часового пояса в минутах'),
            'LastModified_UTC': ('Дата изменения UTC', 160, 'datetime', 'Дата последнего изменения в UTC'),
            'ProfileName': ('Профиль', 150, 'string', 'Имя каталога профиля Firefox'),
            'ItemType': ('Тип элемента', 100, 'string', 'Bookmark, Folder, Separator или Deleted'),
            'FolderPath': ('Папка', 250, 'string', 'Иерархический путь в дереве закладок'),
            'Title': ('Название', 220, 'string', 'Заголовок закладки или папки'),
            'URL': ('URL', 320, 'string', 'Адрес закладки'),
            'Domain': ('Домен', 160, 'string', 'Доменное имя из URL'),
            'Tags': ('Теги', 150, 'string', 'Теги закладки'),
            'Keyword': ('Ключевое слово', 120, 'string', 'Ключевое слово быстрого доступа'),
            'VisitCount': ('Посещений', 90, 'integer', 'Количество посещений по данным moz_places'),
            'GUID': ('GUID', 120, 'string', 'Идентификатор элемента Firefox'),
            'Status': ('Статус', 100, 'string', 'Active, Deleted или BackupOnly'),
            'DataSource': ('Источник данных', 250, 'string', 'Путь к исходному файлу'),
        }

        help_text = (
            f"{self.__p['MODULENAME']}:\n"
            "Анализ закладок браузера Mozilla Firefox (Linux).\n"
            "Источники: places.sqlite (moz_bookmarks, moz_places, moz_keywords, "
            "moz_bookmarks_deleted) и резервные копии bookmarkbackups/*.jsonlz4."
        )

        info = {
            'Name': self.__p['MODULENAME'],
            'Help': help_text,
            'Timestamp': self.__p['CASENAME'],
            'Vendor': 'LabFramework',
        }

        wr.SetFields(fields, self.__recordFields)
        wr.CreateDatabaseTables()
        try:
            await self.__bookmarksParser.Start()
        finally:
            wr.RemoveTempTables()
            await wr.CreateDatabaseIndexes(self.__p['MODULENAME'])
            wr.SetInfo(info)
            wr.WriteMeta()
            await wr.CloseOutput()

        return {self.__p['MODULENAME']: wr.GetDBName()}