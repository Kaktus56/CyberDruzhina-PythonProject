"""Извлечение посещений Firefox из копий баз Places."""

import sqlite3
import sys
from datetime import timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from Common.FirefoxRoutines import FirefoxBaseParser, open_firefox_sqlite


# Тип SQLite, заголовок, ширина, тип в Headers, описание.
FIELDS = {
    'DateTime_UTC': ('TEXT', 'Время UTC', 210, 'datetime', 'Время посещения в UTC'),
    'Timestamp_UTC': ('INTEGER', 'Метка PRTime', 155, 'integer', 'Микросекунды с 1970-01-01 UTC'),
    'DateTime_Local': ('TEXT', 'Местное время', 220, 'datetime', 'Время посещения при UTC+05:00'),
    'TimeZoneOffset': ('INTEGER', 'Смещение', 90, 'integer', 'Смещение от UTC в минутах'),
    'Profile': ('TEXT', 'Профиль', 160, 'string', 'Каталог профиля относительно источника'),
    'VisitId': ('INTEGER', 'ID посещения', 105, 'integer', 'Идентификатор в moz_historyvisits'),
    'PlaceId': ('INTEGER', 'ID страницы', 100, 'integer', 'Идентификатор страницы в moz_places'),
    'URL': ('TEXT', 'URL', 310, 'string', 'Адрес посещённой страницы'),
    'Title': ('TEXT', 'Заголовок', 240, 'string', 'Заголовок страницы, записанный в moz_places'),
    'VisitType': ('INTEGER', 'Код перехода', 105, 'integer', 'Исходный код Firefox'),
    'Transition': ('TEXT', 'Тип перехода', 160, 'string', 'Обозначение типа перехода'),
    'FromVisitId': ('INTEGER', 'ID исходного посещения', 130, 'integer', 'Исходное значение from_visit'),
    'ReferrerURL': ('TEXT', 'Исходный URL', 310, 'string', 'URL посещения, на которое указывает from_visit'),
    'VisitCount': ('INTEGER', 'Счётчик страницы', 120, 'integer', 'Значение visit_count из moz_places'),
    'DataSource': ('TEXT', 'Источник данных', 230, 'string', 'Путь к places.sqlite относительно источника'),
}

TRANSITIONS = {
    1: 'LINK',
    2: 'TYPED',
    3: 'BOOKMARK',
    4: 'EMBED',
    5: 'REDIRECT_PERMANENT',
    6: 'REDIRECT_TEMPORARY',
    7: 'DOWNLOAD',
    8: 'FRAMED_LINK',
    9: 'RELOAD',
}
LOCAL_OFFSET = 300
LOCAL_ZONE = timezone(timedelta(minutes=LOCAL_OFFSET))

VISITS_QUERY = '''
    SELECT v.id, v.place_id, v.visit_date, v.visit_type, v.from_visit,
           p.url, p.title, p.visit_count, origin.url
    FROM moz_historyvisits AS v
    LEFT JOIN moz_places AS p ON p.id = v.place_id
    LEFT JOIN moz_historyvisits AS previous ON previous.id = v.from_visit AND v.from_visit <> 0
    LEFT JOIN moz_places AS origin ON origin.id = previous.place_id
    ORDER BY v.visit_date, v.id
'''


class Parser(FirefoxBaseParser):
    def __init__(self, parameters: dict):
        super().__init__(parameters, {name: field[0] for name, field in FIELDS.items()})

    def _format_times(self, timestamp):
        visit_time = self.prtime_to_datetime(timestamp) if isinstance(timestamp, int) else None
        if visit_time is None:
            return None, None, None
        utc = visit_time.isoformat(sep=' ', timespec='microseconds')
        try:
            local = visit_time.astimezone(LOCAL_ZONE).isoformat(sep=' ', timespec='microseconds')
        except OverflowError:
            return utc, None, None
        return utc, local, LOCAL_OFFSET

    def _history_sources(self):
        storage = Path(self._storage)
        if storage.is_file() and storage.name == 'places.sqlite':
            yield storage, Path(storage.parent.name) / storage.name, True
            return
        for _, directory in self.iter_profiles():
            places = Path(directory) / 'places.sqlite'
            if places.is_file():
                yield places, places.relative_to(storage), False

    async def _write_profile(self, places: Path, source: Path, live: bool) -> int:
        count = 0
        with open_firefox_sqlite(places, live=live) as reader:
            visits = reader.execute(VISITS_QUERY)
            for visit in visits:
                visit_id, place_id, timestamp, visit_type, from_id, url, title, total, referrer = visit
                utc, local, offset = self._format_times(timestamp)
                transition = TRANSITIONS.get(visit_type, 'UNKNOWN') if visit_type is not None else None
                await self._wr.WriteRecord((
                    utc, timestamp, local, offset, source.parent.as_posix(),
                    visit_id, place_id, url, title, visit_type, transition,
                    from_id, referrer, total, source.as_posix(),
                ))
                count += 1
        return count

    def _save_case(self) -> None:
        # Готовим файл рядом с результатом, чтобы заменить его одним переименованием.
        destination = Path(self._db.GetDatabasePath())
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent, prefix='.firefox-history-') as temp:
            snapshot = Path(temp) / destination.name
            self._wr.CommitRecords()
            self._db.Exec('VACUUM INTO ?', (str(snapshot),))
            snapshot.chmod(0o600)
            snapshot.replace(destination)

    async def Start(self) -> dict[str, str] | None:
        try:
            if not self._db.IsConnected():
                self._error('Не удалось открыть базу результатов.')
                return None

            self._wr.SetFields({name: field[1:] for name, field in FIELDS.items()}, self._recordFields)
            self._wr.CreateDatabaseTables()
            profiles = 0
            total = 0
            for places, source, live in self._history_sources():
                self._db.Exec('SAVEPOINT firefox_profile')
                try:
                    count = await self._write_profile(places, source, live)
                except (OSError, sqlite3.Error) as error:
                    self._db.Exec('ROLLBACK TO firefox_profile')
                    message = f'{source.as_posix()} пропущен. Ошибка чтения базы: {error}'
                    self._warn(message)
                    if live:
                        print(message, file=sys.stderr)
                else:
                    profiles += 1
                    total += count
                    self._info(f'{source.as_posix()} — посещений: {count}.')
                finally:
                    self._db.Exec('RELEASE firefox_profile')

            if not profiles:
                self._warn('В источнике нет читаемой places.sqlite со схемой истории Firefox.')
                return None

            self._wr.SetInfo({
                'Name': self._moduleName,
                'Help': 'История Firefox из moz_historyvisits и moz_places. Timestamp_UTC хранит PRTime.',
                'Timestamp': self._p['CASENAME'],
                'Vendor': 'LabFramework',
            })
            self._wr.WriteMeta()
            await self._wr.CreateDatabaseIndexes(self._moduleName)
            self._save_case()
            self._info(f'Обработано профилей: {profiles}. Записано посещений: {total}.')
            print(f'Посещений в результате: {total}')
            print(f'База SQLite: {Path(self._db.GetDatabasePath()).resolve()}')
            return {self._moduleName: self._wr.GetDBName()}
        except (OSError, sqlite3.Error) as error:
            self._error(f'Не удалось сформировать базу результатов: {error}')
            return None
        finally:
            self._db.CloseConnection()
