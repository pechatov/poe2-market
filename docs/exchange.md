# Exiled Exchange 2 под XWayland

Это дополнительное окно проверки цены по Ctrl+D. Для Favours оно необязательно. Если Exchange уже настроен, обновление Exile UI его не затрагивает.

Патч [patch-linux-input.py](../desktop/patch-linux-input.py) рассчитан на **0.16.3**. Он меняет обработку копирования предмета, вставки в чат, поиска в тайнике и возврата фокуса. Закройте Exchange и скачайте `Exiled-Exchange-2-0.16.3.AppImage` со [страницы релизов](https://github.com/Kvan7/exiled-exchange-2/releases) в `~/Downloads`. Запустите блок из корня репозитория. Он остановится, если каталог с этой версией уже существует.

```sh
(
  set -eu
  image="$HOME/Downloads/Exiled-Exchange-2-0.16.3.AppImage"
  printf '%s  %s\n' 6801c510b7652fb71c729cc05bd44e1c5d616430274064cb2ed0e89d2d024f64 "$image" | sha256sum -c -
  chmod +x "$image"
  dest="$HOME/.local/share/exiled-exchange-2/extracted-0.16.3"
  mkdir -p "$(dirname "$dest")"
  test ! -e "$dest"
  tmp=$(mktemp -d)
  (cd "$tmp" && "$image" --appimage-extract >/dev/null)
  mv "$tmp/squashfs-root" "$dest"
  rmdir "$tmp"
  python3 desktop/patch-linux-input.py "$dest/resources/app.asar"
  install -Dm755 bin/exiled-exchange-2 "$HOME/.local/bin/exiled-exchange-2"
)
```

В настройках Exchange задайте заголовок окна `Path of Exile 2`, язык English, открытие оверлея Ctrl+Alt+D, закреплённую проверку цены Ctrl+D и меню предмета Ctrl+E. В рабочем профиле выключены восстановление буфера обмена и скрытие при потере фокуса.

Лаунчер запускает Exchange автоматически, если находит `~/.local/bin/exiled-exchange-2`. Для запуска без него добавьте `POE2_NO_EXILED_EXCHANGE=1` перед путём лаунчера в параметрах Steam. Для отката при закрытом Exchange скопируйте `resources/app.asar.orig` поверх `resources/app.asar`. При смене версии потребуется проверить замены в JavaScript и путь в [обёртке](../bin/exiled-exchange-2).
