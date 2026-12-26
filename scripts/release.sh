#!/usr/bin/env bash
#
# Создание релиза с v-tag для автообновления HACS.
#
# Использование:
#   ./scripts/release.sh <new-version>   например: ./scripts/release.sh 1.1.0
#
# Что делает:
#   1. Проверяет, что рабочая копия чистая и ветка == main
#   2. Синхронизирует версию в VERSION и custom_components/*/manifest.json
#   3. Коммитит и создаёт git-тег вида v<version>
#   4. (опционально) пушит в remote — по умолчанию НЕ пушит
#
set -euo pipefail

VERSION="${1:-}"
if ! echo "$VERSION" | grep -qE '^[0-9]+\.[0-9]+\.[0-9]+$'; then
  echo "Ошибка: укажите версию в формате X.Y.Z (например 1.1.0)" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SCRIPT_DIR"

# чистота
if [ -n "$(git status --porcelain)" ]; then
  echo "Ошибка: есть незакоммиченные изменения. Сначала закоммитьте." >&2
  exit 1
fi
BRANCH="$(git branch --show-current)"
if [ "$BRANCH" != "main" ]; then
  echo "Ошибка: релизы создаются только из проверенной main; текущая ветка: $BRANCH" >&2
  exit 1
fi

# Запрет повторного или обратного номера версии (SemVer X.Y.Z).
python3 - "$VERSION" <<'PY_VERSION'
import sys
from pathlib import Path
current = tuple(map(int, Path("VERSION").read_text().strip().split(".")))
requested = tuple(map(int, sys.argv[1].split(".")))
if requested <= current:
    raise SystemExit("Номер релиза должен быть больше текущего")
PY_VERSION
if git rev-parse --verify --quiet "refs/tags/v$VERSION" >/dev/null; then
  echo "Тег уже существует" >&2; exit 1
fi

# версия в manifest
MANIFEST="custom_components/yandex_bus_arkhangelsk/manifest.json"
echo "$VERSION" > VERSION
python3 - "$VERSION" <<'PY'
import json, sys
ver = sys.argv[1]
p = "custom_components/yandex_bus_arkhangelsk/manifest.json"
d = json.load(open(p, encoding="utf-8"))
d["version"] = ver
json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
open(p, "a", encoding="utf-8").write("\n")
print(f"manifest version -> {ver}")
PY

git add VERSION "$MANIFEST"
git commit -m "release: v$VERSION"

git tag "v$VERSION"
echo
echo "== Готово. Тег v$VERSION создан. =="
echo "Для публикации (вручную, осознанно):"
echo "  git push origin main"
echo "  git push origin v$VERSION"
echo "Затем создайте полноценный GitHub Release из тега v$VERSION после успешных проверок CI."
