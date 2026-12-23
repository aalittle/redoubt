#!/usr/bin/env bash
# Download everything Redoubt needs, once, while you are online. After this and the setup steps in
# README.md, it works with networking off.
#
# Safe to run again: it skips a model that is already there, and continues a download that stopped.
set -eu
cd "$(dirname "$0")/.."

repo="mlx-community/c4ai-command-r7b-12-2024-4bit"
revision="2ae601b3d780410caacd2148c6c96e620144f22d"
weights_sha256="6fcb4d3d36ffca707b077112687e5294d0787d63d5ba1a11e1a06f57fe400ddd"
models="$HOME/.redoubt/models"
model="$models/c4ai-command-r7b-12-2024-4bit"

stop() { echo "error: $1" >&2; exit 1; }

[ "$(uname -s) $(uname -m)" = "Darwin arm64" ] || stop "the local model needs an Apple Silicon Mac"
command -v uv >/dev/null || stop "uv is not installed. See https://docs.astral.sh/uv/"
command -v docker >/dev/null || stop "Docker is not installed. Docker Desktop is one way to get it"
docker info >/dev/null 2>&1 || stop "Docker is not running. Start it, then run this again"

if [ -f "$model/config.json" ]; then
  echo "The model is already in $model."
  need_model=false
else
  need_model=true
  cat <<TEXT
The model is Command R7B, 4-bit. It is a 4.54 GB download, kept in
$model

Its licence is CC-BY-NC 4.0, plus Cohere's acceptable use policy. You may not use it commercially.
  https://creativecommons.org/licenses/by-nc/4.0/
  https://docs.cohere.com/docs/c4ai-acceptable-use-policy

TEXT
fi
echo "Python packages, the web page's packages and the Postgres image come too, if they are missing."
if $need_model; then
  printf 'Type "yes" to accept the licence and start: '
  read -r answer || answer=""
  [ "$answer" = "yes" ] || stop "nothing was downloaded"
fi

echo "==> Python packages"
uv sync --locked
echo "==> web page"
uv run --locked python web/build.py
echo "==> Postgres image"
docker pull postgres:16

if $need_model; then
  echo "==> model"
  # Into a folder of its own, so that half a download is never taken for the model.
  partial="$model.partial"
  mkdir -p "$partial"
  uv run --locked hf download "$repo" --revision "$revision" --local-dir "$partial"
  found="$(shasum -a 256 "$partial/model.safetensors" | cut -d ' ' -f 1)"
  [ "$found" = "$weights_sha256" ] || stop "the model in $partial is not the one Redoubt was measured with. Delete that folder, then run this again"
  echo "$revision" > "$partial/REVISION"
  mv "$partial" "$model"
fi
echo "Ready. Next: the setup steps in README.md. From here on nothing needs the network."
