@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "ECC_DIR=%LOCALAPPDATA%\easyCC\app"
if exist "%~dp0..\easyCC.cmd" set "ECC_DIR=%~dp0.."
if not exist "%ECC_DIR%\app\manager\cbox_updates.py" goto missing
if not exist "%ECC_DIR%\easyCC.cmd" goto missing
set "ECC_APP=%ECC_DIR%\app"
set "ECC_CACHE=%USERPROFILE%\.easycc\_cache"
set "WSLENV=ECC_APP/p:ECC_CACHE/p"
echo 正在校验本地安装和离线补丁...
wsl.exe -d easyCC -u root -- env HOME=/root EASYCC_WSL=1 python3 -I -B ./recover.py check
if errorlevel 1 goto failed
echo.
echo 请先保存所有 easyCC 环境里的工作，关闭 easyCC 窗口。
echo 继续将停止 easyCC 专用 WSL 中的全部环境和任务，未保存的内容会丢失。
echo 已保存的环境和配置会保留，不会关闭其他 WSL 发行版。
choice /C YN /N /M "确认停止并安装补丁？ [Y / N] "
if errorlevel 2 exit /b 0
if not "%ERRORLEVEL%"=="1" exit /b 0
wsl.exe --terminate easyCC
if errorlevel 1 goto failed
wsl.exe -d easyCC -u root -- env HOME=/root EASYCC_WSL=1 python3 -I -B ./recover.py apply
if errorlevel 1 goto failed
echo 修复完成。打开 easyCC 后请在设置中确认补丁号。
pause
exit /b 0
:missing
echo 未找到 easyCC。便携版请把整个 easyCC-Recovery 文件夹放到 easyCC.cmd 旁边，再运行 Repair.cmd。
:failed
echo 未完成修复。请确认已完整解压，并保留上方错误信息。
pause
exit /b 1
