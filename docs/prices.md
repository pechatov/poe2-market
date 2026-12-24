# Цены для Favours и Stash Ninja

При переходе на оценку по объявлениям один раз обновите и образ на NAS, и файл службы на ПК. При последующих обновлениях только Exile UI переустанавливать их не нужно. Установщик переносит адрес из прежнего клиента в локальный файл `integration/prices.url`. Переменная `POE_PRICES_URL` имеет приоритет.

## Сервер на TrueNAS

Скопируйте на NAS весь репозиторий или только `Dockerfile`, `.dockerignore`, `compose.yaml`, `.env.example`, каталог `nas` и файл `src/poe2_market/poe2_prices.py` с сохранением структуры. Запускайте команды из корня этой копии. При обновлении сохраните существующие `.env` и `data/`.

На новой установке создайте конфигурацию и каталог данных.

```sh
cp -n .env.example .env
mkdir -p data
```

В `.env` задайте LAN-адрес NAS в `POE_LAN_IP`, точное название лиги в `POE_LEAGUE` и UID/GID пользователя с правом записи в `data/`. По умолчанию сервер слушает только 127.0.0.1. API без авторизации, оставьте доступ внутри доверенной сети. На сервер не передаются игровые сессии, изображения и история сканов.

```sh
docker compose config -q
docker compose up -d --build prices
docker compose ps
docker compose logs --tail 20 prices
```

Отдельный образ `poe2-services:1` раз в час собирает категории из [poe2_prices.py](../src/poe2_market/poe2_prices.py). Справочник, курсы и история цен хранятся в `data/market.sqlite3`, кэш запросов — в `data/http`. Новый снимок публикуется одной транзакцией. Если загрузка сорвалась, доступен прежний снимок. При смене лиги измените `POE_LEAGUE` и повторите `docker compose up -d prices`.

## Синхронизация на игровом ПК

Выполните из корня репозитория после установки [форка Exile UI](https://github.com/pechatov/Exile-UI). Замените `nas.example` на имя или IP сервера. Сначала проверьте доступность и дождитесь первой полной загрузки.

```sh
server=http://nas.example:30126
curl -fsS "$server/health"
curl -fsS --compressed "$server/v1/prices" | python3 -c 'import json,sys; print(json.load(sys.stdin)["counts"])'
mkdir -p "$HOME/.config/exile-ui"
printf 'POE_PRICES_URL=%s/v1/prices\n' "$server" > "$HOME/.config/exile-ui/prices.env"
install -Dm644 -t "$HOME/.config/systemd/user" systemd/poe2-prices.service systemd/poe2-prices.timer
systemctl --user daemon-reload
systemctl --user enable --now poe2-prices.timer
systemctl --user start poe2-prices.service
systemctl --user list-timers poe2-prices.timer
journalctl --user -u poe2-prices.service --no-pager -n 10
```

Служба рассчитана на стандартный `~/.local/share`. Если заданы свои XDG-пути, поменяйте `ExecStart` в пользовательской копии службы и укажите тот же абсолютный `XDG_STATE_HOME` в `prices.env`, что и для игры.

Каждые пять минут клиент проверяет ETag. При HTTP 304 он оставляет прежние данные. После проверки целостности новая база атомарно заменяет `~/.local/state/exile-ui/favours-prices.sqlite3`. Рядом создаются `stash-runes.json` (цены вкладок рун для Stash Ninja) и `runeshape-prices.json` (цены всех обменных категорий в Exalted для Rune Ninja / Runeshape Combinations). В форке Exile UI одноимённый `stash-runes.json` в `linux/integration` содержит **координаты** вкладок. История предложений и замеров времени пишется в `favours-history.sqlite3`.

## Рынок экипировки

В том же контейнере отдельный поток получает каталог и файлы для локальной оценки через [POE2FUN](https://poe2fun.com/crafting/mcp). Примерно раз в час он проходит по всем доступным категориям. Подписанные ссылки используются только для скачивания. Контрольная сумма, лига и номер снимка проверяются до публикации. В `data/gear/` сохраняются только данные для сравнения вещей. Срок хранения файлов на NAS составляет три дня. Если категория временно недоступна, используется её последний успешный снимок не старше суток. Сборщик Favours работает независимо.

Адрес `/v1/gear` доступен внутри локальной сети. Таймер цен на ПК проверяет обновления раз в пять минут. Второй шаг службы записывает файл `~/.local/state/exile-ui/inventory-market.sqlite3` через атомарную замену. Отсутствие объявлений не останавливает Favours. Для диагностики выполните `journalctl --user -u poe2-prices.service -n 20` и `python3 -B tools/gear_coverage.py`. Покрытие зависит от текущей лиги и доступных у источника баз.

## Trade и распознавание

Для поиска недостающих предметов на Trade соберите локальный помощник. Нужны Rust с поддержкой edition 2024, Cargo, pkg-config и библиотеки разработки WebKitGTK 4.1. Закройте старый помощник перед заменой. Для авторизации откроется отдельное окно сайта.

```sh
pkg-config --modversion webkit2gtk-4.1
cargo build --release --locked --manifest-path trade/Cargo.toml
install -Dm755 trade/target/release/poe-overlay-web "$HOME/.local/bin/poe-overlay-web"
"$HOME/.local/bin/poe-overlay-web" --auth
```

Закройте окно после входа. Сессия WebKit хранится локально в `~/.cache/poe-overlay/webkit-data`. Запустите предварительную загрузку справочника и иконок. Без этого шага первый скан может занять больше времени.

```sh
python3 -B "${XDG_DATA_HOME:-$HOME/.local/share}/exile-ui/integration/favours.py" --warm
```

По метке Local DB видно, что цена найдена для выбранной лиги в локальной базе. Через два часа снимок помечается Stale DB. Для пропусков остаются poe.ninja и Trade. Favours умеет сначала показать кэш и затем обновить цену. Клиент ограничивает параллельность двумя потоками и учитывает паузы сервера. Цены в Chaos, Divine и Exalted приводятся к общей единице до расчёта медианы. Суммы выше 200 ex отображаются в Divine, если известен курс. Оценка по аналогам не учитывает индивидуальные роллы.

Если сканер показывает несколько знаков вопроса вместо одного предмета, наведите курсор на предмет и нажмите Ctrl+C. При успешной проверке образец останется в `~/.local/state/exile-ui/favours-icons`. Если появилось сообщение о неоднозначном изображении, проверьте результат вручную. Для повторной проверки уже накопленной истории в каталоге `linux` форка Exile UI выполните `PYTHONPATH="$HOME/.local/share/exile-ui/integration" python3 -B tests/replay_history.py`. Ей нужна непустая локальная история.
