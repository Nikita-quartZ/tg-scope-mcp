#!/bin/zsh
set -eu
cd "$(dirname "$0")"
if [[ -x "$PWD/TG Scope.app/Contents/MacOS/TGScope" ]]; then
  exec /usr/bin/open "$PWD/TG Scope.app"
fi
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
if [[ ! -x .venv/bin/tg-scope ]] || ! .venv/bin/python -c 'import segno, telethon, playwright, tomlkit, pywhispercpp' 2>/dev/null; then
  if ! command -v uv >/dev/null; then
    echo "Для первого запуска установи uv, например командой brew install uv"
    exit 1
  fi
  uv sync --locked --no-dev --extra broker --python 3.12
fi
echo "Вход и выбор аккаунтов откроются в локальной панели"
exec .venv/bin/tg-scope panel --web-login
