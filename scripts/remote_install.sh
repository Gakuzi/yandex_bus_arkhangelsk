#!/usr/bin/env bash
# Executed on the target over SSH. Existing files are moved to a distinct backup.
set -euo pipefail
TARGET="${1:-homeassistant}"
RESTART="${2:-false}"
[[ "$RESTART" == true || "$RESTART" == false ]] || exit 1
[[ "$TARGET" == /* ]] || TARGET="$HOME/$TARGET"
[[ -d "$TARGET" && -f "$TARGET/configuration.yaml" ]] || {
  echo "Не найден configuration.yaml: $TARGET (укажи действующий каталог HA)" >&2; exit 1;
}
TARGET="$(cd "$TARGET" && pwd -P)"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/yandex_bus_arkhangelsk"
[[ -f "$SRC/manifest.json" && -f "$SRC/www/yandex-bus-card.js" ]] || {
  echo "Неполный комплект интеграции" >&2; exit 1;
}
if [[ "$RESTART" == true ]]; then
  command -v docker >/dev/null
  sudo docker inspect homeassistant >/dev/null
fi

DEST_INT="$TARGET/custom_components/yandex_bus_arkhangelsk"
DEST_CARD="$TARGET/www/yandex-bus-card.js"
# Refuse symlink destinations to keep installation within the selected config.
[[ ! -L "$TARGET/custom_components" && ! -L "$TARGET/www" && ! -L "$DEST_INT" && ! -L "$DEST_CARD" ]] || {
  echo "Символические ссылки в целевом пути не поддерживаются" >&2; exit 1;
}
[[ ! -e "$DEST_INT" || -d "$DEST_INT" ]] || exit 1
[[ ! -e "$DEST_CARD" || -f "$DEST_CARD" ]] || exit 1
sudo mkdir -p "$TARGET/custom_components" "$TARGET/www"
BK="$(sudo mktemp -d "$TARGET/.transport-backup.XXXXXXXX")"
TEMP="$(sudo mktemp -d "$TARGET/.transport-install.XXXXXXXX")"
old_int=false; old_card=false; new_int=false; new_card=false
cleanup() {
  local rc=$?
  trap - EXIT
  if [[ "$rc" != 0 ]]; then
    echo "Ошибка копирования; откат из $BK" >&2
    if "$new_card"; then sudo rm -f -- "$DEST_CARD"; fi
    if "$old_card"; then sudo mv -- "$BK/yandex-bus-card.js" "$DEST_CARD"; fi
    if "$new_int"; then sudo mv -- "$DEST_INT" "$TEMP/failed-component"; fi
    if "$old_int"; then sudo mv -- "$BK/yandex_bus_arkhangelsk" "$DEST_INT"; fi
  fi
  # Only the unique, created-by-us staging path is removed.
  sudo rm -rf -- "$TEMP"
  exit "$rc"
}
trap cleanup EXIT

# Fully stage before moving anything already installed.
sudo cp -a "$SRC" "$TEMP/yandex_bus_arkhangelsk"
sudo cp "$SRC/www/yandex-bus-card.js" "$TEMP/yandex-bus-card.js"
OWNER="$(stat -c '%u:%g' "$TARGET")"
sudo chown -R "$OWNER" "$TEMP/yandex_bus_arkhangelsk" "$TEMP/yandex-bus-card.js"
if [[ -d "$DEST_INT" ]]; then sudo mv -- "$DEST_INT" "$BK/yandex_bus_arkhangelsk"; old_int=true; fi
if [[ -f "$DEST_CARD" ]]; then sudo mv -- "$DEST_CARD" "$BK/yandex-bus-card.js"; old_card=true; fi
sudo mv -- "$TEMP/yandex_bus_arkhangelsk" "$DEST_INT"; new_int=true
sudo mv -- "$TEMP/yandex-bus-card.js" "$DEST_CARD"; new_card=true
echo "Установка завершена; резервная копия: $BK"
# Once copying completed, retain the installed files and backup even if restart fails.
trap - EXIT
sudo rm -rf -- "$TEMP"
if [[ "$RESTART" == true ]]; then
  sudo docker restart homeassistant
else
  echo "HA не перезапускался. Перезапустите его штатно, когда будете готовы."
fi
