import asyncio
import struct
import time

import pytest

from serveur import broker as module
from serveur.broker import Broker, PasConnecte, Refus, decode, echelle, plie
from serveur.terminal_web import Annuaire, MauvaisServeur, annonce, candidats, hote_de

from .conftest import DEMO
from .faux_terminal import FauxTerminal


async def attend(condition, delai=10.0):
    fin = time.monotonic() + delai
    while not condition():
        assert time.monotonic() < fin, "trop long"
        await asyncio.sleep(0.05)


async def test_un_mauvais_mot_de_passe_est_dit_clairement(terminal):
    b = Broker()
    with pytest.raises(Refus, match="refusé la connexion"):
        await b.connexion(12345678, "faux", DEMO, "demo")
    assert not b.connecte and not b.etat()["online"]
    with pytest.raises(PasConnecte):
        await b.bougies("EURUSD", "M30", 10)


@pytest.mark.parametrize("unite,duree", [("M1", 60), ("M5", 300), ("M30", 1800), ("H1", 3600), ("H2", 7200), ("H4", 14400), ("D1", 86400)])
async def test_les_bougies_sont_celles_du_broker_sans_trou(broker, terminal, unite, duree):
    lues = await broker.bougies("EURUSD", unite, 1200)
    assert len(lues) == 1200
    assert all(b[0] - a[0] == duree for a, b in zip(lues, lues[1:]))
    if unite in module.MINUTES:
        vraies = {l[0]: l for l in terminal.bougies("EURUSD", module.MINUTES[unite], lues[0][0], lues[-1][0])}
        # La dernière vit encore : elle n'est pas comparée.
        assert all(lue[:5] == vraies[lue[0]][:5] for lue in lues[:-1])


async def test_les_deux_formats_de_bougies_sont_reconnus_a_toute_longueur(broker, terminal):
    # 336 octets : 7 bougies courtes ou 6 longues. La bibliothèque seule refuse ces réponses.
    for long in (False, True):
        terminal.long = long
        for nombre in range(1, 50):
            de = 1_790_000_000 - 1_790_000_000 % 1800
            lignes = terminal.bougies("EURUSD", 30, de, de + (nombre - 1) * 1800)
            forme = "<i4dqiq" if long else "<i4dqi"
            corps = b"".join(struct.pack(forme, *l, *([7] if long else [])) for l in lignes)
            lues = decode(corps, de, de + nombre * 1800)
            assert [l[:6] for l in lues] == [l[:6] for l in lignes], (long, nombre)
            assert all(l[6] == (7 if long else 0) for l in lues)
    with pytest.raises(Refus):
        decode(b"\x00" * 50, 0, 10)


async def test_une_reponse_plafonnee_ne_laisse_pas_de_trou(broker, terminal):
    terminal.plafond = 300
    lues = await broker.bougies("GBPUSD", "M30", 2500)
    assert len(lues) == 2500 and all(b[0] - a[0] == 1800 for a, b in zip(lues, lues[1:]))


async def test_les_bougies_anciennes_se_demandent_par_leur_heure(broker):
    recentes = await broker.bougies("EURUSD", "M30", 500)
    anciennes = await broker.bougies("EURUSD", "M30", 500, recentes[0][0] - 1)
    assert len(anciennes) == 500 and anciennes[-1][0] == recentes[0][0] - 1800


async def test_le_prix_suit_les_ticks_et_la_derniere_bougie_aussi(broker, terminal):
    await broker.bougies("EURUSD", "M30", 10)
    assert await broker.suit("EURUSD")
    terminal.forces["EURUSD"] = 1.23456
    await attend(lambda: broker.prix.get("EURUSD") and broker.prix["EURUSD"].bid == 1.23456)
    serie = broker._series[("EURUSD", "M30")].bougies[-1]
    assert serie[4] == 1.23456 and serie[2] >= 1.23456
    temps, prix = await broker.tick("EURUSD")
    assert prix == 1.23456 and abs(temps - terminal.maintenant()) < 5
    assert not await broker.suit("INCONNU")


@pytest.mark.parametrize("unite", ["M30", "H2", "D1"])
async def test_le_scanner_lit_les_memes_bougies_sans_rien_garder(broker, unite):
    lues = await broker.parcourt("GBPUSD", unite, 700)
    assert ("GBPUSD", unite) not in broker._series and len(lues) == 700
    suite = await broker.parcourt("GBPUSD", unite, 700, lues[-5][0])
    assert [b[0] for b in suite] == [b[0] for b in lues[-5:]] and suite[:-1] == lues[-5:-1]
    # La dernière vit encore : elle n'est pas comparée.
    assert (await broker.bougies("GBPUSD", unite, 700))[:-1] == lues[:-1]
    assert await broker.parcourt("INCONNU", unite, 10) == []


async def test_le_scanner_ecoute_les_prix_a_travers_une_coupure(broker, terminal):
    await broker.ecoute_les_prix({"XAUUSD", "INCONNU"})
    assert broker._ecoutes == set()  # aucune bougie lue : l'échelle de ses ticks n'est pas connue
    await broker.parcourt("XAUUSD", "H1", 50)
    await broker.ecoute_les_prix({"XAUUSD"})
    terminal.forces["XAUUSD"] = 2700.55
    await attend(lambda: broker.prix.get("XAUUSD") and broker.prix["XAUUSD"].bid == 2700.55)
    avant = broker.client
    await terminal.coupe()
    await attend(lambda: broker.en_ligne and broker.client is not avant, 15)
    terminal.forces["XAUUSD"] = 2600.25
    await attend(lambda: broker.prix["XAUUSD"].bid == 2600.25)


async def test_une_coupure_se_repare_toute_seule(broker, terminal):
    await broker.suit("EURUSD")
    avant = broker.client
    await terminal.coupe()
    await attend(lambda: not broker.en_ligne)
    assert broker.connecte  # le compte reste connu pendant la coupure
    await attend(lambda: broker.en_ligne and broker.client is not avant, 15)
    terminal.forces["EURUSD"] = 1.2
    await attend(lambda: broker.prix.get("EURUSD") and broker.prix["EURUSD"].bid == 1.2)


async def test_aucun_ordre_ne_peut_partir(broker, terminal):
    await broker.bougies("EURUSD", "M30", 100)
    await broker.suit("EURUSD")
    assert set(terminal.commandes) <= module.LECTURE_SEULE
    for interdite in (12, 24, 30, 39):  # ordre, mot de passe, ouverture de compte
        with pytest.raises(Exception):
            await broker.client.transport.send_command(interdite, b"")
    await asyncio.sleep(0.2)
    assert not {12, 24, 30, 39} & set(terminal.commandes)


async def test_le_serveur_se_presente_sous_son_nom(broker, terminal):
    entetes = {n.lower(): v for n, v in terminal.entetes[-1].items()}
    assert entetes["user-agent"].startswith("DegenView-Web/") and "metatrader" not in entetes["origin"]


def test_l_echelle_des_ticks_en_points():
    assert echelle(110059, 1.1, 5) == pytest.approx(1.10059)
    assert echelle(1.10059, 1.1, 5) == 1.10059
    assert echelle(265012, 2650, 2) == pytest.approx(2650.12)


def test_le_pliage_garde_les_extremes():
    fines = [(i * 60, 1.0 + i, 2.0 + i, 0.5 + i, 1.5 + i, 10, 1) for i in range(5)]
    assert plie(fines, 180) == [(0, 1.0, 4.0, 0.5, 3.5, 30, 3), (180, 4.0, 6.0, 3.5, 5.5, 20, 2)]


# --- adresse du terminal web -----------------------------------------------------------------------


def test_l_annonce_exige_le_nom_exact():
    page = '<script>window.__terminal_params = {"trade_server": "VantageInternational-Demo"}</script>'
    assert annonce(page, "VantageInternational-Demo")
    assert not annonce(page, "VantageInternational-Live")
    assert not annonce("VantageInternational-Demo", "VantageInternational-Demo")


def test_les_adresses_collees():
    assert hote_de("https://demo.vtgmt5web.com/terminal?x=1") == "demo.vtgmt5web.com"
    assert "demo.vtgmt5web.com" in candidats(DEMO)
    assert candidats("AutreBroker-Demo") == []
    for mauvaise in ("http://demo.vtgmt5web.com", "https://moi:x@site.com", "https://127.0.0.1/terminal", "https://localhost"):
        with pytest.raises(MauvaisServeur):
            hote_de(mauvaise)


async def test_le_mot_de_passe_ne_part_pas_vers_un_autre_serveur(tmp_path, monkeypatch):
    import httpx

    faux = FauxTerminal(serveur="AutreBroker-Demo")
    port = await faux.demarre()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    async with httpx.AsyncClient() as client:
        annuaire = Annuaire(tmp_path / "t.json", client)
        vrai = annuaire.client.get
        monkeypatch.setattr(annuaire.client, "get", lambda url, **k: vrai(f"http://127.0.0.1:{port}/terminal"))
        with pytest.raises(MauvaisServeur):
            await annuaire.trouve(DEMO, "https://terminal.exemple.com/terminal")
        assert not (tmp_path / "t.json").exists()
    assert faux.commandes == []
    await faux.arrete()
