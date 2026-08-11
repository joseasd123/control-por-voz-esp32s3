@echo off
rem Lanzador de doble clic. Arranca el agente en manos libres con el ESP.
rem Cualquier argumento extra se le pasa tal cual, por ejemplo:
rem     "Control por voz.bat" --simular
rem     "Control por voz.bat" --fuente pc --pulsar

rem UTF-8 en la consola: sin esto las tildes y la ñ salen como basura.
chcp 65001 >nul
title Control por voz

rem %~dp0 es la carpeta de este .bat, así que funciona lo muevas donde lo muevas.
cd /d "%~dp0agente"

rem El intérprete: primero el del entorno virtual si existe, si no el del sistema.
set "PY=python"
if exist "%~dp0agente\.venv\Scripts\python.exe" set "PY=%~dp0agente\.venv\Scripts\python.exe"

echo.
echo   Control por voz — di "oye grok" y despues el comando
echo   Ctrl+C para salir
echo.

"%PY%" -m agente --fuente esp --manos-libres %*

rem La ventana NO se cierra sola: si el agente falla al arrancar, el mensaje que
rem explica por que es justo el que desapareceria.
echo.
if errorlevel 1 (
    echo   El agente termino con error. El motivo esta arriba.
) else (
    echo   Agente cerrado.
)
pause
