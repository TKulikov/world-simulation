"""Проверка формата и целостности контрольных точек."""

import json
import os
import tempfile
from hashlib import sha256
from pathlib import Path

from world_simulation.core.model import require


VERSION = 3


def fingerprint(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return sha256(payload.encode('utf-8')).hexdigest()


def checkpoint(payload: dict) -> dict:
    data = {'version': VERSION, **payload}
    return {**data, 'checksum': fingerprint(data)}


def read_checkpoint(document: dict) -> dict:
    if type(document.get('version')) is not int or document['version'] not in (2, VERSION):
        raise ValueError('Неподдерживаемая версия сохранения')
    data = {key: value for key, value in document.items() if key != 'checksum'}
    if document.get('checksum') != fingerprint(data):
        raise ValueError('Нарушена целостность сохранения')
    expected = {'version', 'scenario', 'turn', 'state', 'queue', 'serial', 'journal'}
    if not expected <= data.keys() <= expected | {'strategy', 'planning', 'pending_days', 'legacy_contacts_through', 'archive'}:
        raise ValueError('Неполная контрольная точка')
    return data


def read_json(path: Path) -> dict:
    def unique_keys(pairs):
        record = {}
        for key, value in pairs:
            require(key not in record, f'{path}: повторный ключ {key}')
            record[key] = value
        return record

    result = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_keys)
    require(isinstance(result, dict), f'{path}: ожидается объект JSON')
    return result


def save_json(path: Path, data: dict) -> None:
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, encoding='utf-8', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
