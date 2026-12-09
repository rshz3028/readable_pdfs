@echo off
rem Convert every PDF in in\ to a readable book in out\, then move each source to done\.
cd /d "%~dp0"
rpdf inbox %*
echo.
pause
