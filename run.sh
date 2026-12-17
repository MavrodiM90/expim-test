#!/usr/bin/env bash
# Запуск прототипа EXPIM на macOS и Linux: ./run.sh
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null || { echo "Не найден python3. Нужен Python 3.12 или новее."; exit 1; }

if [ ! -x .venv/bin/python ]; then
  echo "[1/3] Создаю виртуальное окружение .venv ..."
  "$PY" -m venv .venv
fi

echo "[2/3] Ставлю зависимости ..."
.venv/bin/python -m pip install --disable-pip-version-check --only-binary :all: -q -r requirements.txt

echo "[3/3] Запускаю сервер: http://127.0.0.1:8000  (остановить: Ctrl+C)"
if [ -z "${EXPIM_NO_BROWSER:-}" ]; then
  ( sleep 3; (command -v open >/dev/null && open http://127.0.0.1:8000) || (command -v xdg-open >/dev/null && xdg-open http://127.0.0.1:8000) || true ) &
fi
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
