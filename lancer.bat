@echo off
rem Demarre PC Bot sous Windows en empechant la mise en veille pendant qu'il tourne.
rem   lancer.bat              surveillance continue (double-clic possible)
rem   lancer.bat -v           avec le detail de chaque annonce
rem   lancer.bat once         une seule tournee (toute commande de pc_bot est acceptee)
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Le bot n'est pas installe : lance d'abord installer.bat
    pause
    exit /b 1
)
if not exist .env echo Attention : pas de fichier .env, aucune alerte ne partira sur Discord.
rem Les accents et emojis des annonces s'affichent correctement.
chcp 65001 >nul
set PYTHONUTF8=1
set PC_BOT_KEEP_AWAKE=1
rem Le bot quitte avec le code 75 pour etre relance (redemarrage nocturne ou /redemarrer).
set PC_BOT_SUPERVISED=1
echo PC Bot demarre (Ctrl + C pour l'arreter)...
:demarrer
".venv\Scripts\python.exe" -m pc_bot %*
if errorlevel 75 if not errorlevel 76 goto demarrer
rem Garde la fenetre ouverte pour lire les derniers messages apres un double-clic.
pause
