#!/usr/bin/env python3
"""Снять копию кэша (cache2) локального Firefox и запустить модуль кэша в labframework."""

import argparse
import configparser
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


def profile_candidates(root: Path) -> Iterator[tuple[Path, int]]:
    """Вернуть каталоги профилей с приоритетом настроек Firefox."""
    settings = configparser.ConfigParser(interpolation=None)
    try:
        settings.read(root / 'profiles.ini', encoding='utf-8-sig')
    except (configparser.Error, UnicodeError) as error:
        print(f'Не удалось разобрать {root / "profiles.ini"}: {error}', file=sys.stderr)
        settings.clear()

    for name in settings.sections():
        section = settings[name]
        if name.startswith('Install'):
            if path := section.get('Default'):
                yield root / path, 2
        elif name.startswith('Profile'):
            if path := section.get('Path'):
                yield root / path, int(section.get('Default') == '1')

    for cache_dir in root.glob('*/cache2'):
        yield cache_dir.parent, 0


def _cache_mtime_ns(cache2_dir: Path) -> int:
    entries_dir = cache2_dir / 'entries'
    latest = cache2_dir.stat().st_mtime_ns
    if entries_dir.is_dir():
        try:
            latest = max(latest, entries_dir.stat().st_mtime_ns)
            for entry in entries_dir.iterdir():
                try:
                    latest = max(latest, entry.stat().st_mtime_ns)
                except OSError:
                    pass
        except OSError:
            pass
    return latest


def find_cache_dir(profile: Path | None) -> Path:
    """Найти каталог cache2 указанного или самого свежего профиля Firefox."""
    if profile is not None:
        resolved = profile.expanduser().resolve()
        cache2 = resolved if resolved.name == 'cache2' else resolved / 'cache2'
        if cache2.is_dir():
            return cache2
        raise FileNotFoundError(f'В выбранном профиле нет каталога cache2: {cache2}')

    home = Path.home()
    config = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config')
    roots = (
        home / '.mozilla/firefox',
        config / 'mozilla/firefox',
        home / '.var/app/org.mozilla.firefox/.mozilla/firefox',
        home / 'snap/firefox/common/.mozilla/firefox',
    )
    candidates: list[tuple[int, int, Path]] = []
    for root in roots:
        for directory, priority in profile_candidates(root):
            cache2 = directory.resolve() / 'cache2'
            if not cache2.is_dir():
                continue
            candidates.append((priority, _cache_mtime_ns(cache2), cache2))

    if not candidates:
        raise FileNotFoundError(
            'Профиль Firefox с каталогом cache2 не найден. Укажи путь через --profile.'
        )
    return max(candidates)[2]


def copy_cache_snapshot(cache2_src: Path, cache2_dst: Path) -> int:
    """
    Скопировать cache2/entries (и index при наличии) во временный каталог Source.
    Возвращает число скопированных файлов записей.
    """
    cache2_dst.mkdir(parents=True, exist_ok=True)
    entries_src = cache2_src / 'entries'
    entries_dst = cache2_dst / 'entries'
    entries_dst.mkdir(parents=True, exist_ok=True)

    copied = 0
    if entries_src.is_dir():
        for entry in entries_src.iterdir():
            if not entry.is_file():
                continue
            try:
                shutil.copyfile(entry, entries_dst / entry.name)
                copied += 1
            except OSError:
                # Файл мог быть удалён или заблокирован активным Firefox.
                continue

    index_src = cache2_src / 'index'
    if index_src.is_file():
        try:
            shutil.copyfile(index_src, cache2_dst / 'index')
        except OSError:
            pass

    return copied


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--profile',
        type=Path,
        help='Каталог профиля Firefox (или напрямую каталог cache2) для ручного выбора',
    )
    parser.add_argument(
        '--module',
        default='FirefoxCache',
        help='Имя каталога модуля кэша в Modules/ (по умолчанию: FirefoxCache)',
    )
    args = parser.parse_args()

    project = Path(__file__).resolve().parent
    runner = project / 'Run.py'
    module_src = project / 'Modules' / args.module
    if not runner.is_file() or not (module_src / 'Parser.py').is_file():
        parser.error(
            f'Запускай этот скрипт из корня проекта с Run.py и модулем Modules/{args.module}.'
        )

    os.umask(0o077)
    try:
        cache2_src = find_cache_dir(args.profile)
        profile_name = (
            cache2_src.parent.name if cache2_src.name == 'cache2' else cache2_src.name
        )
        print(f'Каталог кэша Firefox: {cache2_src}', flush=True)

        settings = json.loads((project / 'Settings.json').read_text(encoding='utf-8-sig'))
        case_name = f'firefox-cache-{uuid4().hex[:12]}'
        output_name = f'{case_name}\\{args.module}_{case_name}.sqlite'
        cases = project / settings['CaseFolder']

        with TemporaryDirectory(prefix='firefox-cache-') as name:
            work = Path(name)
            modules = work / 'Modules'
            modules.mkdir()
            (modules / args.module).symlink_to(module_src, target_is_directory=True)

            logs = project / 'Logs'
            logs.mkdir(exist_ok=True)
            (work / 'Logs').symlink_to(logs, target_is_directory=True)

            settings.update(CaseFolder=str(cases), TemporaryFilesFolder='Temp')
            (work / 'Settings.json').write_text(json.dumps(settings), encoding='utf-8')

            source = work / 'Source'
            copied = copy_cache_snapshot(cache2_src, source / profile_name / 'cache2')
            print(f'Скопировано файлов записей cache2/entries: {copied}', flush=True)

            sitecustomize = work / 'sitecustomize.py'
            sitecustomize.write_text(
                'import asyncio\n'
                'try:\n'
                '    asyncio.get_running_loop()\n'
                'except RuntimeError:\n'
                '    asyncio.set_event_loop(asyncio.new_event_loop())\n',
                encoding='utf-8',
            )

            env = os.environ.copy()
            current_pp = env.get('PYTHONPATH', '')
            env['PYTHONPATH'] = f'{work}{os.pathsep}{current_pp}' if current_pp else str(work)

            subprocess.run(
                [
                    sys.executable,
                    str(runner),
                    '--source_folder',
                    str(source),
                    '--output_name',
                    output_name,
                ],
                cwd=work,
                env=env,
                check=True,
            )

        result = next(cases.glob(f'*/{args.module}_{output_name}'), None)
        if result is None:
            raise FileNotFoundError(
                f'{args.module} не создал выходную базу. Проверь журнал в папке Logs/.'
            )

        with closing(sqlite3.connect(f'{result.as_uri()}?mode=ro', uri=True)) as db:
            count, = db.execute('SELECT COUNT(*) FROM Data').fetchone()

        print(f'Записей кэша в результате: {count}')
        print(f'База SQLite: {result}')
        return 0
    except (
        OSError,
        sqlite3.Error,
        subprocess.CalledProcessError,
        RuntimeError,
        ValueError,
        KeyError,
    ) as error:
        print(f'{args.module}: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())