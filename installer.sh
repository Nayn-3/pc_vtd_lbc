#!/usr/bin/env bash
# Installe ou met à jour PC Bot : environnement Python, dépendances et fichier .env.
# Usage : ./installer.sh   (sans risque à relancer après chaque mise à jour)
set -euo pipefail

cd "$(dirname "$0")"

vert() { printf '\033[32m%s\033[0m\n' "$*"; }
jaune() { printf '\033[33m%s\033[0m\n' "$*"; }
rouge() { printf '\033[31m%s\033[0m\n' "$*" >&2; }

echo "=== Installation de PC Bot ==="

# 1. Trouver un Python 3.11 ou plus récent.
PYTHON=""
for candidat in python3.13 python3.12 python3.11 python3 python; do
    if command -v "$candidat" >/dev/null 2>&1 \
        && "$candidat" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        PYTHON="$candidat"
        break
    fi
done
if [ -z "$PYTHON" ]; then
    rouge "Python 3.11 ou plus récent est introuvable."
    echo "Installe-le depuis https://www.python.org/downloads/ ou avec : brew install python@3.12"
    exit 1
fi
vert "✔ Python trouvé : $("$PYTHON" --version)"

# 2. Environnement virtuel (recréé s'il est cassé, par exemple après un déplacement du dossier).
if [ -x .venv/bin/python ] && ! .venv/bin/python -c 'import sys' >/dev/null 2>&1; then
    jaune "Environnement .venv invalide : il va être recréé."
    rm -rf .venv
fi
# Dossier déplacé ou copié : python marche encore, mais pip et les autres scripts pointent
# vers l'ancien emplacement.
if [ -f .venv/bin/pip ] && [ "$(head -n 1 .venv/bin/pip)" != "#!$PWD/.venv/bin/python" ]; then
    jaune "Environnement .venv créé dans un autre dossier : il va être recréé."
    rm -rf .venv
fi
if [ ! -x .venv/bin/python ]; then
    echo "Création de l'environnement Python (.venv)..."
    "$PYTHON" -m venv .venv
fi
vert "✔ Environnement .venv prêt"

# 3. Dépendances.
echo "Installation des dépendances (peut prendre une minute)..."
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt
vert "✔ Dépendances installées"

# 4. Dossiers de travail et fichier des webhooks Discord.
mkdir -p data logs config
if [ ! -f .env ]; then
    cp .env.example .env
    jaune "➜ Fichier .env créé : colle-y les URL de tes webhooks Discord."
    if [ "$(uname)" = "Darwin" ]; then
        open -e .env || true
    fi
else
    vert "✔ Fichier .env déjà présent (conservé)"
fi
if [ -f data/pc_bot.sqlite ]; then
    vert "✔ Historique des prix conservé (data/pc_bot.sqlite)"
fi

# 5. Vérifications.
.venv/bin/python -m pc_bot analyze "RTX 3070" 200 >/dev/null
vert "✔ Le bot fonctionne"

if grep -Eq '^DISCORD_WEBHOOK_[A-Z]+=https://' .env; then
    printf "Envoyer une fiche de test dans tes salons Discord ? [o/N] "
    read -r reponse || reponse=""
    if [[ "$reponse" =~ ^[oOyY] ]]; then
        .venv/bin/python -m pc_bot test-discord || jaune "Le test Discord a échoué : vérifie les URL dans .env."
    fi
else
    jaune "➜ Aucun webhook Discord dans .env pour l'instant : remplis-le puis relance ./installer.sh"
fi

echo
vert "Installation terminée. Pour démarrer le bot : ./lancer.sh"
