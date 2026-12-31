"""Le scanner entier : le vrai moteur, le vrai lien avec le broker, face au faux terminal."""

import asyncio
import base64
import json
import time

import pytest

from serveur import reglages_scan
from serveur.broker import PasConnecte, Refus
from serveur.moteur import Moteur, Panne
from serveur.scanner import REPOS_S, Place, Scanner
from serveur.synchro import Synchro

from .conftest import DEMO
from .test_broker import attend
from .test_moteur import WASM, module_compile  # noqa: F401 - une fixture

pytestmark = pytest.mark.skipif(not WASM.exists(), reason="moteur non compilé")

# Une zone fixe et une condition toujours vraie : le résultat attendu se calcule de tête.
FIXE = '''//@version=6
indicator("Fixe", overlay = true)
haut = input.float(1.0, "Haut")
if barstate.islast
    box.new(bar_index - 5, haut, bar_index, haut - 0.01, text = "Mon support")
alertcondition(true, "Toujours", "x")
'''


def indicateur(source=FIXE, cle="fixe", **reste):
    return {
        "id": cle, "nom": "Fixe", "source": source, "reglages": {}, "criteres": [
            {"id": f"{cle}z", "nom": "Zone", "poids": 60, "regle": {"genre": "zone", "distance": 0.5, "approche": 100, "achat": {"mots": ["support"]}}},
            {"id": f"{cle}s", "nom": "Signal", "poids": 40, "regle": {"genre": "signal", "achat": {"noms": ["Toujours"]}}},
        ], **reste,
    }


@pytest.fixture
async def monde(broker, tmp_path, module_compile):  # noqa: F811
    """Un scanner branché sur le broker ; `cree(fabrique)` en ouvre un autre sur les mêmes données."""
    ouverts, synchro = [], Synchro(tmp_path / "synchro.db", "essai")

    def cree(fabrique=lambda bougies: Moteur(WASM, module_compile, bougies)):
        scanner = Scanner(tmp_path, broker, synchro, fabrique)
        scanner.demarre()
        ouverts.append(scanner)
        return scanner

    yield cree
    for scanner in ouverts:
        await scanner.arrete()


async def etat_quand(scanner, condition, delai=20.0):
    """Ce que la page reçoit, dès que cette condition est remplie."""
    fin = time.monotonic() + delai
    while not condition(etat := await scanner.etat()):
        assert time.monotonic() < fin, "trop long"
        await asyncio.sleep(0.05)
    return etat


async def pret(scanner):
    return await etat_quand(scanner, lambda e: e["total"] and e["faits"] == e["total"], 40)


def ligne(etat, actif, unite="1h"):
    return next(li for li in etat["lignes"] if (li["actif"], li["unite"]) == (actif, unite))


# --- quand calculer --------------------------------------------------------------------------------

H = 3600
OUVERTURE = 1_796_212_800


def place(calcule, forme=True, unite="1h", tick=None, **reste):
    p = Place("i", "EURUSD", unite, {"close_time": (OUVERTURE + H) * 1000 - 1, "forming": forme}, calcule, **reste)
    p.tick = tick or int(calcule)
    return p


def test_ce_qui_n_a_jamais_ete_calcule_passe_d_abord():
    assert Place("i", "EURUSD", "1h").urgence(OUVERTURE, False, 60, None) == (0, 0.0)


@pytest.mark.parametrize(
    "secondes,visite,bouge,attendu",
    [
        (30, True, True, None),  # à peine calculée
        (61, True, True, 2),  # la bougie en cours se suit quand la page est ouverte
        (61, False, True, None),  # personne ne regarde : seules les clôtures comptent
        (61, True, False, None),  # le prix n'a pas bougé
        (1800 + REPOS_S - 1, False, True, None),
        (1800 + REPOS_S, False, False, 1),  # la bougie est fermée et ne sera plus corrigée
    ],
)
def test_la_bougie_en_cours_puis_sa_cloture(secondes, visite, bouge, attendu):
    debut = OUVERTURE + 1800  # au milieu de la bougie
    maintenant = debut + secondes
    p = place(debut)
    urgence = p.urgence(maintenant, visite, 60, int(maintenant) if bouge else p.tick)
    assert (urgence and urgence[0]) == attendu


def test_marche_ferme_rien_ne_se_recalcule_puis_tout_reprend():
    vendredi = OUVERTURE + H + REPOS_S + 5
    p = place(vendredi, forme=False)
    assert p.urgence(vendredi + 40 * H, True, 60, p.tick) is None
    # Le marché rouvre : la prochaine bougie fermée se calcule après sa clôture, pas avant.
    assert p.urgence(OUVERTURE + 2 * H + REPOS_S - 1, False, 60, p.tick + 10) is None
    assert p.urgence(OUVERTURE + 2 * H + REPOS_S, False, 60, p.tick + 10)[0] == 1


def test_un_echec_se_reessaie_de_moins_en_moins_souvent():
    attentes = []
    for rates in range(1, 7):
        p = Place("i", "EURUSD", "1h", rates=rates, rate_a=OUVERTURE)
        attentes.append(next(s for s in range(1, 2000) if p.urgence(OUVERTURE + s, False, 60, None)))
    assert attentes == [10, 30, 90, 270, 600, 600]


# --- calcul ----------------------------------------------------------------------------------------


async def test_une_premiere_visite_scanne_les_paires_du_broker(monde, tmp_path):
    scanner = monde()
    await asyncio.sleep(0.2)
    assert not (tmp_path / "scanner.json").exists()  # tant que personne n'ouvre la page, rien ne tourne
    premier = await scanner.etat()
    assert [li["actif"] for li in premier["lignes"]] == ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
    assert premier["total"] == 12 and not premier["lignes"][0]["pret"]
    assert premier["lignes"][0]["achat"]["criteres"][0]["etat"] == "attente"
    assert (tmp_path / "scanner.json").stat().st_mode & 0o077 == 0
    etat = await pret(scanner)
    assert etat["marche"] and etat["connecte"] and etat["en_ligne"] and etat["moteur"] and not etat["panne"] and etat["manquantes"] == []
    for li in etat["lignes"]:
        assert li["pret"] and li["erreur"] == "" and time.time() * 1000 - li["calcule_ms"] < 60_000
        for sens in ("achat", "vente"):
            criteres = li[sens]["criteres"]
            assert [c["nom"] for c in criteres] == ["Divergence RSI avec excès", "Zone de support ou résistance", "Order block ou breaker"]
            assert all(c["etat"] in ("valide", "formation", "approche", "manquant") and c["detail"] for c in criteres)
            assert li[sens]["note"] == pytest.approx(sum(c["poids"] * c["credit"] for c in criteres), abs=0.6)
    assert ligne(etat, "USDJPY")["titre"] == "US Dollar vs Yen" and len(ligne(etat, "USDJPY")["prix"].split(".")[1]) == 3


async def test_les_notes_suivent_le_prix_sans_recalcul(monde, broker, terminal):
    scanner = monde()
    scanner.regle({"actifs": ["EURUSD"], "indicateurs": [indicateur()]})
    etat = await pret(scanner)
    avant = ligne(etat, "EURUSD")
    assert [c["etat"] for c in avant["achat"]["criteres"]] == ["approche", "valide"] and avant["vente"]["criteres"] == []
    calcule = scanner._places["fixe", "EURUSD", "1h"].calcule
    terminal.forces["EURUSD"] = 0.995
    apres = ligne(await etat_quand(scanner, lambda e: ligne(e, "EURUSD")["prix"] == "0.99500"), "EURUSD")
    assert apres["achat"]["note"] == 100 and apres["achat"]["criteres"][0]["detail"] == "dans « Mon support »"
    assert scanner._places["fixe", "EURUSD", "1h"].calcule == calcule


CADRES = '''//@version=6
indicator("Cadres", overlay = true)
if barstate.islast
    box.new(bar_index - 30, 1.6, bar_index, 1.4, text = "Haut")
    box.new(bar_index - 30, 0.7, bar_index, 0.5, text = "Bas")
'''


def cadres(**regle):
    """Un seul critère : une zone de vente loin au-dessus du prix, une d'achat loin en dessous."""
    zone = {"genre": "zone", "distance": 0, "approche": 0, "achat": {"mots": ["Bas"]}, "vente": {"mots": ["Haut"]}, **regle}
    return {"actifs": ["EURUSD"], "indicateurs": [{**indicateur(CADRES), "criteres": [{"id": "z", "nom": "Zone", "poids": 60, "regle": zone}]}]}


async def test_une_zone_quittee_reste_validee(monde, terminal):
    terminal.forces["EURUSD"] = 1.5
    scanner = monde()
    scanner.regle(cadres())
    dedans = ligne(await pret(scanner), "EURUSD")
    assert dedans["vente"]["criteres"][0]["detail"] == "dans « Haut »" and dedans["meilleur"] == "vente"
    terminal.forces["EURUSD"] = 1.2
    dehors = ligne(await etat_quand(scanner, lambda e: ligne(e, "EURUSD")["prix"] == "1.20000"), "EURUSD")
    assert dehors["vente"]["note"] == 100 and dehors["achat"]["note"] == 0 and dehors["meilleur"] == "vente"
    assert dehors["vente"]["criteres"][0]["detail"].endswith("ATR de « Haut », touchée sur la bougie en cours")


async def test_a_note_egale_la_page_recoit_le_sens_le_plus_proche(monde, terminal):
    scanner = monde()
    scanner.regle(cadres(fenetre=0))
    li = ligne(await pret(scanner), "EURUSD")
    assert li["achat"]["note"] == li["vente"]["note"] == 0 and li["meilleur"] == "vente"  # 0,3 au-dessus, 0,4 en dessous
    terminal.forces["EURUSD"] = 0.9
    li = ligne(await etat_quand(scanner, lambda e: ligne(e, "EURUSD")["prix"] == "0.90000"), "EURUSD")
    assert li["achat"]["note"] == li["vente"]["note"] == 0 and li["meilleur"] == "achat"
    # Les bougies passées ne viennent que si une zone doit s'en souvenir.
    assert not scanner._places["fixe", "EURUSD", "1h"].releve["ranges"]
    scanner.regle(cadres(fenetre=8))
    await pret(scanner)
    assert scanner._places["fixe", "EURUSD", "1h"].releve["ranges"]


async def test_un_changement_ne_recalcule_que_ce_qu_il_touche(monde):
    scanner = monde()
    config = {"actifs": ["EURUSD", "GBPUSD"], "indicateurs": [indicateur(), indicateur(cle="autre")]}
    scanner.regle(config)
    await pret(scanner)
    avant = {cle: p.releve for cle, p in scanner._places.items()}
    # Un poids, un seuil, un actif de plus : les relevés d'avant servent encore.
    config["indicateurs"][0]["criteres"][0]["poids"] = 10
    config["indicateurs"][0]["criteres"][0]["regle"]["distance"] = 2
    config["actifs"].append("USDJPY")
    scanner.regle(config)
    assert all(scanner._places[cle].releve is releve for cle, releve in avant.items()) and len(scanner._places) == 6
    assert ligne(await pret(scanner), "USDJPY")["pret"]
    # Un réglage du script : seulement cet indicateur.
    config["indicateurs"][0]["reglages"] = {"haut": {"kind": "float", "value": 1.5}}
    scanner.regle(config)
    neuves = {cle for cle, p in scanner._places.items() if p.releve is None}
    assert neuves == {("fixe", a, "1h") for a in ("EURUSD", "GBPUSD", "USDJPY")}
    await pret(scanner)
    assert scanner._places["fixe", "EURUSD", "1h"].releve["zones"][0]["top"] == 1.5


async def test_un_critere_peut_avoir_son_unite_et_un_autre_ne_pas_compter(monde):
    scanner = monde()
    fixe = indicateur()
    fixe["criteres"][0]["unite"] = "4h"
    fixe["criteres"].append({"nom": "Inactif", "actif": False, "poids": 100, "regle": {"genre": "zone", "achat": {"mots": ["rien"]}}})
    scanner.regle({"actifs": ["EURUSD"], "unites": ["15m", "1h"], "indicateurs": [fixe]})
    etat = await pret(scanner)
    assert set(scanner._places) == {("fixe", "EURUSD", "4h"), ("fixe", "EURUSD", "15m"), ("fixe", "EURUSD", "1h")}
    assert [(li["unite"], [c["nom"] for c in li["achat"]["criteres"]]) for li in etat["lignes"]] == [("15m", ["Zone", "Signal"]), ("1h", ["Zone", "Signal"])]
    assert etat["lignes"][0]["achat"]["criteres"][0]["unite"] == "4h" and etat["criteres"] == 2


async def test_un_script_fautif_ou_un_actif_absent_n_empechent_pas_le_reste(monde):
    scanner = monde()
    fautif = indicateur('//@version=6\nindicator("R")\na = array.new_float(0)\nplot(array.get(a, 3))\nalertcondition(true, "Toujours", "x")\n', "fautif")
    scanner.regle({"actifs": ["EURUSD", "ABSENT"], "indicateurs": [fautif, indicateur()]})
    etat = await pret(scanner)
    assert ligne(etat, "ABSENT")["erreur"] == "Ton broker n'a pas ce symbole."
    etats = [c["etat"] for c in ligne(etat, "EURUSD")["achat"]["criteres"]]
    assert etats == ["erreur", "erreur", "approche", "valide"]
    assert ligne(etat, "EURUSD")["achat"]["criteres"][0]["detail"].startswith("le script s'est arrêté : ")


async def test_en_pause_le_scanner_rend_sa_memoire(monde):
    scanner = monde()
    config = {"actifs": ["EURUSD"], "indicateurs": [indicateur()]}
    scanner.regle(config)
    await pret(scanner)
    assert scanner._poste.moteur is not None and scanner._poste.memoire > 0
    scanner.regle({**config, "marche": False})
    await attend(lambda: scanner._poste.moteur is None)
    etat = await scanner.etat()
    assert etat["marche"] is False and ligne(etat, "EURUSD")["pret"]  # les dernières notes restent
    scanner.regle({**config, "actifs": ["GBPUSD"], "marche": True})
    assert ligne(await pret(scanner), "GBPUSD")["pret"]


async def test_un_moteur_qui_s_arrete_est_relance(monde, module_compile):  # noqa: F811
    crees = []

    class Fragile(Moteur):
        """Le premier s'arrête à son premier calcul."""

        def demande(self, question):
            if question["op"] == "scan" and self is crees[0]:
                raise Panne("mémoire épuisée")
            return super().demande(question)

    def fabrique(bougies):
        crees.append(Fragile(WASM, module_compile, bougies))
        return crees[-1]

    scanner = monde(fabrique)
    scanner.regle({"actifs": ["EURUSD", "GBPUSD"], "indicateurs": [indicateur()]})
    rate = ligne(await etat_quand(scanner, lambda e: ligne(e, "GBPUSD")["pret"]), "EURUSD")["achat"]["criteres"][0]
    assert (rate["etat"], rate["detail"]) == ("erreur", "Le moteur s'est arrêté sur cet indicateur.") and len(crees) == 2
    scanner._places["fixe", "EURUSD", "1h"].rate_a -= 10  # sans attendre le délai avant de réessayer
    await etat_quand(scanner, lambda e: ligne(e, "EURUSD")["achat"]["criteres"][0]["etat"] == "approche")


async def test_une_coupure_garde_les_notes_un_autre_compte_les_efface(monde, broker, terminal):
    scanner = monde()
    scanner.regle({"actifs": ["EURUSD"], "indicateurs": [indicateur()]})
    await pret(scanner)
    ancien = scanner._places["fixe", "EURUSD", "1h"].releve
    await broker.deconnexion()
    hors = await scanner.etat()
    assert hors["connecte"] is False and ligne(hors, "EURUSD")["pret"]
    await broker.connexion(12345678, "motdepasse", DEMO, "demo")
    await asyncio.sleep(0.5)
    assert scanner._places["fixe", "EURUSD", "1h"].releve is ancien and (await scanner.etat())["connecte"]
    await broker.deconnexion()
    terminal.login = 87654321
    await broker.connexion(87654321, "motdepasse", DEMO, "demo")
    await attend(lambda: scanner._places["fixe", "EURUSD", "1h"].releve is not ancien)
    assert ligne(await pret(scanner), "EURUSD")["pret"]


async def test_un_long_tableau_laisse_passer_les_autres_et_reste_d_un_seul_tenant(monde, broker):
    scanner = monde()
    await broker.deconnexion()
    noms = [f"ACTIF{i}" for i in range(100)]
    scanner.regle({"actifs": noms, "indicateurs": [indicateur()]})
    lecture = asyncio.create_task(scanner.etat())
    await asyncio.sleep(0)
    assert not lecture.done()
    # Les réglages changent au milieu : cette lecture finit avec les anciens, la suivante a les nouveaux.
    scanner.regle({"actifs": ["EURUSD"], "indicateurs": [indicateur(cle="autre")]})
    avant, apres = await lecture, await scanner.etat()
    assert [li["actif"] for li in avant["lignes"]] == noms and (avant["total"], avant["criteres"]) == (100, 2)
    assert [li["actif"] for li in apres["lignes"]] == ["EURUSD"] and apres["total"] == 1


async def test_les_notes_survivent_a_un_redemarrage_de_la_configuration(monde):
    scanner = monde()
    scanner.regle({"actifs": ["EURUSD"], "unites": ["4h"], "indicateurs": [indicateur()]})
    await scanner.arrete()
    assert monde().config == scanner.config


# --- scripts et atelier ----------------------------------------------------------------------------


MIEN = "script." + "a" * 32


def enregistre(scanner, source, fiche=MIEN, nom="Mon script"):
    """Ce que la synchronisation reçoit quand un script est enregistré dans Pine Studio."""
    connue = scanner.synchro.base.execute("SELECT tag FROM fiche WHERE name = ?", (fiche,)).fetchone()
    contenu = json.dumps({"id": fiche.partition(".")[2], "name": nom, "source": source}).encode()
    rendu = scanner.synchro.repond("send", {"device": "pc", "changes": [{
        "seq": 1, "name": fiche, "tag": connue and connue[0], "record": {
            "schema_version": 1, "revision": 1, "origin_device": "pc", "modified_ms": 5, "payload": base64.b64encode(contenu).decode(),
        },
    }]})[1]
    assert rendu["saved"], rendu


async def config_quand(scanner, condition):
    """L'indicateur du scanner et son lien avec Pine Studio, dès que cette condition est remplie."""
    fin = time.monotonic() + 10
    while True:
        scanner._reveil.set()
        await asyncio.sleep(0.02)
        page = scanner.config_page()
        suivi, seul = page["suivis"].get("fixe"), page["config"]["indicateurs"][0]
        if condition(seul, suivi):
            return seul, suivi
        assert time.monotonic() < fin, f"trop long : {suivi}"


async def test_un_indicateur_suit_son_script_de_pine_studio(monde):
    scanner = monde()
    enregistre(scanner, FIXE)
    enregistre(scanner, "[]", "layout.x")
    scanner.synchro.base.execute("INSERT INTO fiche VALUES ('script.abime', 1, 1, 'pc', 5, ?, 3)", (b"pas du json",))
    reglages = {"haut": {"kind": "float", "value": 1.05}}
    page = scanner.regle({"actifs": ["EURUSD"], "indicateurs": [indicateur(origine=MIEN, reglages=reglages)]})
    assert page["scripts"] == [{"fiche": MIEN, "nom": "Mon script"}]
    assert page["suivis"] == {"fixe": {"nom": "Mon script", "etat": "pareil", "erreur": ""}}
    vieille = page["config"]
    note = ligne(await pret(scanner), "EURUSD")["achat"]["criteres"][0]
    assert note["etat"] == "approche"

    # Modifié et enregistré dans Pine Studio : le scanner prend la nouvelle version, avec les mêmes réglages.
    deux = FIXE.replace("haut, bar_index, haut - 0.01", "haut + 1, bar_index, haut - 1")
    assert deux != FIXE
    enregistre(scanner, deux)
    seul, suivi = await config_quand(scanner, lambda i, s: i["source"] == deux)
    assert suivi["etat"] == "pareil" and seul["reglages"] == reglages and abs(seul["version_ms"] / 1000 - time.time()) < 20
    await etat_quand(scanner, lambda e: ligne(e, "EURUSD")["achat"]["criteres"][0]["etat"] == "valide")
    # Une page ouverte avant cela enregistre la sienne : elle ne ramène pas l'ancien code.
    vieille["bougies"] = 600
    assert scanner.regle(vieille)["config"]["indicateurs"][0] == seul

    # Une version qui ne tourne pas : celle d'avant reste, et la page dit pourquoi.
    enregistre(scanner, FIXE + "plot(inconnu)\n")
    seul, suivi = await config_quand(scanner, lambda _, s: s["erreur"])
    assert seul["source"] == deux and suivi["etat"] == "change" and suivi["erreur"].startswith("ligne 7 : ")
    enregistre(scanner, FIXE)
    assert (await config_quand(scanner, lambda i, s: i["source"] == FIXE))[1]["erreur"] == ""

    # Effacé de Pine Studio : le scanner garde sa copie.
    scanner.synchro.repond("send", {"device": "pc", "changes": [{"seq": 1, "name": MIEN, "op": "delete"}]})
    assert (await config_quand(scanner, lambda _, s: s["etat"] == "absent"))[0]["source"] == FIXE


async def test_sans_le_suivre_rien_ne_change_sans_l_accord_de_l_utilisateur(monde):
    scanner = monde()
    enregistre(scanner, FIXE)
    scanner.regle({"actifs": [], "indicateurs": [indicateur(origine=MIEN, suit=False)]})
    enregistre(scanner, FIXE + "// deux\n")
    seul, suivi = await config_quand(scanner, lambda _, s: scanner._vus == scanner.synchro.rang)
    assert seul["source"] == FIXE and suivi == {"nom": "Mon script", "etat": "change", "erreur": ""}
    config = scanner.config_page()["config"]
    config["indicateurs"][0]["suit"] = True
    scanner.regle(config)
    await config_quand(scanner, lambda i, _: i["source"].endswith("// deux\n"))


async def test_un_script_colle_se_relie_au_meme_script_de_pine_studio(monde):
    scanner = monde()
    # Collé depuis Windows, puis enregistré plus tard dans Pine Studio.
    scanner.regle({"actifs": [], "indicateurs": [indicateur(FIXE.replace("\n", "  \r\n"))]})
    enregistre(scanner, FIXE + "// un autre\n", "script.b")
    await config_quand(scanner, lambda *_: scanner._vus == scanner.synchro.rang)
    assert scanner.config["indicateurs"][0]["origine"] == ""
    enregistre(scanner, FIXE)
    seul, _ = await config_quand(scanner, lambda i, _: i["origine"] and i["source"] == FIXE)
    assert seul["origine"] == MIEN


async def test_un_reglage_peut_dependre_d_un_autre(monde):
    scanner = monde()
    source = """//@version=6
indicator("Lié")
filtre = input.bool(false, "Filtrer")
force = input.int(3, "Force", active = filtre)
depart = input.time(timestamp("2026-01-01"), "Depuis")
plot(force)
"""
    def lus(d):
        return {i["label"]: (i["active"], i["dependent"], i["time"]) for i in d["inputs"]}

    assert lus(await scanner.decrit(source)) == {"Filtrer": (True, False, False), "Force": (False, True, False), "Depuis": (True, False, True)}
    assert lus(await scanner.decrit(source, {"filtre": {"kind": "bool", "value": True}}))["Force"] == (True, True, False)


async def test_l_atelier_essaie_un_script_sans_l_ajouter(monde, broker):
    scanner = monde()
    scanner.regle({"actifs": [], "indicateurs": []})
    lu = await scanner.decrit(FIXE)
    assert lu["title"] == "Fixe" and [i["id"] for i in lu["inputs"]] == ["haut"] and lu["conditions"] == ["Toujours"]
    regles = [c["regle"] for c in indicateur()["criteres"]]
    vu = await scanner.apercu(FIXE, {"haut": {"kind": "float", "value": 1.05}}, "EURUSD", "4h", regles)
    assert vu["erreur"] is None and [(z["texte"], z["haut"], z["sens"]) for z in vu["zones"]] == [("Mon support", 1.05, ["achat"])]
    assert vu["avis"][0]["achat"]["etat"] == "approche" and vu["avis"][1]["achat"]["etat"] == "valide" and "vente" not in vu["avis"][0]
    assert vu["signaux"] == [{"nom": "Toujours", "ages": [0, 1, 2]}] and vu["en_cours"]
    casse = await scanner.apercu('//@version=6\nindicator("X")\nplot(inconnu)\n', {}, "EURUSD", "1h", regles)
    assert "inconnu" in casse["erreur"] and casse["avis"] == [{}, {}]
    with pytest.raises(Refus, match="symbole"):
        await scanner.apercu(FIXE, {}, "ABSENT", "1h", [])
    with pytest.raises(Refus, match="Unité"):
        await scanner.apercu(FIXE, {}, "EURUSD", "7m", [])
    await broker.deconnexion()
    with pytest.raises(PasConnecte):
        await scanner.apercu(FIXE, {}, "EURUSD", "1h", [])


# --- configuration ---------------------------------------------------------------------------------


def test_la_configuration_recue_est_verifiee():
    propre = reglages_scan.propre({"actifs": ["EURUSD", " EURUSD ", ""], "unites": ["1h", "7m", "4h"], "bougies": 9, "partiel": 400, "indicateurs": [indicateur(), indicateur()]})
    assert (propre["actifs"], propre["unites"], propre["bougies"], propre["partiel"]) == (["EURUSD"], ["1h", "4h"], 300, 100)
    # Deux fois le même numéro : le second en change, sans quoi leurs résultats se mélangeraient.
    numeros = [i["id"] for i in propre["indicateurs"]] + [c["id"] for i in propre["indicateurs"] for c in i["criteres"]]
    assert len(set(numeros)) == 6 and numeros[0] == "fixe"
    assert reglages_scan.propre(json.loads(json.dumps(propre))) == propre
    for mauvaise, motif in [
        ([], "pas une configuration"), ({"unites": ["7m"]}, "unité"), ({"actifs": [f"A{i}" for i in range(201)]}, "200"),
        ({"indicateurs": [{"nom": "Vide"}]}, "« Vide » n'a pas de script"), ({"indicateurs": [indicateur()] * 13}, "12 indicateurs"),
        ({"indicateurs": [indicateur("x" * 500_001)]}, "trop long"),
        ({"indicateurs": [{**indicateur(), "criteres": [{"regle": {"genre": "magie"}}]}]}, "genre inconnu"),
        ({"indicateurs": [{**indicateur(), "criteres": [{"unite": "7m", "regle": {"genre": "zone"}}]}]}, "Unité de temps inconnue"),
    ]:
        with pytest.raises(ValueError, match=motif):
            reglages_scan.propre(mauvaise)


def test_un_modele_suit_le_site_et_un_script_colle_reste_tel_quel():
    modele = reglages_scan.propre({"indicateurs": [{"modele": "bollinger", "nom": "B"}]})["indicateurs"][0]
    colle = reglages_scan.propre({"indicateurs": [{"modele": "bollinger", "source": FIXE}]})["indicateurs"][0]
    assert (modele["modele"], modele["source"]) == ("bollinger", "") and (colle["modele"], colle["source"]) == ("", FIXE)
    with pytest.raises(ValueError):
        reglages_scan.propre({"indicateurs": [{"modele": "../app"}]})


def test_un_reglage_illisible_est_ignore():
    lus = {
        "a": {"kind": "int", "value": 21}, "b": {"kind": "color", "value": 0xFF0000FF}, "c": {"kind": "string", "value": ""},
        "d": {"kind": "float", "value": 1.5}, "e": {"kind": "bool", "value": False}, "f": {"kind": "source", "value": "hl2"},
    }
    faux = {
        "g": {"kind": "int", "value": 1 << 70}, "h": {"kind": "color", "value": -1}, "i": {"kind": "float", "value": float("nan")},
        "j": {"kind": "magie", "value": 1}, "k": 12, "l": {"kind": "int"},
    }
    assert reglages_scan.reglages_propres({**lus, **faux}) == lus


def test_les_paires_se_retrouvent_sous_le_nom_du_broker():
    symboles = dict.fromkeys(["EURUSD+", "EURUSD.raw", "GBPUSD", "XAUUSD.micro.pro", "BTCUSD"], {})
    assert reglages_scan.actifs_de_depart(symboles) == ["EURUSD+", "GBPUSD"]


def test_un_fichier_abime_ne_bloque_pas_le_demarrage(tmp_path):
    fichier = tmp_path / "scanner.json"
    assert reglages_scan.lit(fichier) is None
    fichier.write_text("{pas du json")
    assert reglages_scan.lit(fichier) is None
    reglages_scan.ecrit(fichier, reglages_scan.neuve())
    assert [i["modele"] for i in reglages_scan.lit(fichier)["indicateurs"]] == ["divergence_rsi", "supports_resistances", "order_blocks"]
