import pytest

from pc_bot.condition import analyze_condition
from pc_bot.models import ConditionStatus, Listing


def make(title, description="", condition=None):
    return Listing("test", "1", title, 100, "https://x", description, condition=condition)


@pytest.mark.parametrize(
    "description",
    [
        "Fonctionne parfaitement, jamais overclockée.",
        "Aucun artefact, aucun problème, pas de pins tordus.",
        "Très bon état, sans rayure.",
    ],
)
def test_working_components(description):
    report = analyze_condition(make("RTX 3070", description))
    assert report.status is ConditionStatus.OK


@pytest.mark.parametrize(
    ("description", "issue"),
    [
        ("Carte vendue sans PCB, juste le ventirad", "PCB"),
        ("Artefacts en jeu après 10 minutes", "artefacts"),
        ("Mémoire défaillante, erreurs VRAM sous OCCT", "mémoire"),
        ("Connecteur 12VHPWR fondu", "fondu"),
        ("HS, pins tordus et écran bleu au démarrage", "instabilité"),
    ],
)
def test_fatal_defects_are_rejected(description, issue):
    report = analyze_condition(make("RTX 3080 pour pièces", description))
    assert report.status is ConditionStatus.DEFECTIVE
    assert any(issue in i for i in report.issues)


def test_generic_hs_without_cause_is_rejected():
    report = analyze_condition(make("Ryzen 5 5600X HS", "Ne démarre plus, je ne sais pas pourquoi"))
    assert report.status is ConditionStatus.DEFECTIVE


@pytest.mark.parametrize(
    ("title", "description", "issue"),
    [
        ("Ryzen 7 5800X pour pièces", "Quelques pins tordus, ne boot pas.", "Pins tordus"),
        ("RTX 3060 Ti", "Un ventilateur HS, sinon nickel", "Ventilateur"),
        ("Carte mère B550", "BIOS à flasher pour les Ryzen 5000", "BIOS"),
        ("Carte mère Z690 broches tordues", "", "Pins tordus"),
    ],
)
def test_repairable_defects(title, description, issue):
    report = analyze_condition(make(title, description))
    assert report.status is ConditionStatus.REPAIRABLE
    assert any(issue in i for i in report.issues)


def test_cosmetic_defects_are_warnings_only():
    report = analyze_condition(make("RTX 3070", "RGB HS, fonctionne parfaitement en jeu"))
    assert report.status is ConditionStatus.OK
    assert any("RGB" in w for w in report.warnings)
    assert "Testé et fonctionnel" in report.positives


def test_positives_and_risks():
    report = analyze_condition(
        make("RX 6800", "Encore sous garantie, facture disponible. Utilisée pour le minage.",
             condition="Très bon état")
    )
    assert "Encore sous garantie" in report.positives
    assert "Facture disponible" in report.positives
    assert "État indiqué : Très bon état" in report.positives
    assert any("minage" in w for w in report.warnings)


def test_expired_warranty_is_not_a_positive():
    report = analyze_condition(make("RTX 3070", "Plus sous garantie, sans facture"))
    assert report.positives == []
