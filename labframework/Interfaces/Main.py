# -*- coding: utf-8 -*-
"""
Модуль основного интерфейса

"""
import argparse
import os
from typing import Any, AnyStr, Dict
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from Common.Routines import FileContentReader
from Interfaces.LogInterface import LogInterface
from Interfaces.SettingsInterface import SettingsInterface
from Interfaces.Solver import Solver


# ----------------------------------------------------------------
class Interface:
    """
    Класс предназначен для управления различными функциями приложения,
    такими как инициализация настроек, журналирование сообщений,
    работа с файлами и запуск основного процесса обработки данных.
    """

    def __init__(self):
        # Время старта ПО для лога и создания каталога хранения результатов
        self.__appStartDateTime: str = str(datetime.now()).split('.')[0].replace(':', '_')

        # Интерфейс журналирования сообщений ПО
        os.makedirs('Logs', exist_ok=True)
        self.__log: LogInterface = LogInterface(self.__appStartDateTime)

        # Интерфейс инициализации настроек
        self.__settingsInterface: SettingsInterface = SettingsInterface(self.__log)

        # Интерфейс работы с файлами
        self.__fileContentReader: FileContentReader = FileContentReader()

        # Параметры из настроек
        self.__caseFolder: str = self.__settingsInterface.GetSettingValueByName('CaseFolder')
        self.__tempFolder: str = self.__settingsInterface.GetSettingValueByName('TemporaryFilesFolder')

        # Сформировать словарь интерфейсов приложения
        self.interfaces: dict = {'LOGGER': self.__log}

        self._solver: Solver = None

    @property
    def GetAppStartDateTime(self) -> AnyStr:
        """
        Метод возвращает время старта приложения в виде строки

        Returns:
            AnyStr: время старта приложения
        """
        return self.__appStartDateTime

    @property
    def GetSettings(self) -> Dict:
        """
        Метод возвращает все настройки приложения в виде словаря.

        Returns:
            Dict: словарь настроек
        """
        return self.__settingsInterface.GetSettings()

    def GetSettingValueByName(self, parameterName: str) -> Any:
        """
        Метод возвращает значение определённого параметра по имени

        Args:
            parameterName (str): имя параметра

        Returns:
            Any: значение
        """
        return self.__settingsInterface.GetSettingValueByName(parameterName)

    def __ClearTempFolder(self) -> None:
        """
        Метод очистки каталога временных файлов
        """
        if not os.path.exists(self.__tempFolder):
            os.mkdir(self.__tempFolder)
            message = f'Каталог временных файлов воссоздан: {self.__tempFolder}'
            self.__log.Info('Interface', message)
            return

        files: list = self.__fileContentReader.ListDir(self.__tempFolder)
        for file in files:
            filePath = os.path.join(os.getcwd(), self.__tempFolder, file)
            try:
                os.remove(filePath)
            except FileNotFoundError:
                continue

    def __CheckCaseFolder(self) -> None:
        """
        Метод проверки наличия и создания каталога с результатами
        """
        if not os.path.exists(self.__caseFolder):
            os.makedirs(self.__caseFolder, exist_ok=True)
            message = f'Каталог кейсов воссоздан: {self.__caseFolder}'
            self.__log.Info('Interface', message)

    @staticmethod
    def __HasFirefoxProfiles(sourceDir: str) -> bool:
        """Проверяет, есть ли в каталоге sourceDir хотя бы один профиль Firefox."""
        from Common.FirefoxRoutines import _PROFILE_MARKERS

        if not sourceDir or not os.path.isdir(sourceDir):
            return False
        if any(os.path.exists(os.path.join(sourceDir, marker)) for marker in _PROFILE_MARKERS):
            return True
        try:
            entries = os.listdir(sourceDir)
        except OSError:
            return False
        for name in entries:
            sub = os.path.join(sourceDir, name)
            if os.path.isdir(sub) and any(
                os.path.exists(os.path.join(sub, marker)) for marker in _PROFILE_MARKERS
            ):
                return True
        return False

    async def Run(self) -> int:
        """Обработать подготовленный источник или выбранный профиль Firefox."""
        firefox_dir_modules = {
            'FirefoxBookmarks',
            'FirefoxDownloads',
            'FirefoxCookies',
            'FirefoxCache',
        }
        firefox_modules = firefox_dir_modules | {'FirefoxHistory'}

        cli = argparse.ArgumentParser(description='CFIR Laboratories Framework')
        cli.add_argument('--module', help='Запустить один модуль из Modules, например FirefoxHistory')
        inputs = cli.add_mutually_exclusive_group()
        inputs.add_argument('--source_folder', help='Каталог выгрузки (обычно Source)')
        inputs.add_argument('--profile', type=Path, help='Папка профиля Firefox (для модулей Firefox*)')
        cli.add_argument('--output_name', help='Имя файла результата без префикса модуля')
        args = cli.parse_args()

        if args.module is None and args.source_folder is None and args.profile is None:
            args.module = self.GetSettings.get('DefaultModule')
        if args.profile is not None:
            if args.module is None:
                args.module = 'FirefoxHistory'
            elif args.module not in firefox_modules:
                cli.error('--profile поддерживается только для модулей Firefox')

        source = args.source_folder if args.source_folder is not None else 'Source'
        output = args.output_name or 'result.sqlite'

        if args.module == 'FirefoxHistory':
            # Для истории используются отдельные временные каталоги на каждый запуск.
            if args.source_folder is not None and not os.path.isdir(args.source_folder):
                cli.error(f'Укажите существующий каталог выгрузки: {args.source_folder}')
            if args.source_folder is None:
                from Common.FirefoxRoutines import find_places
                try:
                    places = find_places(args.profile)
                except OSError as error:
                    cli.error(str(error))
                print(f'Профиль Firefox: {places.parent}', flush=True)
                source = str(places)
                output = args.output_name or f'history-{uuid4().hex[:12]}.sqlite'
        else:
            if args.module in firefox_dir_modules:
                if args.source_folder is not None and not os.path.isdir(args.source_folder):
                    cli.error(f'Укажите существующий каталог выгрузки: {args.source_folder}')
                if args.profile is not None:
                    from Common.FirefoxRoutines import _PROFILE_MARKERS
                    profile_dir = args.profile.expanduser().resolve()
                    if not profile_dir.is_dir():
                        cli.error(f'Укажите существующую папку профиля Firefox: {profile_dir}')
                    if not any((profile_dir / marker).exists() for marker in _PROFILE_MARKERS):
                        cli.error(f'В выбранной папке нет артефактов Firefox: {profile_dir}')
                    print(f'Профиль Firefox: {profile_dir}', flush=True)
                    source = str(profile_dir)
                elif args.source_folder is None and not self.__HasFirefoxProfiles(source):
                    from Common.FirefoxRoutines import find_places
                    try:
                        places = find_places(None)
                    except OSError as error:
                        cli.error(str(error))
                    print(f'Профиль Firefox: {places.parent}', flush=True)
                    source = str(places.parent)
            self.__ClearTempFolder()

        self.__CheckCaseFolder()
        self._solver = Solver(self.GetSettings, self.__appStartDateTime, self.interfaces, source, output)
        result = await self._solver.Start(only_module=args.module)
        if args.module and not result:
            cli.exit(1, f'{args.module}: нет результата. Проверьте модуль, источник и журнал в Logs/.\n')
        return 0
