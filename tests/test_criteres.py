"""Ce que le scanner lit dans un indicateur, sans moteur ni broker."""

import pytest

from serveur import criteres
from serveur.criteres import APPROCHE, FORMATION, MANQUANT, VALIDE, Avis


def releve(**reste):
    """Ce que le moteur rend, au prix 100 et avec un ATR de 2."""
    return {
        "data": "ready", "error": None, "missing": [], "forming": True, "close": 100.0, "atr": 2.0, "bars": 500,
        "ranges": [[100.5, 99.5, 100.0]] * 10, "signals": [], "plots": [], "zones": [], "lines": [], "labels": [], **reste,
    }


def signal(nom, *ages, genre="condition"):
    return {"kind": genre, "name": nom, "ages": list(ages), "text": ""}


def zone(bas, haut, texte="", fin=0, **couleurs):
    return {"top": haut, "bottom": bas, "text": texte, "fill": None, "border": None, "from": 20, "ended": fin, **couleurs}


def juge(regle, lu, sens="achat", prix=100.0, partiel=0.5):
    return criteres.juge(criteres.propre(regle), sens, lu, prix, partiel)


# --- textes ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mots,texte,trouve",
    [
        (["OB"], "OB haussier", True),
        (["ob haussier"], "Nouvel OB  HAUSSIER 12", True),
        (["OB"], "global", False),
        (["resistance"], "Résistance ×3", True),
        (["Résistance"], "RESISTANCE", True),
        (["▲ zone"], "4h ▲ Zone", True),
        (["#00aa88"], "#00AA88", True),
        (["a", "b"], "b", True),
        ([" ", ""], "tout", None),
    ],
)
def test_les_mots_se_cherchent_entiers_sans_accent_ni_majuscule(mots, texte, trouve):
    motif = criteres.cherche(mots)
    assert (motif is None) if trouve is None else bool(motif.search(criteres.simple(texte))) == trouve


# --- signal ----------------------------------------------------------------------------------------

DIVERGENCE = {
    "genre": "signal", "fenetre": 5, "oppose": True,
    "achat": {"noms": ["Hausse"], "formation": ["Hausse en formation"]},
    "vente": {"noms": ["Baisse"], "formation": ["Baisse en formation"]},
}


@pytest.mark.parametrize(
    "signaux,etat,detail",
    [
        # L'âge 0 est la bougie en cours, l'âge 1 la dernière fermée.
        ([signal("Hausse", 1)], VALIDE, "confirmé sur la dernière bougie fermée"),
        ([signal("hausse", 5, 40)], VALIDE, "confirmé il y a 4 bougies"),
        ([signal("Hausse", 6)], MANQUANT, "dernier signal il y a 5 bougies"),
        ([signal("Hausse", 0)], FORMATION, "en formation, pas encore confirmé"),
        ([signal("Hausse en formation", 0)], FORMATION, "en formation, pas encore confirmé"),
        ([signal("Hausse en formation", 1)], MANQUANT, "aucun signal récent"),
        ([signal("Hausse", 9), signal("Hausse en formation", 0, 1)], FORMATION, "en formation, pas encore confirmé"),
        ([signal("Hausse", 4), signal("Baisse", 2)], MANQUANT, "annulé par le signal opposé, il y a 1 bougie"),
        ([signal("Hausse", 2), signal("Baisse", 4)], VALIDE, "confirmé il y a 1 bougie"),
        # Le signal opposé de la bougie en cours n'est pas acquis : il n'annule rien.
        ([signal("Hausse", 2), signal("Baisse", 0)], VALIDE, "confirmé il y a 1 bougie"),
        ([], MANQUANT, "aucun signal récent"),
    ],
)
def test_un_signal_se_forme_puis_se_confirme_puis_expire(signaux, etat, detail):
    avis = juge(DIVERGENCE, releve(signals=signaux))
    assert (avis.etat, avis.detail) == (etat, detail)
    assert avis.credit == {VALIDE: 1.0, FORMATION: 0.5, MANQUANT: 0.0}[etat]


def test_marche_ferme_la_derniere_bougie_est_acquise():
    assert juge(DIVERGENCE, releve(signals=[signal("Hausse", 0)], forming=False)).etat == VALIDE
    assert juge(DIVERGENCE, releve(signals=[signal("Hausse", 5)], forming=False)).etat == MANQUANT


def test_un_signal_se_lit_aussi_dans_une_alerte_ou_une_etiquette():
    regle = {"genre": "signal", "fenetre": 5, "achat": {"mots": ["Achat"]}, "vente": {"mots": ["Vente"]}}
    lu = releve(signals=[signal("EURUSD : achat à 1,10", 3, genre="alert")], labels=[{"text": "Vente", "age": 1, "color": None}])
    assert juge(regle, lu).detail == "« EURUSD : achat à 1,10 », il y a 2 bougies"
    assert juge(regle, lu, "vente").etat == VALIDE
    # Une condition du même nom n'est pas une alerte : elle se choisit par son nom.
    assert juge(regle, releve(signals=[signal("Achat", 3)])).etat == MANQUANT
    assert criteres.parties(criteres.propre(regle)) == {"signals", "labels"}
    assert criteres.parties(criteres.propre(DIVERGENCE)) == {"signals"}


def test_un_sens_sans_nom_n_est_pas_juge():
    regle = {"genre": "signal", "achat": {"noms": ["Hausse"]}}
    assert juge(regle, releve(), "vente") is None
    assert juge({"genre": "zone", "achat": {"mots": ["Support"]}}, releve(), "vente") is None


# --- zone ------------------------------------------------------------------------------------------

SUPPORTS = {"genre": "zone", "camp": "mots", "distance": 0.25, "approche": 1.25, "achat": {"mots": ["Support"]}, "vente": {"mots": ["Résistance"]}}


@pytest.mark.parametrize(
    "zones,etat,credit,detail",
    [
        ([zone(99, 101, "Support ×3")], VALIDE, 1, "dans « Support ×3 »"),
        ([zone(98, 99.5, "Support")], VALIDE, 1, "à 0,25 ATR de « Support »"),
        ([zone(97, 98.5, "Support")], APPROCHE, 0.25, "à 0,75 ATR de « Support »"),
        ([zone(90, 97.5, "Support")], MANQUANT, 0, "la plus proche est à 1,2 ATR"),
        ([zone(99, 101, "Résistance")], MANQUANT, 0, "aucune zone de ce côté"),
        ([zone(99, 101, "Support", fin=30)], MANQUANT, 0, "aucune zone de ce côté"),
        # La plus proche compte, et la plus étroite de celles où le prix se trouve.
        ([zone(90, 91, "Support loin"), zone(95, 105, "Support large"), zone(99.9, 100.1, "Support fin")], VALIDE, 1, "dans « Support fin »"),
        ([zone(100, 100, "Support")], VALIDE, 1, "sur « Support »"),
    ],
)
def test_une_zone_se_mesure_en_atr(zones, etat, credit, detail):
    avis = juge(SUPPORTS, releve(zones=zones))
    assert (avis.etat, avis.detail) == (etat, detail) and avis.credit == pytest.approx(credit)


def test_les_distances_suivent_le_prix_en_direct_pas_celui_du_calcul():
    lu = releve(zones=[zone(90, 91, "Support")])
    assert juge(SUPPORTS, lu).etat == MANQUANT
    assert juge(SUPPORTS, lu, prix=90.5).etat == VALIDE


def test_le_sens_d_une_zone_peut_venir_de_sa_place():
    regle = {**SUPPORTS, "camp": "position", "sans": ["gap"]}
    lu = releve(zones=[zone(98, 99, ""), zone(101, 102, ""), zone(99.9, 100, "Gap")])
    assert juge(regle, lu).detail == "à 0,50 ATR de la zone" and juge(regle, lu, "vente").detail == "à 0,50 ATR de la zone"
    assert juge(regle, lu, prix=98.5).etat == VALIDE and juge(regle, lu, "vente", prix=98.5).etat == VALIDE
    assert juge(regle, lu, prix=97.9).etat == MANQUANT and juge(regle, lu, "vente", prix=97.9).etat == VALIDE


def test_les_filtres_d_une_zone_et_les_lignes():
    lu = releve(
        zones=[zone(99, 101, "Support 4h"), zone(99.5, 100.5, "Support 4h testé"), zone(99.8, 100.2, "Support 1h")],
        lines=[{"price": 100.1, "color": "00AA88FF", "ended": 0}],
    )
    assert juge({**SUPPORTS, "mots": ["4h"], "sans": ["testé"]}, lu).detail == "dans « Support 4h »"
    ligne = {**SUPPORTS, "lignes": True, "achat": {"mots": ["#00aa88"]}}
    assert juge(ligne, lu).detail == "à 0,05 ATR de la ligne"
    assert criteres.parties(criteres.propre(ligne)) == {"zones", "lines"}
    assert juge({**SUPPORTS, "finies": True}, releve(zones=[zone(99, 101, "Support", fin=30)])).etat == VALIDE


# --- courbe et valeur ------------------------------------------------------------------------------

BANDES = {
    "genre": "courbe", "place": "proche_exces", "distance": 0.25, "approche": 1.25, "fenetre": 3,
    "achat": {"courbes": ["Basse"]}, "vente": {"courbes": ["Haute"]},
}


def bandes(basse, haute, **reste):
    return releve(plots=[{"name": "Basse", "values": basse}, {"name": "Haute", "values": haute}], **reste)


@pytest.mark.parametrize(
    "place,basse,etat,detail",
    [
        ("proche_exces", [100.4], VALIDE, "sous Basse"),
        ("proche_exces", [99.6], VALIDE, "à 0,20 ATR de Basse"),
        ("proche_exces", [98.5], APPROCHE, "à 0,75 ATR de Basse"),
        ("proche_exces", [90.0], MANQUANT, "à 5,0 ATR de Basse"),
        ("proche_exces", [98.5, 98.4, 99.6], VALIDE, "Basse touchée il y a 1 bougie"),
        ("proche_exces", [98.5, 98.4, 98.3, 99.6], APPROCHE, "à 0,75 ATR de Basse"),
        ("exces", [99.6], APPROCHE, "à 0,20 ATR de Basse"),
        ("proche", [101.0], APPROCHE, "à 0,50 ATR de Basse"),
        ("cote", [98.0], VALIDE, "au-dessus de Basse"),
        ("cote", [100.5], APPROCHE, "sous Basse, à 0,25 ATR"),
        ("proche", [None], MANQUANT, "pas encore assez de bougies"),
    ],
)
def test_une_courbe_proche_depassee_ou_touchee(place, basse, etat, detail):
    avis = juge({**BANDES, "place": place}, bandes(basse, [110.0] * len(basse)))
    assert (avis.etat, avis.detail) == (etat, detail)


def test_la_vente_se_lit_en_miroir():
    assert juge(BANDES, bandes([90.0], [99.5]), "vente").detail == "au-dessus de Haute"
    assert juge({**BANDES, "place": "cote"}, bandes([90.0], [101.0]), "vente").detail == "sous Haute"
    assert juge(BANDES, releve(plots=[]), "vente").detail == "courbe introuvable dans l'indicateur"


def test_une_valeur_depasse_son_seuil_ou_s_en_approche():
    regle = {"genre": "valeur", "fenetre": 3, "marge": 10, "achat": {"courbe": "RSI", "test": "<=", "seuil": 30}, "vente": {"courbe": "RSI", "test": ">=", "seuil": 70}}

    def lu(*valeurs):
        return releve(plots=[{"name": "RSI", "values": list(valeurs)}])

    assert juge(regle, lu(28.4)).detail == "RSI à 28,4"
    assert juge(regle, lu(35, 33, 29)).detail == "RSI à 29,0, il y a 1 bougie"
    pres = juge(regle, lu(35, 35, 35, 20))
    assert (pres.etat, pres.credit, pres.detail) == (APPROCHE, 0.25, "RSI à 35,0, il faut 30,0")
    assert juge(regle, lu(50)).etat == MANQUANT and juge(regle, lu(75), "vente").etat == VALIDE


# --- note et règles --------------------------------------------------------------------------------


def test_la_note_est_la_part_des_poids_remplis():
    plein, moitie, vide = Avis(VALIDE, 1, ""), Avis(FORMATION, 0.5, ""), Avis(MANQUANT, 0, "")
    assert criteres.note([(40, plein), (30, moitie), (30, vide)]) == 55
    assert criteres.note([(40, plein), (0, vide)]) == 100
    assert criteres.note([(0, plein)]) == 0 and criteres.note([]) == 0


def test_une_regle_recue_est_bornee_et_completee():
    regle = criteres.propre({"genre": "zone", "distance": "3", "approche": 1, "achat": {"mots": "Support, , support ,Support"}, "vente": None, "autre": 1})
    assert regle["distance"] == 3 and regle["approche"] == 3
    assert regle["achat"]["mots"] == ["Support", "support"] and regle["vente"]["mots"] == [] and "autre" not in regle
    assert criteres.propre({"genre": "signal", "fenetre": 1e9})["fenetre"] == 200
    assert criteres.propre({"genre": "signal", "fenetre": float("nan")})["fenetre"] == 5
    assert criteres.propre({"genre": "courbe", "place": "ailleurs"})["place"] == "proche_exces"
    assert criteres.propre({"genre": "valeur", "achat": {"test": "!="}})["achat"]["test"] == "<="
    for mauvaise in ({}, None, {"genre": "magie"}, []):
        with pytest.raises(ValueError):
            criteres.propre(mauvaise)
