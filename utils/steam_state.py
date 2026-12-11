"""Atomic updates to the Steam instance's JSON files."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock


state_lock = RLock()


def write_json(path, data):
    path = Path(path)
    with state_lock:
        temp = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        try:
            with temp:
                json.dump(data, temp, ensure_ascii=False, indent=2)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


@contextmanager
def edit_json(path):
    path = Path(path)
    with state_lock:
        old = json.loads(path.read_bytes()) if path.exists() else {}
        data = deepcopy(old)
        yield data
        if data != old:
            write_json(path, data)
