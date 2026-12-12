# -*- coding: utf-8 -*-
import sys
import types
from pathlib import Path

LAB_DIR = Path(__file__).resolve().parents[1]
if str(LAB_DIR) not in sys.path:
    sys.path.insert(0, str(LAB_DIR))

for _pkg, _attrs in (
    ('regipy', {'registry': types.SimpleNamespace(RegistryHive=object)}),
    ('construct', {'core': object}),
):
    try:
        __import__(_pkg)
    except ImportError:
        sys.modules[_pkg] = types.SimpleNamespace(**_attrs)

from Common.Routines import (
    DetectDeviceOS,
    RegistryFileHandler,
    SQLiteDatabaseInterface,
)


class _DummyLog:
    def Info(self, *args, **kwargs):
        pass

    def Warn(self, *args, **kwargs):
        pass

    def Error(self, *args, **kwargs):
        pass


def test_detect_device_os_host():
    detected = DetectDeviceOS()
    if sys.platform == 'win32':
        assert detected == 'Windows'
    elif sys.platform.startswith('linux'):
        assert detected == 'Linux'


def test_detect_device_os_by_markers(tmp_path: Path):
    win_root = tmp_path / 'win_box'
    (win_root / 'win32').mkdir(parents=True)
    assert DetectDeviceOS(str(win_root)) == 'Windows'

    linux_root = tmp_path / 'linux_box'
    (linux_root / '.mozilla').mkdir(parents=True)
    assert DetectDeviceOS(str(linux_root)) == 'Linux'


def test_check_create_folders_linux_style_path(tmp_path: Path):
    linux_db_path = f"{tmp_path.as_posix()}/Cases/linux_case/Mod_out.sqlite"
    db = SQLiteDatabaseInterface(linux_db_path, _DummyLog(), 'TestMod', True)
    try:
        db._CheckCreateFolders()
        assert (tmp_path / 'Cases' / 'linux_case').is_dir()
    finally:
        db.CloseConnection()


def test_registry_handler_linux_style_path(tmp_path: Path):
    src_dir = tmp_path / 'src'
    temp_dir = tmp_path / 'temp'
    src_dir.mkdir()
    temp_dir.mkdir()

    hive = src_dir / 'NTUSER.DAT'
    hive.write_bytes(b'stub')

    rfh = RegistryFileHandler(str(temp_dir), _DummyLog())
    # Передаём путь с прямыми слэшами (как на Linux) — раньше тут был IndexError
    rfh.SetStorageRegistryFileFullPath(hive.as_posix())
    rfh.GetRegistryHandle()
    assert not (temp_dir / 'NTUSER.DAT').exists()