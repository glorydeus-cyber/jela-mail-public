@echo off
REM JELA-Mail hub supervisor (finca/glorydeus) — reinicia el hub si muere.
REM Instalado como Scheduled Task "JELA-Mail Hub" (onlogon, RunLevel highest).
set PY=C:\Users\agente\AppData\Local\Programs\Python\Python312\python.exe
set HUBDIR=%USERPROFILE%\jela-mail-hub
:loop
"%PY%" "%HUBDIR%\jela_mail_hub.py" >> "%HUBDIR%\hub.out" 2>> "%HUBDIR%\hub.err"
timeout /t 5 /nobreak >nul
goto loop
