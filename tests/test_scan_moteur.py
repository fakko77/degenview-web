"""Ce que le moteur dit au scanner : les réglages d'un script, ses signaux, ses zones et ses courbes."""

import pytest

from serveur import criteres, modeles, reglages_scan

from .test_moteur import CROISEMENT, WASM, croisements, marche, module_compile  # noqa: F401 - deux sont des fixtures

pytestmark = pytest.mark.skipif(not WASM.exists(), reason="moteur non compilé")

ZONES = '''//@version=6
indicator("Zones", overlay = true)
marge = input.float(0.001, "Marge", minval = 0, step = 0.0005, group = "Taille")
bord = input.string("Haut", "Bord", options = ["Haut", "Bas"])
if barstate.islast
    box.new(bar_index - 10, close + marge, bar_index, close - marge, text = "Au prix", bgcolor = color.new(#00AA88, 50), border_color = na)
    box.new(bar_index - 30, close + 0.02, bar_index - 7, close + 0.01, text = "Finie", bgcolor = color.new(#AA0000, 50))
    line.new(bar_index - 10, 1.05, bar_index, 1.05, extend = extend.right, color = #123456)
    label.new(bar_index, high, "Ici")
plot(ta.sma(close, 20), "Moyenne")
plotshape(close > open, "Verte", shape.triangleup)
if close > open
    alert("ça monte")
'''


def scan(marche, source=None, script=None, garde=False, moteur=None, **reste):  # noqa: F811
    question = {"op": "scan", "now_ms": int(marche.t * 1000), "symbol": "EURUSD", "timeframe": "1h", "bars": 600, "recent": 300, "forming": True, "keep": garde}
    question |= {"script": script} if script else {"trial": {"source": source, "inputs": reste.pop("inputs", {})}}
    return (moteur or marche.moteur).demande({**question, **reste})["scan"]


def bougies(marche, nombre):  # noqa: F811
    return marche.bougies("EURUSD", "H1", nombre, None)


def test_un_script_dit_ses_reglages_et_ce_qu_il_sait_dire(marche):  # noqa: F811
    lu = marche.moteur.demande({"op": "describe", "source": ZONES})
    assert (lu["title"], lu["overlay"], lu["errors"], lu["alerts"]) == ("Zones", True, [], True)
    marge, bord = lu["inputs"]
    assert (marge["id"], marge["label"], marge["default"], marge["group"], marge["min"], marge["step"]) == ("marge", "Marge", {"kind": "float", "value": 0.001}, "Taille", 0, 0.0005)
    assert [o["value"] for o in bord["options"]] == ["Haut", "Bas"]
    assert lu["plots"] == ["Moyenne"] and lu["shapes"] == ["Verte"]
    assert marche.moteur.demande({"op": "describe", "source": CROISEMENT})["conditions"] == ["Hausse"]
    fautif = marche.moteur.demande({"op": "describe", "source": '//@version=6\nindicator("X")\nplot(inconnu)\n'})
    assert fautif["errors"][0]["line"] == 3 and "inconnu" in fautif["errors"][0]["message"]


def test_les_signaux_et_les_courbes_sont_ceux_d_un_calcul_a_part(marche):  # noqa: F811
    lu = scan(marche, CROISEMENT, inputs={"longueur": {"kind": "int", "value": 10}})
    vraies = bougies(marche, 600)
    assert lu["data"] == "ready" and lu["error"] is None and lu["bars"] == 600
    assert lu["close"] == vraies[-1][4] and lu["ranges"][3] == [vraies[-4][2], vraies[-4][3], vraies[-4][4]]
    ages = next(s["ages"] for s in lu["signals"] if s["name"] == "Hausse")
    attendus = {len(vraies) - 1 - i for i, b in enumerate(vraies) if b[0] in croisements(vraies, 10)}
    assert ages == sorted(a for a in attendus if a <= 300) and len(ages) > 3
    moyenne = lu["plots"][0]["values"]
    assert moyenne[5] == pytest.approx(sum(b[4] for b in vraies[-15:-5]) / 10)


def test_les_zones_lignes_et_etiquettes_du_graphique(marche):  # noqa: F811
    lu = scan(marche, ZONES)
    prix = lu["close"]
    vivante = next(z for z in lu["zones"] if z["text"] == "Au prix")
    assert (vivante["top"], vivante["bottom"]) == (pytest.approx(prix + 0.001), pytest.approx(prix - 0.001))
    assert vivante["ended"] == 0 and vivante["from"] == 10 and vivante["fill"].startswith("00AA88") and vivante["border"] is None
    assert next(z for z in lu["zones"] if z["text"] == "Finie")["ended"] == 7
    assert [(ligne["price"], ligne["color"][:6], ligne["ended"]) for ligne in lu["lines"]] == [(1.05, "123456", 0)]
    assert [(e["text"], e["age"]) for e in lu["labels"]] == [("Ici", 0)]
    assert {(s["kind"], s["name"]) for s in lu["signals"]} == {("shape", "Verte"), ("alert", "ça monte")}
    # Seulement ce qui est demandé.
    court = scan(marche, ZONES, only=["zones"])
    assert court["zones"] and not (court["signals"] or court["plots"] or court["lines"] or court["labels"])


def dernier_contact(vraies, zone, sens):
    """L'âge du dernier contact avec une zone où le prix est entré du bon côté, en suivant les bougies une à une."""
    trouve, venu_de = None, ""
    for age in range(zone["from"], -1, -1):
        _, _, haut, bas = vraies[len(vraies) - 1 - age][:4]
        if bas > zone["top"]:
            venu_de = "achat"
        elif haut < zone["bottom"]:
            venu_de = "vente"
        elif venu_de == sens:
            trouve = age
    return trouve


CADRES = '''//@version=6
indicator("Cadres", overlay = true, max_boxes_count = 200)
if barstate.islast
    for i = 1 to 60
        box.new(bar_index - i * 3, close[i * 3] + 0.0002 * (i % 5) + 0.000003, bar_index, close[i * 3] - 0.000003, text = "Zone")
'''


def test_le_dernier_contact_avec_une_zone_est_celui_des_bougies(marche):  # noqa: F811
    regle = criteres.propre({"genre": "zone", "camp": "position", "fenetre": 8})
    touchees, epargnees = {"achat": 0, "vente": 0}, {"achat": 0, "vente": 0}
    for _ in range(12):
        marche.t += 3 * 3600 + 1400  # à chaque fois une autre bougie en cours, plus ou moins avancée
        for en_cours in (True, False):
            lu, vraies = scan(marche, CADRES, forming=en_cours, only=sorted(criteres.parties(regle))), bougies(marche, 600)
            vraies = vraies if en_cours else vraies[:-1]
            assert lu["forming"] == en_cours and lu["ranges"][0] == list(vraies[-1][2:5])
            for sens, zones in criteres.zones_du_critere(regle, lu).items():
                assert len(zones) == 60
                for zone in zones:
                    age = dernier_contact(vraies, zone, sens)
                    depuis = None if age is None else age - en_cours
                    attendu = depuis if depuis is not None and depuis < 8 else None
                    assert zone["touchee"] == attendu, (sens, zone)
                    (epargnees if attendu is None else touchees)[sens] += 1
    assert min(*touchees.values(), *epargnees.values()) > 50, (touchees, epargnees)


def visites_suivies(vraies, zone, sens):
    """Les visites d'une zone par le bon côté, en suivant les bougies une à une depuis sa naissance : pour chacune,
    l'âge de sa dernière bougie, et celui de la dernière qui a touché le milieu."""
    visites, venu, dedans = [], False, False
    for age in range(zone["from"], -1, -1):
        _, _, haut, bas = vraies[len(vraies) - 1 - age][:4]
        cote = "achat" if bas > zone["top"] else "vente" if haut < zone["bottom"] else ""
        if cote:
            visites, venu, dedans = visites if cote == sens else [], cote == sens, False
        elif venu:
            milieu = (zone["top"] + zone["bottom"]) / 2
            visites = visites if dedans else [*visites, (age, None)]
            touche = bas <= milieu + 1e-9 if sens == "achat" else haut >= milieu - 1e-9  # souvent un cours exact
            visites[-1], dedans = (age, age if touche else visites[-1][1]), True
    return visites


def test_le_milieu_d_une_zone_deja_touche_est_celui_des_bougies(marche):  # noqa: F811
    vues = {}
    for _ in range(12):
        marche.t += 3 * 3600 + 1400
        for en_cours in (True, False):
            lu, vraies = scan(marche, CADRES, forming=en_cours, only=["history", "zones"]), bougies(marche, 600)
            vraies = vraies if en_cours else vraies[:-1]
            for milieu in ("avant", "jamais"):
                regle = criteres.propre({"genre": "zone", "camp": "position", "fenetre": 8, "milieu": milieu})
                assert criteres.parties(regle) == {"history", "zones"}
                for sens, zones in criteres.zones_du_critere(regle, lu).items():
                    assert len(zones) == 60
                    for zone in zones:
                        visites = visites_suivies(vraies, zone, sens)
                        if milieu == "avant" and visites and visites[-1][0] - en_cours < 8:
                            visites.pop()  # celle d'où part le set-up
                        attendu = next((touche - en_cours for _, touche in reversed(visites) if touche is not None), None)
                        assert zone["entamee"] == attendu, (milieu, sens, zone)
                        cas = milieu, sens, attendu is None
                        vues[cas] = vues.get(cas, 0) + 1
    assert len(vues) == 8 and min(vues.values()) > 50, vues


def test_toutes_les_bougies_du_calcul_seulement_si_elles_servent(marche):  # noqa: F811
    vraies = [list(b[2:5]) for b in reversed(bougies(marche, 600))]
    assert scan(marche, CADRES, only=["zones"])["ranges"] == []
    assert scan(marche, CADRES, only=["plots", "zones"])["ranges"] == vraies[:301]
    assert scan(marche, CADRES, only=["history", "zones"])["ranges"] == vraies
    scripts = {"c": {"source": CADRES, "inputs": {}}}
    marche.moteur.demande({"op": "watch", "scripts": scripts, "places": [["c", "EURUSD", "1h"]]})
    for _ in range(3):  # un script gardé en vie les donne aussi, les nouvelles comprises
        lu = scan(marche, script="c", garde=True, only=["history", "zones"])
        assert lu["ranges"] == [list(b[2:5]) for b in reversed(bougies(marche, lu["bars"]))]
        marche.t += 5 * 3600


def test_un_script_garde_en_vie_dit_la_meme_chose_qu_un_script_neuf(marche):  # noqa: F811
    divergence = modeles.source("divergence_rsi")
    scripts = {"d": {"source": divergence, "inputs": {}}, "z": {"source": modeles.source("order_blocks"), "inputs": {}}}
    marche.moteur.demande({"op": "watch", "scripts": scripts, "places": [["d", "EURUSD", "1h"], ["z", "EURUSD", "1h"]]})

    def trie(lu):
        return {c: sorted(v, key=repr) if isinstance(v, list) and c != "ranges" else v for c, v in lu.items()}

    vus = set()
    for tour in range(60):
        marche.t += 1500  # tantôt au milieu d'une bougie, tantôt après une clôture
        for nom, script in scripts.items():
            garde = scan(marche, script=nom, garde=True)
            neuf = scan(marche, script["source"], bars=garde["bars"])
            assert trie(garde) == trie(neuf), (tour, nom)
            vus |= {s["name"] for s in garde["signals"] if s["ages"][0] < 3}
    assert any("OB" in v for v in vus), "la simulation doit contenir des signaux"
    assert marche.moteur.demande({"op": "watch", "scripts": scripts, "places": [["z", "EURUSD", "1h"]]}) == {"kept": 1}
    # Un script modifié repart de zéro.
    scripts["z"] = {"source": scripts["z"]["source"], "inputs": {"combien": {"kind": "int", "value": 2}}}
    assert marche.moteur.demande({"op": "watch", "scripts": scripts, "places": [["z", "EURUSD", "1h"]]}) == {"kept": 0}


def test_la_bougie_en_cours_propose_et_la_cloture_dispose(marche):  # noqa: F811
    source = '//@version=6\nindicator("T")\nalertcondition(close > open and barstate.isconfirmed, "Verte", "x")\n'
    marche.t += 3600 - marche.t % 3600 + 1800
    marche.faux.forces["EURUSD"] = 9.0  # bien au-dessus de l'ouverture
    lu = scan(marche, source)
    assert lu["forming"] and lu["close"] == 9.0 and lu["signals"][0]["ages"][0] == 0
    marche.faux.forces["EURUSD"] = 0.5
    assert 0 not in scan(marche, source)["signals"][0]["ages"]
    ferme = scan(marche, source, forming=False)
    assert not ferme["forming"] and ferme["close_time"] < marche.t * 1000 and ferme["close"] != 0.5


def test_un_script_qui_s_arrete_le_dit_et_une_serie_absente_aussi(marche):  # noqa: F811
    arrete = scan(marche, '//@version=6\nindicator("R")\na = array.new_float(0)\nplot(array.get(a, 3))\n')
    assert isinstance(arrete["error"], str) and arrete["error"]
    autre = scan(marche, '//@version=6\nindicator("S")\nplot(request.security("FX:GBPUSD", "60", close, ignore_invalid_symbol=true))\n')
    assert autre["missing"] == ["FX:GBPUSD (1h)"]
    assert "Unknown script" in scan(marche, script="inconnu")["error"]


@pytest.mark.parametrize("cle", [m[0] for m in modeles.MODELES])
def test_chaque_indicateur_fourni_tourne_et_porte_les_noms_de_ses_criteres(marche, cle):  # noqa: F811
    source = modeles.source(cle)
    lu = marche.moteur.demande({"op": "describe", "source": source})
    assert lu["errors"] == [] and lu["inputs"]
    modele = next(m for m in modeles.catalogue() if m["cle"] == cle)
    connus = set(lu["conditions"]) | set(lu["shapes"]) | set(lu["plots"])
    for actif in ("EURUSD", "XAUUSD"):
        releve = scan(marche, source, symbol=actif, bars=1500)
        assert releve["error"] is None and releve["missing"] == [] and releve["atr"]
        for critere in reglages_scan.propre({"indicateurs": [reglages_scan.du_modele(modele)]})["indicateurs"][0]["criteres"]:
            regle = critere["regle"]
            for sens in criteres.SENS:
                cote = regle[sens]
                noms = cote.get("noms", []) + cote.get("formation", []) + cote.get("courbes", []) + ([cote["courbe"]] if "courbe" in cote else [])
                assert set(noms) <= connus, critere["nom"]
                avis = criteres.juge(regle, sens, releve, releve["close"], 0.5)
                assert avis and avis.detail and 0 <= avis.credit <= 1
            if regle["genre"] == "zone":
                assert any(criteres.zones_du_critere(regle, releve).values()), f"{cle} ne dessine rien sur {actif}"


def test_la_divergence_se_dit_en_formation_avant_d_etre_confirmee(marche):  # noqa: F811
    """L'indicateur fourni ne fait pas attendre : presque chaque divergence confirmée s'est d'abord formée."""
    sans_exces = {"avecExces": {"kind": "bool", "value": False}}
    lu = scan(marche, modeles.source("divergence_rsi"), bars=1500, inputs=sans_exces, recent=500)
    ages = {s["name"]: s["ages"] for s in lu["signals"]}
    confirmees = [(sens, a) for sens in ("haussière", "baissière") for a in ages.get(f"Divergence {sens}", [])]
    precedees = [1 for sens, a in confirmees if a + 1 in ages[f"Divergence {sens} en formation"]]
    assert len(confirmees) >= 5 and len(precedees) >= 0.8 * len(confirmees)
