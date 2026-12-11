@echo off
rem Opens Lionbox Downloader using the installed Python (python.org installer).
cd /d "%~dp0"
where py >nul 2>nul && (py -3 start.py %* & goto :eof)
where python >nul 2>nul && (python start.py %* & goto :eof)
echo Python 3 is not installed. Get it from https://www.python.org/downloads/ (tick "Add python.exe to PATH"),
echo or download the ready-made "Lionbox Downloader.exe" instead.
pause
