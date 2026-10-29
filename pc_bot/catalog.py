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
ACCESSORY = re.compile(
    r"\b(backplate|waterblock|water block|bracket|support gpu|support carte|riser"
    r"|rallonge|boite vide|boite seule|boite uniquement|juste la boite|carton vide|emballage"
    r"|pate thermique|thermal pad|sticker|coque|housse|dissipateur seul|ventilateur de rechange"
    r"|fan de rechange|adaptateur|boitier externe|dock)\b"
)
LAPTOP = re.compile(r"\b(laptop|pc portable|ordinateur portable|portable gamer|macbook|notebook"
                    r"|so ?dimm|sodimm)\b")
FULL_PC = re.compile(
    r"\b(pc gamer|pc gaming|pc complet|pc fixe|unite centrale|tour gamer|tour gaming|tour pc"
    r"|config complete|configuration complete|ordinateur (?:gamer|gaming|fixe|complet))\b"
)
KIT_WORDS = re.compile(r"\b(kit|pack|lot|bundle|combo|ensemble)\b")
MULTIPLE_UNITS = re.compile(r"\blot de ([2-9])\b|\b([2-9])\s*x\s*(?:rtx|rx|gtx)\b")

GPU_NVIDIA = re.compile(r"\brtx\s*(\d{4})\s*(ti\s*super|ti|super)?\b")
GPU_NVIDIA_BARE = re.compile(r"\b(\d{4})\s*(ti\s*super|ti|super)?\b")
GPU_NVIDIA_HINT = re.compile(r"\b(geforce|nvidia|founders|carte graphique|gpu)\b")
GPU_AMD = re.compile(r"\brx\s*(\d{4})\s*(xtx|xt|gre)?\b")
GPU_INTEL = re.compile(r"\barc\s*([ab]\d{3})\b")

CPU_RYZEN = re.compile(r"\b(?:ryzen|r[3579]|amd)\s*(?:[3579]\s+)?(\d{4})\s*(x3d|x|g|f)?\b")
CPU_X3D = re.compile(r"\b(\d{4})\s*(x3d)\b")
CPU_INTEL = re.compile(r"\b(?:core\s*)?(i[3579])\s*(\d{4,5})\s*(kf|k|f)?\b")
CPU_INTEL_BARE = re.compile(r"\bintel\s*(?:core\s*)?(\d{5})\s*(kf|k|f)?\b")
CPU_ULTRA = re.compile(r"\bultra\s*([579])\s*(2\d{2})\s*(kf|k|f)?\b")

RAM_TYPE = re.compile(r"\bddr\s*([45])\b")
RAM_KIT = re.compile(r"\b(\d)\s*x\s*(\d{1,2})\s*(?:go|gb|g)\b")
RAM_STICKS = re.compile(r"\b([2-8])\s*barrettes?\b|\blot de ([2-8])\b")
RAM_SIZE = re.compile(r"\b(\d{1,3})\s*(?:go|gb)\b")
RAM_SPEED = re.compile(r"\b(\d{4})\s*mhz\b|\bddr[45]\s*(\d{4})\b")
VALID_RAM_SIZES = {16, 24, 32, 48, 64, 96, 128}

SSD_WORD = re.compile(r"\b(ssd|nvme)\b")
SSD_NVME = re.compile(r"\b(nvme|m 2|pcie|gen\s*[345])\b")
SSD_EXCLUDE = re.compile(r"\b(externe|usb|portable)\b")
SIZE_TB = re.compile(r"\b(\d{1,2})\s*(?:to|tb)\b")
SIZE_GB = re.compile(r"\b(\d{3,4})\s*(?:go|gb)\b")

PSU_WORD = re.compile(r"\b(alimentation|alim|psu)\b")
PSU_WATTS = re.compile(r"\b(\d{3,4})\s*(?:w|watts?)\b")
PSU_MODEL = re.compile(r"\b(?:rm|rmx|rme|rmi|hx|hxi|cx|cxm|tx|sf|gx|px|mwe)\s*(\d{3,4})[a-z]?\b")
PSU_CERT = re.compile(r"\b(titanium|platinum|platine|gold|silver|bronze)\b")

CATEGORY_PRIORITY = [
    Category.GPU,
    Category.CPU,
    Category.MOTHERBOARD,
    Category.PSU,
    Category.SSD,
    Category.RAM,
]
KIT_CORE = {Category.CPU, Category.MOTHERBOARD, Category.RAM}


def _suffix(raw: str | None) -> str:
    return " " + re.sub(r"\s+", " ", raw) if raw else ""


def _cited_only(text: str, match: re.Match[str]) -> bool:
    return any(word in CONTEXT_WORDS for word in preceding_words(text, match.start(), 3))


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
        matches = [(m, "rtx") for m in GPU_NVIDIA.finditer(text)]
        if not matches and GPU_NVIDIA_HINT.search(text):
            matches = [(m, "rtx") for m in GPU_NVIDIA_BARE.finditer(text)]
        matches += [(m, "rx") for m in GPU_AMD.finditer(text)]
        matches += [(m, "arc") for m in GPU_INTEL.finditer(text)]
        for match, prefix in matches:
            if _cited_only(text, match):
                continue
            key = f"{prefix} {match.group(1)}"
            if prefix != "arc":
                key += _suffix(match.group(2))
            if key in self.gpus and key not in keys:
                keys.append(key)
        components = []
        for key in keys:
            notes = []
            if key.startswith(("rtx 2", "rx 5")):
                notes.append("Génération ancienne : revente plus lente, viser un prix bas.")
            components.append(
                self._component(Category.GPU, key, _gpu_label(key), self.gpus[key], notes=notes)
            )
        return components

    def find_cpus(self, text: str) -> list[Component]:
        keys: list[str] = []

        def add(key: str | None) -> None:
            if key and key in self.cpus and key not in keys:
                keys.append(key)

        for match in (*CPU_RYZEN.finditer(text), *CPU_X3D.finditer(text)):
            if not _cited_only(text, match):
                add(self.cpu_by_model.get(match.group(1) + (match.group(2) or "")))
        for match in CPU_INTEL.finditer(text):
            if not _cited_only(text, match):
                add(f"{match.group(1)} {match.group(2)}{match.group(3) or ''}")
        for match in CPU_INTEL_BARE.finditer(text):
            if not _cited_only(text, match):
                add(self.cpu_by_model.get(match.group(1) + (match.group(2) or "")))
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

    def find_ram(self, text: str) -> list[Component]:
        type_match = RAM_TYPE.search(text)
        if not type_match or LAPTOP.search(text):
            return []
        cfg = self.data["ram"]
        sizes = [int(n) * int(s) for n, s in RAM_KIT.findall(text)]
        if not sizes:
            sizes = [int(s) for s in RAM_SIZE.findall(text)]
            sticks = RAM_STICKS.search(text)
            if sticks and len(sizes) == 1:
                sizes = [sizes[0] * int(sticks.group(1) or sticks.group(2))]
        sizes = [s for s in sizes if s in VALID_RAM_SIZES
                 and cfg["min_capacity_gb"] <= s <= cfg["max_capacity_gb"]]
        if not sizes:
            return []
        ddr = f"ddr{type_match.group(1)}"
        capacity = max(sizes)
        notes = []
        speed = RAM_SPEED.search(text)
        if speed:
            notes.append(f"Fréquence annoncée : {speed.group(1) or speed.group(2)} MHz.")
        return [self._component(Category.RAM, f"{ddr}-{capacity}",
                                f"{ddr.upper()} {capacity} Go",
                                cfg["price_per_gb"][ddr] * capacity, ddr.upper(), notes)]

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
        kind = "nvme" if SSD_NVME.search(text) and "sata" not in text.split() else "sata"
        size_label = f"{capacity // 1000} To" if capacity >= 1000 else f"{capacity} Go"
        price = cfg["price_per_tb"][kind] * max(capacity, 500) / 1000
        return [self._component(Category.SSD, f"{kind}-{capacity}",
                                f"SSD {'NVMe' if kind == 'nvme' else 'SATA'} {size_label}", price)]

    def find_psus(self, text: str) -> list[Component]:
        if not PSU_WORD.search(text):
            return []
        watts_match = PSU_WATTS.search(text) or PSU_MODEL.search(text)
        if not watts_match:
            return []
        cfg = self.data["psu"]
        watts = int(watts_match.group(1))
        if not cfg["min_watts"] <= watts <= 2000:
            return []
        tiers = sorted(int(w) for w in cfg["gold_price_by_watts"])
        tier = max((t for t in tiers if t <= watts), default=tiers[0])
        cert_match = PSU_CERT.search(text)
        cert = cert_match.group(1) if cert_match else "unknown"
        cert = "platinum" if cert == "platine" else cert
        price = cfg["gold_price_by_watts"][tier] * cfg["certification_multiplier"][cert]
        cert_label = f" 80+ {cert.capitalize()}" if cert != "unknown" else ""
        notes = [] if cert != "unknown" else ["Certification 80+ non précisée."]
        return [self._component(Category.PSU, f"{tier}-{cert}",
                                f"Alimentation {watts} W{cert_label}", price, notes=notes)]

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
        ]

    def classify(self, title: str, include_full_pcs: bool = False) -> Classification:
        text = normalize(title)
        if WANTED.search(text):
            return Classification(None, rejection="annonce de recherche, pas de vente")
        if EXCHANGE.search(text):
            return Classification(None, rejection="échange, pas de vente")
        if ACCESSORY.search(text):
            return Classification(None, rejection="accessoire ou emballage seul")
        if LAPTOP.search(text):
            return Classification(None, rejection="matériel pour PC portable")
        if FULL_PC.search(text) and not include_full_pcs:
            return Classification(None, rejection="PC complet")

        found = {category: detect(text) for category, detect in self.detectors}
        found = {category: comps for category, comps in found.items() if comps}
        if not found:
            return Classification(None, rejection="aucun composant reconnu")

        is_kit = len(KIT_CORE & found.keys()) >= 2 or (
            KIT_WORDS.search(text) is not None and len(found) >= 2
        )
        if is_kit:
            components = [c for category in CATEGORY_PRIORITY for c in found.get(category, [])]
            return Classification(Category.KIT, components)

        if MULTIPLE_UNITS.search(text) and Category.RAM not in found:
            return Classification(None, rejection="lot de plusieurs exemplaires")
        primary = next(category for category in CATEGORY_PRIORITY if category in found)
        if len(found[primary]) > 1:
            return Classification(None, rejection="plusieurs modèles cités dans le titre")
        return Classification(primary, found[primary])


def _gpu_label(key: str) -> str:
    words = {"rtx": "RTX", "rx": "RX", "arc": "Arc", "ti": "Ti", "super": "Super"}
    return " ".join(words.get(word, word.upper()) for word in key.split())
