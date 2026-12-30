"""Le moteur d'alertes, sur des mois de bougies simulées, face à un calcul indépendant."""

import time
from pathlib import Path

import pytest

from serveur.broker import MINUTES, PLIAGE, plie
from serveur.moteur import Moteur

from .faux_terminal import SYMBOLES, FauxTerminal, decalage

WASM = Path(__file__).resolve().parent.parent / "moteur" / "alertes.wasm"
pytestmark = pytest.mark.skipif(not WASM.exists(), reason="moteur non compilé")
# Un mercredi, loin d'un changement d'heure.
DEPART = 1_796_212_800


class Marche:
    """Un broker dont on règle l'heure."""

    def __init__(self, dossier, depart=DEPART):
        self.t = float(depart)
        self.faux = FauxTerminal(toujours_ouvert=False)
        self.faux.maintenant = lambda: self.t + decalage(self.t)
        self.dossier, self.demandes = dossier, []
        self.moteur = self.neuf()

    def neuf(self):
        m = Moteur(WASM, self.dossier, self.bougies, lambda: self.t)
        m.demande({"op": "markets", "symbols": [
            {"name": n, "path": c, "base": n[:3], "currency": n[3:6], "digits": d, "tick_size": 10.0**-d}
            for n, (_, d, c, _, _) in SYMBOLES.items()]})
        heures = [b[0] for b in self.bougies("EURUSD", "H1", 9000, None)]
        horloge = m.demande({"op": "clock", "hours": heures, "tick": None, "now_ms": int(self.t * 1000)})
        assert horloge["clock"] == "ny-close" and horloge["found"], horloge
        return m

    def bougies(self, nom, unite, nombre, depuis):
        self.demandes.append((nom, unite, nombre, depuis))
        if unite in PLIAGE:
            source, minutes = PLIAGE[unite]
            fines = self.bougies(nom, source, nombre * minutes // MINUTES[source], None)
            return [b for b in plie(fines, minutes * 60) if depuis is None or b[0] >= depuis]
        fin = int(self.faux.maintenant())
        etendue = int(nombre * MINUTES[unite] * 60 * 1.5) + 7 * 86400
        lignes = self.faux.bougies(nom, MINUTES[unite], depuis or max(fin - etendue, 0), fin)
        return lignes if depuis else lignes[-nombre:]

    def alertes(self, *alertes, moteur=None):
        (moteur or self.moteur).demande(
            {"op": "alerts", "alerts": [{"alert": a, "since_ms": int(self.t * 1000)} for a in alertes]}
        )

    def passe(self, moteur=None, reprise=None):
        ms = int(self.t * 1000)
        return (moteur or self.moteur).demande({"op": "pass", "now_ms": ms, "as_of_ms": ms, "resumed_ms": reprise})


def alerte(source, selecteur="anyAlertCall", frequence="oncePerBarClose", numero=1, symbole="EURUSD", unite="30m", **reste):
    return {"id": numero, "script_name": "Essai", "source": source, "inputs": reste.pop("inputs", {}), "symbol_key": f"MT5:{symbole}",
            "timeframe": unite, "state": "active", "source_hash": "", "created_at_ms": 0, "chart_id": 1,
            "snapshot": {"selector": selecteur, "frequency": frequence, "name": "Mon alerte", **reste}}


CROISEMENT = '''//@version=6
indicator("Croisement", overlay=true)
longueur = input.int(20, "Longueur")
moyenne = ta.sma(close, longueur)
hausse = ta.crossover(close, moyenne)
plot(moyenne)
alertcondition(hausse, "Hausse", "{{ticker}} {{interval}} à {{close}}")
'''


def croisements(bougies, longueur=20):
    clotures = [b[4] for b in bougies]
    sma = [None] * (longueur - 1) + [sum(clotures[i - longueur + 1 : i + 1]) / longueur for i in range(longueur - 1, len(clotures))]
    return {bougies[i][0] for i in range(longueur, len(bougies)) if clotures[i] > sma[i] and clotures[i - 1] <= sma[i - 1]}


@pytest.fixture(scope="session")
def module_compile(tmp_path_factory):
    """Où le moteur garde sa version compilée : une seule compilation pour tous les tests."""
    return tmp_path_factory.mktemp("moteur")


@pytest.fixture
def marche(module_compile):
    return Marche(module_compile)


def suit(marche, heures, pas=45):
    """Fait passer le temps comme le serveur : une passe toutes les `pas` secondes près des clôtures."""
    signaux, fin = [], marche.t + heures * 3600
    while marche.t < fin:
        reste = 1800 - marche.t % 1800
        marche.t += pas if reste < 60 or reste > 1700 else min(reste - 40, 240)
        signaux += marche.passe()["fired"]
    return signaux


def test_les_signaux_d_un_script_sont_exactement_ceux_attendus(marche):
    site = CROISEMENT.index("alertcondition(")
    marche.alertes(alerte(CROISEMENT, {"condition": site}))
    debut = marche.faux.maintenant()
    assert marche.passe()["fired"] == []  # l'histoire ne prévient pas
    signaux = suit(marche, 60)
    bougies = marche.faux.bougies("EURUSD", 30, int(debut) - 60 * 86400, int(marche.faux.maintenant()))
    fermees = [b for b in bougies if b[0] + 1800 <= marche.faux.maintenant()]
    attendus = {t for t in croisements(fermees) if t + 1800 > debut}
    recus = [s["time"] // 1000 + decalage(s["time"] / 1000) for s in signaux]
    assert len(attendus) >= 3, "la simulation doit contenir des signaux"
    assert sorted(recus) == sorted(attendus) and len(set(recus)) == len(recus)
    premier = signaux[0]
    cloture = next(b[4] for b in bougies if b[0] == recus[0])
    assert premier["message"] == f"EURUSD 30 à {cloture:g}" and premier["name"] == "Mon alerte" and premier["confirmed"]


def test_les_reglages_du_script_comptent(marche):
    site = CROISEMENT.index("alertcondition(")
    regle = alerte(CROISEMENT, {"condition": site}, inputs={"longueur": {"kind": "int", "value": 5}})
    marche.alertes(regle)
    marche.passe()
    debut = marche.faux.maintenant()
    signaux = suit(marche, 30)
    bougies = marche.faux.bougies("EURUSD", 30, int(debut) - 30 * 86400, int(marche.faux.maintenant()))
    fermees = [b for b in bougies if b[0] + 1800 <= marche.faux.maintenant()]
    attendus = {t for t in croisements(fermees, 5) if t + 1800 > debut}
    assert {s["time"] // 1000 + decalage(s["time"] / 1000) for s in signaux} == attendus and attendus


H4 = '''//@version=6
indicator("Biais H4")
fermee = request.security(syminfo.tickerid, "240", close[1], lookahead=barmerge.lookahead_on)
if barstate.isconfirmed
    alert(str.tostring(fermee, "0.00000") + "|" + str.tostring(close, "0.00000"), alert.freq_once_per_bar_close)
'''


def test_une_autre_unite_de_temps_donne_la_vraie_bougie_h4(marche):
    marche.alertes(alerte(H4))
    marche.passe()
    signaux = suit(marche, 26)
    assert len(signaux) in (51, 52)
    h4 = {b[0]: b[4] for b in marche.faux.bougies("EURUSD", 240, int(marche.faux.maintenant()) - 20 * 86400, int(marche.faux.maintenant()))}
    m30 = {b[0]: b[4] for b in marche.faux.bougies("EURUSD", 30, int(marche.faux.maintenant()) - 3 * 86400, int(marche.faux.maintenant()))}
    for s in signaux:
        ouverture = s["time"] // 1000 + decalage(s["time"] / 1000)
        fermee, cloture = map(float, s["message"].split("|"))
        assert fermee == pytest.approx(h4[ouverture - ouverture % 14400 - 14400]), s
        assert cloture == pytest.approx(m30[ouverture])


def test_un_redemarrage_autour_d_une_cloture_ne_perd_rien_et_ne_double_rien(marche):
    source = '//@version=6\nindicator("T")\nif barstate.isconfirmed\n    alert("clôture", alert.freq_once_per_bar_close)\n'
    marche.alertes(alerte(source))
    marche.t += 1800 - marche.t % 1800 - 30
    marche.passe()
    derniere = int(marche.t * 1000)
    marche.t += 90  # la bougie se ferme pendant l'arrêt
    nouveau = marche.neuf()
    nouveau.demande({"op": "alerts", "alerts": [{"alert": alerte(source), "since_ms": 0}]})
    premier = marche.passe(nouveau, derniere)["fired"]
    assert [s["message"] for s in premier] == ["clôture"]
    marche.t += 30
    assert marche.passe(nouveau, derniere)["fired"] == []
    # Après un long arrêt, les vieilles clôtures ne préviennent plus.
    marche.t += 7200
    tardif = marche.neuf()
    tardif.demande({"op": "alerts", "alerts": [{"alert": alerte(source), "since_ms": 0}]})
    assert marche.passe(tardif, derniere)["fired"] == []


def test_une_seule_fois_et_chaque_bougie(marche):
    source = '//@version=6\nindicator("T")\nalertcondition(true, "Toujours", "x")\n'
    site = source.index("alertcondition(")
    marche.alertes(
        alerte(source, {"condition": site}, "onlyOnce", 1), alerte(source, {"condition": site}, "oncePerBar", 2),
        alerte(source, {"condition": site}, "oncePerBarClose", 3),
    )
    marche.passe()
    signaux = suit(marche, 2)
    par = {n: [s for s in signaux if s["id"] == n] for n in (1, 2, 3)}
    assert all(s["only_once"] for s in par[1])
    assert len({s["claim"] for s in par[2]}) == 5 and len({s["claim"] for s in par[3]}) in (4, 5)


def test_un_script_fautif_est_explique_et_n_arrete_pas_les_autres(marche):
    bon = '//@version=6\nindicator("T")\nif barstate.isconfirmed\n    alert("ok", alert.freq_once_per_bar_close)\n'
    v5 = CROISEMENT.replace("version=6", "version=5")
    marche.alertes(
        alerte("//@version=6\nindicator('X')\nplot(inconnu)\n", numero=1), alerte(bon, numero=2), alerte(v5, numero=3),
        {**alerte(bon, numero=4), "symbol_key": "BINANCE:BTCUSDT"},
        alerte('//@version=6\nindicator("S")\nx = request.security("FX:GBPUSD", "60", close)\nplot(x)\n', numero=5),
        alerte('//@version=6\nindicator("R")\na = array.new_float(0)\nplot(array.get(a, 3))\n', numero=6),
    )
    rapport = marche.passe()
    etats = {e["id"]: e for e in rapport["status"]}
    assert "inconnu" in etats[1]["error"] and etats[2]["error"] is None and etats[2]["data"] == "ready"
    assert etats[3]["error"], "un script v5 doit être refusé avec un message"
    assert etats[4]["data"] == "market" and etats[5]["missing"] == ["FX:GBPUSD (1h)"] and etats[6]["error"]
    print("\n".join(str(e) for e in etats.values()))
    assert len([s for s in suit(marche, 2) if s["id"] == 2]) in (4, 5)


def test_les_passes_ne_relisent_que_la_fin_et_restent_rapides(marche):
    paires = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
    site = CROISEMENT.index("alertcondition(")
    marche.alertes(*[alerte(CROISEMENT, {"condition": site}, numero=i, symbole=s) for i, s in enumerate(paires)])
    t = time.perf_counter()
    marche.passe()
    premiere = time.perf_counter() - t
    marche.demandes.clear()
    t = time.perf_counter()
    for _ in range(20):
        marche.t += 2
        marche.passe()
    suivantes = (time.perf_counter() - t) / 20
    print(f"première passe {premiere:.2f} s, suivantes {suivantes * 1000:.1f} ms")
    assert all(d[3] is not None for d in marche.demandes) and suivantes < 0.3


# Corrections de Pine apportées par DegenView 0.6.0-rc.62 : un moteur recompilé doit les garder.
ENTETE = '//@version=6\nindicator("T")\n'
ALERTE_R = 'if barstate.isconfirmed\n    alert(str.tostring(r), alert.freq_once_per_bar_close)\n'
H4_PRECEDENTE = 'request.security(syminfo.tickerid, "240", close[1], lookahead=barmerge.lookahead_on)'


@pytest.mark.parametrize(("corps", "erreur"), [
    ("int n = na\nint x = nz(n, 1.5)\nr = x\n", "float"),
    ("r = ta.sma(close, 5, bidon=1)\n", "bidon"),
], ids=["nz_rend_un_float", "argument_inconnu"])
def test_les_erreurs_de_script_sont_signalees(marche, corps, erreur):
    marche.alertes(alerte(ENTETE + corps + ALERTE_R))
    assert erreur in marche.passe()["status"][0]["error"]


@pytest.mark.parametrize(("corps", "attendu"), [
    ("nz(source, replacement) => 42\nr = nz(source=close, replacement=0)\n", "42"),
    ('f(int k) =>\n    float v = close * k\n    request.security(syminfo.tickerid, "240", v[1], lookahead=barmerge.lookahead_on)\n'
     f"r = f(1) - {H4_PRECEDENTE}\n", "0"),
    ('var a = array.from(0)\nx = request.security(syminfo.tickerid, "30", array.push(a, 1))\nr = array.size(a) > 1\n', "true"),
], ids=["fonction_du_script_avant_l_integree", "request_security_dans_une_fonction", "request_security_modifie_le_tableau"])
def test_les_corrections_de_calcul_sont_la(marche, corps, attendu):
    marche.alertes(alerte(ENTETE + corps + ALERTE_R))
    assert marche.passe()["status"][0]["error"] is None
    signaux = suit(marche, 1)
    assert signaux and signaux[-1]["message"] == attendu
