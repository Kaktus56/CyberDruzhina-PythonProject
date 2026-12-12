# -*- coding: utf-8 -*-
"""
Разбор бинарного формата записей дискового кэша Firefox (cache2/entries).
"""

import os
import struct
from typing import Dict, Optional


def extract_url(raw_key: str) -> str:
    """
    Выделяет URL из строки ключа записи cache2.
    Ключ может содержать префикс контекста или атрибутов до http:// или https://.
    """
    if not raw_key:
        return ""
    for scheme in ("https://", "http://"):
        idx = raw_key.find(scheme)
        if idx != -1:
            return raw_key[idx:]
    return raw_key


def parse_cache2_entry(file_path: str) -> Optional[Dict[str, object]]:
    """
    Читает файл записи из cache2/entries и возвращает словарь полей.
    Возвращает None для пустых или повреждённых файлов.
    """
    file_size = os.path.getsize(file_path)
    if file_size < 4:
        return None

    with open(file_path, "rb") as f:
        # Последние 4 байта (big-endian uint32) — смещение блока метаданных
        f.seek(-4, os.SEEK_END)
        meta_offset = struct.unpack(">I", f.read(4))[0]

        if meta_offset >= file_size - 4:
            return None

        body_size = meta_offset
        f.seek(meta_offset, os.SEEK_SET)
        meta_blob = f.read(file_size - 4 - meta_offset)

    key = ""
    fetch_count = 0
    last_fetched_ts = 0
    last_modified_ts = 0
    expiration_ts = 0

    # Заголовок CacheFileMetadata v2/v3: 8 полей по 4 байта (big-endian)
    if len(meta_blob) >= 32:
        (
            _version,
            fetch_count,
            last_fetched_ts,
            last_modified_ts,
            _frecency,
            expiration_ts,
            key_size,
            _flags,
        ) = struct.unpack(">IIIIIIII", meta_blob[:32])

        raw_key_start = 32
        raw_key_end = min(len(meta_blob), raw_key_start + key_size)
        if key_size > 0 and raw_key_end > raw_key_start:
            raw_key = meta_blob[raw_key_start:raw_key_end].rstrip(b"\x00")
            key = raw_key.decode("utf-8", errors="replace")

    return {
        "EntryHash": os.path.basename(file_path).upper(),
        "Key": key,
        "Url": extract_url(key),
        "BodySize": body_size,
        "FetchCount": fetch_count,
        "LastFetchedTs": last_fetched_ts,
        "LastModifiedTs": last_modified_ts,
        "ExpirationTs": expiration_ts,
    }