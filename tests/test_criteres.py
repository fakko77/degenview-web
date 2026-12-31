"""Ce que le scanner lit dans un indicateur, sans moteur ni broker."""

import math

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


def test_un_signal_peut_compter_en_entier_des_qu_il_se_forme():
    regle = {**DIVERGENCE, "sans_attendre": True}
    for signaux in ([signal("Hausse en formation", 0)], [signal("Hausse", 0)], [signal("Hausse", 9), signal("Hausse en formation", 0)]):
        avis = juge(regle, releve(signals=signaux))
        assert (avis.etat, avis.credit) == (VALIDE, 1.0) and avis.detail == "en formation, compté sans attendre la confirmation"
    assert juge(regle, releve(signals=[signal("Hausse en formation", 1)])).etat == MANQUANT
    assert juge(regle, releve(signals=[signal("Hausse", 1)])).detail == "confirmé sur la dernière bougie fermée"
    assert criteres.propre(DIVERGENCE)["sans_attendre"] is False


def test_un_signal_qui_se_reforme_fait_oublier_celui_qui_a_ete_annule():
    signaux = [signal("Hausse", 4), signal("Baisse", 2), signal("Hausse en formation", 0)]
    assert juge(DIVERGENCE, releve(signals=signaux)).etat == FORMATION
    assert juge({**DIVERGENCE, "sans_attendre": True}, releve(signals=signaux)).etat == VALIDE
    assert juge(DIVERGENCE, releve(signals=signaux), "vente").detail == "confirmé il y a 1 bougie"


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
        lines=[{"price": 100.1, "color": "00AA88FF", "from": 20, "ended": 0}],
    )
    assert juge({**SUPPORTS, "mots": ["4h"], "sans": ["testé"]}, lu).detail == "dans « Support 4h »"
    ligne = {**SUPPORTS, "lignes": True, "achat": {"mots": ["#00aa88"]}}
    assert juge(ligne, lu).detail == "à 0,05 ATR de la ligne"
    assert criteres.parties(criteres.propre({**ligne, "fenetre": 0})) == {"zones", "lines"}
    assert juge({**SUPPORTS, "finies": True}, releve(zones=[zone(99, 101, "Support", fin=30)])).etat == VALIDE


def passe(sens, bougies):
    """Une lettre par bougie, la plus récente d'abord : loin de la zone, dedans, ou passée derrière elle."""
    hauteurs = {".": (100.5, 99.5), "x": (101.5, 100.5), "!": (105.0, 104.0)}
    vues = [hauteurs[b] for b in bougies]
    return [[h, b, b] for h, b in vues] if sens == "vente" else [[200 - b, 200 - h, 200 - h] for h, b in vues]


@pytest.mark.parametrize("sens", criteres.SENS)
@pytest.mark.parametrize(
    "bougies,debut,touchee",
    [
        ("x.........", 20, "sur la bougie en cours"),
        (".x........", 20, "sur la dernière bougie fermée"),
        ("..x.......", 20, "il y a 1 bougie"),
        ("...x......", 20, "il y a 2 bougies"),
        ("....x.....", 20, None),  # trop vieux
        ("..xxxxx...", 20, "il y a 1 bougie"),  # la fin du contact compte, pas son début
        ("..x.x!....", 20, "il y a 1 bougie"),
        # Il en revient par derrière : elle ne l'a pas arrêté.
        ("..x!......", 20, None),
        ("..xx!.x...", 20, None),
        # La bougie dont naît la zone est dedans d'office ; un retour dessus est un contact.
        ("..x.......", 2, None),
        ("..xx......", 3, None),
        ("..x.x.....", 4, "il y a 1 bougie"),
    ],
)
def test_une_zone_touchee_reste_validee_quelques_bougies(sens, bougies, debut, touchee):
    cadre = zone(101, 103, "Résistance") if sens == "vente" else zone(97, 99, "Support")
    lu = releve(zones=[{**cadre, "from": debut}], ranges=passe(sens, bougies))
    avis = juge({**SUPPORTS, "fenetre": 3}, lu, sens)
    approche = f"à 0,50 ATR de « {cadre['text']} »"
    assert (avis.etat, avis.detail) == ((VALIDE, f"{approche}, touchée {touchee}") if touchee else (APPROCHE, approche))
    assert juge({**SUPPORTS, "fenetre": 0}, lu, sens).etat == APPROCHE


def test_la_memoire_d_une_zone_suit_le_prix_et_les_autres_zones():
    pres, loin = zone(101, 103, "Résistance 1h"), zone(101.4, 104, "Résistance 4h")
    lu = releve(zones=[pres, loin], ranges=passe("vente", "....x....."), forming=False)
    assert juge(SUPPORTS, lu, "vente").detail == "à 0,50 ATR de « Résistance 1h », touchée il y a 4 bougies"
    # Le prix en direct entre dans la zone, puis la traverse : elle n'arrête plus rien.
    assert juge(SUPPORTS, lu, "vente", prix=102).detail == "dans « Résistance 1h »"
    assert juge(SUPPORTS, lu, "vente", prix=104.2).etat == VALIDE  # encore tout près de l'autre
    assert juge(SUPPORTS, lu, "vente", prix=105).etat == APPROCHE
    # Même loin, tant que la fenêtre dure.
    assert juge(SUPPORTS, lu, "vente", prix=90).detail == "à 5,50 ATR de « Résistance 1h », touchée il y a 4 bougies"
    # Le contact le plus récent parle, même si une zone touchée avant est plus proche.
    haute = zone(104, 106, "Résistance haute")
    lu = releve(zones=[pres, haute], ranges=passe("vente", ".!.x......"), forming=False)
    assert juge(SUPPORTS, lu, "vente").detail == "à 2,00 ATR de « Résistance haute », touchée il y a 1 bougie"


def test_la_memoire_d_une_zone_vaut_aussi_pour_une_ligne_ou_un_sens_donne_par_la_place():
    lu = releve(lines=[{"price": 101.0, "color": None, "from": 20, "ended": 0}], zones=[zone(101, 103)], ranges=passe("vente", "..x......."))
    assert juge({**SUPPORTS, "camp": "position"}, lu, "vente").detail == "à 0,50 ATR de la zone, touchée il y a 1 bougie"
    assert juge({**SUPPORTS, "camp": "position"}, lu).detail == "aucune zone de ce côté"
    seule = {**SUPPORTS, "camp": "position", "lignes": True}
    assert juge(seule, {**lu, "zones": []}, "vente").detail == "à 0,50 ATR de la ligne, touchée il y a 1 bougie"
    # Les bougies passées ne se demandent au moteur que si elles servent.
    assert criteres.parties(criteres.propre(SUPPORTS)) == {"zones", "plots"}
    assert criteres.parties(criteres.propre({**SUPPORTS, "fenetre": 0})) == {"zones"}


def bougies(sens, dessin):
    """Une lettre par bougie, la plus récente d'abord : loin de la zone, au bord, dedans jusqu'au-delà du milieu,
    ou passée derrière elle. À la vente la zone va de 101 à 103, à l'achat de 97 à 99."""
    hauteurs = {".": (100.5, 99.5), "x": (101.5, 100.5), "O": (102.5, 100.5), "!": (105.0, 104.0)}
    vues = [hauteurs[b] for b in dessin]
    return [[h, b, b] for h, b in vues] if sens == "vente" else [[200 - b, 200 - h, 200 - h] for h, b in vues]


@pytest.mark.parametrize("sens", criteres.SENS)
@pytest.mark.parametrize(
    "dessin,debut,avant,jamais",
    [
        # Au bord seulement : le milieu est intact.
        ("x....x....", 20, None, None),
        # La visite en cours le touche : c'est elle, le set-up, sauf s'il ne doit jamais l'être.
        ("O.........", 20, None, "sur la bougie en cours"),
        ("xO........", 20, None, "sur la dernière bougie fermée"),
        # Elle vient de finir, et la zone en reste validée 3 bougies.
        ("..xO......", 20, None, "il y a 2 bougies"),
        # Une visite d'avant l'a touché.
        ("x...O.....", 20, "il y a 3 bougies", "il y a 3 bougies"),
        ("..x..xO...", 20, "il y a 5 bougies", "il y a 5 bougies"),
        ("O...O.....", 20, "il y a 3 bougies", "sur la bougie en cours"),
        # La visite est trop vieille pour valider la zone : c'est une visite d'avant.
        (".....O....", 20, "il y a 4 bougies", "il y a 4 bougies"),
        # Avant d'être traversée, la zone était celle de l'autre sens ; à sa naissance, le prix est dedans.
        ("x..!.O....", 20, None, None),
        ("x...OOO...", 6, None, None),
        ("x...OO.O..", 7, "il y a 3 bougies", "il y a 3 bougies"),
    ],
)
def test_le_milieu_d_une_zone_peut_l_ecarter(sens, dessin, debut, avant, jamais):
    cadre = zone(101, 103, "Résistance") if sens == "vente" else zone(97, 99, "Support")
    lu = releve(zones=[{**cadre, "from": debut}], ranges=bougies(sens, dessin))
    regle, ici = {**SUPPORTS, "fenetre": 3}, 101.2 if sens == "vente" else 98.8
    assert juge(regle, lu, sens, prix=ici).detail == f"dans « {cadre['text']} »"
    for milieu, quand in (("avant", avant), ("jamais", jamais)):
        avis = juge({**regle, "milieu": milieu}, lu, sens, prix=ici)
        if quand is None:
            assert (avis.etat, avis.detail) == (VALIDE, f"dans « {cadre['text']} »"), milieu
        else:
            assert (avis.etat, avis.credit) == (MANQUANT, 0) and math.isinf(avis.manque), milieu
            assert avis.detail == f"50 % de « {cadre['text']} » déjà touché {quand}", milieu


def test_une_zone_ecartee_par_son_milieu_laisse_parler_les_autres():
    usee, neuve = zone(97, 99, "Support usé"), zone(93, 94, "Support neuf")
    regle = {**SUPPORTS, "fenetre": 0, "milieu": "avant"}
    lu = releve(zones=[usee, neuve], ranges=bougies("achat", "x...O....."))
    # Le prix est dans celle qui est usée : le tableau dit pourquoi elle ne compte pas, sauf si une autre compte.
    avis = juge(regle, lu, prix=98.9)
    assert (avis.etat, avis.detail) == (MANQUANT, "50 % de « Support usé » déjà touché il y a 3 bougies")
    assert avis.manque == pytest.approx(2.45)
    assert juge(regle, lu, prix=95.5).detail == "à 0,75 ATR de « Support neuf »"
    assert juge(regle, lu, prix=93.5).detail == "dans « Support neuf »"
    # Loin des deux, seule compte la distance de celle qui reste.
    assert juge(regle, lu, prix=110).detail == "la plus proche est à 8,0 ATR"
    assert juge(regle, {**lu, "zones": [usee]}, prix=110).detail == "50 % de « Support usé » déjà touché il y a 3 bougies"
    # Une ligne n'a pas de milieu.
    ligne = {**regle, "camp": "position", "lignes": True}
    lu = releve(lines=[{"price": 99.0, "color": None, "from": 20, "ended": 0}], ranges=bougies("achat", "x...O....."))
    assert juge(ligne, lu, prix=99.0).detail == "sur la ligne"


def test_le_milieu_se_regarde_depuis_la_naissance_de_la_zone():
    assert criteres.propre(SUPPORTS)["milieu"] == "libre" and criteres.propre({**SUPPORTS, "milieu": "autre"})["milieu"] == "libre"
    regle = criteres.propre({**SUPPORTS, "milieu": "avant"})
    assert criteres.parties(regle) == {"zones", "history"} and criteres.parties({**regle, "lignes": True}) == {"zones", "lines", "history"}
    # Un essai montre la zone écartée.
    lu = releve(zones=[zone(97, 99, "Support")], ranges=bougies("achat", "x...O....."), close=98.9)
    assert [(z["sens"], z["entamee"]) for z in criteres.resume(lu, [{**regle, "fenetre": 0}], 0.5)["zones"]] == [(["achat"], True)]
    assert not criteres.resume(lu, [{**regle, "fenetre": 0, "milieu": "libre"}], 0.5)["zones"][0]["entamee"]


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


def sens_montre(**sens):
    """Le sens choisi, d'après ce que chaque critère dit à l'achat et à la vente : poids, état, crédit, manque."""
    return criteres.meilleur({
        s: {nom: (poids, Avis(etat, credit, "", *manque)) for nom, (poids, etat, credit, *manque) in sens.get(s, {}).items()}
        for s in criteres.SENS
    })


def test_le_sens_montre_est_celui_de_la_note_puis_celui_qui_en_a_le_plus_de_remplis():
    plein, moitie, vide = (30, VALIDE, 1.0), (30, APPROCHE, 0.5, 0.1), (30, MANQUANT, 0.0, 9.0)
    assert sens_montre(achat={"a": vide}, vente={"a": moitie}) == "vente"
    assert sens_montre(achat={"a": moitie}, vente={"a": vide}) == "achat"
    assert sens_montre(achat={"a": moitie, "b": moitie}, vente={"a": plein, "b": vide}) == "vente"
    assert sens_montre(achat={"a": plein, "b": vide}, vente={"a": moitie, "b": moitie}) == "achat"


def test_a_note_egale_le_sens_montre_est_celui_dont_les_criteres_sont_le_plus_pres():
    # Une divergence baissière il y a 40 bougies et une zone au-dessus, contre une haussière bien plus vieille.
    vente = {"divergence": (30, MANQUANT, 0.0, 40), "rsi": (10, MANQUANT, 0.0, 22.1), "zone": (60, MANQUANT, 0.0, 2.2)}
    achat = {"divergence": (30, MANQUANT, 0.0, 180), "rsi": (10, MANQUANT, 0.0, 17.9), "zone": (60, MANQUANT, 0.0)}
    assert sens_montre(achat=achat, vente=vente) == "vente" and sens_montre(achat=vente, vente=achat) == "achat"
    # Le poids départage : ici le RSI seul est plus près de l'achat.
    assert sens_montre(achat={"rsi": (10, MANQUANT, 0.0, 1), "zone": (60, MANQUANT, 0.0, 3)}, vente={"rsi": (10, MANQUANT, 0.0, 5), "zone": (60, MANQUANT, 0.0, 2)}) == "vente"
    # Rien ne les sépare, ou rien n'est encore calculé : l'achat, comme avant.
    assert sens_montre(achat=vente, vente=vente) == "achat" and sens_montre() == "achat"
    assert sens_montre(achat={"a": (30, "attente", 0.0)}, vente={"a": (30, "attente", 0.0)}) == "achat"
    # Un critère qui ne juge qu'un sens compte pour lui.
    assert sens_montre(vente={"zone": (60, MANQUANT, 0.0, 5)}) == "vente"


def test_chaque_critere_dit_ce_qui_lui_manque():
    assert juge(DIVERGENCE, releve(signals=[signal("Hausse", 41)])).manque == 40
    assert juge(DIVERGENCE, releve(signals=[signal("Hausse", 4), signal("Baisse", 2)])).manque == 3
    assert juge(DIVERGENCE, releve()).manque == math.inf
    assert juge(SUPPORTS, releve(zones=[zone(90, 95, "Support")])).manque == 2.5
    assert juge(SUPPORTS, releve(zones=[zone(97, 98.5, "Support")])).manque == 0.75
    assert juge(SUPPORTS, releve()).manque == math.inf
    # De plusieurs courbes hors de portée, la plus proche parle.
    deux = {**BANDES, "achat": {"courbes": ["Loin", "Près"]}}
    lu = releve(plots=[{"name": "Loin", "values": [80.0]}, {"name": "Près", "values": [96.0]}])
    assert (juge(deux, lu).detail, juge(deux, lu).manque) == ("à 2,0 ATR de Près", 2.0)
    regle = {"genre": "valeur", "achat": {"courbe": "RSI", "test": "<=", "seuil": 30}, "vente": {"courbe": "RSI", "test": ">=", "seuil": 70}}
    rsi = releve(plots=[{"name": "RSI", "values": [48.0]}])
    assert (juge(regle, rsi).manque, juge(regle, rsi, "vente").manque) == (18, 22)


def test_une_regle_recue_est_bornee_et_completee():
    regle = criteres.propre({"genre": "zone", "distance": "3", "approche": 1, "achat": {"mots": "Support, , support ,Support"}, "vente": None, "autre": 1})
    assert regle["distance"] == 3 and regle["approche"] == 3
    assert regle["achat"]["mots"] == ["Support", "support"] and regle["vente"]["mots"] == [] and "autre" not in regle
    # Une zone d'avant ce réglage garde la mémoire de départ ; 0 la coupe.
    assert regle["fenetre"] == 8 and criteres.propre({**regle, "fenetre": 0})["fenetre"] == 0 and criteres.propre({**regle, "fenetre": -4})["fenetre"] == 0
    assert criteres.propre({"genre": "signal", "fenetre": 1e9})["fenetre"] == 200
    assert criteres.propre({"genre": "signal", "fenetre": float("nan")})["fenetre"] == 5
    assert criteres.propre({"genre": "courbe", "place": "ailleurs"})["place"] == "proche_exces"
    assert criteres.propre({"genre": "valeur", "achat": {"test": "!="}})["achat"]["test"] == "<="
    for mauvaise in ({}, None, {"genre": "magie"}, []):
        with pytest.raises(ValueError):
            criteres.propre(mauvaise)
