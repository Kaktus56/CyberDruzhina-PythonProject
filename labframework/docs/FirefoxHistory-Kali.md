# История Firefox в Kali Linux

## Обычный запуск

Открой терминал в каталоге `labframework`, где лежат `Run.py` и `run_firefox_history.py`. Запускай программу под тем же пользователем Linux, который работает в Firefox.

```bash
.venv/bin/python run_firefox_history.py
```

Эта же команда подходит после перезагрузки. Программа найдёт профиль Firefox, сделает временный снимок истории и напечатает количество посещений и полный путь к SQLite в `Cases/`. При каждом запуске создаётся отдельный файл. Если Firefox продолжает менять базу и программа попросила закрыть браузер, закрой его и повтори запуск.

## Первая настройка

Для новой копии проекта создай окружение с Python 3.12. Нужны `uv` и компилятор `gcc`. Если они уже установлены, выполни команды из каталога `labframework`.

```bash
uv venv --python 3.12 .venv &&
CC=gcc uv pip install --python .venv/bin/python -r requirements.txt
```

На Kali Rolling недостающие инструменты можно установить через `sudo apt update && sudo apt install uv build-essential`. Если интернет недоступен, но Python 3.12 и пакеты уже есть в кэше после предыдущего запуска, добавь `--offline` к обеим командам настройки (`uv venv --offline` и `uv pip install --offline`). Готовое окружение работает без интернета.

## Выбор профиля и проверка

Первой строкой программа показывает выбранный профиль. Для другого профиля передай путь к папке с `places.sqlite`:

```bash
.venv/bin/python run_firefox_history.py --profile "/путь/к/профилю"
```

Открой итоговую SQLite в просмотрщике и посмотри таблицу `Data`. Для проверки самой программы запусти тесты на синтетических данных. Успешный итог — `OK`.

```bash
.venv/bin/python -m unittest discover -s tests -p test_firefox_history.py -v
```
