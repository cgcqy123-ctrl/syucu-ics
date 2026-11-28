@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================
echo  构建单文件 exe（PyInstaller）
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 python，请先安装 Python 3.12 并加入 PATH。
    pause
    exit /b 1
)

python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [提示] 正在安装 PyInstaller ...
    python -m pip install --disable-pip-version-check pyinstaller
    if errorlevel 1 (
        echo [错误] PyInstaller 安装失败，请手动执行： python -m pip install pyinstaller
        pause
        exit /b 1
    )
)

echo [提示] 清理旧构建 ...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [提示] 写入版本信息 v1.3.0 ...
> version_info.txt echo VSVersionInfo(
>>version_info.txt echo   ffi=FixedFileInfo(
>>version_info.txt echo     filevers=(1, 3, 0, 0), prodvers=(1, 3, 0, 0),
>>version_info.txt echo     mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
>>version_info.txt echo     subtype=0x0, date=(0, 0)
>>version_info.txt echo   ),
>>version_info.txt echo   kids=[
>>version_info.txt echo     StringFileInfo([
>>version_info.txt echo       StringTable('040904b0', [
>>version_info.txt echo         StringStruct('CompanyName', 'syucu-ics'),
>>version_info.txt echo         StringStruct('FileDescription', '沈阳城市建设学院教务系统日程生成器'),
>>version_info.txt echo         StringStruct('FileVersion', '1.3.0'),
>>version_info.txt echo         StringStruct('InternalName', 'syucu-ics'),
>>version_info.txt echo         StringStruct('OriginalFilename', 'syucu-ics.exe'),
>>version_info.txt echo         StringStruct('ProductName', 'syucu-ics'),
>>version_info.txt echo         StringStruct('ProductVersion', '1.3.0')
>>version_info.txt echo       ])
>>version_info.txt echo     ]),
>>version_info.txt echo     VarFileInfo([VarStruct('Translation', [1033, 1200])])
>>version_info.txt echo   ]
>>version_info.txt echo )

echo [提示] 开始打包（第一次较慢，请耐心等待）...
python -m PyInstaller ^
    --noconfirm --clean --onefile --windowed ^
    --name syucu-ics ^
    --version-file version_info.txt ^
    --runtime-tmpdir .data/pyi-runtime ^
    --add-data "jwxt_ics/static;jwxt_ics/static" ^
    --add-data "vendor/chromium;vendor/chromium" ^
    --hidden-import websockets.sync.client ^
    --hidden-import websockets.sync.server ^
    --exclude-module tkinter ^
    --exclude-module pytest ^
    exe_entry.py
if errorlevel 1 (
    echo.
    echo [错误] 打包失败，请检查上面的输出。
    pause
    exit /b 1
)

echo.
echo [OK] 打包完成： dist\syucu-ics.exe
echo      这个 exe 可以单独复制到任意文件夹运行，首次运行会在同目录创建 .data 保存 Cookie/日志/导出文件。
echo.
pause
