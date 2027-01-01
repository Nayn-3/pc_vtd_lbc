"""Reconnaissance des composants PC dans le titre d'une annonce."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from importlib import resources
from typing import Any

import yaml

from .models import Category, Classification, Component
from .text import normalize, preceding_words

# Mots qui, juste avant un modèle, indiquent qu'il est seulement cité ("compatible B550").
CONTEXT_WORDS = {"compatible", "compatibles", "compat", "pour"}

WANTED = re.compile(r"\b(recherche|cherche|achete|rachete|echange contre)\b")
EXCHANGE = re.compile(r"^(?:echange|troc)\b|\b(?:a echanger|echange uniquement|troc uniquement)\b")
# Raspberry Pi 4 et 5 (« pi 4b », « rpi5 ») ; les Pi 400/500 (clavier), 3, Zero et Pico
# ne correspondent pas.
RASPBERRY = re.compile(r"\b(?:raspberry\s*pi|rpi)\s*(4|5)(?:\s*(?:model\s*)?b)?\b")
RASPBERRY_RAM = re.compile(r"\b(\d{1,2})\s*(?:go|gb|g)\b")
# Accessoire cité avant le modèle (« boîtier pour Raspberry Pi 5 ») : pas la carte elle-même.
# Après le modèle, ce sont des extras vendus avec (« Pi 5 8 Go + boîtier + alim »).
RASPBERRY_ACCESSORY = re.compile(
    r"\b(boitier|coque|case|alimentation|alim|chargeur|ventilateur|fan|dissipateur|hat"
    r"|ecran|camera|cables?|support|module|carte sd|nvme base|refroidissement|pour"
    r"|compatible|for)\b")
ACCESSORY = re.compile(
    r"\b(backplate|waterblock|water block|bracket|support gpu|support carte|riser"
    r"|rallonge|boite vide|boite seule|boite uniquement|juste la boite|carton vide|emballage"
    r"|pate thermique pour|thermal pad|sticker|coque|housse|dissipateur seul"
    r"|ventilateur de rechange|fan de rechange|adaptateur|adaptador|adattatore|boitier externe"
    r"|boitier ssd|ssd case"
    r"|enclosure|carcasa|caja vacia|scatola vuota|scatole|dock|ventirad pour"
    r"|ventirad (?:\+ |et )?(?:sa |la )?boite"
    r"|cables? d alimentation|cordon|chargeur|light enhancement kit"
    r"|watercooling custom|custom loop|boucle custom|kit complet de watercooling)\b"
)
CASE = re.compile(r"\b(boitier|boiter)\b")
LAPTOP = re.compile(
    r"\b(laptop|pc portable|ordinateur portable|portable gamer|portatile|portatil|macbook"
    r"|notebook|so ?dimm|sodimm|thinkpad|latitude|elitebook|probook|vivobook|ideapad|zenbook"
    r"|chromebook|ultrabook|matebook|surface (?:pro|go|laptop)|tablette|\d{2}(?: \d)? pouces"
    # Gammes de portables gamer et processeurs mobiles (« Ryzen 5 7535H », « i7 12700H »),
    # vus parmi les « PC Gamer » le 04/11/2026.
    r"|tuf (?:gaming )?[af]\d{2}|thin (?:gf63|a15|15)|legion (?:5|7|pro|slim)"
    r"|omen (?:1\d|transcend)"
    # (« Victus 15L » est une tour ; « Wraith Stealth » un ventirad : non retenus.)
    r"|victus(?! 15 ?l)|nitro (?:5|v|an\d*)|predator helios|helios"
    r"|rog (?:strix g\d*|zephyrus|flow)|zephyrus|katana|cyborg|sword 1\d|msi stealth|raider"
    r"|aorus 1\d|loq"
    r"|\d{4,5}h[sx]?)\b"
)
FULL_PC = re.compile(
    r"\b(pc gamer|pc gaming|pc complet|unite centrale|tour gamer|tour gaming|tour pc"
    r"|config complete|configuration complete|ordinateur (?:gamer|gaming|complet)"
    r"|gaming pc|desktop pc|tout en un|all in one"
    # Tours gamer de marque (« Lenovo Legion T5 – RTX 3070 » était pris pour une carte seule).
    r"|legion t\d|legion tower|omen \d{2} ?l|victus 15 ?l|alienware aurora"
    r"|msi (?:aegis|trident|codex))\b"
)
# Mots qui désignent aussi l'usage d'un composant ("RAM pour PC de bureau", "SSD + Windows 11") :
# ils ne signalent un PC complet que si le titre ne commence pas par le composant.
FULL_PC_WEAK = re.compile(
    r"\b(pc fixe|pc de bureau|ordinateur (?:fixe|de bureau)|mini pc|pc fisso|pc fijo"
    r"|pc sobremesa|windows 1[01])\b"
)
COMPONENT_FIRST = re.compile(
    r"^(?:\W*(?:kit|lot)\s+(?:de\s+\d+\s+)?)?(?:ram|memoire|memoria|barrettes?|ssd|disque|nvme"
    r"|alimentation|alim|processeur|cpu|carte graphique|carte mere)\b"
)
KIT_WORDS = re.compile(r"\b(kit|pack|lot|bundle|combo|ensemble)\b")
MULTIPLE_UNITS = re.compile(r"\blot de ([2-9])\b|\b([2-9])\s*x\s*(?:rtx|rx|gtx)\b")

GPU_NVIDIA = re.compile(r"\b(rtx|gtx)\s*(\d{4})\s*(ti\s*super|ti|super)?\b")
GPU_NVIDIA_BARE = re.compile(r"\b(\d{4})\s*(ti\s*super|ti|super)?\b")
GPU_NVIDIA_HINT = re.compile(r"\b(geforce|nvidia|founders|carte graphique|gpu)\b")
GPU_AMD = re.compile(r"\brx\s*(\d{4})\s*(xtx|xt|gre)?\b")
GPU_INTEL = re.compile(r"\barc\s*([ab]\d{3})\b")
GPU_VRAM = re.compile(r"\b(6|8|12|16)\s*(?:go|gb|g)\b")

CPU_RYZEN = re.compile(
    r"\b(?:ryzen|r[3579]|amd)\s*(?:[3579]\s+)?(\d{4})\s*(x3d|xt|x|gt|g|f)?\b"
)
# Modèle AMD cité seul, avec un suffixe sans ambiguïté : "5800x", "7800x3d", "8400f".
CPU_AMD_SUFFIXED = re.compile(r"\b([3-9]\d{3})\s*(x3d|xt|x|gt|g|f)\b")
INTEL_CONTEXT = re.compile(r"\b(intel|i[3579])\b")
CPU_INTEL = re.compile(r"\b(?:core\s*)?(i[3579])\s*(\d{4,5})\s*(ks|kf|k|f)?\b")
CPU_INTEL_HINT = re.compile(r"\b(intel|core|processeur|processore|procesador|cpu)\b")
CPU_INTEL_BARE = re.compile(r"\b(1[0-4]\d{3}|2[4-9]\d)\s*(ks|kf|k|f)?\b")
CPU_ULTRA = re.compile(r"\bultra\s*([579])\s*(2\d{2})\s*(kf|k|f)?\b")

RAM_TYPE = re.compile(r"\bddr\s*([45])\b")
RAM_KIT = re.compile(r"\b(\d)\s*x\s*(\d{1,2})\s*(?:go|gb|g)?\b(?!\s*(?:mhz|mt))")
RAM_WORD = re.compile(r"\b(ram|memoire|barrettes?|vengeance|fury|trident|ripjaws|ballistix"
                      r"|dominator|mhz)\b")
RAM_SERVER = re.compile(r"\b(ecc|rdimm|lrdimm|registered|registred|reg|serveur|server|udimm ecc)\b")
RAM_TOTAL = re.compile(r"\b(soit|total|au total)\b")
STORAGE_SIZES = re.compile(r"\b(?:ssd|nvme|hdd|disque|emmc)\b(?:\s+\S+){0,3}"
                           r"|\b\d+\s*(?:go|gb|to|tb)\s+(?:de\s+)?(?:ssd|nvme|hdd)\b")
# Mémoire de la carte graphique et nombre de ventilateurs (« MSI RTX 4070 Ventus 2X 12 Go
# GDDR6X ») : à retirer avant de chercher la RAM, sinon « 2X 12 Go » devient 2 × 12 Go
# (PC du 13/11/2026 lu avec 24 Go au lieu de 32 Go).
GPU_MEMORY = re.compile(
    r"\b\d{1,2}\s*(?:go|gb|g)\s+(?:de\s+)?(?:gddr\d\w*|vram)\b"
    r"|\b(?:ventus|windforce|eagle|dual|twin|gaming|aero|phantom|ichill|pulse|fighter"
    r"|challenger|mech)\s+[234]\s*x\b(?:\s*(?:oc|v2))?(?:\s+\d{1,2}\s*(?:go|gb|g)\b)?")
RAM_STICKS = re.compile(r"\b([2-8])\s*barrettes?\b|\blot de ([2-8])\b")
RAM_SIZE = re.compile(r"\b(\d{1,3})\s*(?:go|gb)\b")
RAM_SPEED = re.compile(r"\b(\d{4})\s*mhz\b|\bddr[45]\s*(\d{4})\b|\bpc[45]\s*(\d{4})[a-z]?\b")
RAM_SPEED_BARE = re.compile(r"\b(\d{4})[a-z]?\b")
RAM_VALID_SPEEDS = {
    "ddr4": {2133, 2400, 2666, 2933, 3000, 3200, 3466, 3600, 3733, 3800, 4000, 4400},
    "ddr5": {4800, 5200, 5600, 6000, 6200, 6400, 6800, 7200, 7600, 8000},
}
CPU_CONTEXT = {"ryzen", "r3", "r5", "r7", "r9", "i3", "i5", "i7", "i9", "core", "intel", "amd"}
VALID_RAM_SIZES = {16, 24, 32, 48, 64, 96, 128}

SSD_WORD = re.compile(
    r"\b(ssd|nvme|9[789]0 ?(?:evo|pro)(?: plus)?|870 evo|sn\d{3}x?|mp[67]00|kc3000|fury renegade"
    r"|firecuda \d{3}|t[57]00|p[35] plus|p41|nv[123]|s[a-z]?\d{3} pro)\b"
)
SSD_NVME = re.compile(r"\b(nvme|m 2|pcie|gen\s*[345])\b")
SSD_SATA_HINT = re.compile(r"\b(sata|2 5|870 evo|860 evo|mx500|bx500)\b")
SSD_GENERATION = re.compile(r"\b(?:gen|pcie)\s*([345])\b")
SSD_EXCLUDE = re.compile(r"\b(externe|usb|portable)\b")
SIZE_TB = re.compile(r"\b(\d{1,2})\s*(?:to|tb)\b")
SIZE_GB = re.compile(r"\b(\d{3,4})\s*(?:go|gb)\b")
# « 1,5To », « 1.92 TB » : à lire avant la normalisation, qui efface la virgule et donnait
# « 1 5to », lu 5 To. Le chiffre de gauche ne doit pas finir un autre nombre ou un nom
# (« PCIe 4.0,2To », « M.2,2To », « Gen4,1To »).
DECIMAL_TB = re.compile(r"(?<![\w.,])(\d{1,2})[.,](\d{1,2})\s*(?:to|tb)\b", re.IGNORECASE)
# Mots suivis d'un numéro qui n'est pas une capacité : « SATA 3,1To » est un SATA 3 de 1 To.
NUMBERED_WORD = re.compile(r"\b(?:gen|pcie|sata|usb|ddr|nv|ps|windows|win)\s*$", re.IGNORECASE)
MIN_DECIMAL_GB = 240

PSU_WORD = re.compile(r"\b(alimentation|alim|psu|alimentatore|fuente|netzteil)\b")
PSU_WATTS = re.compile(r"\b(\d{3,4})\s*(?:w|watts?)\b")
PSU_MODEL = re.compile(
    r"\b(?:rm|rmx|rme|rmi|hx|hxi|cx|cxm|tx|sf|gx|px|mwe|hcg|gm)\s*(\d{3,4})[a-z]?\b"
    r"|\ba(\d{3,4})(?:bn|bne|gl|gs|gf)\b"
)
PSU_CERT = re.compile(r"\b(titanium|platinum|platine|gold|silver|bronze)\b")
PSU_80PLUS = re.compile(r"\b80\s*(?:\+|plus)")

CATEGORY_PRIORITY = [
    Category.GPU,
    Category.CPU,
    Category.MOTHERBOARD,
    Category.PSU,
    Category.SSD,
    Category.RAM,
    Category.COOLING,
    Category.CASE,
]
# Pièces qui, vendues avec un boîtier, forment un lot « boîtier + ... » plutôt qu'une pièce.
CASE_BUNDLE = {Category.CASE, Category.PSU, Category.COOLING, Category.SSD}

# Watercooling tout-en-un (les pièces de custom loop restent des accessoires, voir ACCESSORY).
AIO_WORD = re.compile(
    r"\b(water ?cooling|watercool|aio|refroidissement (?:par )?liquide|liquid cooler"
    r"|liquid freezer|nzxt kraken|galahad|icue (?:link )?h\d+i|wasserkuhlung|wakü|waku"
    r"|raffreddamento a liquido|dissipatore a liquido|refrigeracion liquida)\b")
# « AiO » seul désigne aussi un PC tout-en-un (« ASUS Vivo AiO ») : il faut alors une taille
# de radiateur ou un mot de refroidissement.
AIO_COOLING_HINT = re.compile(r"\b(cooler|cooling|liquid|liquide|rgb|argb|cpu|pompe|radiateur)\b")
# Taille du radiateur, aussi collée au nom du modèle (« TH420 », « K240 », « 240R »).
AIO_SIZE = re.compile(r"(?<!\d)(120|140|240|280|360|420)(?!\d)")
AIO_LCD = re.compile(r"\b(lcd|ecran|display|screen|kraken elite|z53|z63|z73)\b")
# Ventirad (refroidissement à air du processeur). « Dissipateur » seul désigne aussi celui
# d'un SSD : il faut alors préciser CPU ou processeur.
AIR_WORD = re.compile(
    r"\b(ventirads?|cpu cooler|air cooler|refroidisseur (?:cpu|processeur|a air)"
    r"|dissipateur (?:cpu|processeur)|cpu kuhler|prozessorkuhler|dissipatore (?:cpu|ad aria)"
    r"|disipador (?:cpu|por aire))\b")
# Annonce qui commence par le ventirad (« Ventirad d'origine AMD Ryzen 5 5600X ») : le
# processeur n'est cité que pour la compatibilité, ce n'est pas lui qui est vendu.
COOLER_FIRST = re.compile(r"^\W*(?:ventirads?|cpu cooler|refroidisseur|dissipateur|disipador"
                          r"|dissipatore|kuhler)\b")
# Autres pièces dans l'annonce d'un ventirad (« CPU » seul fait partie de son nom courant).
COOLER_WITH_PARTS = re.compile(
    r"\b(processeur|procesador|processore|carte mere|placa|scheda madre|mainboard|ram"
    r"|memoire|carte graphique|gpu|i[3579]|ryzen [3579]|xeon|pentium|ddr[2345]|socket)\b")
AIO_FIRST = re.compile(r"^\W*(?:kit (?:de )?)?(?:water ?cooling|watercool|aio|refroidissement)\b")
# Kit de fixation ou support vendu seul, même pour un modèle connu.
MOUNT_FIRST = re.compile(r"^\W*(?:kit de (?:fixation|montage)|fixations?|supports?|brackets?)\b")
# Ventirads d'origine (fournis avec le processeur) et pièces détachées : trop peu de valeur.
AIR_NOT = re.compile(
    r"\b(wraith|stock|d origine|laminar|ventilateurs? seuls?|fan seul|pate thermique seule"
    r"|support|fixation|bracket|kit de montage|nm am\d)\b")
# Boîtier PC (les boîtiers externes et coques sont des accessoires, voir ACCESSORY).
CASE_WORD = re.compile(
    r"\b(boitier|boiter|gehause|chassis|pc case|case pc|tower case|atx case|case atx"
    r"|midi tower|mid tower|mini tower|full tower|caja pc|caja atx|torre pc|case gaming)\b")
CASE_FIRST = re.compile(r"^\W*(?:boitier|boiter|gehause|chassis|caja|case|torre)\b")
CASE_NOT = re.compile(
    r"\bboitier d (?:origine|alimentation)\b"
    # Pièces de boîtier ou autre chose qu'un boîtier PC (vus le 13/11/2026).
    r"|^\W*panneau|\b(?:i o panel|panneau seul|facade seule|tete et pied|pieds? de boitier"
    r"|ventilateurs? de boitier|filtre a poussiere|jeu|lego|vitre seule|verre seul)\b")
# Boîtier vendu avec des pièces non reconnues (« Torre PC con placa... ») : pas un boîtier seul.
CASE_WITH_PARTS = re.compile(
    r"\b(processeur|procesador|processore|cpu|carte mere|placa|scheda madre|mainboard|ram"
    r"|memoire|carte graphique|gpu|i[3579]|ryzen|xeon|pentium|ddr[2345]|socket)\b")
# Boîtier sans marque : seulement si l'annonce commence par le boîtier et parle d'un PC.
CASE_PC_HINT = re.compile(
    r"\b(pc|atx|itx|matx|micro atx|e atx|gamer|gaming|tower|tour|verre|vitre|trempe|rgb|mesh"
    r"|ventilateurs?|fans?)\b")
# Boîtier sans marque qui n'est pas un boîtier PC (disque externe, NAS, multimédia...).
CASE_OTHER = re.compile(
    r"\b(baie|hdd|disque dur|multimedia|nas|sata|m 2|nvme|decodeur|tv|cpl|fibre|dvd"
    r"|disquette|cle usb|carte sd|batterie|onduleur|electrique|fusible|ssd|ugreen|orico"
    r"|cenmate|raspberry|serveur|server|rack|ibm)\b")
# Pièces de watercooling custom ou de montage : pas un AIO complet.
COOLER_NOT = re.compile(
    r"\b(support|fixation|bracket|montage|adaptateur|pompe seule|reservoir|tuyaux?|raccords?"
    r"|fittings?|d5|ddc|custom|pacific|radiateur seul|liquide de refroidissement|coolant"
    r"|ventilateurs? seuls?|casque|headset|cuffie|auriculares|kopfhorer)\b")
# « Boîtier + alimentation » : un lot seulement si les deux sont vendus ensemble.
BUNDLE_JOINER = re.compile(r"\+|\b(avec|et|with|und|con|y|inclus|offerte?)\b")
KIT_CORE = {Category.CPU, Category.MOTHERBOARD, Category.RAM}


def _suffix(raw: str | None) -> str:
    return " " + re.sub(r"\s+", " ", raw) if raw else ""


def _cited_only(text: str, match: re.Match[str]) -> bool:
    return any(word in CONTEXT_WORDS for word in preceding_words(text, match.start(), 3))


def whole_capacities(raw: str) -> str:
    """Réécrit les capacités à virgule en nombre entier : « 1,5To » -> « 1500 go »."""
    def rewrite(match: re.Match[str]) -> str:
        whole, decimals = match.groups()
        capacity = int(whole) * 1000 + int(decimals.ljust(3, "0"))
        if capacity < MIN_DECIMAL_GB or NUMBERED_WORD.search(raw[:match.start()]):
            return match.group(0)
        return f"{capacity // 1000} to" if capacity % 1000 == 0 else f"{capacity} go"

    return DECIMAL_TB.sub(rewrite, raw)


class ComponentCatalog:
    """Catalogue des modèles connus et logique de classification des annonces."""

    def __init__(self, data: dict[str, Any], overrides: dict[str, float] | None = None):
        self.data = data
        self.overrides = overrides or {}
        self.gpus: dict[str, float] = {str(k): float(v) for k, v in data["gpu"].items()}
        self.cpus: dict[str, float] = {str(k): float(v) for k, v in data["cpu"].items()}
        # Index "5600x" -> "ryzen 5 5600x", "12400f" -> "i5 12400f"...
        self.cpu_by_model = {key.split()[-1]: key for key in self.cpus}
        self.boards: dict[str, tuple[float, str, str]] = {
            str(k): (float(v[0]), str(v[1]), str(v[2])) for k, v in data["motherboard"].items()
        }
        chipsets = sorted({k.rstrip("e") for k in self.boards}, key=len, reverse=True)
        self.board_pattern = re.compile(r"\b(" + "|".join(chipsets) + r")(e?)[a-z]?\b")

    @classmethod
    def load(cls, overrides: dict[str, float] | None = None) -> ComponentCatalog:
        text = resources.files("pc_bot.data").joinpath("catalog.yaml").read_text("utf-8")
        return cls(yaml.safe_load(text), overrides)

    # -- Construction des composants -------------------------------------------------

    def _component(self, category: Category, key: str, label: str, price: float,
                   platform: str | None = None, notes: Iterable[str] = ()) -> Component:
        full_key = f"{category.value}:{key}"
        price = float(self.overrides.get(full_key, price))
        return Component(category, full_key, label, round(price, 2), platform, tuple(notes))

    # -- Détecteurs par catégorie -------------------------------------------------------

    def find_gpus(self, text: str) -> list[Component]:
        keys: list[str] = []
        # (correspondance, préfixe, groupe du numéro, groupe du suffixe)
        matches = [(m, m.group(1), 2, 3) for m in GPU_NVIDIA.finditer(text)]
        if not matches and GPU_NVIDIA_HINT.search(text):
            matches = [(m, "rtx", 1, 2) for m in GPU_NVIDIA_BARE.finditer(text)]
        matches += [(m, "rx", 1, 2) for m in GPU_AMD.finditer(text)]
        matches += [(m, "arc", 1, None) for m in GPU_INTEL.finditer(text)]
        vram_by_key: dict[str, set[int]] = {}
        for match, prefix, number, suffix in matches:
            if _cited_only(text, match):
                continue
            key = f"{prefix} {match.group(number)}"
            if suffix is not None:
                key += _suffix(match.group(suffix))
            if key in self.gpus and key not in keys:
                keys.append(key)
                vram_by_key[key] = _gpu_vram(text, match)
        components = []
        for key in keys:
            notes = []
            vram = vram_by_key[key]
            # Seulement « rtx 5060 16gb », pas « rtx 5060 ti 16gb » (une RTX 5060 lue comme
            # une 5060 Ti 16 Go le 13/11/2026).
            variants = {int(m.group(1)): k for k in self.gpus
                        if (m := re.fullmatch(re.escape(key) + r" (\d+)gb", k))}
            matching = [variants[v] for v in vram if v in variants]
            if matching:
                key = matching[0]
            elif variants and not vram:
                notes.append("Quantité de mémoire non précisée : vérifier qu'il ne s'agit pas de "
                             f"la version {'/'.join(f'{v} Go' for v in sorted(variants))}.")
            if key.startswith(("gtx", "rtx 2", "rx 5", "rx 64", "rx 65", "arc a3")):
                notes.append("Génération ancienne ou entrée de gamme : revente plus lente, "
                             "viser un prix bas.")
            components.append(
                self._component(Category.GPU, key, _gpu_label(key), self.gpus[key], notes=notes)
            )
        return components

    def find_cpus(self, text: str) -> list[Component]:
        keys: list[str] = []

        def add(key: str | None) -> None:
            if key and key in self.cpus and key not in keys:
                keys.append(key)

        amd_matches = list(CPU_RYZEN.finditer(text))
        if not INTEL_CONTEXT.search(text):
            # "7900x" seul est un Ryzen, mais "i9 7900x" est un vieil Intel.
            amd_matches += CPU_AMD_SUFFIXED.finditer(text)
        for match in amd_matches:
            if not _cited_only(text, match):
                key = self.cpu_by_model.get(match.group(1) + (match.group(2) or ""))
                if key and key.startswith("ryzen"):
                    add(key)
        for match in CPU_INTEL.finditer(text):
            if not _cited_only(text, match):
                model = f"{match.group(2)}{match.group(3) or ''}"
                add(f"{match.group(1)} {model}")
                # "i7 265k" : un Core Ultra désigné à l'ancienne.
                if len(match.group(2)) == 3:
                    add(self.cpu_by_model.get(model))
        if not keys and CPU_INTEL_HINT.search(text):
            for match in CPU_INTEL_BARE.finditer(text):
                if not _cited_only(text, match):
                    key = self.cpu_by_model.get(match.group(1) + (match.group(2) or ""))
                    if key and not key.startswith("ryzen"):
                        add(key)
        for match in CPU_ULTRA.finditer(text):
            if not _cited_only(text, match):
                add(f"ultra {match.group(1)} {match.group(2)}{match.group(3) or ''}")
        return [self._cpu_component(key) for key in keys]

    def _cpu_component(self, key: str) -> Component:
        model = key.split()[-1]
        notes: list[str] = []
        if key.startswith("ryzen"):
            platform = "AM4" if model[0] in "35" else "AM5"
            label = "Ryzen " + key.removeprefix("ryzen ").upper()
            if platform == "AM5":
                notes.append("Plateforme AM5 : DDR5 obligatoire, socket supporté longtemps.")
            if model.endswith("x3d"):
                notes.append("Puce X3D (3D V-Cache) : très demandée pour le gaming.")
        elif key.startswith("ultra"):
            platform = "LGA1851"
            label = "Core Ultra " + key.removeprefix("ultra ").upper()
        else:
            gen = int(model[:2])
            platform = "LGA1200" if gen <= 11 else "LGA1700"
            label = "Core " + key.replace(" ", "-").upper().replace("I", "i", 1)
            if gen in (13, 14) and key.startswith(("i7", "i9")):
                notes.append("Intel 13e/14e gen i7/i9 : vérifier un BIOS à jour (microcode "
                             "0x12B+) et l'absence d'instabilité (dégradation connue).")
        if model.endswith("f") and not model.endswith("x3d"):
            notes.append("Pas de partie graphique intégrée : carte graphique obligatoire.")
        return self._component(Category.CPU, key, label, self.cpus[key], platform, notes)

    def find_motherboards(self, text: str) -> list[Component]:
        components: list[Component] = []
        for match in self.board_pattern.finditer(text):
            if _cited_only(text, match):
                continue
            chipset = match.group(1) + match.group(2)
            if chipset not in self.boards:
                chipset = match.group(1)
            if chipset not in self.boards or any(c.key.endswith(chipset) for c in components):
                continue
            price, platform, memory = self.boards[chipset]
            components.append(self._component(
                Category.MOTHERBOARD, chipset, f"Carte mère {chipset.upper()}", price, platform,
                [f"Plateforme {platform}, mémoire {memory}."],
            ))
        return components

    def find_ram(self, text: str, default_ddr: str | None = None) -> list[Component]:
        """Barrettes de RAM ; ``default_ddr`` sert quand le type est déduit d'un kit."""
        type_match = RAM_TYPE.search(text)
        if LAPTOP.search(text) or RAM_SERVER.search(text):
            return []
        if type_match:
            ddr = f"ddr{type_match.group(1)}"
        elif default_ddr and RAM_WORD.search(text):
            ddr = default_ddr
        else:
            return []
        cfg = self.data["ram"]
        text = GPU_MEMORY.sub(" ", STORAGE_SIZES.sub(" ", text))
        kits = [(int(n), int(s)) for n, s in RAM_KIT.findall(text) if int(n) > 1]
        sizes = [n * s for n, s in kits]
        if not sizes:
            sizes = [int(s) for s in RAM_SIZE.findall(text)]
            sticks = RAM_STICKS.search(text)
            if sticks and len(sizes) == 1 and sizes[0] <= 16 and not RAM_TOTAL.search(text):
                kits = [(int(sticks.group(1) or sticks.group(2)), sizes[0])]
                sizes = [kits[0][0] * sizes[0]]
        # 8 x 4 Go ou 4 x 4 Go : trop de petites barrettes pour une carte mère à 4 slots.
        if any(n > cfg["max_sticks"] or s < cfg["min_stick_gb"] for n, s in kits):
            return []
        sizes = [s for s in sizes if s in VALID_RAM_SIZES
                 and cfg["min_capacity_gb"] <= s <= cfg["max_capacity_gb"]]
        if not sizes:
            return []
        capacity = max(sizes)
        notes = []
        if not type_match:
            notes.append(f"Type de mémoire non précisé : {ddr.upper()} déduit de la plateforme.")
        price = cfg["price_per_gb"][ddr] * capacity
        key, label = f"{ddr}-{capacity}", f"{ddr.upper()} {capacity} Go"
        speed = _ram_speed(text, ddr)
        if speed:
            label += f" {speed} MHz"
            tiers = cfg["speed_tiers"][ddr]
            tier = "slow" if speed < tiers["slow"] else "fast" if speed >= tiers["fast"] else None
            if tier:
                # Historique de prix séparé : la DDR4 2666 ne vaut pas la DDR4 3600.
                key += f"-{tier}"
                price *= cfg["speed_multiplier"][tier]
                notes.append("Fréquence basse : moins recherchée par les joueurs, revente plus "
                             "difficile." if tier == "slow" else "Fréquence élevée : recherchée "
                             "pour le gaming.")
        brands = "|".join(map(re.escape, cfg["gaming_brands"]))
        if not re.search(rf"\b({brands})\b", text):
            price *= cfg["oem_multiplier"]
            notes.append("Barrettes OEM ou de marque peu connue : moins attractives à la revente.")
        return [self._component(Category.RAM, key, label, price, ddr.upper(), notes)]

    def find_ssds(self, text: str) -> list[Component]:
        if not SSD_WORD.search(text) or SSD_EXCLUDE.search(text):
            return []
        cfg = self.data["ssd"]
        sizes = [int(t) * 1000 for t in SIZE_TB.findall(text)]
        sizes += [int(g) for g in SIZE_GB.findall(text)]
        sizes = [s for s in sizes if cfg["min_capacity_gb"] <= s <= cfg["max_capacity_gb"]]
        if not sizes:
            return []
        capacity = max(sizes)
        # Type lu juste après la capacité retenue : « 500 GB M.2-SSD + 250 GB SATA-SSD » est un
        # NVMe de 500 Go (lu SATA le 13/11/2026 à cause du second disque).
        in_tb = capacity >= 1000 and capacity % 1000 == 0
        label_size = f"{capacity // 1000}" if in_tb else f"{capacity}"
        unit = r"(?:to|tb)" if in_tb else r"(?:go|gb)"
        local = re.search(rf"((?:\S+\s+){{0,3}})\b{label_size}\s*{unit}\b((?:\s+\S+){{0,4}})",
                          text)
        nearby = f"{local.group(1)} {local.group(2)}" if local else ""
        if SSD_SATA_HINT.search(nearby) or re.search(r"\bsata\b", nearby):
            kind = "sata"
        elif SSD_NVME.search(nearby):
            kind = "nvme"
        else:
            sata = "sata" in text.split() or re.search(r"\b(?:870|860) evo\b", text)
            kind = "nvme" if not sata and (SSD_NVME.search(text)
                                           or not SSD_SATA_HINT.search(text)) else "sata"
        size_label = (f"{capacity / 1000:g} To".replace(".", ",") if capacity >= 1000
                      else f"{capacity} Go")
        price = cfg["price_per_tb"][kind] * max(capacity, 500) / 1000
        key = f"{kind}-{capacity}"
        label = f"SSD {'NVMe' if kind == 'nvme' else 'SATA'} {size_label}"
        notes = []
        if kind == "nvme":
            generation = self.ssd_generation(text)
            if generation:
                # Un PCIe 3.0 (970 EVO) ne vaut pas un PCIe 4.0 (990 Pro) : historique séparé.
                key += f"-gen{generation}"
                label += f" (PCIe {generation}.0)"
                price *= cfg["generation_multiplier"][generation]
            else:
                notes.append("Génération PCIe non précisée : vérifier le modèle exact.")
        return [self._component(Category.SSD, key, label, price, notes=notes)]

    def ssd_generation(self, text: str) -> int | None:
        explicit = SSD_GENERATION.search(text)
        if explicit:
            return int(explicit.group(1))
        models = self.data["ssd"]["generation_models"]
        for generation in sorted(models, reverse=True):
            # str() : YAML lit « 980 » comme un nombre.
            names = (re.escape(str(model)) for model in models[generation])
            pattern = r"\b(" + "|".join(names) + r")\b"
            if re.search(pattern, text):
                return int(generation)
        return None

    def ssd_fake_risk(self, text: str, capacity_gb: int) -> str | None:
        """Raison de rejet si le SSD ressemble à un faux à capacité truquée."""
        cfg = self.data["ssd"]
        fake = re.search(r"\b(" + "|".join(map(re.escape, cfg["fake_models"])) + r")\b", text)
        if fake:
            return f"modèle « {fake.group(1)} » inexistant : probable faux SSD"
        brand = re.search(r"\b(" + "|".join(map(re.escape, cfg["brands"])) + r")\b", text)
        if not brand and capacity_gb >= cfg["fake_risk_min_gb"]:
            return "SSD grande capacité sans marque : risque de faux à capacité truquée"
        return None

    def find_psus(self, text: str) -> list[Component]:
        cfg = self.data["psu"]
        model_match = PSU_MODEL.search(text)
        # Une référence de modèle connue (RM850x, A650BN...) vaut une marque reconnue.
        brand = re.search(r"\b(" + "|".join(cfg["brands"]) + r")\b", text) or model_match
        watts_match = PSU_WATTS.search(text) or model_match
        if not watts_match or not (PSU_WORD.search(text) or brand):
            return []
        watts = int(next(g for g in watts_match.groups() if g))
        if not cfg["min_watts"] <= watts <= 2000:
            return []
        tiers = sorted(int(w) for w in cfg["gold_price_by_watts"])
        tier = max((t for t in tiers if t <= watts), default=tiers[0])
        cert_match = PSU_CERT.search(text)
        if cert_match:
            cert = "platinum" if cert_match.group(1) == "platine" else cert_match.group(1)
        else:
            cert = "white" if PSU_80PLUS.search(text) else "unknown"
        price = cfg["gold_price_by_watts"][tier] * cfg["certification_multiplier"][cert]
        notes = []
        if not brand:
            price *= cfg["unknown_brand_multiplier"]
            notes.append("Marque peu connue ou non précisée : revente difficile.")
        if cert == "unknown":
            notes.append("Certification 80+ non précisée.")
        labels = {"unknown": "", "white": " 80+"}
        cert_label = labels.get(cert, f" 80+ {cert.capitalize()}")
        key = f"{tier}-{cert}" + ("" if brand else "-generic")
        return [self._component(Category.PSU, key, f"Alimentation {watts} W{cert_label}", price,
                                notes=notes)]

    def find_coolers(self, text: str) -> list[Component]:
        """Watercooling tout-en-un : valeur selon la taille du radiateur, la marque et l'écran."""
        cfg = self.data["cooling"]
        model_size = next((size for model, size in cfg["models"].items()
                           if re.search(rf"\b{re.escape(model)}\b", text)), None)
        words = {m.group(1) for m in AIO_WORD.finditer(text)}
        if words == {"aio"} and model_size is None and not (
                AIO_SIZE.search(text) or AIO_COOLING_HINT.search(text)):
            words = set()
        if (not words and model_size is None) or COOLER_NOT.search(text):
            return self.find_air_coolers(text)
        # « Processeur i7-3820 + Watercooling Kraken » : le lot n'est pas un AIO seul.
        if not COOLER_FIRST.search(text) and not AIO_FIRST.search(text) \
                and COOLER_WITH_PARTS.search(_without_compatibility(text)):
            return []
        sizes = cfg["aio_price_by_size"]
        size_match = AIO_SIZE.search(text)
        size = int(size_match.group(1)) if size_match else model_size
        notes = []
        if size is None:
            size = min(sizes)
            notes.append("Taille du radiateur non précisée : estimée au plus petit modèle.")
        brand = any(re.search(rf"\b{re.escape(b)}\b", text) for b in cfg["brands"])
        lcd = bool(AIO_LCD.search(text))
        price = sizes[size] * (cfg["lcd_multiplier"] if lcd else 1)
        if not brand:
            price *= cfg["unknown_brand_multiplier"]
            notes.append("Marque peu connue ou non précisée : revente difficile.")
        key = f"aio-{size}" + ("-lcd" if lcd else "") + ("" if brand else "-generic")
        label = f"Watercooling AIO {size} mm" + (" avec écran" if lcd else "")
        return [self._component(Category.COOLING, key, label, price, notes=notes)]

    def find_air_coolers(self, text: str) -> list[Component]:
        """Ventirad : prix du modèle connu, sinon selon la marque (même catégorie que l'AIO)."""
        cfg = self.data["air_cooling"]
        # « NH-L9i », « AK400 » : suffixe accepté après un nom finissant par un chiffre.
        model = next((m for m in cfg["models"] if re.search(
            rf"\b{re.escape(m)}{'[a-z]{0,2}' if m[-1].isdigit() else ''}\b", text)), None)
        brand = next((b for b in cfg["brands"] if re.search(rf"\b{re.escape(b)}\b", text)),
                     None)
        # Nom de modèle qui est aussi un mot courant (« Mugen », « Fuma ») : il faut la marque
        # ou un mot de ventirad (« Jeu PC Engine Mugen Senshi » n'est pas un Scythe Mugen).
        if model and " " not in model and not any(ch.isdigit() for ch in model) \
                and not (brand or AIR_WORD.search(text)):
            model = None
        if model is None and (not AIR_WORD.search(text) or AIR_NOT.search(text)):
            return []
        if MOUNT_FIRST.search(text):
            return []
        # « Carte mère + processeur + ventirad » : c'est le reste du lot qui est vendu. Le prix
        # du lot ne doit pas entrer dans l'historique du ventirad.
        # « dissipateur pour processeur » : compatibilité, pas un processeur vendu avec.
        if not COOLER_FIRST.search(text) and COOLER_WITH_PARTS.search(
                _without_compatibility(text)):
            return []
        if model:
            return [self._component(Category.COOLING, f"air-{model.replace(' ', '-')}",
                                    f"Ventirad {(brand or '').title()} {model.upper()}".replace(
                                        "  ", " "), cfg["models"][model])]
        if brand:
            return [self._component(Category.COOLING, f"air-{brand.replace(' ', '-')}",
                                    f"Ventirad {brand.title()}", cfg["known_brand"],
                                    notes=["Modèle de ventirad non reconnu : valeur moyenne de "
                                           "la marque."])]
        return [self._component(Category.COOLING, "air-generic", "Ventirad sans marque",
                                cfg["generic"],
                                notes=["Ventirad sans marque : vérifie la compatibilité du "
                                       "socket (AM4, AM5, LGA1700...)."])]

    def find_cases(self, text: str) -> list[Component]:
        """Boîtier PC : prix du modèle connu, sinon selon la marque."""
        if CASE_NOT.search(text) or CASE_WITH_PARTS.search(text):
            return []
        cfg = self.data["case"]
        for alias, brand in cfg["aliases"].items():
            text = re.sub(rf"\b{re.escape(alias)}\b", brand, text)
        for brand, models in cfg["brands"].items():
            if not re.search(rf"\b{re.escape(brand)}\b", text):
                continue
            for model, price in (models or {}).items():
                if re.search(rf"\b{re.escape(str(model))}\b", text):
                    return [self._component(Category.CASE, f"{brand} {model}",
                                            f"Boîtier {brand.title()} {str(model).upper()}",
                                            price)]
            if CASE_WORD.search(text):
                return [self._component(Category.CASE, brand, f"Boîtier {brand.title()}",
                                        cfg["known_brand"],
                                        notes=["Modèle de boîtier non reconnu : valeur moyenne "
                                               "de la marque."])]
        if (not CASE_WORD.search(text) or CASE_OTHER.search(text)
                or not CASE_FIRST.search(text) or not CASE_PC_HINT.search(text)):
            return []
        budget = any(re.search(rf"\b{re.escape(b)}\b", text) for b in cfg["budget_brands"])
        return [self._component(Category.CASE, "budget" if budget else "generic",
                                "Boîtier entrée de gamme" if budget else "Boîtier sans marque",
                                cfg["generic"],
                                notes=["Boîtier d'entrée de gamme ou sans marque : se revend "
                                       "mal, surtout avec le port."])]

    # -- Classification -----------------------------------------------------------------

    @property
    def detectors(self) -> list[tuple[Category, Callable[[str], list[Component]]]]:
        return [
            (Category.GPU, self.find_gpus),
            (Category.CPU, self.find_cpus),
            (Category.MOTHERBOARD, self.find_motherboards),
            (Category.RAM, self.find_ram),
            (Category.SSD, self.find_ssds),
            (Category.PSU, self.find_psus),
            (Category.COOLING, self.find_coolers),
            (Category.CASE, self.find_cases),
        ]

    def classify(self, title: str, include_full_pcs: bool = False,
                 description: str = "") -> Classification:
        text = normalize(whole_capacities(title))
        if WANTED.search(text):
            return Classification(None, rejection="annonce de recherche, pas de vente")
        if EXCHANGE.search(text):
            return Classification(None, rejection="échange, pas de vente")
        sbc = self.classify_raspberry(text)
        if sbc is not None:
            return sbc
        if ACCESSORY.search(text):
            return Classification(None, rejection="accessoire ou emballage seul")
        if LAPTOP.search(text):
            return Classification(None, rejection="matériel pour PC portable")
        full_pc = FULL_PC.search(text) or (
            FULL_PC_WEAK.search(text) and not COMPONENT_FIRST.search(text)
        )
        # « Boîtier tour PC gamer ATX » : un boîtier vide, pas un PC complet.
        if full_pc and not CASE_FIRST.search(text):
            if not include_full_pcs:
                return Classification(None, rejection="PC complet")
            # La configuration est souvent détaillée dans la description plutôt que le titre.
            details = normalize(whole_capacities(description[:1500]))
            return self.classify_full_pc(f"{text} {details}")

        found = {category: detect(text) for category, detect in self.detectors}
        found = {category: comps for category, comps in found.items() if comps}
        if COOLER_FIRST.search(text) and not BUNDLE_JOINER.search(text):
            found.pop(Category.CPU, None)
            if not found:
                return Classification(None, rejection="ventirad d'origine ou sans valeur")
        platform_parts = found.get(Category.CPU, []) + found.get(Category.MOTHERBOARD, [])
        if Category.RAM not in found and platform_parts:
            # Kit sans "DDR4/DDR5" écrit : le type de RAM se déduit de la plateforme.
            ram = self.find_ram(text, _platform_ddr(platform_parts))
            if ram:
                found[Category.RAM] = ram
        if not found:
            return Classification(None, rejection="aucun composant reconnu")

        # Carte graphique + processeur dans le même titre (« RTX 5070 + Ryzen 7 7800X3D +
        # alimentation ») : un lot, pas une carte seule à ce prix.
        gpu_and_cpu = {Category.GPU, Category.CPU} <= found.keys()
        is_kit = gpu_and_cpu or len(KIT_CORE & found.keys()) >= 2 or (
            KIT_WORDS.search(text) is not None and len(found) >= 2
        )
        if is_kit:
            components = [c for category in CATEGORY_PRIORITY for c in found.get(category, [])]
            return Classification(Category.KIT, components)

        if Category.CASE in found and found.keys() <= CASE_BUNDLE:
            case = found[Category.CASE][0]
            if Category.SSD in found and case.key in ("case:generic", "case:budget"):
                return Classification(None, rejection="boîtier externe pour disque")
            found.pop(Category.SSD, None)
            # « Boîtier Corsair RM1000x » : « boîtier » décrit l'alimentation, pas un lot.
            if len(found) > 1 and not BUNDLE_JOINER.search(text):
                found.pop(Category.CASE)
                primary = next(category for category in CATEGORY_PRIORITY if category in found)
                return Classification(primary, found[primary])
            # « Boîtier + alimentation » : lot valorisé comme la somme des pièces.
            if len(found) > 1:
                components = [c for category in CATEGORY_PRIORITY
                              for c in found.get(category, [])]
                return Classification(Category.KIT, components)
            return Classification(Category.CASE, found[Category.CASE])
        if CASE.search(text) and found.keys() <= {Category.PSU, Category.SSD}:
            return Classification(None, rejection="boîtier (PC ou externe)")
        found.pop(Category.CASE, None)
        if not found:
            return Classification(None, rejection="boîtier vendu avec d'autres pièces")
        if MULTIPLE_UNITS.search(text) and Category.RAM not in found:
            return Classification(None, rejection="lot de plusieurs exemplaires")
        primary = next(category for category in CATEGORY_PRIORITY if category in found)
        if primary is Category.SSD:
            capacity = int(re.search(r"-(\d+)", found[primary][0].key).group(1))
            risk = self.ssd_fake_risk(text, capacity)
            if risk:
                return Classification(None, rejection=risk)
        if len(found[primary]) > 1:
            return Classification(None, rejection="plusieurs modèles cités dans le titre")
        return Classification(primary, found[primary])


    def classify_raspberry(self, text: str) -> Classification | None:
        """Raspberry Pi 4/5 et sa quantité de RAM ; None si aucun Raspberry Pi cité."""
        match = RASPBERRY.search(text)
        if match is None:
            return None
        if RASPBERRY_ACCESSORY.search(text[:match.start()]):
            return Classification(None, rejection="accessoire pour Raspberry Pi")
        model = f"raspberry pi {match.group(1)}"
        variants = {int(k): float(v) for k, v in self.data["raspberry_pi"][model].items()}
        ram = next((int(m.group(1)) for m in RASPBERRY_RAM.finditer(text, match.end())
                    if int(m.group(1)) in variants), None)
        label = f"Raspberry Pi {match.group(1)}"
        if ram is None:
            note = ("Quantité de RAM non précisée : valorisé comme la plus petite version "
                    f"({min(variants)} Go), demande au vendeur.")
            return Classification(Category.SBC, [self._component(
                Category.SBC, model, label, min(variants.values()), notes=[note])])
        return Classification(Category.SBC, [self._component(
            Category.SBC, f"{model} {ram}gb", f"{label} {ram} Go", variants[ram])])

    def classify_full_pc(self, text: str) -> Classification:
        """PC complet : composants reconnus + estimation des pièces non détaillées."""
        gpus, cpus = self.find_gpus(text), self.find_cpus(text)
        if gpus and not cpus:
            vague = self.vague_cpu(text)
            cpus = [vague] if vague else []
        if not gpus or not cpus:
            missing = "carte graphique" if not gpus else "processeur"
            return Classification(None, rejection=f"PC complet : {missing} non identifié(e)")
        gpu, cpu = gpus[0], cpus[0]
        cfg = self.data["full_pc"]
        ddr = _platform_ddr([cpu])
        components = [gpu, cpu]
        ram = self.find_ram(text, ddr)
        components.append(ram[0] if ram else self._estimated(
            Category.RAM, f"{ddr}-{cfg['default_ram_gb']}",
            f"RAM {ddr.upper()} {cfg['default_ram_gb']} Go",
            self.data["ram"]["price_per_gb"][ddr] * cfg["default_ram_gb"]))
        ssds = self.find_ssds(text)
        components.append(ssds[0] if ssds else self._estimated(
            Category.SSD, f"ssd-{cfg['default_ssd_gb']}", f"SSD {cfg['default_ssd_gb']} Go",
            self.data["ssd"]["price_per_tb"]["nvme"] * cfg["default_ssd_gb"] / 1000 * 0.75))
        boards = self.find_motherboards(text)
        board_price = cfg["motherboard_by_platform"].get(cpu.platform or "", 60)
        components.append(boards[0] if boards else self._estimated(
            Category.MOTHERBOARD, f"carte-mere-{(cpu.platform or 'x').lower()}",
            f"carte mère {cpu.platform or ''}".strip(), board_price))
        psus = self.find_psus(text)
        psu_price = cfg["psu_high_end"] if gpu.ref_price > 400 else cfg["psu"]
        components.append(psus[0] if psus else self._estimated(
            Category.PSU, "alimentation", "alimentation", psu_price))
        components.append(self._estimated(Category.PC, "boitier-ventirad", "boîtier et ventirad",
                                          cfg["case"] + cfg["cooler"]))
        return Classification(Category.PC, components)

    def vague_cpu(self, text: str) -> Component | None:
        """Processeur cité sans modèle (« Intel Core i5 », « Ryzen 5 », « AMD ») dans un PC.

        Valeur prudente : le modèle le moins cher de la gamme au catalogue (environ 225 PC
        gamer écartés faute de modèle précis entre le 31/10 et le 04/11/2026).
        """
        for pattern, prefix, label in VAGUE_CPUS:
            match = pattern.search(text)
            if match:
                family = prefix.format(*match.groups())
                prices = [price for key, price in self.cpus.items() if key.startswith(family)]
                if prices:
                    name = label.format(*match.groups())
                    return Component(
                        Category.CPU, f"estimation:cpu-{family.strip().replace(' ', '-')}",
                        f"{name} (modèle non précisé, estimé)", round(min(prices), 2),
                        notes=(f"Processeur « {name} » sans modèle exact : estimé au moins cher "
                               "de la gamme, demande le modèle au vendeur.",))
        return None

    def _estimated(self, category: Category, key: str, label: str, price: float) -> Component:
        """Pièce non détaillée dans l'annonce, estimée au prix d'entrée de gamme."""
        return Component(category, f"estimation:{key}", f"{label} (estimé)", round(price, 2))


# Processeurs cités sans modèle, du plus précis au plus vague : (motif, préfixe des clés du
# catalogue, libellé).
VAGUE_CPUS = (
    # Un numéro de modèle absent du catalogue (« i7 6700k », « Ryzen 5 1600x ») n'est pas un
    # processeur vague : l'estimer au prix de la gamme récente le surévaluerait.
    (re.compile(r"\bryzen ?([3579])\b(?! ?\d{3,4})"), "ryzen {}", "Ryzen {}"),
    (re.compile(r"\b(?:intel |core )*i([3579])\b(?! ?\d{3,5})"), "i{} ", "Intel Core i{}"),
    (re.compile(r"\bryzen\b(?! ?\d)|\bamd\b(?! ryzen ?\d)"), "ryzen", "AMD Ryzen"),
    (re.compile(r"\bintel\b(?! (?:core )?i?\d)"), "i", "Intel Core"),
)


# Mémoire vive de l'ordinateur (« 16 GB RAM », « 16 Go DDR4 ») : pas celle de la carte.
SYSTEM_RAM_AFTER = re.compile(r"\s*(?:de\s+)?(?:ram|ddr[345]|memoire|arbeitsspeicher|kingston"
                              r"|corsair|g skill|crucial)\b")
GPU_VRAM_WINDOW = 6


def _gpu_vram(text: str, match: re.Match[str]) -> set[int]:
    """Mémoire de la carte graphique : citée juste après le modèle, ou suivie de GDDR/VRAM ;
    sinon toute taille plausible qui n'est pas celle de la RAM du PC."""
    after = " ".join(text[match.end():].split()[:GPU_VRAM_WINDOW])
    near = {int(v) for v in GPU_VRAM.findall(after)}
    if near:
        return near
    tagged = {int(m.group(1)) for m in GPU_VRAM.finditer(text)
              if re.match(r"\s*(?:de\s+)?(?:gddr|vram)", text[m.end():])}
    if tagged:
        return tagged
    return {int(m.group(1)) for m in GPU_VRAM.finditer(text)
            if not SYSTEM_RAM_AFTER.match(text[m.end():])}


def _without_compatibility(text: str) -> str:
    """Retire « pour processeur » / « pour CPU » : une compatibilité, pas une pièce vendue."""
    return re.sub(r"\bpour (?:les? )?(?:processeurs?|cpu)\b", " ", text)


def _ram_speed(text: str, ddr: str) -> int | None:
    """Fréquence de la RAM : forme explicite d'abord, sinon un nombre seul plausible."""
    match = RAM_SPEED.search(text)
    if match:
        return int(next(g for g in match.groups() if g))
    for match in RAM_SPEED_BARE.finditer(text):
        speed = int(match.group(1))
        # "Ryzen 5 5600" n'est pas une fréquence de DDR5.
        if speed in RAM_VALID_SPEEDS[ddr] and not set(preceding_words(text, match.start(), 2)) \
                & CPU_CONTEXT:
            return speed
    return None


def _platform_ddr(components: list[Component]) -> str:
    platforms = {c.platform for c in components}
    return "ddr5" if platforms & {"AM5", "LGA1851"} else "ddr4"


def _gpu_label(key: str) -> str:
    words = {"rtx": "RTX", "rx": "RX", "arc": "Arc", "ti": "Ti", "super": "Super"}
    return " ".join(word[:-2] + " Go" if word.endswith("gb") and word[:-2].isdigit()
                    else words.get(word, word.upper()) for word in key.split())
