#!/usr/bin/env bash
# Agent Linux 启动脚本
set -e
cd "$(dirname "$0")"

if ! python3 -c "import rich, requests, bs4, lxml, asteval" 2>/dev/null; then
    echo "首次运行，正在安装依赖..."
    python3 -m pip install -r requirements.txt
fi

python3 main.py
