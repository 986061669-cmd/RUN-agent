@echo off
chcp 65001 >nul
cd /d "%~dp0"

python -c "import rich, requests, bs4, lxml, asteval" 2>nul
if errorlevel 1 (
    echo 首次运行，正在安装依赖...
    python -m pip install -r requirements.txt
)

python main.py
echo.
echo 按任意键关闭窗口...
pause >nul
