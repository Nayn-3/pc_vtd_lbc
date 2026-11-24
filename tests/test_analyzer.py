from pc_bot.models import Category, Listing


def listing(title, price, description="", uid="1", **kwargs):
    return Listing("vinted", uid, title, price, "https://x", description, **kwargs)


def test_good_price_is_a_deal(analyzer):
    ev = analyzer.evaluate(listing("MSI RTX 3070 Gaming X Trio", 180, "Fonctionne parfaitement"))
    assert ev.is_deal, ev.rejection
    assert ev.classification.category is Category.GPU
    assert round(ev.discount, 2) == 0.28
    assert any("sous la référence" in r for r in ev.reasons)
    assert "Testé et fonctionnel" in ev.reasons
    assert any("Référence estimée" in w for w in ev.warnings)


def test_market_price_is_not_a_deal(analyzer):
    ev = analyzer.evaluate(listing("RTX 3070", 240))
    assert not ev.is_deal
    assert "insuffisante" in ev.rejection


def test_history_changes_the_reference(analyzer):
    for i, price in enumerate([200, 205, 210]):
        ev = analyzer.evaluate(listing("RTX 3070", price, uid=f"h{i}"))
        analyzer.record(ev)
    ev = analyzer.evaluate(listing("RTX 3070", 175, uid="new"))
    assert ev.reference.value == 205
    assert not ev.is_deal


def test_defective_and_over_budget_are_rejected(analyzer):
    assert "défectueux" in analyzer.evaluate(listing("RTX 3080 HS", 50, "artefacts")).rejection
    assert "budget" in analyzer.evaluate(listing("RTX 4090", 1300)).rejection


def test_box_only_gpu_is_flagged_not_rejected(analyzer):
    # Annonce réelle du 29/10/2026 (« scatola originale » = boîte d'origine) : envoyée, mais
    # avec un avertissement en tête, pour ne pas rater une vraie carte vendue avec sa boîte.
    title = "Scheda video zotac gaming ve force RTX5080 – Scatola originale"
    ev = analyzer.evaluate(listing(title, 350))
    assert ev.is_deal
    assert ev.warnings[0].startswith("⚠️ POSSIBLEMENT LA BOÎTE SEULE")
    # Avec la boîte mais à un prix crédible : pas d'avertissement.
    ev = analyzer.evaluate(listing("RTX 3070 avec boîte d'origine", 190, uid="2"))
    assert ev.is_deal
    assert not any("BOÎTE SEULE" in w for w in ev.warnings)


def test_box_only_rejected_when_title_starts_with_box_or_price_is_tiny(analyzer):
    # Annonces réelles du 02/11/2026 (« caja » = boîte en espagnol).
    for uid, title in (("b1", "Caja placa B550 aorus"), ("b2", "Caja Amd Ryzen 5 5600 procesador")):
        ev = analyzer.evaluate(listing(title, 15, uid=uid))
        assert not ev.is_deal and "boîte seule" in ev.rejection
    ev = analyzer.evaluate(listing("RTX 3070 avec sa boite", 60, uid="b3"))
    assert not ev.is_deal and "boîte seule" in ev.rejection
    # Boîte en tête mais prix crédible : une vraie pièce, envoyée normalement.
    assert analyzer.evaluate(listing("Boite d'origine + RTX 3070", 190, uid="b4")).is_deal


def test_box_warning_applies_to_every_component(analyzer):
    ev = analyzer.evaluate(listing("Ryzen 5 5600 avec boite", 30, uid="w1"))
    assert ev.is_deal and ev.warnings[0].startswith("⚠️ POSSIBLEMENT LA BOÎTE SEULE")


def test_cooler_and_box_without_cpu_is_an_accessory(analyzer):
    # Annonce réelle du 01/11/2026 : ventirad et boîte d'un Ryzen, sans le processeur.
    assert not analyzer.evaluate(listing("Ventirad + boite ryzen 5500", 50)).is_deal


def test_scam_price_is_rejected(analyzer):
    assert "anormalement bas" in analyzer.evaluate(listing("RTX 4080", 60)).rejection


def test_repairable_needs_bigger_discount(analyzer):
    title = "Ryzen 7 5800X3D pins tordus"
    assert not analyzer.evaluate(listing(title, 140)).is_deal
    ev = analyzer.evaluate(listing(title, 100))
    assert ev.is_deal
    assert any("Pins tordus" in r for r in ev.reasons)


def test_kit_is_valued_as_sum_of_parts(analyzer):
    ev = analyzer.evaluate(listing("Kit Ryzen 5 5600 + B550 + 16Go DDR4", 130))
    assert ev.is_deal, ev.rejection
    parts = ev.classification.components
    assert [c.key for c in parts][:2] == ["cpu:ryzen 5 5600", "motherboard:b550"]
    assert ev.reference.value == round(sum(c.ref_price for c in parts), 2)
    assert any(r.startswith("Kit de 3 pièces") for r in ev.reasons)


def test_record_skips_kits_and_repairables(analyzer, storage):
    analyzer.record(analyzer.evaluate(listing("Kit Ryzen 5 5600 + B550", 120, uid="k")))
    analyzer.record(analyzer.evaluate(listing("Ryzen 5 5600 pins tordus", 30, uid="r")))
    analyzer.record(analyzer.evaluate(listing("Ryzen 5 5600", 70, uid="ok")))
    rows = storage.conn.execute("SELECT uid FROM price_observations").fetchall()
    assert rows == [("vinted:ok",)]


def test_exchange_in_description_is_rejected(analyzer):
    description = "J'échange ma carte graphique RTX 3070 contre un PC portable."
    assert "échange" in analyzer.evaluate(listing("RTX 3070", 150, description)).rejection
    ok = "Échange possible avec facture, envoi rapide."
    assert analyzer.evaluate(listing("RTX 3070", 150, ok, uid="2")).is_deal


def test_small_savings_are_not_worth_it(analyzer):
    ev = analyzer.evaluate(listing("Alimentation pc 600w", 10))
    assert not ev.is_deal
    assert "trop faible" in ev.rejection


def test_unavailable_listing_is_rejected(analyzer):
    gone = listing("RTX 3070", 150, unavailable=True)
    assert "indisponible" in analyzer.evaluate(gone).rejection


def watch_analyzer(storage, pricing_config):
    from pc_bot.analyzer import Analyzer
    from pc_bot.catalog import ComponentCatalog
    from pc_bot.pricing import PriceEngine

    return Analyzer(ComponentCatalog.load({"gpu:rtx 5070 ti": 650}),
                    PriceEngine(storage, min_samples=3), pricing_config)


def test_watch_alert_for_personal_budget(storage, pricing_config):
    analyzer = watch_analyzer(storage, pricing_config)
    ev = analyzer.evaluate(listing("Asus TUF RTX 5070 Ti 16Go", 720, "Fonctionne parfaitement"))
    assert ev.watchable and not ev.is_deal  # trop cher pour la revente, mais éligible
    alert = analyzer.for_watch(ev, 750)
    assert alert.watch and alert.is_deal and alert.rejection is None
    assert alert.reasons[0] == "⭐ Sur ta liste de souhaits : 720 € pour un budget de 750 €."
    assert "au-dessus de la référence" in alert.reasons[1]
    assert ev.reasons == []  # l'évaluation d'origine n'est pas modifiée


def test_unsafe_listings_are_not_watchable(storage, pricing_config):
    analyzer = watch_analyzer(storage, pricing_config)
    assert not analyzer.evaluate(listing("RTX 5070 Ti HS", 300, "artefacts")).watchable
    assert not analyzer.evaluate(listing("RTX 5070 Ti pins tordus", 400, uid="3")).watchable
    assert not analyzer.evaluate(listing("RTX 5070 Ti", 60, uid="4")).watchable
    kit = analyzer.evaluate(listing("Kit Ryzen 5 5600 + B550 + 16Go DDR4", 130, uid="5"))
    assert not kit.watchable



def test_net_margin_includes_fees_and_shipping(analyzer):
    ev = analyzer.evaluate(listing("MSI RTX 3070 Gaming X", 180, "Fonctionne parfaitement"))
    # Vinted : 180 € x 1,05 + 0,70 € + 7 € de port ; revente 250 € x 0,9
    assert ev.purchase_cost == 196.7
    assert ev.resale_value == 225
    assert ev.net_margin == 28.3
    assert any(r.startswith("Coût réel : 197 €") for r in ev.reasons)
    assert any(r.startswith("Marge nette estimée : ~28 €") for r in ev.reasons)


def test_small_net_margin_is_rejected(analyzer):
    # 22 % sous la référence, mais les frais mangent la marge.
    ev = analyzer.evaluate(listing("RTX 3070", 195, "Fonctionne parfaitement"))
    assert not ev.is_deal
    assert "marge nette" in ev.rejection


def test_buyer_total_and_shipping_from_listing_are_used(analyzer):
    ev = analyzer.evaluate(listing("RTX 3070", 150, buyer_total=158.2, shipping_price=4.5))
    assert ev.purchase_cost == 162.7


def test_new_account_selling_far_below_market_is_rejected(analyzer):
    # Arnaque à la RTX 5070 Ti republiée depuis de nouveaux comptes (01/11/2026).
    scam = listing("RTX 3070 Gaming X", 200, "Neuve", seller_reviews=0)
    assert "compte sans aucun avis" in analyzer.evaluate(scam).rejection
    honest = listing("RTX 3070 Gaming X", 240, "Fonctionne", uid="2", seller_reviews=0)
    ev = analyzer.evaluate(honest)  # 4 % sous le marché : accepté, avec avertissement
    assert ev.rejection is None or "compte" not in ev.rejection


def test_seller_reputation_in_fiche(analyzer):
    good = analyzer.evaluate(listing("RTX 3070", 180, "Fonctionne parfaitement",
                                     seller_reviews=109, seller_rating=0.92))
    assert "Vendeur : 4,6/5 (109 avis)." in good.reasons
    bad = analyzer.evaluate(listing("RTX 3070", 180, "Fonctionne parfaitement", uid="2",
                                    seller_reviews=12, seller_rating=0.6))
    assert any("Note du vendeur faible" in w for w in bad.warnings)



def test_underpriced_full_pc_is_a_deal(storage, pricing_config):
    from pc_bot.analyzer import Analyzer
    from pc_bot.catalog import ComponentCatalog
    from pc_bot.pricing import PriceEngine

    analyzer = Analyzer(ComponentCatalog.load(), PriceEngine(storage, min_samples=3),
                        pricing_config, include_full_pcs=True)
    title = "PC Gamer Ryzen 5 5600 RTX 3060 16Go DDR4 SSD 1To"
    parts = analyzer.evaluate(listing(title, 1400)).reference.value
    ev = analyzer.evaluate(listing(title, round(parts * 0.6), "Fonctionne parfaitement", uid="2"))
    assert ev.is_deal, ev.rejection
    assert ev.classification.category is Category.PC
    assert any(r.startswith("Valeur en pièces détachées") for r in ev.reasons)
    assert any("estimées" in w for w in ev.warnings)
    assert not ev.watchable
    # 20 % sous la valeur des pièces : pas assez pour un PC (seuil de 25 %).
    near = analyzer.evaluate(listing(title, round(parts * 0.8), "Fonctionne", uid="3"))
    assert not near.is_deal


def test_seller_publishing_several_cheap_high_end_parts_is_flagged(analyzer, storage):
    """Cas réel du 09/11/2026 : compte piraté, deux grosses cartes bradées à 9 s d'écart."""
    first = listing("RTX 3070 Gaming OC", 150, uid="a", seller="sac10")
    storage.save_listing(first, "gpu")
    ev = analyzer.evaluate(listing("RTX 3070 Ventus", 150, uid="b", seller="sac10"))
    assert ev.is_deal
    assert ev.warnings[0].startswith("⚠️ VENDEUR SUSPECT")
    assert "RTX 3070 Gaming OC à 150 €" in ev.warnings[0]
    # Un autre vendeur, ou une petite pièce, ne déclenche rien.
    other = analyzer.evaluate(listing("RTX 3070 Ventus", 150, uid="c", seller="alice"))
    assert not any("SUSPECT" in w for w in other.warnings)
    storage.save_listing(listing("Ryzen 5 5600", 40, uid="d", seller="bob"), "cpu")
    ev = analyzer.evaluate(listing("RTX 3070 Ventus", 150, uid="e", seller="bob"))
    assert not any("SUSPECT" in w for w in ev.warnings)


def test_cases_and_coolers_need_a_discount_but_no_resale_margin(analyzer):
    """Boîtiers et ventirads servent à monter des PC : la marge de revente ne compte pas."""
    analyzer.pricing = {**analyzer.pricing, "min_net_margin_by_category": {"case": 0,
                                                                          "cooling": 0}}
    ev = analyzer.evaluate(listing("Boîtier corsair 5000D", 50))
    assert ev.is_deal, ev.rejection
    assert (ev.net_margin or 0) < analyzer.pricing["min_net_margin"]
    # La remise reste exigée.
    assert not analyzer.evaluate(listing("Boîtier corsair 5000D", 75, uid="2")).is_deal


def test_scam_series_is_rejected_and_not_recorded(analyzer, storage):
    """Vu sur Vinted : une « RTX 5070 Ti » à 639 € republiée dix fois, chaque copie supprimée."""
    from datetime import UTC, datetime, timedelta

    first = analyzer.evaluate(listing("MSI RTX 3070 Gaming Trio", 180, uid="1"))
    storage.save_listing(first.listing, "gpu", "gpu:rtx 3070")
    storage.mark_checked("vinted:1", "gone")
    later = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    storage.conn.execute("UPDATE listings SET gone_at = ?", (later,))
    ev = analyzer.evaluate(listing("MSI Geforce RTX 3070 Gaming Trio OC", 180, uid="2"))
    assert not ev.is_deal
    assert "republiée" in ev.rejection
    assert ev.suspicious
    analyzer.record(ev)
    assert storage.prices_since("gpu:rtx 3070", datetime.now(UTC) - timedelta(days=1)) == []


def test_suspicious_prices_are_not_recorded(analyzer, storage):
    from datetime import UTC, datetime, timedelta

    ev = analyzer.evaluate(listing("RTX 3070", 30))
    assert ev.suspicious
    analyzer.record(ev)
    assert storage.prices_since("gpu:rtx 3070", datetime.now(UTC) - timedelta(days=1)) == []
