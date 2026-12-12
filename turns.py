"""Запуск из командной строки и совместимый импорт Simulation."""

from world_simulation import Simulation, read_json, save_json
from world_simulation.cli.commands import run_cli

__all__ = ['Simulation', 'read_json', 'save_json', 'main']


def main() -> int:
    return run_cli(Simulation)


if __name__ == '__main__':
    raise SystemExit(main())
