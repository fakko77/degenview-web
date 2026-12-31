"""Le backtest du scanner : à une date passée, il doit dire ce qu'il aurait dit ce jour-là, et rien de la suite."""

import asyncio
import random
import threading
import time
from itertools import groupby

import pytest

from serveur import modeles
from serveur import replay as backtest
from serveur.broker import MINUTES, PLIAGE, PRESSEE, PasConnecte, Refus
from serveur.moteur import Moteur, Panne
from serveur.replay import AVANCE, Archive, fin_de, fond

from .faux_terminal import decalage
from .test_broker import attend
from .test_moteur import DEPART, WASM, module_compile  # noqa: F401 - une fixture
from .test_scanner import indicateur, ligne, monde  # noqa: F401 - une fixture

pytestmark = pytest.mark.skipif(not WASM.exists(), reason="moteur non compilé")

JOUR = 86400
# Un script qui regarde aussi au-dessus de son unité, de la façon la plus indiscrète que Pine permette.
AU_DESSUS = '''//@version=6
indicator("Au-dessus", overlay = true)
[ho, hh, hl, hc] = request.security(syminfo.tickerid, "240", [open, high, low, close], lookahead = barmerge.lookahead_on)
jour = request.security(syminfo.tickerid, "D", close, lookahead = barmerge.lookahead_on)
semaine = request.security(syminfo.tickerid, "W", high)
deux = request.security(syminfo.tickerid, "120", ta.rsi(close, 14))
plot(ho, "Ouverture 4h")
plot(hh, "Haut 4h")
plot(hl, "Bas 4h")
plot(hc, "Clôture 4h")
plot(jour, "Jour")
plot(semaine, "Semaine")
plot(deux, "RSI 2h")
if barstate.islast
    box.new(bar_index - 10, hh, bar_index, hl, text = "Bougie de 4h")
'''


class Histoire:
    """Un marché tiré au sort, de minute en minute, fermé le week-end, dont toutes les bougies viennent des
    mêmes prix : on sait donc à quoi ressemblait chacune à n'importe quel instant."""

    def __init__(self, jours=80, graine=7, base=5):
        self.fin = DEPART + decalage(DEPART)
        hasard, prix, self.base, self.fines, self.lectures = random.Random(graine), 1.1, base, [], 0
        for t in range(self.fin - jours * JOUR, self.fin, base * 60):
            if (t // JOUR + 4) % 7 in (0, 6):  # samedi, dimanche
                continue
            points = [prix := prix * (1 + hasard.gauss(0, 0.00025)) for _ in range(4)]
            self.fines.append((t, points[0], max(points), min(points), points[-1], hasard.randrange(1, 50), 0))

    def bougies(self, unite, jusqua):
        """Celles qu'un broker montrait à cette heure-là, la dernière encore en cours."""
        lues = [b for b in self.fines if b[0] < jusqua]
        if unite == "MN1":
            raise NotImplementedError
        duree = (MINUTES.get(unite) or PLIAGE[unite][1]) * 60
        recul = 4 * JOUR if unite == "W1" else 0  # les semaines de MetaTrader s'ouvrent le dimanche
        return [fond(debut, g) for debut, g in groupby(lues, lambda b: b[0] - (b[0] + recul) % duree)] if duree > self.base * 60 else lues

    def entre(self, nom, unite, de, a):
        """Ce que le broker répond aujourd'hui : l'histoire entière."""
        self.lectures += 1
        return [b for b in self.bougies(unite, self.fin + 1) if de <= b[0] <= a]


def en_place(moteur, histoire):
    moteur.demande({"op": "markets", "symbols": [{"name": "EURUSD", "path": "Forex\\EURUSD", "base": "EUR", "currency": "USD", "digits": 5, "tick_size": 1e-5}]})
    assert moteur.demande({"op": "clock", "hours": [b[0] for b in histoire.bougies("H1", histoire.fin)], "tick": None, "now_ms": DEPART * 1000})["found"]
    return moteur


@pytest.fixture(scope="module")
def histoire():
    return Histoire()


@pytest.fixture
def passe(histoire, module_compile):  # noqa: F811
    """Le moteur du backtest, avec son archive, face à un broker qui connaît déjà la suite."""
    archive = Archive(histoire.entre, lambda: histoire.fin)
    return en_place(Moteur(WASM, module_compile, lambda n, u, c, depuis, jusqua: archive.bougies(n, u, c, depuis, jusqua)), histoire)


def ce_jour_la(histoire, module_compile, t):  # noqa: F811
    """Un moteur en direct chez un broker dont l'histoire s'arrête à cet instant."""
    def bougies(nom, unite, nombre, depuis):
        lues = histoire.bougies(unite, t + decalage(t))
        return [b for b in lues if b[0] >= depuis] if depuis else lues[-nombre:]

    return en_place(Moteur(WASM, module_compile, bougies, lambda: t), histoire)


def releve(moteur, source, unite="1h", **reste):
    lu = moteur.demande({"op": "scan", "symbol": "EURUSD", "timeframe": unite, "bars": 400, "recent": 100, "forming": True, "trial": {"source": source}, **reste})["scan"]
    assert lu["data"] == "ready" and lu["error"] is None and lu["missing"] == []
    return {c: sorted(v, key=repr) if isinstance(v, list) and c != "ranges" else v for c, v in lu.items()}


# Une clôture de 4 h, une d'une heure, une de 5 minutes au milieu de tout, et un lundi matin.
INSTANTS = [-3 * JOUR, -3 * JOUR - 3 * 3600, -7 * JOUR - 3600 - 25 * 60, -30 * JOUR + 35 * 60, -9 * JOUR + 7200 + 600]


@pytest.mark.parametrize("source", [AU_DESSUS, modeles.source("divergence_rsi"), modeles.source("order_blocks")], ids=["au-dessus", "divergence", "order blocks"])
def test_une_date_passee_ne_sait_rien_de_la_suite(histoire, passe, module_compile, source):  # noqa: F811
    for ecart in INSTANTS:
        t = DEPART + ecart
        vrai = ce_jour_la(histoire, module_compile, t)
        for unite in ("15m", "1h", "4h"):
            attendu = releve(vrai, source, unite, now_ms=(t + 60) * 1000)
            assert releve(passe, source, unite, now_ms=DEPART * 1000, past_ms=t * 1000) == attendu, (ecart, unite)


def test_avancer_et_reculer_donnent_le_meme_releve_qu_y_aller_directement(histoire, passe, module_compile):  # noqa: F811
    source = modeles.source("order_blocks")
    passe.demande({"op": "watch", "scripts": {"s": {"source": source}, "h": {"source": AU_DESSUS}}, "places": [["s", "EURUSD", "1h"], ["h", "EURUSD", "1h"]]})
    debut = DEPART - 20 * JOUR
    heures = [debut + h * 3600 for h in [0, 1, 2, 3, 4, 5, 30, 31, 29, 3, 4, 200, 201, 202, 0]]
    for t in heures:
        for nom, script in (("s", source), ("h", AU_DESSUS)):
            question = {"op": "scan", "symbol": "EURUSD", "timeframe": "1h", "bars": 400, "recent": 100, "forming": True, "now_ms": 0, "past_ms": t * 1000}
            garde = passe.demande({**question, "script": nom, "keep": True})["scan"]
            vrai = ce_jour_la(histoire, module_compile, t).demande({**question, "past_ms": None, "now_ms": (t + 60) * 1000, "bars": garde["bars"], "trial": {"source": script}})["scan"]
            for lu in (garde, vrai):
                for c in ("zones", "signals", "lines", "labels"):
                    lu[c].sort(key=repr)
                if nom == "h":
                    # Comme en direct, ce que ce script a vu bouger reste tel qu'il l'a vu : on compare la dernière bougie.
                    lu["zones"] = [z for z in lu["zones"] if z["ended"] == 0]
                    lu["plots"] = [(c["name"], c["values"][0]) for c in lu["plots"]]
            assert garde == vrai, (t, nom)


def test_l_archive_ne_relit_pas_ce_qu_elle_a(histoire):
    archive, avant = Archive(histoire.entre, lambda: histoire.fin), histoire.lectures
    t = histoire.fin - 40 * JOUR
    for heure in range(200):
        jusqua = t + heure * 3600
        depuis = jusqua - 3 * 3600 if heure else None
        attendues = [b[:6] for b in histoire.bougies("H1", jusqua)][-300:]
        assert archive.bougies("EURUSD", "H1", 300, depuis, jusqua) == [b for b in attendues if b[0] >= (depuis or 0)]
    assert histoire.lectures - avant == 1
    # Une unité pliée, une bougie en cours refaite, une date hors de ce qui est lu.
    milieu = histoire.fin - 6 * JOUR + 5 * 3600 + 20 * 60
    for unite, combien in (("H2", 50), ("H4", 50), ("D1", 20), ("W1", 5)):
        assert archive.bougies("EURUSD", unite, combien, None, milieu) == [b[:6] for b in histoire.bougies(unite, milieu)][-combien:]
    assert histoire.lectures - avant < 12


@pytest.mark.parametrize("unite", ["M5", "M15", "M30"])
def test_depasser_ce_qui_est_lu_d_avance_ne_double_aucune_bougie(histoire, unite):
    duree = MINUTES[unite] * 60
    debut = (histoire.fin - 6 * JOUR) // JOUR * JOUR + 12 * 3600 - AVANCE * duree
    # Là où finit la première lecture : un jeudi à midi.
    bord = debut + AVANCE * duree
    assert any(b[0] == bord for b in histoire.fines)
    chemins = {
        "un saut": [debut, bord + 5 * duree],
        "pas à pas": [debut, *range(bord - 2 * duree, bord + 4 * duree, duree)],
        "au milieu d'une bougie": [debut, bord - 60, bord + 60, bord + duree + 60],
        "deux sauts": [debut - AVANCE * duree // 2, debut, bord + duree],
    }
    for nom, dates in chemins.items():
        archive = Archive(histoire.entre, lambda: histoire.fin)
        for jusqua in dates:
            attendues = [b[:6] for b in histoire.bougies(unite, jusqua - jusqua % 300)][-300:]
            lues = archive.bougies("EURUSD", unite, 300, None, jusqua - jusqua % 300)
            assert lues == attendues, (nom, jusqua)


def test_une_bougie_a_peine_fermee_se_relit(histoire):
    maintenant = histoire.fin - 7 * JOUR
    archive = Archive(lambda n, u, de, a: [b for b in histoire.entre(n, u, de, a) if b[0] < maintenant], lambda: maintenant)
    avant = histoire.lectures
    for _ in range(2):
        assert archive.bougies("EURUSD", "H1", 100, None, maintenant)[-1][0] == maintenant - 3600
    assert histoire.lectures - avant == 2
    maintenant += 120  # la dernière bougie ne changera plus : elle se garde
    for _ in range(3):
        archive.bougies("EURUSD", "H1", 100, None, maintenant - 120)
    assert histoire.lectures - avant == 3


# --- le tableau ------------------------------------------------------------------------------------

H = 3600
# Un mercredi à midi, il y a quelques semaines : l'histoire d'après existe déjà.
MIDI = int(time.time()) // (7 * JOUR) * 7 * JOUR - 4 * 7 * JOUR + 6 * JOUR + 12 * H
SUIT = '''//@version=6
indicator("Suit", overlay = true)
if barstate.islast
    box.new(bar_index - 5, open, bar_index, open - 0.01, text = "Mon support")
alertcondition(true, "Toujours", "x")
'''


async def tableau(scanner, t, **reste):
    """Le tableau complet à cette date (en secondes UTC)."""
    fin = time.monotonic() + 40
    while True:
        etat = await scanner.replay.etat(t * 1000, reste.pop("neuve", False), reste.get("actif", ""))
        if etat["replay"]["date"] == t * 1000 and etat["faits"] == etat["total"]:
            return etat
        assert time.monotonic() < fin, "trop long"


def prix_a(terminal, nom, t):
    return f"{terminal.prix(nom, t + decalage(t)):.5f}"


async def test_le_tableau_est_celui_de_la_date(monde, terminal):  # noqa: F811
    scanner = monde()
    quatre = indicateur(SUIT, "quatre")
    for critere in quatre["criteres"]:
        critere["unite"] = "4h"
    scanner.regle({"actifs": ["EURUSD", "GBPUSD"], "indicateurs": [indicateur(SUIT), quatre]})
    for t in (MIDI, MIDI + H, MIDI + 2 * H, MIDI - 3 * H):
        etat = await tableau(scanner, t)
        assert etat["replay"] == {"date": t * 1000, "voulue": t * 1000} and etat["marche"] and etat["criteres"] == 4
        for nom in ("EURUSD", "GBPUSD"):
            li = ligne(etat, nom)
            assert li["prix"] == prix_a(terminal, nom, t) and li["pret"] and li["calcule_ms"] == t * 1000
        # La bougie de 4 h alors en cours est refaite : elle s'ouvre où elle s'est vraiment ouverte.
        place = scanner.replay._places["quatre", "EURUSD", "4h"].releve
        serveur = t + decalage(t)
        assert place["forming"] is (serveur % (4 * H) != 0) and f"{place['close']:.5f}" == prix_a(terminal, "EURUSD", t)
        ouverture = (serveur - 1) // (4 * H) * 4 * H - decalage(t)
        assert f"{next(z['top'] for z in place['zones'] if z['ended'] == 0):.5f}" == prix_a(terminal, "EURUSD", ouverture)
    # Pendant ce temps, le direct n'a pas bougé d'un prix.
    vivant = ligne(await scanner.etat(), "EURUSD")
    assert vivant["prix"] != prix_a(terminal, "EURUSD", MIDI)


async def test_un_pas_ne_relit_rien_et_revenir_ne_calcule_rien(monde, terminal):  # noqa: F811
    scanner = monde()
    scanner.regle({"actifs": ["EURUSD", "GBPUSD"], "indicateurs": [indicateur(SUIT)]})
    premier = await tableau(scanner, MIDI)
    lectures = terminal.commandes.count(11)
    for heure in range(1, 6):
        suivant = await tableau(scanner, MIDI + heure * H)
        assert all(p.gardee for p in scanner.replay._places.values())
    assert terminal.commandes.count(11) == lectures and suivant["lignes"] != premier["lignes"]
    calcules = {cle: p.releve for cle, p in scanner.replay._places.items()}
    debut = time.monotonic()
    assert (await tableau(scanner, MIDI))["lignes"] == premier["lignes"] and time.monotonic() - debut < 0.5
    assert all(scanner.replay._places[cle].releve is r for cle, r in calcules.items())


async def test_un_petit_pas_garde_l_ancien_tableau_un_saut_montre_le_nouveau_qui_se_remplit(monde, module_compile):  # noqa: F811
    attente, crees = asyncio.Event(), []
    boucle = asyncio.get_running_loop()

    class Lent(Moteur):
        def demande(self, question):
            if question["op"] == "scan" and question["symbol"] == "GBPUSD" and not attente.is_set():
                asyncio.run_coroutine_threadsafe(attente.wait(), boucle).result(30)
            return super().demande(question)

    def fabrique(bougies):
        crees.append(Lent(WASM, module_compile, bougies))
        return crees[-1]

    scanner = monde(fabrique)
    scanner.regle({"actifs": ["EURUSD", "GBPUSD"], "indicateurs": [indicateur(SUIT)]})
    # Le premier tableau se montre au fur et à mesure, l'actif regardé d'abord.
    etat = await scanner.replay.etat(MIDI * 1000, True, "EURUSD")
    assert (etat["faits"], etat["total"], etat["replay"]["date"]) == (1, 2, MIDI * 1000)
    assert ligne(etat, "EURUSD")["pret"] and not ligne(etat, "GBPUSD")["pret"]
    attente.set()
    await tableau(scanner, MIDI)
    attente.clear()
    # Une bougie de plus : l'ancien reste, entier, avec sa date.
    etat = await scanner.replay.etat((MIDI + H) * 1000, True, "EURUSD")
    assert etat["replay"] == {"date": MIDI * 1000, "voulue": (MIDI + H) * 1000} and etat["faits"] == 1
    assert all(li["pret"] and li["calcule_ms"] == MIDI * 1000 for li in etat["lignes"])
    # Un saut en arrière : le nouveau, même inachevé.
    attente.set()
    await tableau(scanner, MIDI + H)
    attente.clear()
    etat = await scanner.replay.etat((MIDI - 50 * H) * 1000, True, "EURUSD")
    assert etat["replay"]["date"] == (MIDI - 50 * H) * 1000 and not ligne(etat, "GBPUSD")["pret"]
    attente.set()


async def test_plusieurs_moteurs_se_partagent_les_actifs(monde, module_compile, monkeypatch):  # noqa: F811
    monkeypatch.setattr(backtest, "moteurs_de_la_machine", lambda: 3)
    actifs = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
    # Trois calculs doivent se trouver là ensemble pour que le premier d'entre eux avance.
    ensemble, chez, casse = threading.Barrier(3, timeout=30), {}, []

    class Suivi(Moteur):
        def demande(self, question):
            if question["op"] == "scan":
                if not ensemble.broken and len(chez) < 3 and question["symbol"] not in chez:
                    chez[question["symbol"]] = set()
                    ensemble.wait()
                chez.setdefault(question["symbol"], set()).add(self)
                if casse == [question["symbol"]]:
                    casse.clear()
                    raise Panne("plus de mémoire")
            return super().demande(question)

    scanner = monde(lambda bougies: Suivi(WASM, module_compile, bougies))
    scanner.regle({"actifs": actifs, "indicateurs": [indicateur(SUIT)]})
    premier = await tableau(scanner, MIDI)
    assert all(li["pret"] for li in premier["lignes"]) and len(scanner.replay.postes) == 3
    await tableau(scanner, MIDI + H)
    # Chacun garde les siens en vie ; le quatrième actif va chez le premier.
    assert all(p.gardee for p in scanner.replay._places.values()) and [len(chez[a]) for a in actifs] == [1, 1, 1, 1]
    assert chez["XAUUSD"] == chez["EURUSD"] and len(set.union(*chez.values())) == 3
    assert scanner.replay.memoire == sum(p.memoire for p in scanner.replay.postes) > 0
    # L'un s'arrête : un neuf reprend sa part, les autres ne perdent rien.
    casse.append("GBPUSD")
    apres = await tableau(scanner, MIDI + 2 * H)
    assert not casse and all(li["pret"] and li["calcule_ms"] == (MIDI + 2 * H) * 1000 for li in apres["lignes"])
    assert [len(chez[a]) for a in actifs] == [1, 2, 1, 1]
    # Et d'un seul moteur, comme sur une petite machine, le même tableau.
    monkeypatch.setattr(backtest, "moteurs_de_la_machine", lambda: 1)
    seul = monde()
    seul.regle({"actifs": actifs, "indicateurs": [indicateur(SUIT)]})
    assert (await tableau(seul, MIDI))["lignes"] == premier["lignes"] and len(seul.replay.postes) == 1


async def test_un_replay_qui_file_a_quand_meme_des_tableaux(monde):  # noqa: F811
    scanner = monde()
    scanner.regle({"actifs": ["EURUSD", "GBPUSD", "USDJPY"], "indicateurs": [indicateur(SUIT)]})
    await tableau(scanner, MIDI)
    for heure in range(1, 40):
        etat = asyncio.create_task(scanner.replay.etat((MIDI + heure * H) * 1000, True, ""))
        await asyncio.sleep(0.01)
    assert len(scanner.replay._faits) > 2 and (await etat)["replay"]["date"] > MIDI * 1000
    assert ligne(await tableau(scanner, MIDI + 39 * H), "EURUSD")["calcule_ms"] == (MIDI + 39 * H) * 1000


async def test_changer_un_reglage_en_backtest_refait_le_tableau(monde):  # noqa: F811
    scanner = monde()
    config = {"actifs": ["EURUSD"], "indicateurs": [indicateur(), indicateur(cle="autre")]}
    scanner.regle(config)
    avant = await tableau(scanner, MIDI)
    autre = scanner.replay._places["autre", "EURUSD", "1h"].releve
    config["indicateurs"][0]["reglages"] = {"haut": {"kind": "float", "value": 9.0}}
    scanner.regle(config)
    apres = await tableau(scanner, MIDI)
    assert ligne(apres, "EURUSD")["vente"] == ligne(avant, "EURUSD")["vente"]
    assert scanner.replay._places["fixe", "EURUSD", "1h"].releve["zones"][0]["top"] == 9.0
    assert scanner.replay._places["autre", "EURUSD", "1h"].releve is autre
    # L'essai d'un script regarde la même date.
    vu = await scanner.apercu(SUIT, {}, "EURUSD", "1h", [], MIDI * 1000)
    assert f"{vu['prix']:.5f}" == ligne(apres, "EURUSD")["prix"] and not vu["en_cours"]


async def test_le_calendrier_saute_les_fermetures(monde, terminal, broker):  # noqa: F811
    terminal.toujours_ouvert = False
    scanner = monde()
    scanner.regle({"actifs": ["EURUSD"], "indicateurs": [indicateur()]})
    vendredi = MIDI + 2 * JOUR
    minuit = (vendredi + decalage(vendredi)) // JOUR * JOUR + JOUR - decalage(vendredi)  # vendredi, 24 h chez le broker
    lundi = minuit + 2 * JOUR

    async def pas(t, unite, sens):
        return (await scanner.replay.pas(t * 1000, unite, sens, "")) / 1000

    assert await pas(minuit - H, "1h", 1) == minuit and await pas(minuit, "1h", 1) == lundi + H
    assert await pas(lundi + H, "1h", -1) == minuit and await pas(minuit + 30 * H, "1h", 0) == minuit
    assert await pas(MIDI + 700, "15m", 0) == MIDI and await pas(MIDI, "2h", 1) - MIDI in (H, 2 * H)
    assert await pas(minuit, "4h", 1) == lundi + 4 * H
    # Pas plus loin que maintenant.
    maintenant = int(time.time()) * 1000
    assert await scanner.replay.pas(maintenant, "1h", 1, "") == maintenant
    with pytest.raises(Refus, match="Unité"):
        await scanner.replay.pas(MIDI * 1000, "7m", 1, "")
    with pytest.raises(Refus, match="pas encore passée"):
        await scanner.replay.etat(maintenant + 60_000, True, "")
    await broker.deconnexion()
    with pytest.raises(PasConnecte):
        await scanner.replay.pas(MIDI * 1000, "1h", 1, "")


async def test_un_pas_demande_par_une_page_passe_devant_le_scanner(monde, broker, monkeypatch):  # noqa: F811
    scanner, entre, pressees = monde(), broker.entre, []
    scanner.regle({"actifs": ["EURUSD"], "indicateurs": [indicateur()]})

    async def note(*quoi):
        pressees.append(PRESSEE.get())
        return await entre(*quoi)

    monkeypatch.setattr(broker, "entre", note)

    async def pas(page, jours):
        PRESSEE.set(page)
        pressees.clear()
        await scanner.replay.pas(int(time.time() - jours * JOUR) * 1000, "1h", 1, "EURUSD")
        return set(pressees)

    # La lecture part d'un autre fil : elle sait quand même pour qui elle est.
    assert await asyncio.create_task(pas(True, 60)) == {True}
    assert await asyncio.create_task(pas(False, 200)) == {False}


async def test_une_lecture_ratee_ne_se_garde_pas(monde, broker, monkeypatch):  # noqa: F811
    scanner, rate = monde(), {"reste": 2}
    vraie = broker.entre

    async def entre(nom, unite, de, a):
        if nom == "GBPUSD" and rate["reste"]:
            rate["reste"] -= 1
            raise Refus("Le broker n'a pas donné les bougies.")
        return await vraie(nom, unite, de, a)

    monkeypatch.setattr(broker, "entre", entre)
    scanner.regle({"actifs": ["EURUSD", "GBPUSD"], "indicateurs": [indicateur()]})
    etat = await tableau(scanner, MIDI)
    assert ligne(etat, "EURUSD")["achat"]["criteres"][1]["etat"] == "valide"
    assert ligne(etat, "GBPUSD")["achat"]["criteres"][0] | {"id": ""} == {
        "id": "", "nom": "Zone", "poids": 60, "unite": "", "etat": "erreur", "credit": 0, "detail": "Le broker n'a pas donné les bougies.",
    }
    # Une bougie plus loin, il répond.
    assert ligne(await tableau(scanner, MIDI + H), "GBPUSD")["achat"]["criteres"][1]["etat"] == "valide"


async def test_le_direct_cede_la_place_puis_la_reprend(monde, monkeypatch):  # noqa: F811
    scanner = monde()
    scanner._budget = 1
    scanner.regle({"actifs": ["EURUSD"], "indicateurs": [indicateur()]})
    await attend(lambda: scanner._places["fixe", "EURUSD", "1h"].releve)
    await tableau(scanner, MIDI)
    await attend(lambda: scanner._poste.moteur is None)
    assert any(poste.moteur for poste in scanner.replay.postes)
    # Plus personne ne regarde le passé.
    scanner.replay._vu -= 700
    scanner.replay._reveil.set()
    await attend(lambda: not any(poste.moteur for poste in scanner.replay.postes))
    assert not scanner.replay.actif and not scanner.replay._faits and not scanner.replay.archive._bandes


def test_la_fin_d_une_bougie():
    assert fin_de("H4", 0) == 4 * 3600
    assert fin_de("MN1", 1_764_547_200) - 1_764_547_200 == 31 * JOUR  # décembre 2025
