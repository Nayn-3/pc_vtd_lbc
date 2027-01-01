import pytest

from pc_bot.catalog import ComponentCatalog
from pc_bot.models import Category
from pc_bot.text import find_affirmed, normalize, normalize_sentences


@pytest.fixture(scope="module")
def catalog():
    return ComponentCatalog.load()


def keys(classification):
    return [c.key for c in classification.components]


def test_normalize_removes_accents_and_punctuation():
    assert normalize("Carte Mère B550-M (Très bon état) !") == "carte mere b550 m tres bon etat"


def test_find_affirmed_ignores_negations():
    import re

    pattern = re.compile(r"\bartefacts?\b")
    assert find_affirmed(pattern, "aucun artefact en jeu") is None
    assert find_affirmed(pattern, "quelques artefacts en jeu") is not None


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("MSI GeForce RTX 3070 Ti Gaming X Trio 8Go", "gpu:rtx 3070 ti"),
        ("RTX3060 12go", "gpu:rtx 3060"),
        ("Asus Dual RTX 4070 Ti Super OC", "gpu:rtx 4070 ti super"),
        ("Sapphire Pulse RX 6700XT 12go", "gpu:rx 6700 xt"),
        ("Radeon RX 7900 XTX Nitro+", "gpu:rx 7900 xtx"),
        ("Gigabyte carte graphique 4070 super", "gpu:rtx 4070 super"),
        ("Intel Arc B580 Limited Edition", "gpu:arc b580"),
    ],
)
def test_gpu_detection(catalog, title, expected):
    result = catalog.classify(title)
    assert result.category is Category.GPU
    assert keys(result) == [expected]


@pytest.mark.parametrize(
    ("title", "expected", "platform"),
    [
        ("AMD Ryzen 7 5800X3D", "cpu:ryzen 7 5800x3d", "AM4"),
        ("Ryzen 5600x", "cpu:ryzen 5 5600x", "AM4"),
        ("r5 7500f tray", "cpu:ryzen 5 7500f", "AM5"),
        ("9800X3D neuf", "cpu:ryzen 7 9800x3d", "AM5"),
        ("Processeur Intel Core i5-12400F", "cpu:i5 12400f", "LGA1700"),
        ("Intel 13600K", "cpu:i5 13600k", "LGA1700"),
        ("Intel Core Ultra 7 265K", "cpu:ultra 7 265k", "LGA1851"),
    ],
)
def test_cpu_detection(catalog, title, expected, platform):
    result = catalog.classify(title)
    assert keys(result) == [expected]
    assert result.components[0].platform == platform


def test_old_or_laptop_cpus_are_ignored(catalog):
    assert catalog.classify("Intel Core i7 4790K").category is None
    assert catalog.classify("Ryzen 7 7735HS").category is None


def test_intel_raptor_lake_warning(catalog):
    notes = catalog.classify("Intel i9 14900K").components[0].notes
    assert any("microcode" in note for note in notes)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Carte mère MSI MAG B550M Mortar", "motherboard:b550"),
        ("ASUS ROG Strix X670E-E Gaming", "motherboard:x670e"),
        ("Gigabyte B650 Aorus Elite AX", "motherboard:b650"),
        ("MSI PRO Z790-P DDR5", "motherboard:z790"),
    ],
)
def test_motherboard_detection(catalog, title, expected):
    assert keys(catalog.classify(title)) == [expected]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Corsair Vengeance DDR5 32Go (2x16go) 6000MHz", "ram:ddr5-32-fast"),
        ("G.Skill Ripjaws DDR4 16 Go 3200", "ram:ddr4-16"),
        ("Lot de 2 barrettes 8Go DDR4", "ram:ddr4-16"),
    ],
)
def test_ram_detection(catalog, title, expected):
    assert keys(catalog.classify(title)) == [expected]


def test_small_or_laptop_ram_is_ignored(catalog):
    assert catalog.classify("Barrette DDR4 8Go").category is None
    assert catalog.classify("Crucial 16go DDR4 SO-DIMM").category is None


def test_ssd_and_psu_detection(catalog):
    assert keys(catalog.classify("Samsung 980 Pro SSD NVMe 1To")) == ["ssd:nvme-1000-gen4"]
    assert keys(catalog.classify("SSD Crucial MX500 SATA 1to")) == ["ssd:sata-1000"]
    assert keys(catalog.classify("Alimentation Corsair RM850x 80+ Gold")) == ["psu:850-gold"]
    assert keys(catalog.classify("Alim be quiet 650W bronze")) == ["psu:650-bronze"]
    assert catalog.classify("Alimentation 450W").category is None


def test_kit_detection(catalog):
    result = catalog.classify("Kit Ryzen 5 5600 + B550 + 16Go DDR4 3200")
    assert result.category is Category.KIT
    assert keys(result) == ["cpu:ryzen 5 5600", "motherboard:b550", "ram:ddr4-16"]
    combo = catalog.classify("Bundle i5 12600K et Z690")
    assert combo.category is Category.KIT



def test_gpu_with_cpu_is_a_lot(catalog):
    """Vu sur Vinted : compté à tort comme une RTX 5070 seule à 800 €."""
    result = catalog.classify("RTX 5070 + Ryzen 7 7800X3D + alimentatore")
    assert result.category is Category.KIT
    assert keys(result) == ["gpu:rtx 5070", "cpu:ryzen 7 7800x3d"]

def test_cited_compatibility_is_not_a_kit(catalog):
    result = catalog.classify("Ryzen 5 5600X compatible B450 B550")
    assert result.category is Category.CPU


def test_secondary_component_mention_keeps_primary(catalog):
    result = catalog.classify("RTX 3080 FE + alimentation 750w")
    assert result.category is Category.GPU
    assert keys(result) == ["gpu:rtx 3080"]


@pytest.mark.parametrize(
    ("title", "reason"),
    [
        ("Recherche RTX 3080", "recherche"),
        ("Échange RTX 3080 Ti Aorus Master 12GB", "échange"),
        ("RTX 3070 à échanger", "échange"),
        ("Backplate RTX 3080", "accessoire"),
        ("Boîte vide RTX 4090", "accessoire"),
        ("PC gamer Ryzen 5 RTX 3060", "PC complet"),
        ("PC portable RTX 4060", "portable"),
        ("RTX 3060 ou RTX 3070", "plusieurs"),
        ("Lot de 2 RTX 3060", "lot"),
        ("Clavier mécanique", "aucun"),
    ],
)
def test_rejections(catalog, title, reason):
    result = catalog.classify(title)
    assert result.category is None
    assert reason in result.rejection


def test_full_pc_is_valued_as_parts(catalog):
    result = catalog.classify("PC Gamer Ryzen 5 5600 RTX 3060 16Go DDR4 SSD 1To",
                              include_full_pcs=True)
    assert result.category is Category.PC
    found = keys(result)
    assert found[:4] == ["gpu:rtx 3060", "cpu:ryzen 5 5600", "ram:ddr4-16",
                         "ssd:nvme-1000"]
    assert "estimation:carte-mere-am4" in found and "estimation:alimentation" in found


def test_full_pc_specs_can_come_from_the_description(catalog):
    result = catalog.classify("PC Gamer très bon état", include_full_pcs=True,
                              description="Config : i5-12400F, RTX 4060, 32 Go DDR4, 1 To NVMe")
    assert result.category is Category.PC
    assert {"gpu:rtx 4060", "cpu:i5 12400f", "ram:ddr4-32"} <= set(keys(result))
    assert "estimation:carte-mere-lga1700" in keys(result)


def test_full_pc_without_gpu_or_cpu_is_rejected(catalog):
    office = catalog.classify("PC de bureau Intel Core i5 8 Go Windows 11", include_full_pcs=True)
    assert office.category is None and "carte graphique" in office.rejection
    assert catalog.classify("PC Gamer RTX 3060", include_full_pcs=True).category is None
    assert catalog.classify("PC Gamer RTX 3060 Ryzen 5 5600").rejection == "PC complet"


@pytest.mark.parametrize("title, cpu_key", [
    # Annonces réelles du 02-04/11/2026, écartées jusque-là faute de modèle exact.
    ("PC GAMER – Intel Core i5 / GTX 1660 6 Go / 12 Go RAM / 512 Go SSD", "estimation:cpu-i5"),
    ("PC Gamer - Ryzen 5 - RTX 3070Ti - 32Go RAM", "estimation:cpu-ryzen-5"),
    ("PC Gamer AMD + Radeon RX 5700 Excellent état", "estimation:cpu-ryzen"),
])
def test_full_pc_with_vague_cpu_is_valued_conservatively(catalog, title, cpu_key):
    result = catalog.classify(title, include_full_pcs=True)
    assert result.category is Category.PC
    cpu = next(c for c in result.components if c.category is Category.CPU)
    assert cpu.key == cpu_key and "modèle non précisé" in cpu.label
    family = cpu_key.removeprefix("estimation:cpu-").replace("-", " ")
    assert cpu.ref_price == min(p for k, p in catalog.cpus.items() if k.startswith(family))
    assert "demande le modèle" in cpu.notes[0]


@pytest.mark.parametrize("title", [
    "PC Gaming i7-6700K | GTX 1080 Ti | 16GB RAM",  # modèle cité mais absent du catalogue
    "Gaming-PC mit RTX 2060 Super | Ryzen 5 1600X | 16 GB RAM",
    "PC Gamer RTX 3060",  # aucun processeur cité
])
def test_full_pc_with_unknown_cpu_model_stays_rejected(catalog, title):
    result = catalog.classify(title, include_full_pcs=True)
    assert result.category is None and "processeur" in result.rejection


@pytest.mark.parametrize("title", [
    "HP Omen 16 RTX 3070", "Asus tuf gaming a15 - rtx 4060", "Lenovo LOQ RTX 4060 Ryzen 7",
    "Acer Nitro 5 RTX 3060 - i5-11400H - 16 Go RAM", "Asus ROG Zephyrus G14 - Ryzen 9 / RTX 2060",
    "PC Gamer MSI RTX 4060 – Ryzen 5 7535H– 16 Go RAM – SSD 2To – 144Hz",
])
def test_gaming_laptops_are_not_parts_or_desktops(catalog, title):
    result = catalog.classify(title, include_full_pcs=True)
    assert result.category is None and "portable" in result.rejection


@pytest.mark.parametrize("title, category", [
    ("pc de jeu hp victus 15L- i7-12700/RX 6600XT/16GO DDR4/SSD 1 to", Category.PC),
    ("Lenovo Legion T5 RTX 3070 Ryzen 7 5800X", Category.PC),
    ("AMD Ryzen 5 5600 Sockel AM4 inkl. Wraith Stealth Kühler", Category.CPU),
    ("Kit ram DDR5 32 GB (2x16 GB) 6400 MHz CL32 Stealth Matte Black", Category.RAM),
])
def test_desktop_towers_and_parts_are_not_laptops(catalog, title, category):
    assert catalog.classify(title, include_full_pcs=True).category is category


@pytest.mark.parametrize("title, key, price", [
    ("Boîtier PC Lian-Li O11 Dynamic EVO", "case:lian li o11 dynamic evo", 100),
    ("be quiet! Pure Base 500DX", "case:be quiet pure base 500dx", 55),
    ("Gehäuse Fractal Design North", "case:fractal north", 80),
    ("Corsair 4000D Airflow", "case:corsair 4000d", 50),
    ("Boîtier PC Thermaltake ATX noir", "case:thermaltake", 35),
    ("Boitier PC gamer tour ATX RGB", "case:generic", 20),
    ("Boîtier Aerocool Cylon mini tower", "case:budget", 20),
])
def test_cases_are_recognized(catalog, title, key, price):
    result = catalog.classify(title, include_full_pcs=True)
    assert result.category is Category.CASE
    assert keys(result) == [key] and result.components[0].ref_price == price


@pytest.mark.parametrize("title, key", [
    ("Watercooling Arctic Liquid Freezer III 360 A-RGB", "cooling:aio-360"),
    ("NZXT Kraken Elite 360 LCD", "cooling:aio-360-lcd"),
    ("Corsair H150i Elite", "cooling:aio-360"),
    ("Watercooling 240mm RGB", "cooling:aio-240-generic"),
    ("Refroidissement liquide Deepcool LS720", "cooling:aio-360"),
    ("Watercooling AIO Thermaltake - TH420 V2 argb", "cooling:aio-420"),
])
def test_aio_coolers_are_recognized(catalog, title, key):
    result = catalog.classify(title, include_full_pcs=True)
    assert result.category is Category.COOLING and keys(result) == [key]


def test_case_bundles_and_non_cases(catalog):
    bundle = catalog.classify("Boîtier PC MS-Tech CA-0130 + Alimentation Advance 650W")
    assert bundle.category is Category.KIT
    assert {c.category for c in bundle.components} == {Category.CASE, Category.PSU}
    # « boîtier d'origine » = la boîte du produit ; waterblock = pièce de custom loop.
    assert catalog.classify("Ryzen 7 5800X avec boitier d'origine").category is Category.CPU
    assert catalog.classify("Waterblock EK RTX 3080").category is None
    assert catalog.classify("Corsair RM850x 850W gold").category is Category.PSU
    # Annonces réelles mal reconnues au premier essai (04/11/2026).
    psu = catalog.classify("Boitier Corsair RM1000x 80 PLUS Gold 1000 Watts Bloc d'alimentation")
    assert psu.category is Category.PSU
    assert catalog.classify("Boîtier Cenmate USB-C – 1 baie HDD/SSD SATA").category is None
    assert catalog.classify("Thermaltake Pacific Gaming R240 D5 – Kit Watercooling").category \
        is None
    assert catalog.classify("Kit de support de montage watercooling 240 AM4").category is None
    assert catalog.classify("Casque Gamer Razer Kraken X Console").category is None
    assert catalog.classify("ASUS (modèle Vivo AiO V221IC)").category is None
    assert catalog.classify("Sonde capteur DS18B20 boitier TO-92").category is None
    assert catalog.classify("EKWB kit complet de watercooling pour AM5 et RTX4080").category \
        is None
    # Boîtier vendu avec une carte graphique : seule la carte est valorisée (prudent).
    assert catalog.classify("RTX 3070 + boitier").category is Category.GPU


@pytest.mark.parametrize("title, description, ram", [
    # PC réel du 13/11/2026 : « Ventus 2X — 12 Go GDDR6X » était lu comme 2 × 12 Go de RAM.
    ("PC gaming complet", "Intel Core i5-13600KF, MSI GeForce RTX 4070 Ventus 2X — 12 Go "
     "GDDR6X, 32 Go DDR5 G.Skill 6000 MT/s, SSD NVMe 2 To", "ram:ddr5-32-fast"),
    ("PC gamer RTX 4070 Ventus 2X 12G i5 13600kf DDR5 32 Go", "", "ram:ddr5-32"),
    ("PC gamer Ryzen 5 5600 RTX 3070 Gaming 2X 8 Go 2x8 Go DDR4", "", "ram:ddr4-16"),
])
def test_gpu_memory_is_not_read_as_ram(catalog, title, description, ram):
    result = catalog.classify(title, include_full_pcs=True, description=description)
    assert ram in keys(result)


@pytest.mark.parametrize("title, description, gpu", [
    # PC réel du 13/11/2026 : RTX 5060 8 Go lue « RTX 5060 Ti 16 Go » (le 16 Go de la RAM).
    ("Gaming-PC – Ryzen 5 5600X | RTX 5060 | 16 GB RAM | Windows 11",
     "Grafikkarte: MSI GeForce RTX 5060 8 GB GDDR7 Arbeitsspeicher: 16 GB Kingston Fury DDR4",
     "gpu:rtx 5060"),
    ("Pc Gaming RTX 4060 | Ryzen 5 | 16GB Ram | 1TB", "", "gpu:rtx 4060"),
    ("PC GAMER RTX 5060 Ti 8 Go – Ryzen 5 5500 – 16 Go RAM", "", "gpu:rtx 5060 ti"),
    ("PC gamer RTX 4060 Ti 16 Go Ryzen 5 5600 16 Go DDR4", "", "gpu:rtx 4060 ti 16gb"),
    ("MSI RTX 4060 Ti 16GB Ventus", "", "gpu:rtx 4060 ti 16gb"),
])
def test_gpu_variant_comes_from_the_card_not_the_ram(catalog, title, description, gpu):
    result = catalog.classify(title, include_full_pcs=True, description=description)
    assert keys(result)[0] == gpu


@pytest.mark.parametrize("title, description, ssd", [
    ("Gaming-PC Ryzen 5 5600X RTX 5060", "Speicher: 500 GB M.2-SSD + 250 GB SATA-SSD",
     "ssd:nvme-500"),
    ("SSD M.2 SATA 480 Go - WD Green (M.2 2280)", "", "ssd:sata-480"),
    ("SSD Samsung 870 EVO 1 To", "", "ssd:sata-1000"),
])
def test_ssd_type_is_read_next_to_its_capacity(catalog, title, description, ssd):
    result = catalog.classify(title, include_full_pcs=True, description=description)
    assert ssd in keys(result)


@pytest.mark.parametrize("title, key", [
    ("Noctua NH-U12s SE AM4 + kit Chromax", "cooling:air-nh-u12s"),
    ("Noctua Nh-l9i + kit NM-AM4-L9aL9i dissipateur thermique pour processeur",
     "cooling:air-nh-l9"),
    ("Thermalright Peerless Assassin 120 SE", "cooling:air-peerless-assassin"),
    ("Ventirad CPU Arctic Freezer 36 sans pâte thermique", "cooling:air-freezer-36"),
    ("Scythe Mugen 5 Black Edition Rev. C - Dissipatore CPU", "cooling:air-mugen"),
    ("Deepcool AK400 Digital", "cooling:air-ak400"),
    ("Ventirad RGB 4 caloducs", "cooling:air-generic"),
])
def test_air_coolers_are_recognized(catalog, title, key):
    result = catalog.classify(title, include_full_pcs=True)
    assert result.category is Category.COOLING and keys(result) == [key]


@pytest.mark.parametrize("title, category", [
    # Ventirad d'origine : le processeur n'est cité que pour la compatibilité.
    ("Ventirad d'origine AMD Ryzen 5 5600X", None),
    ("Jeu Nec pc engine Mugen senshi valis Jap", None),
    ("kit de fixation(amd /intel )  ventirad pure rock amd", None),
    ("Kit Upgrade PC – Intel Core i7-7700K + Asus B150 Pro Gaming + Be Quiet! Pure Rock 2", None),
    ("Processeur Intel i7-3820 + Watercooling NZXT Kraken 120", None),
    ("Case PC Mid-Tower Cooler Master Elite 334 Nero ATX", Category.CASE),
    ("ASUS Prime LC 240 ARGB – Watercooling AIO 240 mm pour processeur Intel & AMD",
     Category.COOLING),
    ("Boîtier be quiet Pure Base 600 Panneau latéral en verre trempé", Category.CASE),
    ("Panneau latéral en verre trempé Corsair 4000D", None),
    ("Corsair 275R Airflow I/O Panel, Black", None),
    ("Ventilateur de boîtier PC Antec", None),
    ("Boitier vide jeu PC lego creator", None),
    # « + pâte thermique » ne fait pas d'un processeur ou d'une carte un accessoire.
    ("Processeur AMD Ryzen 5 8400F + pâte thermique Arctic MX-2", Category.CPU),
    ("Sapphire Pulse Radeon RX 6600 8 Go GDDR6 – entretenue, pâte thermique neuve",
     Category.GPU),
    ("Pâte thermique Artic MX-7", None),
])
def test_cooler_and_case_false_positives(catalog, title, category):
    assert catalog.classify(title, include_full_pcs=True).category is category


def test_overrides_replace_reference_price():
    catalog = ComponentCatalog.load({"gpu:rtx 3070": 199})
    assert catalog.classify("RTX 3070").components[0].ref_price == 199


# Cas réels relevés dans les logs du 29/10/2026.
@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Gtx 1660 super Asus 6GB", ["gpu:gtx 1660 super"]),
        ("MSI Radeon RX 6800 gaming x Trio 16GB (Caja Original)", ["gpu:rx 6800"]),
        ("AMD Ryzen 7 5800XT", ["cpu:ryzen 7 5800xt"]),
        ("Cpu ryzen 5 8400F am5", ["cpu:ryzen 5 8400f"]),
        ("Intel core i7 265k", ["cpu:ultra 7 265k"]),
        ("Intel Core i7 Processore per sistemi desktop 14700KF 20 core", ["cpu:i7 14700kf"]),
        ("Lot de 4 barrettes mémoires DDR4 3000Mhz soit 32 Go", ["ram:ddr4-32"]),
        ("Ram Lexar 2×16G cl30 ddr5 rgb", ["ram:ddr5-32"]),
        ("Kit RAM HyperX Fury 2x8 3733 MHz DDR4", ["ram:ddr4-16-fast"]),
        ("Corsair RM 850w", ["psu:850-unknown"]),
        ("Alimentation PC: A650BN Neuve", ["psu:650-unknown"]),
        ("MSI MPG A1000GS PCIE5.1 ATX 3.1 80 Plus Gold Alimentation PC NEUF", ["psu:1000-gold"]),
        ("Alimentation pc 600w", ["psu:550-unknown-generic"]),
    ],
)
def test_real_titles_are_recognised(catalog, title, expected):
    assert keys(catalog.classify(title)) == expected


@pytest.mark.parametrize(
    "title",
    [
        "Processeur Intel Core i9-7900X",
        "Hp amd silver windows 11 ecran 15 pouces ssd de 128 go et 8 go ddr4 tien bien la charge",
        "Lenovo ThinkPad L14 Gen 6 – (NEUF) – Ryzen 5 PRO – 16 Go DDR5",
        "Dell Precision 3660 | i7-12700 | 16 Go DDR5 | SSD 512 Go | Windows 11 Pro",
        "barrette ram serveur 16 go ddr4 pc4-2400t 2400mhz ecc samsung rdimm",
        "Kit RAM Server 16GB 4x4GB DDR4 2133MHz ECC Registered RDIMM",
        "SATECHI Boîtier SSD NVMe USB4 pour Mac Mini M4, Jusqu'à 8 To",
        "RTX 2060 12gb caja vacía",
        "Pc fisso i5-10400 16gb ram",
        "Snelle Gaming PC - Ryzen 5 3600 & RTX 2060",
    ],
)
def test_real_false_positives_are_rejected(catalog, title):
    assert catalog.classify(title).category is None


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Memoria Ram RGB white 16 GB DDR4 3600 MHz pc sobremesa", "ram:ddr4-16-fast"),
        ("RAM DDR4 64Go (4x16Go) 2400 MHz PC de bureau UDIMM", "ram:ddr4-64-slow"),
        ("SSD / 1 To / NVME / Windows 11 pro / Excellent état", "ssd:nvme-1000"),
    ],
)
def test_desktop_usage_words_do_not_mean_full_pc(catalog, title, expected):
    assert keys(catalog.classify(title)) == [expected]


def test_desktop_pc_is_a_full_pc(catalog):
    assert catalog.classify("Desktop PC - Intel i7, 64gb DDR4 RAM, Gtx 1080").category is None
    assert catalog.classify("Mini PC Ryzen 7 8845HS 32 Go DDR5").category is None


@pytest.mark.parametrize(
    "title",
    [
        "SSD Nvme 980 Evo-M.2 2280 PCIe – 4 To",  # annonce réelle du 29/10/2026
        "SSD NVMe M.2 4To neuf PS5",
        "Samsung 990 Evo Pro 2To",
    ],
)
def test_likely_fake_ssds_are_rejected(catalog, title):
    result = catalog.classify(title)
    assert result.category is None
    assert "faux" in result.rejection


def test_genuine_ssds_are_kept(catalog):
    assert keys(catalog.classify("Samsung 990 Pro 4To NVMe")) == ["ssd:nvme-4000-gen4"]
    assert keys(catalog.classify("WD Black SN850X 2To")) == ["ssd:nvme-2000-gen4"]
    assert keys(catalog.classify("SSD NVMe 1To")) == ["ssd:nvme-1000"]


def test_kit_ram_type_is_inferred_from_platform(catalog):
    result = catalog.classify(
        "Kit AM4 : 5800x + B550-F ASUS Strix + 16go 3600 MHz Corsair vengeance RS")
    assert result.category is Category.KIT
    assert keys(result) == ["cpu:ryzen 7 5800x", "motherboard:b550", "ram:ddr4-16-fast"]
    am5 = catalog.classify("Kit AM5 Ryzen 5 8400F + MSI b650M-B + 16 gb ram + cooler")
    assert "ram:ddr5-16" in keys(am5)


def test_unknown_psu_brand_is_worth_less(catalog):
    branded = catalog.classify("Alimentation Corsair 650W 80+ Gold").components[0]
    generic = catalog.classify("Alimentation 650W 80+ Gold").components[0]
    assert generic.ref_price < branded.ref_price
    assert any("Marque" in note for note in generic.notes)



@pytest.mark.parametrize(
    "title",
    [
        "RAM DDR4 Corsair LPX 32gb (8x4) 2400 MHz",  # annonce réelle du 30/10/2026
        "Kit RAM Kingston HyperX Predator 16Go (4x4Go) DDR4 2800MHz",
        "Lot de 4 barrettes 4Go DDR4",
    ],
)
def test_kits_of_small_sticks_are_rejected(catalog, title):
    assert catalog.classify(title).category is None


def test_ram_speed_and_brand_change_value(catalog):
    def ram(title):
        return catalog.classify(title).components[0]

    slow_oem = ram("Barrette mémoire oleane 2x8 go ddr4 2666")
    standard = ram("Corsair Vengeance LPX 16Go (2x8) DDR4 3200")
    fast = ram("G.Skill Trident Z 16Go DDR4 3600 CL16")
    assert (slow_oem.key, standard.key, fast.key) == (
        "ram:ddr4-16-slow", "ram:ddr4-16", "ram:ddr4-16-fast")
    assert slow_oem.ref_price < standard.ref_price < fast.ref_price
    assert any("OEM" in note for note in slow_oem.notes)
    assert ram("Lot de 2 Barrettes RAM 8 Go DDR4 2666v KINGSTON").key == "ram:ddr4-16-slow"


def test_cpu_model_is_not_read_as_ram_speed(catalog):
    kit = catalog.classify("Kit Ryzen 5 5600 + B550 + 16Go DDR4 3200")
    assert "ram:ddr4-16" in keys(kit)
    am5 = catalog.classify("Kit Ryzen 5 7600 + B650 + 32Go DDR5")
    assert "ram:ddr5-32" in keys(am5)



@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Je vends un nvidia rtx 3060 8 go", "gpu:rtx 3060 8gb"),  # annonce réelle
        ("Gigabyte RTX 3060 EAGLE OC 12Go", "gpu:rtx 3060"),
        ("RTX 4060 Ti 16 Go Asus Dual", "gpu:rtx 4060 ti 16gb"),
        ("Asus DUAL Radeon RX 9060 XT 16gb blanche", "gpu:rx 9060 xt 16gb"),
        ("RX 9060 XT 8Go", "gpu:rx 9060 xt"),
    ],
)
def test_gpu_memory_variants(catalog, title, expected):
    assert keys(catalog.classify(title)) == [expected]


def test_gpu_variant_value_and_warning(catalog):
    small = catalog.classify("RTX 3060 8 Go").components[0]
    usual = catalog.classify("RTX 3060").components[0]
    assert small.ref_price < usual.ref_price
    assert small.label == "RTX 3060 8 Go"
    assert any("8 Go" in note for note in usual.notes)



@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Samsung SSD 970 EVO 1TB nvme", "ssd:nvme-1000-gen3"),  # annonce réelle du 31/10
        ("SSD Samsung 980 1To", "ssd:nvme-1000-gen3"),
        ("Samsung 980 Pro 1To", "ssd:nvme-1000-gen4"),
        ("Crucial P3 1To NVMe", "ssd:nvme-1000-gen3"),
        ("Crucial P3 Plus 1To", "ssd:nvme-1000-gen4"),
        ("Crucial T700 2To", "ssd:nvme-2000-gen5"),
        ("SSD NVMe 1To PCIe 4.0", "ssd:nvme-1000-gen4"),
        ("SSD NVMe Gen3 512Go", "ssd:nvme-512-gen3"),
        ("SSD NVMe 1To", "ssd:nvme-1000"),
    ],
)
def test_ssd_generation(catalog, title, expected):
    assert keys(catalog.classify(title)) == [expected]


def test_older_ssd_generation_is_worth_less(catalog):
    gen3 = catalog.classify("Samsung 970 EVO 1To").components[0]
    gen4 = catalog.classify("Samsung 990 Pro 1To").components[0]
    gen5 = catalog.classify("Crucial T700 1To").components[0]
    assert gen3.ref_price < gen4.ref_price < gen5.ref_price
    assert gen3.label == "SSD NVMe 1 To (PCIe 3.0)"


@pytest.mark.parametrize("text", [
    "Carte Mère B550-M (Très bon état) !", "Sans boîte.\r\n\r\nPort M.2 ; 2.5 pouces… ok ?",
    "Aucun\nproblème", "...", "",
])
def test_normalize_sentences_gives_the_same_text_as_normalize(text):
    normalized, starts = normalize_sentences(text)
    assert normalized == normalize(text)
    assert all(start == 0 or normalized[start - 1] == " " for start in starts)


@pytest.mark.parametrize(("title", "key", "label"), [
    ("SSD Samsung NVMe 1,5To", "ssd:nvme-1500", "SSD NVMe 1,5 To"),
    ("SSD Samsung NVMe 1.5 TB", "ssd:nvme-1500", "SSD NVMe 1,5 To"),
    ("SSD Samsung NVMe 1500 Go", "ssd:nvme-1500", "SSD NVMe 1,5 To"),
    ("SSD Samsung NVMe 1,6To", "ssd:nvme-1600", "SSD NVMe 1,6 To"),
    ("SSD Samsung NVMe 0,5 To", "ssd:nvme-500", "SSD NVMe 500 Go"),
    ("SSD Samsung NVMe 1,0 To", "ssd:nvme-1000", "SSD NVMe 1 To"),
    ("SSD Samsung 1.92TB SATA", "ssd:sata-1920", "SSD SATA 1,92 To"),
    ("SSD Samsung NVMe 3,84 To", "ssd:nvme-3840", "SSD NVMe 3,84 To"),
    ("SSD Samsung NVMe PCIe 4.0 1,5To", "ssd:nvme-1500-gen4", "SSD NVMe 1,5 To (PCIe 4.0)"),
    ("SSD Samsung 2,5 pouces SATA 3 1,92 To", "ssd:sata-1920", "SSD SATA 1,92 To"),
])
def test_decimal_ssd_capacities(catalog, title, key, label):
    component, = catalog.classify(title).components
    assert (component.key, component.label) == (key, label)


@pytest.mark.parametrize(("title", "key"), [
    ("SSD Kingston NV 2 1To NVMe", "ssd:nvme-1000"),
    ("SSD WD Black PS 5 2To NVMe", "ssd:nvme-2000"),
    ("SSD Samsung Windows 11 1To NVMe", "ssd:nvme-1000"),
    ("SSD Samsung 2.5 1To", "ssd:sata-1000"),
    ("SSD Samsung SATA 3,1To", "ssd:sata-1000"),
    ("SSD Samsung NVMe M.2,2To", "ssd:nvme-2000"),
    ("SSD Samsung NVMe PCIe 4.0,2To", "ssd:nvme-2000-gen4"),
])
def test_other_numbers_are_not_part_of_the_ssd_capacity(catalog, title, key):
    assert keys(catalog.classify(title)) == [key]


def test_decimal_ssd_capacity_in_full_pc_description(catalog):
    result = catalog.classify("PC Gamer Ryzen 5 5600 RTX 3060", include_full_pcs=True,
                              description="16 Go DDR4, SSD NVMe 1,5 To")
    assert {"ssd:nvme-1500", "ram:ddr4-16"} <= set(keys(result))
