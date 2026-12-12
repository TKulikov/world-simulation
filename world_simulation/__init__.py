"""Публичный Python API движка пошаговой симуляции."""

from world_simulation.core.persistence import read_json, save_json
from world_simulation.core.simulation import Simulation

__all__ = ['Simulation', 'read_json', 'save_json']
