#!/usr/bin/env python3
"""Снять копию истории локального Firefox и запустить FirefoxHistory в labframework."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


def backup_database(source: sqlite3.Connection, snapshot: Path) -> None:
    # Фиксируем транзакцию чтения, чтобы одновременные записи не перезапускали копирование.
    source.execute('BEGIN')
    source.execute('SELECT count(*) FROM sqlite_schema').fetchone()
    with closing(sqlite3.connect(snapshot)) as target:
        source.backup(target, pages=256)


def make_snapshot(places: Path, snapshot: Path) -> None:
    snapshot.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(f'{places.as_uri()}?mode=ro', uri=True, timeout=1)) as source:
        backup_database(source, snapshot)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', type=Path, required=True, help='Каталог профиля Firefox для ручного выбора')
    args = parser.parse_args()

    project = Path(__file__).resolve().parent
    runner = project / 'Run.py'
    if not runner.is_file() or not (project / 'Modules/FirefoxHistory/Parser.py').is_file():
        parser.error('Запускай этот скрипт из проекта с Run.py и модулем FirefoxHistory.')

    os.umask(0o077)
    try:
        places = args.profile.expanduser().resolve() / 'places.sqlite'
        if not places.is_file():
            raise FileNotFoundError(f'В выбранном профиле нет базы: {places}')
        print(f'Профиль Firefox: {places.parent}', flush=True)
        settings = json.loads((project / 'Settings.json').read_text(encoding='utf-8-sig'))
        cases = project / settings['CaseFolder']
        output_name = f'history-{uuid4().hex[:12]}.sqlite'

        # Solver загружает все модули из рабочего каталога. Выбираем только историю
        # и даём каждому запуску свой Temp, сохраняя Cases и Logs проекта.
        with TemporaryDirectory(prefix='firefox-history-') as name:
            work = Path(name)
            modules = work / 'Modules'
            modules.mkdir()
            (modules / 'FirefoxHistory').symlink_to(project / 'Modules/FirefoxHistory', target_is_directory=True)
            logs = project / 'Logs'
            logs.mkdir(exist_ok=True)
            (work / 'Logs').symlink_to(logs, target_is_directory=True)
            settings.update(CaseFolder=str(cases), TemporaryFilesFolder='Temp')
            (work / 'Settings.json').write_text(json.dumps(settings), encoding='utf-8')
            source = work / 'Source'
            source.mkdir()
            make_snapshot(places, source / places.parent.name / 'places.sqlite')
            subprocess.run(
                [sys.executable, str(runner), '--source_folder', str(source), '--output_name', output_name],
                cwd=work, check=True,
            )

        result = next(cases.glob(f'*/FirefoxHistory_{output_name}'), None)
        if result is None:
            raise FileNotFoundError('FirefoxHistory не создал выходную базу. Проверь журнал в папке Logs/.')
        with closing(sqlite3.connect(f'{result.as_uri()}?mode=ro', uri=True)) as db:
            count, = db.execute('SELECT COUNT(*) FROM Data').fetchone()
        print(f'Посещений в результате: {count}')
        print(f'База SQLite: {result}')
        return 0
    except (OSError, sqlite3.Error, subprocess.CalledProcessError, RuntimeError, ValueError, KeyError) as error:
        print(f'FirefoxHistory: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
