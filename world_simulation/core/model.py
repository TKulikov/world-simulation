"""Чтение именованных записей и проверка числовых величин."""

from copy import deepcopy
from typing import Any


def named_records(data: dict, key: str, model: type) -> dict:
    records = data[key]
    if (not isinstance(records, dict) or not all(isinstance(name, str) and name and isinstance(entry, dict)
                                                for name, entry in records.items())):
        raise ValueError(f'{key}: ожидается объект с непустыми идентификаторами и записями')
    try:
        return {name: model(**deepcopy(entry)) for name, entry in records.items()}
    except TypeError as error:
        raise ValueError(f'{key}: {error}') from error


def integer(value: Any, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


COMBAT_SCALE = 10


def combat_rating(value: Any) -> bool:
    return integer(value) or (type(value) is float and 0 <= value < float('inf')
                              and value == round(value, 1))


def combat_points(value: int | float) -> int:
    return round(value * COMBAT_SCALE)


def combat_value(points: int) -> int | float:
    whole, fraction = divmod(points, COMBAT_SCALE)
    return whole if fraction == 0 else points / COMBAT_SCALE


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)
