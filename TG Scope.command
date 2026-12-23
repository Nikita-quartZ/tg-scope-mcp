#!/bin/zsh
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
if [[ ! -x .venv/bin/tg-scope ]]; then
  if ! command -v uv >/dev/null; then
    echo "Для первого запуска установи uv, например командой brew install uv"
    exit 1
  fi
  uv sync --locked --no-dev --extra broker --python 3.12
fi
if [[ ! -f "$HOME/.local/share/tg-scope/live/account.vault" ]]; then
  echo "Локальная настройка аккаунта. Для демонстрации открой Demo.command"
  echo "Для изоляции используй отдельную учётную запись macOS. Смотри SECURITY.md"
  .venv/bin/tg-scope login
fi
exec .venv/bin/tg-scope panel
