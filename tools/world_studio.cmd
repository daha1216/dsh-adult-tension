@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || exit /b 1
python -B tools\world_studio.py --open -- "%~1"
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
