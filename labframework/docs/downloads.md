# Модуль FirefoxDownloads

Модуль предназначен для извлечения и нормализации данных о загрузках файлов из профилей браузера Mozilla Firefox (актуальные версии, хранящие историю загрузок в `places.sqlite`).

## Источники данных

Модуль перебирает профили Firefox в каталоге `STORAGE` (через `FirefoxBaseParser.iter_profiles()`) и безопасно копирует `places.sqlite` вместе с файлами журнала транзакций (`-wal`, `-shm`) во временный каталог `TEMP` (`open_sqlite_copy`).

Используемые таблицы `places.sqlite`:
- `moz_places` — URL источника загрузки (`url`), заголовок ресурса (`title`).
- `moz_annos` + `moz_anno_attributes` — аннотации загрузок:
  - `downloads/destinationFileURI` — URI сохранения (`file:///...`);
  - `downloads/destinationFileName` — резервное имя файла (если URI отсутствует);
  - `downloads/metaData` — JSON-метаданные (`state`, `endTime`, `fileSize`, `deleted`, `error`);
  - `dateAdded`, `lastModified` — временные метки в формате **PRTime** (микросекунды с 1970-01-01 UTC).
- `moz_historyvisits` (`visit_type = 7`, `TRANSITION_DOWNLOAD`) — события загрузок:
  - используется для извлечения `ReferrerURL` (через `from_visit`);
  - позволяет восстановить факт загрузки даже в случае очистки списка загрузок в UI Firefox (когда строки в `moz_annos` удалены, а визит в истории сохранился), а также ранние повторные загрузки одного и того же URL.

Строки `moz_annos` группируются по `place_id`, чтобы избежать дублирования записей из-за нескольких атрибутов на одну загрузку.

## Нормализация данных

- **Время:**
  - `dateAdded` / `visit_date` (PRTime, мкс) и `metaData.endTime` (Unix, мс) преобразуются через `Common.Routines.TimeConverter` в формат приложения `DateTime_UTC`, `DateTime_Local` (`FixedOffset(300, 'Asia/Yekaterinburg')`) и `Timestamp_UTC` (64-битный Windows FILETIME `INTEGER`).
- **Путь и имя файла:**
  - `destinationFileURI` декодируется из percent-encoding (включая UTF-8/кириллицу) с поддержкой путей Linux/macOS, Windows (`file:///C:/...`) и UNC (`file://server/share/...`). Выделяются `TargetPath` и `FileName`.
- **URL и домен:**
  - из `URL` выделяется `Domain` (включая `blob:https://...`).
- **Статус загрузки (`State`, `StateCode`):**
  - числовой код `metaData.state` переводится в текстовый статус (`Downloading`, `Finished`, `Failed`, `Canceled`, `Paused`, `Queued`, `Blocked (Parental)`, `Scanning`, `Blocked (Dirty/Malware)`, `Blocked (Policy)`). Для записей только из `moz_historyvisits` выставляется `StateCode = -1` и `Unknown (History visit only)`.
- **Ошибки и флаги:**
  - из `metaData.error` извлекаются причины ошибки/блокировки (`Error`), из `metaData.deleted` — признак удаления (`Deleted`).

## Структура выходной БД (`Data` и `Headers`)

| Поле (`Data`) | Тип SQLite | Описание |
|---|---|---|
| `DateTime_UTC` | `TEXT` | Дата и время начала загрузки (UTC) |
| `Timestamp_UTC` | `INTEGER` | Временная метка начала загрузки FILETIME (UTC), скрыта (`Width = -1`) |
| `DateTime_Local` | `TEXT` | Локальные дата и время начала загрузки |
| `TimeZoneOffset` | `INTEGER` | Смещение часового пояса в минутах (`300`) |
| `EndDateTime_UTC` | `TEXT` | Дата и время завершения загрузки (UTC) |
| `EndDateTime_Local` | `TEXT` | Локальные дата и время завершения загрузки |
| `Profile` | `TEXT` | Имя профиля Firefox |
| `FileName` | `TEXT` | Имя загруженного файла |
| `TargetPath` | `TEXT` | Нормализованный локальный путь сохранения |
| `URL` | `TEXT` | URL источника загрузки |
| `Domain` | `TEXT` | Хост/домен источника |
| `ReferrerURL` | `TEXT` | Страница перехода (`from_visit`) |
| `Title` | `TEXT` | Заголовок ресурса в `moz_places` |
| `FileSize` | `INTEGER` | Размер файла в байтах |
| `State` | `TEXT` | Нормализованный статус загрузки |
| `StateCode` | `INTEGER` | Исходный числовой код статуса |
| `Deleted` | `TEXT` | Признак удаления файла (`True`/`False`/пусто) |
| `Error` | `TEXT` | Подробности ошибки или блокировки |
| `ArtifactSource` | `TEXT` | Таблица-источник (`moz_annos` или `moz_historyvisits`) |
| `DataSource` | `TEXT` | Полный путь к исходному `places.sqlite` |

## Тестирование

Автотесты находятся в `tests/test_firefox_downloads.py` (`unittest`):
- модульные тесты нормализации URI, доменов, времени (`endTime` в мс), JSON-метаданных и статусов;
- интеграционные тесты на синтетических профилях (включая несколько профилей, WAL-журнал и очищенную историю загрузок);
- интеграционная проверка на реальном сгенерированном профиле Firefox (`tests/fixtures/profile_test/places.sqlite`).

Запуск тестов из каталога `labframework`:
```bash
python3 -m unittest tests/test_firefox_downloads.py -v
