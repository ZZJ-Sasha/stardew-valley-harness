#!/bin/bash
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v uv >/dev/null; then
    echo '请先按 Docs/环境安装与运行指南.md 安装 uv。'
    exit 1
fi
echo '正在打开 Pixel 农场小助手。请保留服务窗口，按 Control+C 可停止本次启动的服务。'
exec uv run --frozen python -m web --pixel
