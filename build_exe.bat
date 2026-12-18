@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================
echo  构建单文件 exe（PyInstaller）
echo ============================================
echo.

rem ---- 自动探测可用的 Python ----
set "PY_CMD="

py -3.12 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY_CMD=py -3.12"
if defined PY_CMD goto :python_found

py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY_CMD=py -3"
if defined PY_CMD goto :python_found

python -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY_CMD=python"
if defined PY_CMD goto :python_found

python3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY_CMD=python3"
if defined PY_CMD goto :python_found

for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%ProgramFiles%\Python312\python.exe"
    "%ProgramFiles%\Python313\python.exe"
    "C:\Python312\python.exe"
) do (
    if exist %%P (
        if not defined PY_CMD (
            %%P -c "import sys" >nul 2>nul
            if not errorlevel 1 set PY_CMD=%%P
        )
    )
)
if defined PY_CMD goto :python_found

echo [错误] 未找到可用的 Python。
echo.
echo 请确认已安装 64 位 Python 3.12，并在安装时勾选 "Add python.exe to PATH"。
echo 也可以在命令提示符中测试：
echo     where python
echo     py -3.12 --version
echo     python --version
echo 如果 py 可用，也可以直接执行：
echo     py -3.12 build_exe.bat
pause
exit /b 1

:python_found
echo [提示] 使用 Python：
%PY_CMD% --version
%PY_CMD% -c "import sys; print('Python 路径:', sys.executable)"
echo.

%PY_CMD% -c "import struct; raise SystemExit(0 if struct.calcsize('P')*8 == 64 else 1)" >nul 2>nul
if errorlevel 1 (
    echo [错误] 当前 Python 不是 64 位，请安装 64 位 Python 3.12。
    pause
    exit /b 1
)

echo [提示] 检查运行依赖 ...
%PY_CMD% -c "import requests, lxml, websockets, wx" >nul 2>nul
if errorlevel 1 (
    echo [提示] 缺少依赖，正在安装 requirements.txt ...
    %PY_CMD% -m pip install --disable-pip-version-check -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络，或手动执行：
        echo         %PY_CMD% -m pip install -r requirements.txt
        pause
        exit /b 1
    )
)

if not exist "vendor\chromium\chrome.exe" (
    echo [提示] 未找到 vendor\chromium\chrome.exe，正在准备内置 Chromium ...
    %PY_CMD% tools\prepare_chromium.py
    if errorlevel 1 (
        echo [错误] 内置 Chromium 准备失败，请检查网络后重试。
        pause
        exit /b 1
    )
)

%PY_CMD% -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [提示] 正在安装 PyInstaller ...
    %PY_CMD% -m pip install --disable-pip-version-check pyinstaller
    if errorlevel 1 (
        echo [错误] PyInstaller 安装失败，请手动执行：
        echo         %PY_CMD% -m pip install pyinstaller
        pause
        exit /b 1
    )
)

echo [提示] 清理旧构建 ...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [提示] 写入版本信息 v1.7.1 ...
> version_info.txt echo VSVersionInfo(
>>version_info.txt echo   ffi=FixedFileInfo(
>>version_info.txt echo     filevers=(1, 7, 1, 0), prodvers=(1, 7, 1, 0),
>>version_info.txt echo     mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
>>version_info.txt echo     subtype=0x0, date=(0, 0)
>>version_info.txt echo   ),
>>version_info.txt echo   kids=[
>>version_info.txt echo     StringFileInfo([
>>version_info.txt echo       StringTable('040904b0', [
>>version_info.txt echo         StringStruct('CompanyName', 'syucu-ics'),
>>version_info.txt echo         StringStruct('FileDescription', '沈阳城市建设学院教务系统日程生成器'),
>>version_info.txt echo         StringStruct('FileVersion', '1.7.1'),
>>version_info.txt echo         StringStruct('InternalName', 'syucu-ics'),
>>version_info.txt echo         StringStruct('OriginalFilename', 'syucu-ics.exe'),
>>version_info.txt echo         StringStruct('ProductName', 'syucu-ics'),
>>version_info.txt echo         StringStruct('ProductVersion', '1.7.1')
>>version_info.txt echo       ])
>>version_info.txt echo     ]),
>>version_info.txt echo     VarFileInfo([VarStruct('Translation', [1033, 1200])])
>>version_info.txt echo   ]
>>version_info.txt echo )

%PY_CMD% -m PyInstaller --noconfirm --clean syucu-ics.spec
if errorlevel 1 (
    echo.
    echo [错误] 打包失败，请检查上面的输出。
    pause
    exit /b 1
)

echo.
echo [提示] 生成 SHA256 ...
powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA256 'dist\syucu-ics.exe').Hash.ToLower() + '  syucu-ics.exe' | Set-Content -Encoding ASCII 'dist\syucu-ics.exe.sha256'"
echo [OK] 打包完成： dist\syucu-ics.exe
for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "[Environment]::GetFolderPath('Desktop')"`) do set "DESKTOP=%%D"
if defined DESKTOP (
    copy /y "dist\syucu-ics.exe" "%DESKTOP%\syucu-ics.exe" >nul
    echo      已复制一份到桌面： %DESKTOP%\syucu-ics.exe
) else (
    echo      [提示] 未找到桌面路径，请手动复制 dist\syucu-ics.exe 到桌面。
)
echo.
pause
