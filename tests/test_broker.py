import asyncio
import struct
import time

import pytest

from serveur import broker as module
from serveur.broker import PRESSEE, Broker, Guichet, PasConnecte, Refus, decode, echelle, plie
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


def test_une_vieille_bougie_abimee_ne_fait_pas_perdre_les_autres():
    de = 1_300_000_000 - 1_300_000_000 % 86400
    bonnes = [(de + n * 86400, 10.0 + n, 12.0 + n, 9.0 + n, 11.0 + n, 5, 1) for n in range(60)]
    abimees = list(bonnes)
    abimees[20] = (bonnes[20][0], 30.0, 29.0, 28.0, 31.0, 5, 1)  # ouverture et clôture au-dessus du plus haut
    abimees[40] = (bonnes[40][0], 50.0, 52.0, 0.0, 51.0, 5, 1)  # un prix nul
    lues = decode(b"".join(struct.pack("<i4dqi", *b) for b in abimees), de, de + 60 * 86400)
    assert [b[0] for b in lues] == [b[0] for b in bonnes if b[0] != bonnes[40][0]]
    assert lues[20][1:5] == (30.0, 31.0, 28.0, 31.0) and lues[0][1:5] == bonnes[0][1:5]
    # Quand rien ne se tient, ce ne sont pas des bougies.
    with pytest.raises(Refus):
        decode(b"".join(struct.pack("<i4dqi", *b[:2], 0.0, 0.0, 0.0, 5, 1) for b in bonnes), de, de + 60 * 86400)


def test_les_volumes_absurdes_d_une_vieille_histoire_ne_debordent_pas():
    # Vus chez un broker entre 2014 et 2017 : la page refuse un nombre de plus de 64 bits, donc toute la réponse.
    lundi = 1_490_000_000 - 1_490_000_000 % 604800 + 4 * 86400
    volumes = [9_190_000_000_000_000_000, 1200, -4_600_000_000_000_000_000, 4_983_232_987_685_770_295, 800]
    for forme, reste in (("<i4dqi", ()), ("<i4dqiq", (2**62,))):
        jours = decode(b"".join(struct.pack(forme, lundi + n * 86400, 1.0, 1.2, 0.9, 1.1, v, 3, *reste) for n, v in enumerate(volumes)), lundi, lundi + 5 * 86400)
        assert [b[5] for b in jours] == [0, 1200, 0, 0, 800] and all(b[6] == 0 for b in jours)
        assert [b[5:] for b in plie(jours, 7 * 86400)] == [(2000, 0)]


async def test_une_reponse_plafonnee_ne_laisse_pas_de_trou(broker, terminal):
    terminal.plafond = 300
    lues = await broker.bougies("GBPUSD", "M30", 2500)
    assert len(lues) == 2500 and all(b[0] - a[0] == 1800 for a, b in zip(lues, lues[1:]))


async def test_les_bougies_anciennes_se_demandent_par_leur_heure(broker):
    recentes = await broker.bougies("EURUSD", "M30", 500)
    anciennes = await broker.bougies("EURUSD", "M30", 500, recentes[0][0] - 1)
    assert len(anciennes) == 500 and anciennes[-1][0] == recentes[0][0] - 1800


def unites_lues(terminal):
    """Les unités, en minutes, que le broker a servies depuis la dernière fois."""
    lues = {minutes for _, minutes in terminal.lectures}
    terminal.lectures.clear()
    return lues


@pytest.mark.parametrize("unite,duree,source", [("H1", 60, 30), ("H2", 120, 30), ("H4", 240, 30), ("W1", 10080, 1440)])
@pytest.mark.parametrize("ou", [None, 0, 0.5, 1])
async def test_les_grandes_unites_viennent_de_bougies_deja_lues(broker, terminal, unite, duree, source, ou):
    # Maintenant, ou une bougie d'il y a 200 jours : à son ouverture, au milieu, à sa dernière seconde.
    ouverte = terminal.bougies("EURUSD", source, int(terminal.maintenant()) - 200 * 86400, int(terminal.maintenant()))
    ouverte = next(b[0] for b in ouverte if (b[0] + (4 * 86400 if unite == "W1" else 0)) % (duree * 60) == 0)
    jusqua = None if ou is None else ouverte + int(ou * (duree * 60 - 1))
    lues = await broker.bougies("EURUSD", unite, 400, jusqua)
    assert ou is None or lues[-1][0] == ouverte
    assert unites_lues(terminal) == {source} and len(lues) == 400
    if duree in module.MINUTES.values():
        vraies = [b[:6] for b in terminal.bougies("EURUSD", duree, lues[0][0], lues[-1][0])]
        # En direct, la dernière vit encore : elle n'est pas comparée.
        fin = -1 if ou is None else None
        assert [b[:6] for b in lues[:fin]] == vraies[:fin]
    # Le scanner prend le même chemin, pour toute la série comme pour la suite.
    toutes = await broker.parcourt("GBPUSD", unite, 400)
    assert toutes[:-1] == (await broker.bougies("GBPUSD", unite, 400))[:-1]
    assert (await broker.parcourt("GBPUSD", unite, 400, toutes[-5][0]))[:-1] == toutes[-5:-1]
    assert unites_lues(terminal) == {source}


@pytest.mark.parametrize("unite,duree,source", [("H1", 60, 30), ("H4", 240, 30), ("W1", 10080, 1440), ("D1", 1440, 1440), ("M30", 30, 30)])
async def test_le_backtest_les_lit_aussi_a_partir_des_petites(broker, terminal, unite, duree, source):
    ouverte = terminal.bougies("EURUSD", duree, int(terminal.maintenant()) - 90 * 86400, int(terminal.maintenant()))[0][0]
    duree *= 60
    for de, a in ((0, 10 * duree), (1, 10 * duree), (-1, 10 * duree - 1), (-duree // 2, 5 * duree + 7), (0, 0), (1, duree - 1), (1, duree)):
        lues = await broker.entre("EURUSD", unite, ouverte + de, ouverte + a)
        assert [b[:6] for b in lues] == [b[:6] for b in terminal.bougies("EURUSD", duree // 60, ouverte + de, ouverte + a)], (de, a)
    assert unites_lues(terminal) == {source}
    assert await broker.entre("INCONNU", unite, ouverte, ouverte + duree) == []


async def test_une_grande_unite_se_lit_elle_meme_quand_il_le_faut(broker, terminal, monkeypatch):
    # Trop de bougies pour les refaire : elle se lit, et sert ensuite.
    assert len(await broker.bougies("EURUSD", "H4", 4000)) == 4000
    await broker.bougies("EURUSD", "H4", 100)
    assert unites_lues(terminal) == {240}
    # Chez certains brokers, les petites unités remontent moins loin que les grandes.
    sert, debut = terminal.sert, int(terminal.maintenant()) - 100 * 86400
    monkeypatch.setattr(terminal, "sert", lambda nom, m, de, a: [b for b in sert(nom, m, de, a) if m > 30 or b[0] > debut])
    for lit, nom in ((broker.bougies, "GBPUSD"), (broker.parcourt, "USDJPY")):
        lues = await lit(nom, "H4", 1000)
        assert len(lues) == 1000 and all(b[0] - a[0] == 14400 for a, b in zip(lues, lues[1:]))
        assert 240 in unites_lues(terminal)
    assert await broker.entre("USDJPY", "H4", lues[0][0], lues[99][0]) == lues[:100]
    assert len(await broker.entre("USDJPY", "H4", lues[0][0] - 1000 * 86400, lues[0][0])) == 6001
    assert 240 in unites_lues(terminal)


async def test_les_semaines_d_un_actif_recent_viennent_aussi_des_jours(broker, terminal, monkeypatch):
    # Il a moins de semaines que demandé : tous ses jours sont lus, donc toutes ses semaines.
    sert, debut = terminal.sert, int(terminal.maintenant()) - 1000 * 86400
    monkeypatch.setattr(terminal, "sert", lambda nom, m, de, a: sert(nom, m, max(de, debut), a) if a >= debut else [])
    for lit, nom in ((broker.bougies, "GBPUSD"), (broker.parcourt, "USDJPY")):
        lues, jours = await lit(nom, "W1", 500), await lit(nom, "D1", 2000)
        assert 142 <= len(lues) <= 144 and len(jours) in (1000, 1001) and unites_lues(terminal) == {1440}
        assert sum(b[5] for b in lues[:-1]) == sum(b[5] for b in jours if b[0] < lues[-1][0])


async def test_une_date_passee_se_relit_sans_rien_demander_au_broker(broker, terminal):
    recentes = await broker.bougies("EURUSD", "M30", 500)
    vieille = recentes[-100][0]
    avant = await broker.bougies("EURUSD", "M30", 300, vieille)
    broker._series[("EURUSD", "M30")].lue_a = 0.0  # comme si la dernière lecture datait
    demandes = terminal.commandes.count(11)
    assert await broker.bougies("EURUSD", "M30", 300, vieille) == avant and avant[-1][0] == vieille
    assert terminal.commandes.count(11) == demandes
    # Les dernières, que le broker peut encore corriger, se relisent toujours.
    for jusqua in (None, recentes[-1][0], recentes[-3][0]):
        broker._series[("EURUSD", "M30")].lue_a = 0.0
        await broker.bougies("EURUSD", "M30", 300, jusqua)
        avant, demandes = demandes, terminal.commandes.count(11)
        assert demandes > avant, jusqua


class File:
    """Le guichet, l'ordre où les lectures y passent, et le temps qu'elles prennent."""

    def __init__(self):
        self.guichet, self.ordre = Guichet(), []

    def lit(self, nom, page=False, charge=False, fois=1, duree=0.01):
        async def lecture():
            PRESSEE.set(page)
            with self.guichet.chargement(charge):
                for _ in range(fois):
                    async with self.guichet:
                        self.ordre.append(nom)
                        await asyncio.sleep(duree)

        return asyncio.create_task(lecture())


async def test_les_demandes_d_une_page_passent_avant_celles_du_scanner(monkeypatch):
    monkeypatch.setattr(module, "REPIT_S", 0.2)
    file = File()
    scanner = [file.lit(f"scanner {n}") for n in range(4)]
    await asyncio.sleep(0)
    await file.lit("graphique 1", page=True, charge=True, fois=2)
    # Le graphique demande la suite un instant après la réponse : personne n'est passé entre les deux.
    await asyncio.sleep(0.05)
    await file.lit("graphique 2", page=True, charge=True)
    assert file.ordre == ["scanner 0", "graphique 1", "graphique 1", "graphique 2"]
    await asyncio.wait_for(asyncio.gather(*scanner), 2)
    assert file.ordre[4:] == ["scanner 1", "scanner 2", "scanner 3"]


async def test_un_prix_relu_par_une_page_ne_fait_pas_patienter_le_scanner(monkeypatch):
    monkeypatch.setattr(module, "REPIT_S", 60.0)
    file = File()
    scanner = [file.lit(f"scanner {n}") for n in range(2)]
    await asyncio.sleep(0)
    await file.lit("page", page=True)
    await asyncio.wait_for(asyncio.gather(*scanner), 2)
    assert file.ordre == ["scanner 0", "page", "scanner 1"]


async def test_des_graphiques_qui_chargent_sans_cesse_laissent_passer_les_alertes(monkeypatch):
    monkeypatch.setattr(module, "PATIENCE_S", 0.2)
    file = File()
    graphique = file.lit("graphique", page=True, charge=True, fois=40)
    await asyncio.sleep(0)
    await asyncio.wait_for(asyncio.gather(file.lit("alerte 1"), file.lit("alerte 2")), 5)
    assert not graphique.done() and file.ordre.count("graphique") > 5
    await graphique


async def test_une_page_attend_une_serie_que_les_alertes_sont_en_train_de_lire(broker):
    async def lit(page, unite):
        PRESSEE.set(page)
        return await broker.bougies("EURUSD", unite, 3000)

    alertes = asyncio.create_task(lit(False, "M30"))
    await asyncio.sleep(0)
    pages = [asyncio.create_task(lit(True, unite)) for unite in ("M30", "H2", "H4")]
    lues = await asyncio.wait_for(asyncio.gather(alertes, *pages), 10)
    assert [len(bougies) for bougies in lues] == [3000] * 4


async def test_une_demande_abandonnee_ne_bloque_pas_les_suivantes():
    guichet = Guichet()

    async def lit(duree):
        async with guichet:
            await asyncio.sleep(duree)
            return True

    en_cours, abandonnee, suivante = (asyncio.create_task(lit(d)) for d in (0.05, 0, 0))
    await asyncio.sleep(0)
    abandonnee.cancel()
    assert await asyncio.wait_for(suivante, 2) and await en_cours
    # Abandonnée au moment même où son tour arrive, elle le rend aussi.
    en_cours, abandonnee, suivante = (asyncio.create_task(lit(d)) for d in (0, 0, 0))
    await en_cours
    abandonnee.cancel()
    assert await asyncio.wait_for(suivante, 2)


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
