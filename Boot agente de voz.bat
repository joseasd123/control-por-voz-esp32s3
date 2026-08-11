@echo off
rem Compila el firmware y lo carga en el XIAO ESP32-S3, de doble clic.
rem
rem Hace los cinco pasos que si no hay que hacer a mano y en orden:
rem   1. cierra el agente, que tiene el puerto tomado
rem   2. prepara el entorno de ESP-IDF
rem   3. compila
rem   4. pone el board en modo descarga y averigua en que COM quedo
rem   5. flashea
rem
rem Solo para ESTE proyecto: usa rutas relativas a donde esta el .bat.

chcp 65001 >nul
title Boot agente de voz
setlocal

set "PROYECTO=%~dp0"
set "FIRMWARE=%PROYECTO%firmware"
set "AGENTE=%PROYECTO%agente"
set "IDF=C:\Users\Jose\esp\esp-idf"

echo.
echo   ============================================
echo     Boot agente de voz  -  compila y flashea
echo   ============================================
echo.

if not exist "%IDF%\export.bat" (
    echo   [X] No encuentro ESP-IDF en %IDF%
    echo       Si lo moviste, corrige la variable IDF de este .bat.
    goto :error
)

rem El interprete se resuelve a RUTA ABSOLUTA aca arriba, antes de export.bat,
rem y no como la palabra "python". Motivo: export.bat mete el Python propio de
rem ESP-IDF al frente del PATH, asi que despues de ese paso "python" deja de ser
rem el tuyo y pasa a ser el de la toolchain, que no tiene numpy ni las demas
rem dependencias del agente. Se cae recien en el paso 4, con un ImportError que
rem no tiene nada que ver con lo que realmente paso.
set "PY="
if exist "%AGENTE%\.venv\Scripts\python.exe" set "PY=%AGENTE%\.venv\Scripts\python.exe"
if not defined PY (
    for /f "delims=" %%p in ('where python 2^>nul') do if not defined PY set "PY=%%p"
)
if not defined PY (
    echo   [X] No encuentro Python en el PATH.
    goto :error
)

"%PY%" -c "import numpy, yaml, serial" >nul 2>&1
if errorlevel 1 (
    echo   [X] A este Python le faltan dependencias del agente:
    echo       %PY%
    echo.
    echo       Instalalas con:
    echo           "%PY%" -m pip install -r "%AGENTE%\requirements.txt"
    goto :error
)

rem --- 1. El agente tiene el COM abierto; sin cerrarlo nada de lo de abajo anda.
echo   [1/5] Cerrando el agente si esta corriendo...
powershell -NoProfile -Command ^
  "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*agente*--fuente*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; '      cerrado PID ' + $_.ProcessId }"

rem --- 2. Entorno de ESP-IDF (toolchain, cmake, ninja, python propio).
echo   [2/5] Preparando ESP-IDF...
call "%IDF%\export.bat" >nul 2>&1
if errorlevel 1 (
    echo   [X] Fallo al preparar ESP-IDF.
    goto :error
)

rem --- 3. Compilar.
echo   [3/5] Compilando...
idf.py -C "%FIRMWARE%" build
if errorlevel 1 (
    echo.
    echo   [X] La compilacion fallo. El error esta arriba.
    goto :error
)

rem --- 4. Modo descarga. Con el firmware corriendo lo hace el propio agente,
rem        asi no hay que tocar los botones BOOT y RESET.
echo.
echo   [4/5] Poniendo el board en modo descarga...
pushd "%AGENTE%"
"%PY%" -m agente --bootloader
popd

rem Esperar a que Windows enumere el puerto nuevo: aparece un par de segundos
rem despues del reset, y preguntar antes devuelve el COM viejo o ninguno.
set "PUERTO="
for /l %%i in (1,1,10) do (
    if not defined PUERTO (
        ping -n 2 127.0.0.1 >nul
        pushd "%AGENTE%"
        for /f "usebackq delims=" %%p in (`"%PY%" -m agente --puerto-descarga 2^>nul`) do set "PUERTO=%%p"
        popd
    )
)

if not defined PUERTO (
    echo.
    echo   [X] No encontre el board en modo descarga.
    echo.
    echo       Si el firmware anterior estaba roto, el agente no puede reiniciarlo
    echo       solo. Hazlo a mano: manten apretado BOOT, toca RESET, suelta BOOT,
    echo       y vuelve a ejecutar este archivo.
    goto :error
)

rem --- 5. Flashear.
echo   [5/5] Flasheando en %PUERTO%...
echo.
idf.py -C "%FIRMWARE%" -p %PUERTO% flash
if errorlevel 1 (
    echo.
    echo   [X] El flasheo fallo. El error esta arriba.
    goto :error
)

echo.
echo   ============================================
echo     LISTO. Ahora DESENCHUFA Y VUELVE A ENCHUFAR
echo     el cable USB. No es opcional.
echo   ============================================
echo.
echo   El XIAO se programa por el USB-Serial/JTAG interno del chip, y ese
echo   periferico se queda con el PHY del USB. El reset por software no lo
echo   suelta, asi que TinyUSB no alcanza a levantar y el board se ve igual
echo   que uno con el firmware roto. Solo un corte de corriente real lo libera.
echo.
echo   Para confirmar que quedo bien, despues de reenchufar:
echo       python -m agente --listar-puertos
echo   Tiene que decir PID 4020. Si dice 1001, repite el reenchufe.
echo.
pause
exit /b 0

:error
echo.
pause
exit /b 1
