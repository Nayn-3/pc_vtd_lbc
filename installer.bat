@echo off
rem Installe ou met a jour PC Bot sous Windows : environnement Python, dependances, .env.
rem Double-clic, ou "installer.bat" dans un terminal. Sans risque a relancer apres une mise a jour.
setlocal
cd /d "%~dp0"
echo === Installation de PC Bot ===

rem 1. Trouver Python 3.11 ou plus recent (lanceur "py" installe avec Python pour Windows).
set "PY="
for %%V in (3.14 3.13 3.12 3.11) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
)
if not defined PY (
    python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo Python 3.11 ou plus recent est introuvable.
    echo Installe-le depuis https://www.python.org/downloads/ en cochant "Add python.exe to PATH".
    goto :erreur
)
echo [OK] Python trouve : %PY%

rem 2. Environnement virtuel (recree s'il est casse, par exemple apres un deplacement).
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys" >nul 2>&1 || rmdir /s /q .venv
)
if not exist ".venv\Scripts\python.exe" (
    echo Creation de l'environnement Python ^(.venv^)...
    %PY% -m venv .venv || goto :erreur
)
echo [OK] Environnement .venv pret

rem 3. Dependances.
echo Installation des dependances (peut prendre une minute)...
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || goto :erreur
echo [OK] Dependances installees

rem 4. Dossiers de travail et fichier des secrets.
if not exist data mkdir data
if not exist logs mkdir logs
if not exist config mkdir config
if not exist .env (
    copy .env.example .env >nul
    echo [!] Fichier .env cree : colle-y ton jeton Discord et tes webhooks.
    start "" notepad .env
) else (
    echo [OK] Fichier .env deja present ^(conserve^)
)
if exist data\pc_bot.sqlite echo [OK] Historique des prix conserve ^(data\pc_bot.sqlite^)

rem 5. Verification.
".venv\Scripts\python.exe" -m pc_bot analyze "RTX 3070" 200 >nul || goto :erreur
echo [OK] Le bot fonctionne
echo.
echo Installation terminee. Pour demarrer le bot : lancer.bat
pause
exit /b 0

:erreur
echo.
echo [ERREUR] L'installation a echoue : lis le message ci-dessus.
pause
exit /b 1
