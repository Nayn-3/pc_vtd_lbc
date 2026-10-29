#!/usr/bin/env bash
# Démarre PC Bot en empêchant le Mac de se mettre en veille.
# Usage : ./lancer.sh          surveillance continue
#         ./lancer.sh -v       avec le détail de chaque annonce
#         ./lancer.sh once     une seule tournée (toute commande de pc_bot est acceptée)
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    echo "Le bot n'est pas installé : lance d'abord ./installer.sh" >&2
    exit 1
fi
if [ ! -f .env ]; then
    echo "Attention : pas de fichier .env, aucune alerte ne sera envoyée sur Discord." >&2
fi

echo "PC Bot démarre (Ctrl + C pour l'arrêter)..."
if command -v caffeinate >/dev/null 2>&1; then
    exec caffeinate -i .venv/bin/python -m pc_bot ${@+"$@"}
else
    exec .venv/bin/python -m pc_bot ${@+"$@"}
fi
