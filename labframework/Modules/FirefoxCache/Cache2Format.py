# -*- coding: utf-8 -*-
"""Кроссплатформенный разбор записей дискового кэша Firefox (cache2/entries)."""

import os
import struct
from pathlib import Path
from typing import Dict, Optional


def extract_url(raw_key: str) -> str:
    """Выделяет URL из ключа записи cache2 (после префикса контекста/атрибутов)."""
    if not raw_key:
        return ''
    for scheme in ('https://', 'http://'):
        idx = raw_key.find(scheme)
        if idx != -1:
            return raw_key[idx:]
    return raw_key


def is_cache2_entry_name(name: str) -> bool:
    """Проверяет, что имя файла похоже на SHA-1 хэш записи cache2/entries."""
    if len(name) != 40:
        return False
    return all(ch in '0123456789abcdefABCDEF' for ch in name)


def parse_cache2_entry(file_path: os.PathLike | str) -> Optional[Dict[str, object]]:
    """Разбирает файл записи cache2/entries; возвращает None для битых/коротких файлов."""
    path = Path(file_path)
    try:
        file_size = path.stat().st_size
    except OSError:
        return None
    if file_size < 4:
        return None

    with path.open('rb') as f:
        f.seek(-4, os.SEEK_END)
        meta_offset = struct.unpack('>I', f.read(4))[0]
        if meta_offset >= file_size - 4:
            return None

        body_size = meta_offset
        f.seek(meta_offset, os.SEEK_SET)
        meta_blob = f.read(file_size - 4 - meta_offset)

    key = ''
    fetch_count = 0
    last_fetched_ts = 0
    last_modified_ts = 0
    expiration_ts = 0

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
        ) = struct.unpack('>IIIIIIII', meta_blob[:32])

        raw_key_start = 32
        raw_key_end = min(len(meta_blob), raw_key_start + key_size)
        if key_size > 0 and raw_key_end > raw_key_start:
            raw_key = meta_blob[raw_key_start:raw_key_end].rstrip(b'\x00')
            key = raw_key.decode('utf-8', errors='replace')

    return {
        'EntryHash': path.name.upper(),
        'Key': key,
        'Url': extract_url(key),
        'BodySize': body_size,
        'FetchCount': fetch_count,
        'LastFetchedTs': last_fetched_ts,
        'LastModifiedTs': last_modified_ts,
        'ExpirationTs': expiration_ts,
    }