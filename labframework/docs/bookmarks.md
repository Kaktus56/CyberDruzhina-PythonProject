# FirefoxBookmarks — анализ закладок Mozilla Firefox

Модуль извлекает и нормализует данные о закладках, папках, разделителях, тегах, ключевых словах и удалённых записях браузера Mozilla Firefox (целевая ОС — **Linux**).

## 1. Места хранения файлов (Linux)

Профили Firefox в Linux по умолчанию располагаются по пути:
- Стандартная установка: `~/.mozilla/firefox/<profile_id>.<profile_name>/`
- Snap (Ubuntu и др.): `~/snap/firefox/common/.mozilla/firefox/<profile_id>.<profile_name>/`
- Flatpak: `~/.var/app/org.mozilla.firefox/.mozilla/firefox/<profile_id>.<profile_name>/`

Используемые файлы внутри каталога профиля:
1. **`places.sqlite`** (а также журналы `places.sqlite-wal` и `places.sqlite-shm` при режиме WAL) — основная база данных закладок и истории посещений.
2. **`bookmarkbackups/*.jsonlz4`** (и `*.json`) — автоматические резервные копии дерева закладок.

## 2. Форматы исходных файлов

### 2.1. База данных `places.sqlite` (SQLite 3)

Модуль обращается к следующим таблицам:

- **`moz_bookmarks`** — основная таблица дерева закладок:
  - `id` — внутренний идентификатор элемента;
  - `type` — тип записи (`1` — закладка, `2` — папка, `3` — разделитель);
  - `fk` — внешний ключ на `moz_places.id` (заполнен для закладок);
  - `parent` — `id` родительской папки (используется для восстановления полного пути);
  - `position` — порядок элемента внутри папки;
  - `title` — заголовок закладки или папки;
  - `dateAdded`, `lastModified` — временные метки в формате **PRTime** (64-битное целое, количество микросекунд с `1970-01-01 00:00:00 UTC`);
  - `guid` — уникальный 12-символьный идентификатор. Корневые контейнеры определяются по GUID: `root________`, `menu________`, `toolbar_____`, `unfiled_____`, `mobile______`, `tags________`.
  - **Теги** в современном Firefox хранятся как подпапки внутри системного корня `tags________`, а дочерние записи с `fk` связывают URL с соответствующим тегом.

- **`moz_places`** — таблица URL и статистики посещений (связь `moz_bookmarks.fk = moz_places.id`):
  - `url` — адрес страницы;
  - `title` — заголовок страницы (используется как резервный, если `moz_bookmarks.title` пуст);
  - `visit_count` — количество посещений.

- **`moz_keywords`** *(опционально)* — привязка ключевых слов быстрого доступа (`place_id`, `keyword`).

- **`moz_bookmarks_deleted`** *(опционально)* — журнал удалённых элементов (`guid`, `dateRemoved` в формате PRTime).

### 2.2. Резервные копии `bookmarkbackups/*.jsonlz4`

Формат **Mozilla LZ4 (`mozLz40`)**:
- байты `0..7` — сигнатура `mozLz40\0` (`6d 6f 7a 4c 7a 34 30 00`);
- байты `8..11` — размер распакованных данных (`uint32`, little-endian);
- байты `12..` — сжатый поток в формате raw LZ4 block.

После распаковки содержимое представляет собой JSON-дерево с полями `guid`, `typeCode`, `title`, `uri`, `dateAdded`, `lastModified`, `tags`, `keyword`, `children`. Из бэкапов извлекаются элементы, отсутствующие в `places.sqlite` (статус `BackupOnly`).

## 3. Схема выходной таблицы `Data`

| Поле               | Тип SQLite | Описание                                                           |
| ------------------ | ---------- | ------------------------------------------------------------------ |
| `DateTime_UTC`     | `TEXT`     | Дата добавления (или удаления) в UTC (`YYYY.MM.DD HH:MM:SS.micro`) |
| `Timestamp_UTC`    | `INTEGER`  | Метка времени в формате Microsoft FILETIME UTC                     |
| `DateTime_Local`   | `TEXT`     | Локальная дата и время                                             |
| `TimeZoneOffset`   | `INTEGER`  | Смещение часового пояса в минутах                                  |
| `LastModified_UTC` | `TEXT`     | Дата последнего изменения в UTC                                    |
| `ProfileName`      | `TEXT`     | Имя каталога профиля Firefox                                       |
| `ItemType`         | `TEXT`     | `Bookmark`, `Folder`, `Separator` или `Deleted`                    |
| `FolderPath`       | `TEXT`     | Восстановленный путь папок (через ` / `)                           |
| `Title`            | `TEXT`     | Название закладки или папки                                        |
| `URL`              | `TEXT`     | Полный URL закладки                                                |
| `Domain`           | `TEXT`     | Домен из URL                                                       |
| `Tags`             | `TEXT`     | Список тегов через запятую                                         |
| `Keyword`          | `TEXT`     | Ключевое слово быстрого доступа                                    |
| `VisitCount`       | `INTEGER`  | Количество посещений из `moz_places`                               |
| `GUID`             | `TEXT`     | Идентификатор элемента Firefox                                     |
| `Status`           | `TEXT`     | `Active`, `Deleted` или `BackupOnly`                               |
| `DataSource`       | `TEXT`     | Путь к исходному файлу (`places.sqlite` или `.jsonlz4`)            |