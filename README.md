# Exile UI для Path of Exile 2 под Hyprland

Репозиторий восстанавливает нашу сборку поверх чистого [Exile UI](https://github.com/Lailloken/Exile-UI). Установщик загружает исходники по Git SHA, применяет правки и ставит модули для Wine, OCR и Favours. Патчи лежат в [integration/patch.py](integration/patch.py), дополнительные модули — рядом с ним.

Рабочий профиль рассчитан на **3440×1440, SDR, английский интерфейс PoE 2** и Steam с Proton. Favours проверяет размер окна перед сканированием. Для другого разрешения придётся заново подобрать координаты сетки, образцы цветов, области Duplicate Frames и шаблон Rune Ninja.

## Восстановление после обновления

Все команды выполняются из корня репозитория без sudo. Если Steam и Hyprland уже настроены, достаточно этих команд. Перед второй закройте игру и Exile UI.

```sh
./install.py --check
./install.py
```

По умолчанию ставится **1.66.5** из [upstream-revision](upstream-revision). Это версия, с которой сняты настройки. Даже если встроенный апдейтер заменил часть файлов, установщик заново соберёт эту версию. Используйте для обновлений `install.py`. Штатный апдейтер может затереть правки.

Чтобы перейти на **1.67.2**, для которой также проверено применение патчей и загрузка скриптов AutoHotkey, выполните обе команды с одним SHA.

```sh
ref=1562a81f8ed7920fe245637d93ff6829a080b4ce
./install.py --check --ref "$ref" && ./install.py --ref "$ref"
```

Следующую версию можно проверить, пока игра запущена. Сохраните полный SHA, чтобы между проверкой и установкой ветка не успела измениться.

```sh
ref=$(git ls-remote https://github.com/Lailloken/Exile-UI.git HEAD | cut -f1)
./install.py --check --ref "$ref"
# После успешной проверки закройте игру
./install.py --ref "$ref"
```

`--check` собирает временную копию и удаляет её. Он проверяет зависимости, файлы Act Decoder, применимость патчей и контрольные суммы AutoHotkey и OCR. Саму игру он не запускает. После проверки в игре можно записать выбранный SHA в `upstream-revision` командой `printf '%s\n' "$ref" > upstream-revision`. Без этого следующий запуск без `--ref` вернёт закреплённую версию.

Если появился `Unsupported Exile UI source`, в сообщении указаны файл и начало блока. Сравните этот фрагмент с новой версией, поправьте замену в `integration/patch.py` и повторите проверку. Если автор уже исправил проблему, проверьте результат и уберите лишнюю замену. При ошибке сборки установленная копия останется на месте. Для проверки локального Git-репозитория есть `--repo /путь/к/Exile-UI --ref "$ref"`. Незакоммиченные файлы оттуда не читаются. ZIP с GitHub пропускает карты Act Decoder из-за `export-ignore`.

## Первая установка

1. Запустите PoE 2 из Steam один раз и закройте. Нужен обычный Linux-клиент Steam с Proton, XWayland и доступом к домашнему каталогу. Установите Git, curl, Python 3.12+, Pillow, requests, Tesseract, DejaVu Sans, xdotool, xprop и pgrep.
2. Запустите `./install.py`. Он скачает AutoHotkey v1.1.37.02 и английские данные Tesseract, если их ещё нет. После установки скопируйте последнюю строку с абсолютным путём и `%command%` в свойства игры в Steam → «Параметры запуска». Уберите прежнюю обёртку gamescope.
3. Для rofi установите ярлык. Убедитесь, что `~/.local/bin` есть в PATH графического сеанса.

```sh
install -Dm644 'desktop/Path of Exile 2.desktop' "$HOME/.local/share/applications/Path of Exile 2.desktop"
```

4. Для Hyprland с Lua подключите [desktop/poe2.lua](desktop/poe2.lua) один раз. Скопируйте файл командой ниже и добавьте `require("user.poe2")` после основных правил и биндов в `~/.config/hypr/hyprland.lua`. Пропустите этот шаг, если такие же правила и F2 уже есть. В HyDE при залипании Alt после смены окна есть отдельный [фрагмент для отпускания Alt](desktop/hyde-alt.lua). Он требует `hyde.sh.altab`. После изменений выполните `hyprctl reload` и `hyprctl configerrors`.

```sh
install -Dm644 desktop/poe2.lua "$HOME/.config/hypr/user/poe2.lua"
```

5. Настройте [локальную базу и Trade](docs/prices.md). Для привычного Ctrl+D можно дополнительно поставить [Exiled Exchange 2](docs/exchange.md).

Ярлык rofi вызывает Steam по ID 2694490. Из Steam [лаунчер](bin/poe2-exile-ui) запускает PoE 2 и Exile UI внутри общего рабочего стола Wine на workspace 5. Лаунчер задаёт безрамочный режим, 3440×1440 и выключает HDR в конфиге PoE 2. Первую копию исходного конфига он сохраняет в `~/.local/state/exile-ui/backups/poe2-before-launch.ini`. Правило для окна Exchange использует логический размер 2752×1152 при масштабе 1.25 и начало экрана (0, 0).

## Проверка в игре

[Оценка вещей в рюкзаке и магазине](docs/inventory.md) · [Таблица аффиксов](integration/inventory-rules.csv) · [Отчёт по 27 возвышениям](docs/gear/report.md)

| Что проверить | Ожидаемый результат |
|---|---|
| F2, затем Esc | Открываются и закрываются настройки. После Alt+Tab работает ввод в поиске Currency Exchange. |
| F1 над предметом | Item Info и контекстное меню читаемы. Craft of Exile получает текст предмета без заметки из тайника. |
| F1 в окне Runeshape Combinations | Rune Ninja показывает цены. При смещении заголовка повторите калибровку runeshaping в Screen Checks. |
| Удержать F1 над пустым слотом тайника | Stash Ninja распознаёт вкладку. Профиль 3 выводит цены в Divine. Проверьте Breach, Ritual, Delirium, Expedition, Abyss, Essences и все пять страниц Runes. Для вкладок в папке важна вторая строка заголовков. |
| В Merchant → Shop нажать F6, затем Mouse4 или Mouse5 над предметом слева и над вещью в рюкзаке | Под каждой сеткой видно M4/5 EVALUATE. Переключите цветную вкладку. Рамка магазина исчезает, рамка рюкзака остаётся. Следующая оценка работает без повторного F6. |
| Открыть Favours, затем обновить предложения | Цены отображаются на сетке, справа видны средние цены и время скана. F4 повторяет скан. Ctrl+C над неизвестным предметом сохраняет образец. Сообщение Saved and verified подтверждает повторное распознавание. |
| Duplicate Frames и Map Tracker | Отображаются области ES и CD. Индикатор карт находится вверху у точки (2140, 10). |
| Кампания | В F2 выберите текущего персонажа, включите Act Decoder и Leveling Guide и смените зону. Слева должны появиться маршрут и карты доступных зон. В профиле для эндгейма оба модуля выключены. |

## Настройки и откат

Каталоги указаны для стандартных значений XDG. Логи запуска лежат в `~/.local/state/exile-ui/session.log` и `~/.local/share/exile-ui/app/data/log.txt`. В `source-commit.txt` рядом с каталогом `app` записан SHA установленного Exile UI.

Установщик переносит существующие `ini`, `ini 2`, пользовательские хоткеи, экспорты, шпаргалки, дополнения, калибровки и локальные данные Stash Ninja. [Профили из config](config) заполняют **только отсутствующие файлы**. Чтобы вернуть один профиль, закройте игру, перенесите соответствующий INI из `app/ini 2` в безопасное место и повторите установку. Не удаляйте весь каталог с прогрессом. Новые файлы INI записываются в UTF-16. Самостоятельные правки в `app/modules` и `integration` нужно заранее перенести в код репозитория.

Перед заменой установщик выводит путь резервной копии. Для отката после обновления закройте игру, подставьте выведенный путь и выполните блок в Bash. Он сохранит и неудачную установку. Вернутся настройки на момент резервирования. История Favours, изученные изображения и цены хранятся отдельно и не откатываются.

```bash
backup=/путь/из/строки/Backup
(
  set -eu
  data="${XDG_DATA_HOME:-$HOME/.local/share}/exile-ui"
  test -f "$backup/app/Exile UI.ahk"
  test -f "$backup/integration/launch.ahk"
  saved=$(mktemp -d "$data/../exile-ui-replaced.XXXXXXXX")
  for part in app integration autohotkey tessdata source-commit.txt; do
    if test -e "$backup/$part"; then
      mv "$data/$part" "$saved/"
      cp -a "$backup/$part" "$data/"
    fi
  done
  if test -f "$backup/poe2-exile-ui"; then
    mv "$HOME/.local/bin/poe2-exile-ui" "$saved/"
    cp -a "$backup/poe2-exile-ui" "$HOME/.local/bin/"
  fi
)
```

Резервные копии содержат локальные настройки и остаются на диске. Удаляйте старые копии вручную после проверки результата. Для полного переноса на другой ПК отдельно сохраните `~/.local/state/exile-ui/favours-icons` и базы `favours-*.sqlite3` при закрытой игре и остановленной синхронизации. Не добавляйте эти данные в Git.

## Тесты

```sh
PYTHONPATH=integration:nas python3 -B -m unittest discover -s tests
./install.py --check
docker compose config -q
cargo build --release --locked --manifest-path trade/Cargo.toml
```

Тесты проверяют обучение Favours, рамки отложенных предметов, цены, запросы к Trade, историю и откат установщика. Проверка Compose и сборка Trade нужны при изменении этих компонентов. Условия использования исходного Exile UI приведены в [LICENSE-Exile-UI.md](LICENSE-Exile-UI.md).
