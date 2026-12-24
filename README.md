# poe2-market

Пакет Python для оценки предметов Path of Exile 2. Здесь находятся правила, локальная история, сбор цен на TrueNAS и клиент Trade. Отрисовка, распознавание и горячие клавиши живут в [форке Exile UI](https://github.com/pechatov/Exile-UI).

Если нужен только оверлей, достаточно установщика из каталога `linux` форка. Он берёт проверенную версию пакета по SHA. Для своего сервера и таймера на игровом ПК см. [настройку цен](docs/prices.md).

## Использование без игры

Нужен Python 3.12 или новее.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
poe2-inventory recent
```

Передайте английское расширенное описание из буфера обмена. Для серии оценок можно один раз загрузить профиль через `rules()`.

```python
from pathlib import Path
from poe2_market import evaluate, rules

profile = rules()
result = evaluate(Path("item.txt").read_text(), profile)
print(result["color"], result["divine_range"], result["estimate"])
```

Оценка не обращается к сети и не пишет историю. При отсутствии локальной базы работают правила. Параметр `use_market=False` отключает и чтение снимков. Поле `divine_range` содержит нижнюю границу включительно и верхнюю исключительно. У фиолетовой категории верхней границы нет. У серой весь диапазон равен `None`. Поле `estimate` содержит доступные основания оценки, в том числе число похожих объявлений. Цены объявлений могут отличаться от сумм реальных продаж.

- [Критерии, цвета и ручная калибровка](docs/inventory.md)
- [Справочник баз](src/poe2_market/inventory-bases.json) и [баллы аффиксов](src/poe2_market/inventory-rules.csv)
- [Историческая выборка PoB Redux и ограничения анализа](docs/gear/report.md)

## Разработка

```sh
PYTHONPATH=src:nas python -m unittest discover -s tests
docker compose config -q
docker build -t poe2-market-test .
docker run --rm --network none -e POE_LEAGUE=test poe2-market-test python -c 'import service, gear, collect'
```

Для выпуска обновите версию в `pyproject.toml` и `src/poe2_market/__init__.py`, проверьте установку пакета в чистом окружении и поставьте тег. Подключайте новую версию отдельным изменением `linux/market-revision` в форке. Серверу достаточно существующего формата снимков v1. При изменении формата сначала добавьте поддержку в клиент.

До разделения проект назывался `poe-overlay-2.0`. [Последняя совместная сборка](https://github.com/pechatov/poe2-market/tree/archive/pre-market-split) и [экспериментальный Rust-оверлей](https://github.com/pechatov/poe2-market/tree/archive/rust-mvp) доступны отдельно.
