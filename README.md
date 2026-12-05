# World Simulation

Детерминированный движок пошаговой симуляции вымышленных миров. Карта, акторы, ресурсы, склады, отряды, события и приказы задаются в сценарии JSON. Движок рассчитывает перемещение, торговлю, снабжение, конфликты и политические события. Журнал хода можно сохранить, продолжить или воспроизвести.

## Запуск

Требуется Python 3.10 или новее. Все зависимости входят в стандартную библиотеку. После клонирования из корня репозитория выполните:

```sh
python -B turns.py validate scenarios/river_crossing.json
python -B turns.py run scenarios/river_crossing.json --turns 2 --strategy profiles/river_crossing_mock.json --save start.json
python -B turns.py resume start.json --turns 4 --strategy profiles/river_crossing_mock.json --save final.json
python -B turns.py run scenarios/river_crossing.json --turns 6 --replay final.json --save replay.json
python -B -m unittest discover
```

В примере дозор занимает переправу, а обоз везёт припасы на восточный склад. Mock-профиль задаёт приказы в JSON. Без `--strategy` решения принимаются встроенными правилами. `--replay` использует записанные решения и проверяет совпадение результатов.

Для контроллера `local` ключ по умолчанию берётся из `WORLD_SIMULATION_LOCAL_API_KEY`. В профиле можно явно указать имя переменной через `api_key_env`.

Из другого каталога укажите путь к `turns.py` и передайте пути к своим JSON-файлам. Список команд и параметров доступен через `python -B turns.py --help`.

## Свой сценарий

Возьмите [пример с доставкой](scenarios/delivery.json) для карты, складов, предложений продавцов и маршрута обоза. В [сценарии переправы](scenarios/river_crossing.json) показаны акторы, формирования, снабжение и приказы.

| Поля JSON | Что задают |
| --- | --- |
| `start`, `days_per_turn` | Начальная дата в формате ГГГГ-ММ-ДД и длительность хода в днях (по умолчанию три). |
| `nodes`, `edges`, `routes` | Узлы, двусторонние рёбра и маршруты с пропусками. |
| `wallets`, `stores`, `offers`, `caravans` | Казны, склады, предложения продавцов и обозы. Тип обычного товара задаётся полем `resource` склада. |
| `version: 2`, `depots`, `actors`, `formations` | Конечные запасы снабжения, акторы со своими целями и запасами и формирования на карте. |

Будущие события и приказы можно передать отдельным JSON через `--events` при запуске или продолжении. Для старых данных с неявными правилами власти сначала выполните миграцию в исходном комплекте сценариев. Движок принимает явные `government_profiles` и `council_mandate`.

## Python API

Добавьте каталог движка в путь поиска модулей Python для запуска из другого проекта. `Simulation` принимает обычный словарь с данными сценария.

```python
from turns import Simulation, read_json

simulation = Simulation(read_json("scenarios/river_crossing.json"))
simulation.run(2)
checkpoint = simulation.save()

resumed = Simulation.restore(checkpoint)
resumed.run(4)
```

## Лицензирование

© 2026 TKulikov и участники проекта.

Доступны два варианта лицензирования.

- [GNU Affero General Public License версии 3](LICENSE) (`AGPL-3.0-only`). Она разрешает в том числе коммерческое использование при соблюдении её условий.
- [Коммерческая лицензия](COMMERCIAL-LICENSE.md) по отдельному письменному договору для проектов, которым нужны иные условия использования, в том числе закрытая интеграция.
