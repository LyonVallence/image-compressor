@echo off
chcp 65001 >nul
setlocal

echo =====================================
echo       图片批量压缩工具 - Windows 构建
echo =====================================

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.11 x64
    pause
    exit /b 1
)

echo.
echo [1/4] 安装依赖...
python -m pip install --upgrade pip
if errorlevel 1 goto error
python -m pip install -r requirements.txt
if errorlevel 1 goto error

echo.
echo [2/4] 运行自动化测试...
python -m unittest discover -s tests -v
if errorlevel 1 goto error

echo.
echo [3/4] 打包 EXE...
python -m PyInstaller --noconfirm --clean --onefile --console --name "图片批量压缩工具" compress.py
if errorlevel 1 goto error

echo.
echo [4/4] 检查 EXE...
dist\图片批量压缩工具.exe --help
if errorlevel 1 goto error

echo.
echo [成功] EXE 已生成：
echo dist\图片批量压缩工具.exe
pause
exit /b 0

:error
echo.
echo [失败] 构建或测试失败，请检查上方日志。
pause
exit /b 1
