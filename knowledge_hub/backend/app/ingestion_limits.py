"""导入和人工维护修订共用的切片上限。"""
from pathlib import PureWindowsPath

MAX_CHUNKS_PER_REVISION = 10_000
MAX_CHUNK_BYTES = 65_535
MAX_UPLOAD_FILES = 20
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def safe_import_basename(name):
    return (bool(name) and name == name.rstrip(" .")
            and not any(char in '<>:"/\\|?*' or ord(char) < 32 for char in name)
            and not PureWindowsPath(name).is_reserved())
