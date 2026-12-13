# CyberDruzhina-PythonProject

Разработка совместного проекта на Python.

Creation of a module for researching Firefox's browsing history, cookies, cache, downloads, and bookmarks.

## FirefoxHistory · История посещений Firefox

[Запуск и выбор профиля](labframework/docs/FirefoxHistory-Kali.md) · [Поля SQLite и SQL-запрос](labframework/docs/places.md) · [Код парсера](labframework/Modules/FirefoxHistory/Parser.py) · [Тесты](labframework/tests/test_firefox_history.py)

Модуль показывает, **когда и как пользователь открыл страницу**. Каждое посещение занимает отдельную строку. Если Firefox сохранил связь с предыдущим посещением, в результате будет и адрес исходной страницы.

В Kali Linux модуль запускается из корня репозитория двумя командами.

```bash
cd labframework
python3 Run.py --module FirefoxHistory
```

Команда выбирает локальный профиль Firefox, обрабатывает снимок `places.sqlite` и выводит число посещений и путь к новой базе в `Cases/`. Для истории достаточно Python со стандартным модулем SQLite.

> **Для участников команды**
>
> История запускается через общий `Run.py`. При штатных настройках запуск без аргументов обрабатывает каталог `Source/` всеми модулями.

## Задачи проекта

- [ ] Create or rewrite Parser class in firefox's modules
- [ ] Create parser of firefox's data
