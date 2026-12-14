@echo off
setlocal
pushd "%~dp0" || exit /b 1

py -3 -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 goto use_py

python -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 goto use_python

python3 -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 goto use_python3

echo Python 3.9 or later is required. Install Python and enable its PATH option.
set "review_exit=1"
goto finish

:use_py
py -3 app.py %*
set "review_exit=%errorlevel%"
goto finish

:use_python
python app.py %*
set "review_exit=%errorlevel%"
goto finish

:use_python3
python3 app.py %*
set "review_exit=%errorlevel%"

:finish
popd
exit /b %review_exit%
