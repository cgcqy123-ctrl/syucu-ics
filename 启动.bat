@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 python，请先安装 Python 3.12 并加入 PATH。
    pause
    exit /b 1
)

python -c "import requests, lxml, websockets" >nul 2>nul
if errorlevel 1 (
    echo [提示] 正在安装依赖 requests / lxml / websockets ...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请手动执行： python -m pip install -r requirements.txt
        pause
        exit /b 1
    )
)

echo [提示] 正在启动课表 ICS 工具，稍等片刻会自动打开浏览器...
echo.
python -m jwxt_ics
echo.
echo 服务已停止。按任意键关闭窗口。
pause >nul
