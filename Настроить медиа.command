#!/bin/zsh
set -eu
umask 077
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then
  echo "Сначала установи FFmpeg командой brew install ffmpeg"
  exit 1
fi
folder=.cache/tg-scope
model="$folder/ggml-small-q5_1.bin"
expected=ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb
check_model() {
  [[ -f "$1" && "$(shasum -a 256 "$1" | cut -d ' ' -f 1)" == "$expected" ]]
}
if ! check_model "$model"; then
  mkdir -p "$folder"
  tmp=$(mktemp "$folder/model.XXXXXXXX")
  trap 'rm -f -- "$tmp"' EXIT
  echo "Загружаю многоязычную модель Whisper, около 190 МБ"
  curl --fail --location --proto '=https' --proto-redir '=https' --connect-timeout 15 \
    --max-time 480 --retry 2 --output "$tmp" \
    'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin?download=true'
  if ! check_model "$tmp"; then
    echo "Не совпала контрольная сумма модели. Повтори загрузку"
    exit 1
  fi
  mv -f -- "$tmp" "$model"
fi
echo "FFmpeg и модель Whisper готовы для локального распознавания"
