"""Параметры моделей из окружения и файла .env."""

import os
from pathlib import Path


_ENV_FILE = Path(__file__).resolve().parents[2] / '.env'


def _model_setting(name):
    if name in os.environ:
        return os.environ[name]
    try:
        lines = _ENV_FILE.read_text(encoding='utf-8-sig').splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        key, separator, value = line.partition('=')
        if separator and key.strip() == name:
            value = value.strip()
            if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
                value = value[1:-1]
            return value or None
    return None
