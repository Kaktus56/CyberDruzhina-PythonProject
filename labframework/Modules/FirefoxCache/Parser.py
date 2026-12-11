# -*- coding: utf-8 -*-
"""
Модуль обработки Firefox Cache

"""

import os
import struct
from typing import Dict, Optional
from Common.FirefoxRoutines import FirefoxBaseParser

#----------------------------------------------------------------------
class Parser:
    def __init__(self, parameters: dict):
        self.__p = parameters
        self.__recordFields = {'DataSource': 'TEXT'}  # TODO: схема после утверждения

    async def Start(self) -> Dict:
        wr = self.__p['OUTPUTWRITER']
        if not self.__p['DBCONNECTION'].IsConnected():
            return {}
        fields = {'DataSource': ('Источник данных', 230, 'string', 'Путь к файлу')}
        info = {'Name': self.__p['MODULENAME'], 'Help': 'TODO',
                'Timestamp': self.__p['CASENAME'], 'Vendor': 'LabFramework'}
        wr.SetFields(fields, self.__recordFields)
        wr.CreateDatabaseTables()
        try:
            await wr.WriteRecord(('stub',))  # TODO: заменить парсингом
        finally:
            wr.RemoveTempTables()
            await wr.CreateDatabaseIndexes(self.__p['MODULENAME'])
            wr.SetInfo(info); wr.WriteMeta()
            await wr.CloseOutput()
        return {self.__p['MODULENAME']: wr.GetDBName()}

