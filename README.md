# PC Bot 🖥️💸

Bot personnel qui surveille **Vinted** et **Leboncoin** et t'envoie sur **Discord**, dans un
salon par type de composant, les **bonnes affaires de composants PC gaming d'occasion** :
cartes graphiques, processeurs, cartes mères, RAM, SSD, alimentations et kits (CPU + carte
mère + RAM).

Chaque alerte est une **fiche** qui explique pourquoi l'annonce est intéressante : prix
comparé au marché, marge potentielle, plateforme (AM4, AM5, LGA1700…), état, défaut
réparable éventuel et points de vigilance.

---

## Sommaire

1. [Comment le bot repère une bonne affaire](#1-comment-le-bot-repère-une-bonne-affaire)
2. [Installation sur Windows](#2-installation-sur-windows) ou [sur macOS](#2-bis-installation-sur-macos)
3. [Créer le serveur Discord et les webhooks](#3-créer-le-serveur-discord-et-les-webhooks)
4. [Configuration](#4-configuration)
5. [Utilisation](#5-utilisation)
6. [Ne pas se faire repérer comme robot](#6-ne-pas-se-faire-repérer-comme-robot)
7. [Passer sur un VPS (Docker)](#7-passer-sur-un-vps-docker)
8. [Développement](#8-développement)
9. [Dépannage](#9-dépannage)

---

## 1. Comment le bot repère une bonne affaire

À chaque tournée (toutes les ~5 minutes), le bot lance une série de recherches larges
(« rtx », « ryzen », « ddr5 »…) sur les deux sites, uniquement **avec livraison**, puis
analyse chaque nouvelle annonce :

1. **Reconnaissance du composant** à partir du titre, grâce au catalogue
   [`pc_bot/data/catalog.yaml`](pc_bot/data/catalog.yaml) :
   - GPU : RTX 2060 à RTX 5090, RX 5600 XT à RX 9070 XT, Intel Arc ;
   - CPU : Ryzen 3000 à 9000 (AM4/AM5), Intel Core 10e à 14e gen, Core Ultra ;
   - cartes mères par chipset (A520, B550, X570, B650, X870, B760, Z790…) ;
   - RAM DDR4/DDR5 à partir de 16 Go, SSD à partir de 480 Go, alimentations à partir de 550 W ;
   - **kits** : au moins deux pièces parmi CPU, carte mère et RAM, valorisés comme la
     somme des pièces vendues séparément.

   Les modèles trop anciens sont ignorés. Sont aussi écartés : les PC complets (option
   activable), le matériel pour PC portable, les accessoires et boîtes vides, les annonces
   « recherche… » et les lots de plusieurs exemplaires.
2. **Analyse de l'état** (titre + description) :
   - ❌ **rejeté** : PCB ou puce manquants, artefacts, mémoire défaillante, composant
     brûlé, fondu ou oxydé, code 43, instabilité, ou « HS » sans cause identifiée ;
   - 🔧 **réparable** (accepté avec une remise plus forte, 45 % par défaut) : pins
     tordus, ventilateur HS, pâte thermique à refaire, BIOS à flasher, clip cassé ;
   - ✅ **points positifs** : garantie, facture, boîte d'origine, testé, jamais
     overclocké…
   - Les négations sont comprises : « aucun artefact » ou « pas de pins tordus » ne
     déclenchent pas de rejet.
3. **Prix de référence** :
   - le bot **enregistre le prix de chaque annonce fonctionnelle** qu'il voit, dans une
     base SQLite locale ;
   - dès qu'il a vu au moins 5 annonces d'un même modèle sur les 30 derniers jours, la
     référence devient la **médiane de ces prix**, donc le vrai marché ;
   - cette médiane est **nettoyée** : une annonce republiée (même titre particulier ou
     même vendeur) ne compte qu'une fois, une annonce Vinted supprimée en moins de 7 jours
     sans être vendue (arnaque retirée par la modération) ne compte pas, et les prix à
     moins de 55 % ou plus du double de la médiane sont écartés ;
   - avant cela, il utilise le prix estimé du catalogue (recalé sur les prix observés de
     novembre 2026, pendant la flambée de la mémoire).
4. **Décision** : l'annonce est une bonne affaire si son prix est au moins **20 % sous la
   référence**, sous le budget maximum de sa catégorie, et pas anormalement bas (moins de
   15 % de la référence, souvent une arnaque).
5. **Notification** dans le salon Discord de la catégorie. Une annonce déjà notifiée est
   re-signalée seulement si son prix baisse encore d'au moins 10 %.

> 💡 Les premiers jours, la référence vient du catalogue, dont les prix sont approximatifs.
> Plus le bot tourne, plus il s'appuie sur les prix réellement observés. Tu peux corriger
> une estimation dans `pricing.overrides` (voir la section 4).

---

## 2. Installation sur Windows

### Prérequis

1. **Python 3.11 ou plus récent** : télécharge-le sur <https://www.python.org/downloads/>.
   ⚠️ Pendant l'installation, coche **« Add python.exe to PATH »**.
2. **Git** (facultatif mais conseillé) : <https://git-scm.com/download/win>.

### Méthode rapide (recommandée)

Après avoir récupéré le projet (voir ci-dessous), double-clique sur **`installer.bat`** :
il trouve Python, crée l'environnement `.venv`, installe les dépendances et crée le
fichier `.env` (ouvert dans le Bloc-notes). Ensuite, double-clique sur **`lancer.bat`** :
le bot démarre et Windows ne se met pas en veille tant qu'il tourne. Dans un terminal,
`lancer.bat` accepte les mêmes options que `python -m pc_bot` (`lancer.bat -v`,
`lancer.bat once`, `lancer.bat prices`...).

### Méthode manuelle

### Récupérer le projet

Ouvre **PowerShell** dans le dossier de ton choix :

```bash
git clone https://github.com/Nayn-2/PC_bot.git
```

```bash
cd PC_bot
```

Sans Git, tu peux aussi télécharger le ZIP depuis GitHub (bouton **Code → Download ZIP**)
et l'extraire.

### Créer l'environnement Python et installer les dépendances

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate
```

```bash
pip install -r requirements.txt
```

> Si PowerShell refuse d'exécuter `activate`, lance une fois
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, puis réessaie.

À chaque nouvelle session PowerShell, pense à réactiver l'environnement avec
`.venv\Scripts\activate` avant de lancer le bot.

---

## 2 bis. Installation sur macOS

### Méthode rapide (recommandée)

Dans le Terminal, depuis le dossier du projet :

```bash
./installer.sh
```

Le script vérifie Python, crée l'environnement `.venv`, installe les dépendances, crée le
fichier `.env` (et l'ouvre dans TextEdit) puis propose un test Discord. Il conserve ton
`.env` et ton historique : relance-le après chaque mise à jour du projet. Ensuite :

```bash
./lancer.sh
```

`./lancer.sh` démarre le bot en empêchant la mise en veille, et accepte les mêmes options
que `python -m pc_bot` (`./lancer.sh -v`, `./lancer.sh once`, `./lancer.sh prices`...).
Si macOS répond « permission denied », lance `bash installer.sh` ou `bash lancer.sh`.

### Méthode manuelle

Le projet fonctionne sur Mac Intel comme sur Apple Silicon (M1, M2, M3…).

1. **Python 3.11 ou plus récent** : le `python3` fourni par macOS est souvent trop ancien.
   Vérifie avec `python3 --version`. Si besoin, installe Python depuis
   <https://www.python.org/downloads/macos/>, ou avec [Homebrew](https://brew.sh) :

   ```bash
   brew install python@3.12
   ```

2. Ouvre le **Terminal** dans le dossier du projet extrait, par exemple :

   ```bash
   cd ~/Downloads/PC_bot
   ```

3. Crée l'environnement et installe les dépendances :

   ```bash
   python3 -m venv .venv
   ```

   ```bash
   source .venv/bin/activate
   ```

   ```bash
   pip install -r requirements.txt
   ```

4. Pour les étapes suivantes, utilise `cp` au lieu de `copy`, et des `/` au lieu des `\`
   dans les chemins :

   ```bash
   cp .env.example .env
   ```

   ```bash
   open -e .env
   ```

   (`open -e` ouvre le fichier dans TextEdit.) Une fois l'environnement activé,
   `python -m pc_bot ...` fonctionne comme sous Windows.

5. **Mise en veille** : le bot empêche lui-même le Mac de s'endormir tant qu'il tourne
   (il lance `caffeinate`, aussi avec `python -m pc_bot`). Le capot doit quand même rester
   ouvert, ou le Mac branché sur secteur avec un écran externe : capot fermé, macOS
   s'endort quoi qu'il arrive.

---

## 3. Créer le serveur Discord et les webhooks

1. Dans Discord, clique sur **+** (à gauche) → **Créer le mien** → **Pour moi et mes
   amis** → nomme le serveur (par exemple « PC Bot »).
2. Crée un **salon textuel** par catégorie, par exemple : `#gpu`, `#cpu`, `#carte-mere`,
   `#ram`, `#ssd`, `#alim`, `#watercooling` (ventirads et watercoolings), `#boitier`, `#kits`, plus un salon `#bot-status` pour les messages d'état.
3. Pour chaque salon : ⚙️ **Modifier le salon → Intégrations → Webhooks → Nouveau
   webhook → Copier l'URL du webhook**.
4. Copie `.env.example` en `.env` (sur macOS : `cp .env.example .env`) :

   ```bash
   copy .env.example .env
   ```

5. Ouvre `.env` avec le Bloc-notes et colle chaque URL au bon endroit :

   ```ini
   DISCORD_WEBHOOK_GPU=https://discord.com/api/webhooks/...
   DISCORD_WEBHOOK_CPU=https://discord.com/api/webhooks/...
   DISCORD_WEBHOOK_MOTHERBOARD=https://discord.com/api/webhooks/...
   DISCORD_WEBHOOK_RAM=https://discord.com/api/webhooks/...
   DISCORD_WEBHOOK_SSD=https://discord.com/api/webhooks/...
   DISCORD_WEBHOOK_PSU=https://discord.com/api/webhooks/...
   DISCORD_WEBHOOK_KIT=https://discord.com/api/webhooks/...
   DISCORD_WEBHOOK_PC=https://discord.com/api/webhooks/...
   DISCORD_WEBHOOK_CASE=https://discord.com/api/webhooks/...      # salon #boitier
   DISCORD_WEBHOOK_AIO=https://discord.com/api/webhooks/...       # salon #watercooling
   DISCORD_WEBHOOK_DEFAULT=https://discord.com/api/webhooks/...   # salon #bot-status
   ```

   Une catégorie sans webhook utilise `DISCORD_WEBHOOK_DEFAULT`.
6. Vérifie que tout fonctionne : chaque salon doit recevoir une fiche d'exemple
   marquée `[TEST]`.

   ```bash
   python -m pc_bot test-discord
   ```

> 🔒 Une URL de webhook permet à n'importe qui d'écrire dans ton salon : ne la partage pas.
> Le fichier `.env` est exclu de Git.

### Bot Discord avec commandes (facultatif)

Les webhooks suffisent pour recevoir les alertes. Pour que **chaque membre du serveur**
gère sa propre liste de souhaits depuis Discord et reçoive ses alertes en **message
privé**, crée en plus un bot Discord (gratuit, environ 5 minutes) :

1. Va sur <https://discord.com/developers/applications>, puis **New Application**, et
   nomme-la « PC Bot ».
2. Dans l'onglet **Bot**, clique sur **Reset Token** et copie le jeton dans `.env` :
   `DISCORD_BOT_TOKEN=...`. Ne le partage jamais : il donne le contrôle du bot.
3. Dans **OAuth2 → URL Generator**, coche les scopes `bot` et `applications.commands`,
   puis les permissions **View Channels**, **Send Messages** et **Embed Links**. Ouvre
   l'URL générée et ajoute le bot à ton serveur.
4. Dans Discord, active **Paramètres → Avancés → Mode développeur**, puis :
   - clic droit sur ton serveur → **Copier l'identifiant du serveur** →
     `DISCORD_GUILD_ID=...` (les commandes apparaissent alors immédiatement) ;
   - facultatif : clic droit sur un salon → **Copier l'identifiant du salon** →
     `DISCORD_WATCH_CHANNEL_ID=...`, utilisé quand quelqu'un a fermé ses messages
     privés (le bot l'y mentionne).
5. Relance le bot : « Bot Discord connecté » apparaît dans le terminal. Vérifie que le bot
   apparaît dans la **liste des membres** du serveur : sinon il n'a été autorisé que pour
   les commandes (erreur 50278) et ne peut envoyer aucun message privé. Dans ce cas, onglet
   **Installation** du portail : scopes `bot` + `applications.commands`, puis réinvite-le
   avec l'Install Link.

**Alertes publiées par le bot.** Une fois connecté, c'est le bot lui-même qui publie les
alertes dans les salons, retrouvés par leur nom : `#gpu`, `#cpu`, `#carte-mere`, `#ram`,
`#ssd`, `#alim`, `#watercooling`, `#boitier`, `#kits`, et `#bot-status` pour les messages d'état. Les webhooks
deviennent facultatifs : ils ne servent plus qu'en secours, si le bot est déconnecté.

Pour ajouter des salons, modifie la section `discord` de `config/config.yaml` :

```yaml
discord:
  channels:
    gpu: cartes-graphiques    # renommer le salon d'une catégorie
  routes:                     # salons spécialisés, testés avant les catégories
    - {model: "gpu:rtx 50", channel: rtx-50}
    - {platform: AM5, channel: am5}
```

Commandes réservées aux administrateurs (permission « Gérer les salons ») :

| Commande | Effet |
| --- | --- |
| `/channels list` | quel salon reçoit quelle catégorie, et ceux qui sont introuvables |
| `/channels create` | crée les salons manquants (le bot doit avoir « Gérer les salons ») |
| `/channels test` | publie un message de test dans chaque salon |

Commandes disponibles pour tous les membres (réponses visibles par eux seuls) :

| Commande | Effet |
| --- | --- |
| `/wishlist add model:rtx 5070 ti max_price:750` | alerte en message privé pour toute annonce fonctionnelle sous ce prix |
| `/wishlist add model:raspberry pi 5 max_price:60` | fonctionne aussi pour les Raspberry Pi 4 et 5 : sans quantité de RAM, toutes les versions sont surveillées (Pi 4 : 2/4/8 Go, Pi 5 : 2/4/8/16 Go) ; « raspberry pi 5 8go » pour une version précise. Les accessoires seuls, Pi 3, 400/500, Zero et Pico sont écartés. Les Raspberry Pi ne génèrent pas d'alertes « bonne affaire », seulement celles de ta liste |
| `/wishlist list` | voir sa liste |
| `/wishlist remove model:rtx 5070 ti` | retirer un modèle (avec autocomplétion) |
| `/wishlist test` | recevoir une fausse alerte « [TEST] » en message privé pour vérifier que tout fonctionne |
| `/ignore link:<annonce>` | bloque une annonce frauduleuse et son vendeur, et retire leurs prix de l'historique. Si le titre est assez particulier (« Gainward Phantom RTX 4070 Ti Super »), ses republications depuis un autre compte sont aussi bloquées ; un titre banal (« Carte graphique RTX 4070 Ti super ») ne l'est pas, pour ne pas écarter les vendeurs honnêtes |
| `/price model:rtx 3070` | prix de référence et prix observés |
| `/leaderboard` | modèles les plus vus avec médiane, minimum et ventes (catégorie et nombre de lignes en option) |
| `/status` | dernière tournée, sources en pause, nombre de souhaits |
| `/restart` | redémarre le bot à la fin de la tournée en cours, avec un message dans #bot-status (réservé aux membres qui peuvent gérer le serveur) |
| bouton **✅ Acheté** sous une alerte | ouvre une fenêtre pour saisir le prix payé et ajoute l'article à ton stock |
| bouton **❌ Pas intéressé** | enregistre ton retour (sert à affiner les alertes) |
| `/stock list` | ton stock, le prix payé, depuis combien de jours et la valeur actuelle du marché |
| `/stock add item:RTX 3070 price:220` | ajouter un achat fait hors du bot |
| `/stock sold item:<n°> price:300` | enregistrer une revente : affiche la marge réalisée |
| `/stock report days:30` | achats, ventes, marge réalisée, délai moyen de revente, argent immobilisé |
| `/stock remove item:<n°>` | supprimer une erreur de saisie |
| `/pc configs` | coût et marge de chaque configuration de la section `builds` (pièces en stock au prix payé) |
| `/pc profit parts:ryzen 5 5600, b550, ddr4 16go, rtx 3070, ssd nvme 1to, alim 650w gold sale_price:700 costs:60` | chiffrer une configuration à la volée |

Chaque modèle surveillé ajoute une recherche : 6 souhaits par personne et 8 modèles
différents au maximum (section `discord` de la configuration). Sur Leboncoin, au-delà
de 3 recherches prioritaires, les souhaits passent en rotation. Les membres doivent
autoriser les messages privés venant des membres du serveur (paramètres de
confidentialité du serveur).

---

## 4. Configuration

Tous les réglages par défaut sont dans
[`pc_bot/data/default_config.yaml`](pc_bot/data/default_config.yaml), avec des
commentaires. Pour les changer, copie l'exemple (sur macOS : `cp config/config.example.yaml config/config.yaml`) :

```bash
copy config\config.example.yaml config\config.yaml
```

Dans `config/config.yaml`, ne garde **que les clés que tu modifies** : le reste reprend
les valeurs par défaut. Exemple :

```yaml
pricing:
  deal_threshold: 0.25          # exiger 25 % de remise au lieu de 20 %
  max_price:
    gpu: 500                    # pas de GPU au-dessus de 500 €
  overrides:
    "gpu:rtx 3070": 240         # corrige le prix de référence du catalogue
    "cpu:ryzen 7 5800x3d": 190

general:
  quiet_hours: [1, 8]           # le bot dort de 1 h à 8 h
  restart_time: "05:30"         # redémarrage nocturne (null pour le désactiver)

searches:                       # remplace entièrement la liste des recherches
  - {query: "rtx", max_price: 500}
  - {query: "ryzen", max_price: 600}
  - {query: "b550", max_price: 150}
```

### PC complets

Les PC gamer d'occasion sont signalés dans `#pc-complets` (à créer avec `/channels create`)
quand leur prix est nettement inférieur à la **valeur de leurs pièces détachées** :

- la **carte graphique et le processeur** doivent être identifiés (dans le titre, ou dans
  la description sur Leboncoin) ; RAM, SSD, carte mère et alimentation le sont s'ils sont
  indiqués, sinon ils sont **estimés au prix d'entrée de gamme** (section `full_pc` du
  catalogue), et la fiche le signale ;
- il faut au moins **25 % sous la valeur des pièces** (`pricing.pc_deal_threshold`), port
  d'environ 30 € compris dans la marge ;
- PC portables, PC de bureau sans carte graphique et mini PC sont écartés.

Pour ne plus les recevoir : `general.include_full_pcs: false`.

### Configurations à monter (`builds`)

Décris dans `config/config.yaml` les PC que tu veux monter et revendre (exemples dans
`config/config.example.yaml`) :

```yaml
builds:
  - name: "AM4 1080p"
    sale_price: 650          # prix de revente visé
    parts: ["ryzen 5 5600", "b550", "ddr4 16go 3200", "rtx 3060 ti", "ssd nvme 1to",
            "alim 650w gold"]
    extras: {boitier: 45, ventirad: 15}
```

`/pc configs` (ou `python -m pc_bot builds`) calcule le coût de chaque config : une pièce
présente dans ton `/stock` compte pour son prix payé, les autres pour le prix du marché
observé. Tu vois la marge et les pièces qui restent à acheter. Les alertes des pièces
utilisées par une config affichent « 🧩 Utile pour ta config … ».

### Marge nette, ventes constatées et surveillance

- **Marge nette** : chaque alerte indique le coût réel (prix + frais acheteur Vinted ou
  Leboncoin + port estimé) et la marge nette en revendant un peu sous le prix du marché
  (`pricing.costs`). Une affaire doit dépasser `pricing.min_net_margin` (15 € par défaut).
- **Ventes constatées** : à chaque tournée, le bot revérifie quelques annonces déjà vues
  (`availability_checks_per_cycle`). Celles qui sont vendues ou retirées donnent le **prix
  auquel les modèles partent vraiment** et **en combien de jours** ; dès 3 ventes
  (`pricing.min_sales`), ce prix sert de référence. Une « vente » à moins de 55 % des prix
  demandés n'est pas crédible (arnaque marquée vendue, pièce défectueuse) et ne compte pas.
  Sur Leboncoin, seule une annonce affichant « Article vendu » compte comme vente ; « Un
  achat est en cours » (souvent une arnaque qui sera annulée puis remise en vente) et
  « Annonce en pause » restent en ligne. Une annonce remise en vente (même titre particulier
  ou même vendeur) ne compte qu'une vente. Visible dans les fiches,
  `python -m pc_bot prices` et `/price`.
- **Voie rapide** : entre deux tournées, les recherches des listes de souhaits sont
  relancées toutes les ~90 s (Leboncoin ~3 min) — `general.watch_fast_lane`.
- **Surveillance** : message dans le salon par défaut si une source ne renvoie plus rien
  depuis 30 min, puis quand elle repart ; **résumé quotidien** à 21 h (affaires du jour,
  ventes, blocages, modèles qui partent le plus vite) — `general.health`.
- **Chien de garde** : un thread séparé vérifie le bot chaque minute, même pendant une
  tournée. Si une tournée est bloquée depuis 20 min, ou qu'une source ne renvoie plus rien
  depuis 30 min (hors pause volontaire après un blocage), il prévient **tout de suite** sur
  Discord puis **redémarre le bot**, ce qui suffit souvent ; un message confirme ensuite que la
  panne est réglée. Au plus un redémarrage automatique par heure et 4 par 24 h. Il repère aussi
  la **mise en veille de l'ordinateur** (pas une panne : il l'explique au réveil, sans
  redémarrer) — `general.watchdog`.
- **Prix de référence réactifs** : les 14 derniers jours servent en priorité quand ils ont assez
  de données (5 ventes ou 8 annonces), sinon les 30 jours ; les ventes constatées passent avant
  les prix demandés — `pricing.recent_days`.

Arnaques en série : sur Vinted, une annonce au même prix qu'un article du même modèle
supprimé peu avant par la plateforme (souvent la même fausse annonce republiée depuis un
nouveau compte, sous un titre un peu différent) est écartée, sans alerte ni prix mémorisé.
Un titre citant une carte graphique **et** un processeur est un lot, pas une carte seule.

Autres signaux d'arnaque, qui écartent l'annonce sans alerte ni prix mémorisé :
- **vendeur Leboncoin** (lu sur la page de l'annonce, seulement pour les affaires) : compte
  sans aucun avis, ou créé il y a moins de 3 mois (« Membre depuis »), qui vend à au moins
  10 % sous le marché — `pricing.scam_guard` ;
- **paiement ou contact hors plateforme** dans le texte : virement uniquement, PayPal entre
  amis, WhatsApp, Telegram, Western Union, mandat cash… (« pas de virement » ne compte pas) ;
- **« lire la description »** dans le titre avec un prix à 40 % ou plus sous le marché : défaut
  ou condition cachée presque à coup sûr.

Après une mise à jour qui change la reconnaissance des modèles, lance
`python -m pc_bot clean-history` pour rattacher l'historique aux nouvelles clés.

### Liste de souhaits (achats pour toi)

Pour un composant que tu veux acheter pour toi, peu importe la marge à la revente :

```yaml
watchlist:
  - {query: "rtx 5070 ti", max_price: 750}
```

Le bot ajoute alors une recherche prioritaire sur chaque site et t'alerte (⭐) pour toute
annonce fonctionnelle de ce modèle sous ton prix maximum, même au-dessus du budget ou du
prix de référence. Les protections restent actives : annonces HS, réparables, arnaques,
échanges et main propre sont écartées. Pour recevoir ces alertes dans un salon à part,
renseigne `DISCORD_WEBHOOK_WATCH` dans `.env`.

Réglages principaux :

| Clé | Rôle | Défaut |
| --- | --- | --- |
| `general.interval_seconds` / `jitter_seconds` | pause entre deux tournées (± aléatoire) | 300 ± 120 s |
| `general.quiet_hours` | heures où le bot ne cherche pas | 2 h à 7 h |
| `pricing.min_net_margin_by_category` | marge minimale propre à une catégorie (boîtiers et refroidissements : aucune, ils servent à monter des PC) | `{case: 0, cooling: 0}` |
| `general.restart_time` | redémarrage automatique chaque nuit (`"HH:MM"`, `null` pour désactiver), annoncé dans #bot-status | `"04:00"` |
| `general.max_listing_age_hours` | ignore les annonces plus anciennes | 12 h |
| `general.include_full_pcs` | notifier aussi les PC complets | `false` |
| `pricing.deal_threshold` | remise minimale pour une affaire | 20 % |
| `pricing.min_net_margin` | marge nette minimale, après frais d'achat, port et revente | 15 € |
| `pricing.costs` | frais acheteur par site, port par catégorie, décote de revente | voir le fichier |
| `pricing.repairable_threshold` | remise minimale si défaut réparable | 45 % |
| `pricing.min_samples` / `history_days` | annonces nécessaires pour la médiane, fenêtre | 5 annonces / 30 jours |
| `pricing.max_price.<catégorie>` | budget maximum par catégorie | voir le fichier |
| `sources.<site>.enabled` | activer ou désactiver Vinted / Leboncoin | `true` |
| `sources.<site>.mode` | `html` (lit la page comme un navigateur) ou `api` | `html` |

Pour connaître la clé d'un modèle (à utiliser dans `overrides`), lance la commande
`analyze` de la section suivante, ou regarde le catalogue : les clés sont de la forme
`catégorie:modèle`, par exemple `gpu:rtx 4070 super`, `motherboard:b650` ou `ram:ddr5-32`.

---

## 5. Utilisation

Toutes les commandes se lancent depuis le dossier du projet, environnement activé.

| Commande | Effet |
| --- | --- |
| `python -m pc_bot` | surveille en continu (Ctrl+C pour arrêter) |
| `python -m pc_bot once` | une seule tournée, pratique pour tester |
| `python -m pc_bot test-discord` | envoie une fiche d'exemple dans chaque salon |
| `python -m pc_bot analyze "RTX 3070 pins tordus" 150` | montre comment le bot juge une annonce |
| `python -m pc_bot prices` | prix médians observés par modèle |
| `python -m pc_bot builds` | coût et marge des configurations de la section `builds` |
| `python -m pc_bot -v once` | tournée avec logs détaillés (raison de chaque rejet) |
| `python -m pc_bot clean-history -n` | montre les prix mal classés par d'anciennes versions (sans `-n` : les corrige) |
| `python -m pc_bot diagnose` | teste l'accès à Vinted et Leboncoin et la lecture des annonces |

Les logs sont aussi écrits dans `logs/pc_bot.log`, et l'historique des prix dans
`data/pc_bot.sqlite`.

**Lancer le bot au démarrage de Windows** (facultatif) : crée un fichier
`lancer_pc_bot.bat` contenant :

```bat
cd /d C:\chemin\vers\PC_bot
call .venv\Scripts\activate
python -m pc_bot
```

Place ensuite un raccourci vers ce fichier dans le dossier de démarrage (`Win + R`, puis
`shell:startup`).

---

## 6. Ne pas se faire repérer comme robot

Le bot est conçu pour rester discret et se comporter comme un visiteur normal :

- **empreinte de vrai navigateur** : `curl_cffi` imite Chrome (TLS, HTTP/2, en-têtes),
  ce qui passe les protections anti-bot (Cloudflare, DataDome) bien mieux que `requests` ;
- **session réaliste** : visite de la page d'accueil, cookies conservés, en-têtes
  `Referer` et `Accept-Language` en français ;
- **rythme humain** : 4 à 10 s aléatoires entre deux requêtes, ordre des recherches
  mélangé, intervalle entre tournées variable, et pause la nuit ;
- **retrait automatique** : en cas de captcha ou d'erreur 403/429, le site est mis en
  pause 15 min, puis 30, 60… jusqu'à 3 h, avec une nouvelle session. Tu reçois un
  message dans `#bot-status` ;
- **peu de requêtes** : quelques recherches larges plutôt qu'une par modèle, et la
  description Vinted n'est chargée que pour les annonces candidates.

Conseils :

- Leboncoin est le plus strict : seules 3 pages environ y sont chargées par tournée. Les
  recherches marquées `priority: true` (par défaut « rtx ») passent à chaque tournée ; les
  autres passent à tour de rôle (`sources.leboncoin.searches_per_cycle`), avec des délais
  plus longs (`sources.leboncoin.http`). `every_n_cycles` permet aussi d'espacer une source ;
- ne descends pas `interval_seconds` sous 180 s et n'ajoute pas trop de recherches.
  Environ 15 recherches toutes les 5 minutes, c'est raisonnable ;
- sur un **VPS**, les adresses IP de datacenter sont souvent bloquées par Leboncoin :
  prévois un **proxy résidentiel** (variable `PC_BOT_PROXY` dans `.env`) ;
- reste en usage personnel et raisonnable : les conditions d'utilisation de Vinted et de
  Leboncoin encadrent la collecte automatisée.

---

## 7. Changer de machine (Mac → PC fixe, VPS...)

Le code se récupère avec Git ; les **secrets et l'historique** (`.env`, `config/config.yaml`,
`data/pc_bot.sqlite`) ne sont jamais sur GitHub : ils se transfèrent avec une sauvegarde.

1. Sur l'ancienne machine (le bot peut tourner) :
   ```bash
   ./lancer.sh sauvegarde
   ```
   Un fichier `sauvegarde-pc-bot-AAAAMMJJ-HHMM.zip` est créé dans le dossier du bot.
2. Transfère ce zip par un moyen **privé** : clé USB, câble, partage réseau local. Évite
   Discord, l'e-mail ou un dépôt GitHub : il contient le jeton du bot.
3. Sur la nouvelle machine : `git clone` du dépôt, dézippe la sauvegarde **dans le dossier
   du bot** (les fichiers retrouvent leur place), puis `installer.bat` / `./installer.sh`.
4. **Arrête le bot sur l'ancienne machine** : deux bots avec le même jeton Discord
   enverraient chaque alerte en double et doubleraient les requêtes vers Vinted/Leboncoin.

## 7. Passer sur un VPS (Docker)

Sur un serveur Linux avec Docker installé :

```bash
git clone https://github.com/Nayn-2/PC_bot.git && cd PC_bot
```

```bash
cp .env.example .env && nano .env
```

```bash
docker compose up -d --build
```

```bash
docker compose logs -f
```

La configuration (`config/`), la base de prix (`data/`) et les logs (`logs/`) sont
conservés sur le serveur. Pour reprendre ton historique de prix, copie ton fichier
`data/pc_bot.sqlite` dans le dossier `data/` du serveur.

---

## 8. Développement

```bash
pip install -r requirements-dev.txt
```

```bash
pytest
```

```bash
ruff check .
```

Organisation du code :

| Module | Rôle |
| --- | --- |
| `pc_bot/catalog.py` + `data/catalog.yaml` | reconnaissance des composants et prix catalogue |
| `pc_bot/condition.py` | défauts rédhibitoires, réparables, points positifs |
| `pc_bot/pricing.py` + `storage.py` | historique SQLite et prix médian |
| `pc_bot/analyzer.py` | décision « bonne affaire » et contenu de la fiche |
| `pc_bot/http.py` | client HTTP discret (délais, pauses, empreinte navigateur) |
| `pc_bot/sources/` | connecteurs Vinted et Leboncoin |
| `pc_bot/notifier.py` | fiches Discord et routage par salon |
| `pc_bot/runner.py` / `cli.py` | boucle principale et ligne de commande |

**Git** : chaque fonctionnalité est développée sur sa propre branche (`feature/...`,
`fix/...`, `ci/...`, `docs/...`), avec des commits au format *Conventional Commits*
(`feat:`, `fix:`, `test:`, `docs:`…), puis fusionnée avec `--no-ff` pour garder
l'historique lisible. La CI GitHub Actions lance `ruff` et `pytest` (Linux, macOS et Windows) sur `main` et les pull requests
à chaque push.

---

## 9. Dépannage

| Problème | Solution |
| --- | --- |
| `python` n'est pas reconnu | Windows : réinstalle Python en cochant « Add to PATH ». macOS : utilise `python3` pour créer l'environnement, puis active-le |
| Le bot s'arrête sur Mac | le Mac s'est mis en veille (capot fermé ?) : garde-le ouvert et branché |
| `bad interpreter` / `pip` introuvable | le dossier a été déplacé : relance `./installer.sh`, il recrée `.venv` |
| Aucune notification | lance `python -m pc_bot test-discord`, puis `python -m pc_bot -v once` pour voir les rejets |
| « bloqué (HTTP 403) » dans les logs | normal de temps en temps : le bot fait une pause. Si c'est permanent, augmente les délais ou utilise un proxy |
| Une source ne renvoie plus rien | lance `python -m pc_bot diagnose` : il teste l'accès et la lecture des annonces avec plusieurs empreintes de navigateur |
| Un site bloque avec l'empreinte par défaut | choisis celle qui passe dans le diagnostic, par exemple `sources: {leboncoin: {http: {impersonate: firefox}}}` |
| Trop d'alertes | augmente `deal_threshold` ou baisse les `max_price` |
| Un modèle a un prix de référence faux | corrige-le dans `pricing.overrides` |
| Une annonce HS est passée | ajoute le motif dans `pc_bot/condition.py` (liste `FATAL`) avec un test |
<!-- Commit de test : vérification de l auteur Git -->
