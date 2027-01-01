@echo off
chcp 65001 >nul
REM ============================================================================
REM  智能实验教学系统 · Windows 启动脚本（web 部署，源码运行）
REM
REM  用法：双击本文件，或在命令行执行  scripts\start_windows.bat [端口]
REM  形态：前台运行，浏览器访问；Ctrl+C 停止。
REM  前置：Python 3.10+，且已创建 backend\.venv 并装好 backend\requirements.txt
REM        （首次准备见 backend\docs\部署与使用说明.md 第二节）
REM ============================================================================
setlocal
set "ROOT=%~dp0.."
set "PY=%ROOT%\backend\.venv\Scripts\python.exe"

if not exist "%PY%" (
  echo [错误] 没找到 backend\.venv\Scripts\python.exe
  echo.
  echo   在项目根目录依次执行：
  echo     py -3 -m venv backend\.venv
  echo     backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
  echo.
  echo   然后重新运行本脚本。
  pause
  exit /b 1
)

if not exist "%ROOT%\frontend\dist\index.html" (
  echo [提示] frontend\dist 不存在，网页会返回 404（/api 仍可用）。构建方法：
  echo        pnpm --dir frontend install ^&^& pnpm --dir frontend build
  echo.
)

if not "%~1"=="" set "LAB_PORT=%~1"
if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"

echo ==========================================
echo   智能实验教学系统  v2.3.0
echo ==========================================
if defined LAB_PORT (
  echo   端口：%LAB_PORT%（来自命令行参数）
) else (
  echo   端口：见 data\launcher.json（默认 5055）
)
echo   访问：浏览器打开 http://127.0.0.1:5055
echo   停止：在本窗口按 Ctrl+C
echo ==========================================
echo.

REM 必须先 config.bootstrap()：它会加载 data\.env（JWT 密钥、数据目录），
REM 直接用 python -m server 会导致每次重启换密钥，全员被登出。
cd /d "%ROOT%\backend"
"%PY%" -c "from server.launcher import config; config.bootstrap(); from server import run_server; run_server()"

echo.
echo 服务已退出。
pause
