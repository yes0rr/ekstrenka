#!/usr/bin/env bash
# Расширяет поле attempts.media_note до TEXT — причина «Ошибки 500» при завершении теста.
# Запуск из папки проекта:  bash tools/fix_media_note.sh
# Пароль БД не печатается: берётся из окружения или из .env и передаётся приложению.
set -u
cd "$(dirname "$0")/.." || exit 1

echo "== папка: $(pwd)"

# 1. каким python работает сервис (у него точно есть драйвер базы)
PY=""
for unit in ispytaniya ispytaniya.service; do
  if systemctl show "$unit" -p LoadState 2>/dev/null | grep -q loaded; then
    PY=$(systemctl show "$unit" -p ExecStart 2>/dev/null | grep -oE '/[^ ]*python[0-9.]*' | head -1)
    [ -n "$PY" ] && break
  fi
done
for candidate in "$PY" .venv/bin/python venv/bin/python python3 python; do
  [ -n "${candidate:-}" ] || continue
  if "$candidate" -c 'import sqlalchemy, dsnless' >/dev/null 2>&1 || "$candidate" -c 'import sqlalchemy' >/dev/null 2>&1; then
    PY="$candidate"; break
  fi
done
echo "== python: ${PY:-(не найден)}"

if [ -z "${PY:-}" ]; then
  echo "Не нашёл python с SQLAlchemy. Попробуйте так:"
  echo "Возьмите строку подключения из .env и выполните в psql:"
  echo "  psql \"postgresql://ПОЛЬЗОВАТЕЛЬ:ПАРОЛЬ@ХОСТ:5432/БАЗА\" -c \"ALTER TABLE attempts ALTER COLUMN media_note TYPE TEXT;\""
  exit 1
fi

"$PY" - <<'PY_EOF'
import os, sys
sys.path.insert(0, os.getcwd())

# .env читаем сами: python-dotenv может отсутствовать
env_file = os.path.join(os.getcwd(), ".env")
if os.path.exists(env_file):
    for line in open(env_file, encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

from sqlalchemy import text
from backend.app.db import engine

url = str(engine.url).replace("+psycopg", "").split("?")[0]
print("== база:", url.split("@")[-1] if "@" in url else url)

with engine.begin() as conn:
    if engine.dialect.name == "sqlite":
        print("Это SQLite — длина строки здесь не ограничена, правка не нужна.")
        rows = conn.execute(text("select name, type from pragma_table_info('attempts')")).all()
    else:
        before = conn.execute(text(
            "select data_type, character_maximum_length from information_schema.columns "
            "where table_name='attempts' and column_name='media_note'")).all()
        print("== было:", before)
        conn.execute(text("ALTER TABLE attempts ALTER COLUMN media_note TYPE TEXT"))
        after = conn.execute(text(
            "select data_type, character_maximum_length from information_schema.columns "
            "where table_name='attempts' and column_name='media_note'")).all()
        print("== стало:", after)
        rows = []
    for name, type_ in rows:
        if "note" in name:
            print(f"   {name}: {type_}")
print("== готово")
PY_EOF

echo "== перезапуск сервиса"
systemctl restart ispytaniya 2>/dev/null || sudo systemctl restart ispytaniya
systemctl is-active ispytaniya 2>/dev/null || true
echo "== проверка: пройдите тест и нажмите «Завершить» — итог должен появиться"
