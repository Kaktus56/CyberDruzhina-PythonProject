# История посещений Firefox

`Modules/FirefoxHistory/Parser.py` подключается через `Solver`. Модуль читает из `places.sqlite` записи `moz_historyvisits` и дополняет их сведениями из `moz_places`. Одно посещение даёт одну строку. Повторные посещения одного URL сохраняются отдельно. Записи страниц без посещений в выборку не попадают.

[Запуск и выбор источника](FirefoxHistory-Kali.md) · [Код модуля](../Modules/FirefoxHistory/Parser.py)

## Схема базы результатов

`Data` содержит строки посещений, `Headers` описывает поля для просмотра, `Info` хранит имя модуля, справку, дату запуска и поставщика. Каркас добавляет `ID` сам.

| Поле `Data` | Тип SQLite | Значение |
| --- | --- | --- |
| `DateTime_UTC` | `TEXT` | Время посещения в UTC в ISO 8601, с шестью знаками микросекунд |
| `Timestamp_UTC` | `INTEGER` | Исходное `visit_date` в микросекундах с 1970-01-01 UTC (PRTime) |
| `DateTime_Local` | `TEXT` | То же время с фиксированным смещением `+05:00` |
| `TimeZoneOffset` | `INTEGER` | `300`, смещение от UTC в минутах |
| `Profile` | `TEXT` | Имя папки локального профиля. При работе с выгрузкой — подпапка относительно `--source_folder` или `.` для корня |
| `VisitId`, `PlaceId` | `INTEGER` | Идентификаторы посещения и страницы внутри исходной базы |
| `URL`, `Title` | `TEXT` | Адрес и сохранённый в `moz_places` заголовок страницы |
| `VisitType`, `Transition` | `INTEGER`, `TEXT` | Исходный `visit_type` и его обозначение, например `LINK` или `RELOAD`. Неизвестный код сохраняется с обозначением `UNKNOWN` |
| `FromVisitId`, `ReferrerURL` | `INTEGER`, `TEXT` | Исходный `from_visit` и URL посещения, на которое он указывает. При отсутствии ссылки или записи URL будет `NULL` |
| `VisitCount` | `INTEGER` | Сохранённый Firefox счётчик `moz_places.visit_count` для страницы |
| `DataSource` | `TEXT` | Имя профиля и `places.sqlite` для локального запуска или путь к базе относительно каталога выгрузки |

Заголовок и счётчик берутся из записи страницы на момент создания снимка. Непредставимые даты, нулевые и отрицательные временные метки остаются в `Timestamp_UTC`, а соответствующие текстовые поля могут быть `NULL`.

## Как проверить

Откройте итоговую базу в любом просмотрщике SQLite и выполните следующий запрос.

```sql
SELECT Profile, DateTime_UTC, DateTime_Local, URL, Transition, ReferrerURL
FROM Data
ORDER BY Timestamp_UTC, Profile, VisitId;
```

## Источники

- [Файлы профиля Firefox](https://support.mozilla.org/en-US/kb/profiles-where-firefox-stores-user-data)
- [Схема Places в исходниках Firefox](https://searchfox.org/firefox-main/source/toolkit/components/places/nsPlacesTables.h)
- [Коды переходов Firefox](https://searchfox.org/firefox-main/source/toolkit/components/places/nsINavHistoryService.idl#1813)
- [Формат PRTime](https://firefox-source-docs.mozilla.org/nspr/reference/prtime.html)
