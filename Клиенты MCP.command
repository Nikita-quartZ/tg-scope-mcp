#!/bin/zsh
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
if [[ ! -x .venv/bin/tg-scope ]] || ! .venv/bin/python -c 'import segno, telethon, playwright, tomlkit' 2>/dev/null; then
  if ! command -v uv >/dev/null; then
    echo "Для первого запуска установи uv, например командой brew install uv"
    exit 1
  fi
  uv sync --locked --no-dev --extra broker --python 3.12
fi
echo "Настройки клиентов откроются в браузере. Подключение к Telegram не требуется"
exec .venv/bin/tg-scope clients
