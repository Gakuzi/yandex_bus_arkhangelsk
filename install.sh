#!/usr/bin/env bash
# Installs only the integration and its optional legacy card; no restart unless requested.
set -euo pipefail

usage() {
  cat <<'HELP'
Использование: ./install.sh user@host [путь-к-конфигу-HA] [--dry-run] [--restart]
По умолчанию: homeassistant относительно домашнего каталога SSH-пользователя.
--dry-run  Только проверить локальные файлы и показать план, без SSH.
--restart  После успешной установки перезапустить Docker-контейнер (homeassistant).
HELP
}
if [[ ${1:-} == --help || ${1:-} == -h ]]; then usage; exit 0; fi
if [[ $# -lt 1 ]]; then usage >&2; exit 1; fi
HOST="$1"; shift
[[ "$HOST" =~ ^[a-zA-Z0-9._@:-]+$ && "$HOST" != -* ]] || { echo "Некорректный SSH-хост" >&2; exit 1; }
HA_CONFIG=homeassistant
if [[ $# -gt 0 && "$1" != --* ]]; then HA_CONFIG="$1"; shift; fi
DRY_RUN=false
RESTART=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=true ;;
    --restart) RESTART=true ;;
    *) echo "Неизвестный параметр: $1" >&2; exit 1 ;;
  esac
  shift
done
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_INT="$SCRIPT_DIR/custom_components/yandex_bus_arkhangelsk"
REMOTE_SCRIPT="$SCRIPT_DIR/scripts/remote_install.sh"
VERSION="$(cat "$SCRIPT_DIR/VERSION")"
for p in "$SRC_INT/manifest.json" "$SRC_INT/www/yandex-bus-card.js" "$REMOTE_SCRIPT"; do
  [[ -f "$p" ]] || { echo "Не найден: $p" >&2; exit 1; }
done
SSH_OPT=( -o BatchMode=yes )
if [[ -n "${TRANSPORT_SSH_KEY:-}" ]]; then
  SSH_OPT+=( -i "$TRANSPORT_SSH_KEY" -o IdentitiesOnly=yes )
fi

printf 'Яндекс Транспорт %s → %s:%s\nПерезапуск: %s\n' "$VERSION" "$HOST" "$HA_CONFIG" "$RESTART"
if "$DRY_RUN"; then echo "Проверка успешна; удалённых операций нет."; exit 0; fi

# Private, unique staging directory, created by the target user.
REMOTE_STAGE="$(ssh "${SSH_OPT[@]}" "$HOST" 'mktemp -d /tmp/yandex-transport.XXXXXXXX')"
[[ "$REMOTE_STAGE" =~ ^/tmp/yandex-transport\.[a-zA-Z0-9]+$ ]] || {
  echo "Не удалось получить безопасный путь временной папки" >&2; exit 1;
}
cleanup() {
  ssh "${SSH_OPT[@]}" "$HOST" "rm -rf -- '$REMOTE_STAGE'" >/dev/null 2>&1 || true
}
trap cleanup EXIT
scp -q "${SSH_OPT[@]}" -r "$SRC_INT" "$HOST:$REMOTE_STAGE/"
scp -q "${SSH_OPT[@]}" "$REMOTE_SCRIPT" "$HOST:$REMOTE_STAGE/remote_install.sh"
# POSIX single-quote the path, including embedded apostrophes.
replacement="'\\''"
quoted_config="'${HA_CONFIG//\'/$replacement}'"
ssh "${SSH_OPT[@]}" "$HOST" "bash '$REMOTE_STAGE/remote_install.sh' $quoted_config '$RESTART'"
