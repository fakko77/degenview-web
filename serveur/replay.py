"""Le backtest du scanner : le même tableau, tel qu'il aurait été à une date passée.

Il suit le replay de DegenView. Rien de ce qui est arrivé après la date n'entre dans un calcul : les
bougies s'arrêtent là, et celle qui était alors en cours est refaite avec les plus fines déjà fermées.

Une date neuve demande des milliers de bougies à chaque script : plusieurs moteurs se partagent les actifs.
Ils avancent avec la date : un pas en avant ne calcule que les bougies nouvelles.
"""

from __future__ import annotations

import asyncio
import calendar
import contextlib
import json
import logging
import os
import threading
import time
import zlib
from array import array
from bisect import bisect_left
from collections.abc import Callable, Iterable
from itertools import groupby
from typing import TYPE_CHECKING

from .broker import MAX_BOUGIES, MINUTES, PLIAGE, ConnexionEnCours, PasConnecte, Refus
from .moteur import Panne, Poste
from .reglages_scan import UNITES

if TYPE_CHECKING:
    from .scanner import Place, Scanner

journal = logging.getLogger("degenview-web.replay")

JOUR = 86400
# Une bougie peut encore être corrigée un peu après sa clôture.
REPOS_S = 60
# Avec quoi refaire une bougie en cours, d'unité en unité jusqu'à la minute.
PLUS_FINE = {"MN1": "D1", "W1": "D1", "D1": "H1", "H4": "H1", "H1": "M5", "M30": "M5", "M15": "M5", "M5": "M1"}
# Les noms de MetaTrader pour les unités du scanner.
PERIODES = {
    "1m": "M1", "5m": "M5", "15m": "M15", "30m": "M30", "1h": "H1", "2h": "H2", "4h": "H4", "1D": "D1", "1W": "W1",
}
# Les bougies lues d'avance, pour ne rien redemander au broker à chaque pas.
AVANCE = 1000
# Un pas en avant garde l'ancien tableau à l'écran le temps du calcul, jusqu'à ce nombre de bougies.
PAS = 200
# Une page attend un peu la fin du calcul avant de recevoir un tableau inachevé.
ATTENTE_S = 1.5
# Les tableaux finis restent, pour revenir en arrière sans calcul.
GARDES = 400
# Sans page pour regarder, tout est oublié ; plus vite si une autre regarde le direct.
OUBLI_S, CEDE_S = 600, 60
# Combien de moteurs, au plus.
MOTEURS = 4

Bougie = tuple[int, float, float, float, float, float]


def fin_de(unite: str, ouverture: int) -> int:
    """Quand se termine une bougie, à l'heure du serveur du broker."""
    if unite != "MN1":
        return ouverture + MINUTES[unite] * 60
    t = time.gmtime(ouverture)
    return calendar.timegm((t.tm_year + t.tm_mon // 12, t.tm_mon % 12 + 1, 1, 0, 0, 0))


def fond(ouverture: int, bougies: Iterable[Bougie]) -> Bougie:
    """Une seule bougie de plusieurs qui se suivent."""
    lues = list(bougies)
    hauts, bas = max(b[2] for b in lues), min(b[3] for b in lues)
    return ouverture, lues[0][1], hauts, bas, lues[-1][4], sum(b[5] for b in lues)


def moteurs_de_la_machine() -> int:
    """La moitié de ses cœurs : le reste est au navigateur, aux alertes et aux graphiques."""
    return min(max((os.cpu_count() or 1) // 2, 1), MOTEURS)


class Bande:
    """Les bougies d'un symbole entre deux heures du serveur, sans trou."""

    def __init__(self, de: int):
        # Tout ce qui s'est ouvert à partir de `de` et avant `a` est là, et ne changera plus.
        self.de = self.a = de
        self.debut_atteint = False
        self._heures = array("q")
        self._nombres = array("d")

    def ajoute(self, lignes: list[tuple], devant: bool = False) -> None:
        heures = array("q", (ligne[0] for ligne in lignes))
        nombres = array("d", (nombre for ligne in lignes for nombre in ligne[:6]))
        self._heures = heures + self._heures if devant else self._heures + heures
        self._nombres = nombres + self._nombres if devant else self._nombres + nombres

    def rang(self, heure: int) -> int:
        """Combien se sont ouvertes avant cette heure."""
        return bisect_left(self._heures, heure)

    def lignes(self, de: int, a: int) -> list[Bougie]:
        nombres = iter(self._nombres[6 * de : 6 * a])
        return [(int(t), *reste) for t, *reste in zip(*[nombres] * 6)]


class Archive:
    """Les bougies du broker autour d'une date, lues une seule fois. Elle en lit d'avance, mais ne rend
    jamais rien de ce qui s'est ouvert, ou passé, après l'heure demandée. Plusieurs fils s'en servent."""

    def __init__(self, lit: Callable[[str, str, int, int], list[tuple]], heure: Callable[[], float]):
        self._lit, self._heure = lit, heure
        self._bandes: dict[tuple[str, str], Bande] = {}
        # Un par série : attendre le broker pour l'une ne retient pas les autres.
        self._verrous: dict[tuple[str, str], threading.Lock] = {}

    def vide(self) -> None:
        self._bandes = {}

    def bougies(self, nom: str, unite: str, nombre: int, depuis: int | None, jusqua: int) -> list[Bougie]:
        """Ce qu'on savait à `jusqua` : les `nombre` dernières bougies, ou celles ouvertes depuis
        `depuis`. Celle qui était en cours est telle qu'on la voyait, ou absente si le broker n'a pas
        de quoi la refaire."""
        if unite in PLIAGE:
            source, minutes = PLIAGE[unite]
            fines = self.bougies(nom, source, (nombre + 1) * minutes // MINUTES[source], depuis, jusqua)
            groupes = groupby(fines, lambda b: b[0] - b[0] % (minutes * 60))
            return [fond(debut, groupe) for debut, groupe in groupes][-nombre:]
        lignes = self._ouvertes(nom, unite, nombre, depuis, jusqua)
        if lignes and fin_de(unite, lignes[-1][0]) > jusqua:
            debut = lignes.pop()[0]
            fines = self.bougies(nom, PLUS_FINE[unite], 1, debut, jusqua) if unite in PLUS_FINE else []
            if fines:
                lignes.append(fond(debut, fines))
        return lignes

    def ouvertures(self, nom: str, unite: str, de: int, a: int) -> list[int]:
        """Quand des bougies se sont ouvertes entre ces deux heures : le calendrier, sans un seul prix."""
        if unite in PLIAGE:
            source, minutes = PLIAGE[unite]
            return sorted({t - t % (minutes * 60) for t in self.ouvertures(nom, source, de, a)})
        return [b[0] for b in self._ouvertes(nom, unite, 1, de, a)]

    def _ouvertes(self, nom: str, unite: str, nombre: int, depuis: int | None, jusqua: int) -> list[Bougie]:
        """Les bougies ouvertes avant `jusqua`, entières : la dernière dit peut-être déjà la suite."""
        duree, nombre = MINUTES[unite] * 60, max(1, min(nombre, MAX_BOUGIES))

        def etendue(combien: int) -> int:
            # Les nuits et les week-ends n'ont pas de bougies : on lit plus large que le compte.
            return int(combien * duree * 1.6) + 4 * JOUR

        with self._verrous.setdefault((nom, unite), threading.Lock()):
            bande = self._bandes.get((nom, unite))
            depart = max(jusqua - etendue(nombre) if depuis is None else depuis, 0)
            if bande is None or depart > bande.a or jusqua < bande.de:
                bande = self._bandes[nom, unite] = Bande(depart)
            encore = self._avance(nom, unite, bande, jusqua, duree) if jusqua > bande.a else []
            vides = 0
            while not bande.debut_atteint:
                manque = nombre - bande.rang(jusqua) if depuis is None else (bande.de - depuis) // duree
                if manque <= 0:
                    break
                de = max(bande.de - etendue(max(manque, 500)) * (vides + 1), 0) if depuis is None else depuis
                anciennes = self._lit(nom, unite, de, bande.de - 1)
                if anciennes or depuis is not None:
                    bande.ajoute(anciennes, devant=True)
                    bande.de, vides = de, 0
                else:
                    vides += 1
                    bande.debut_atteint = vides == 3 or de == 0
            fin = bande.rang(jusqua)
            debut = max(fin - nombre, 0) if depuis is None else bande.rang(depuis)
            return bande.lignes(debut, fin) + [b[:6] for b in encore if depuis is None or b[0] >= depuis]

    def _avance(self, nom: str, unite: str, bande: Bande, jusqua: int, duree: int) -> list[tuple]:
        """Lit la suite, et rend à part ce qui peut encore changer : une bougie en cours, ou à peine
        fermée. Une réponse vide ne prouve rien : elle se redemandera."""
        a = jusqua + AVANCE * duree
        # Les deux heures comptent dans une lecture : celle qui s'ouvre à `a` viendra avec la suivante.
        lues = self._lit(nom, unite, bande.a, a - 1)
        sur = int(self._heure()) - REPOS_S
        sures = [b for b in lues if fin_de(unite, b[0]) <= sur]
        if lues:
            bande.ajoute(sures)
            bande.a = lues[len(sures)][0] if len(sures) < len(lues) else max(bande.a, min(a, sur))
        return [b for b in lues[len(sures) :] if b[0] < jusqua]


class Replay:
    def __init__(self, scanner: Scanner, fabrique: Callable | None):
        self._scanner = scanner
        self._broker = scanner.broker
        self.archive = Archive(self._lit, scanner.broker.heure)
        self.postes = [
            Poste(f"backtest-{n}", fabrique, self.archive.bougies, scanner.broker) for n in range(moteurs_de_la_machine())
        ]
        self._boucle: asyncio.AbstractEventLoop | None = None
        self._tache: asyncio.Task | None = None
        self._reveil = asyncio.Event()
        self._fini = asyncio.Event()
        # `Place.calcule` est ici la date dont parle son relevé.
        self._places: dict[tuple[str, str, str], Place] = {}
        # Celles de chaque moteur : un actif a toujours le même, qui garde ses scripts en vie.
        self._parts: list[dict[tuple[str, str, str], Place]] = [{} for _ in self.postes]
        # Les dates demandées, en ms UTC : quand chacune est arrivée, et la dernière fois qu'on l'a voulue.
        self._demandes: dict[int, list[float]] = {}
        self._vu = -1e9
        self._devant = ""
        # Les tableaux finis, et le dernier d'entre eux.
        self._faits: dict[int, bytes] = {}
        self._dernier: int | None = None
        self.panne = ""

    @property
    def actif(self) -> bool:
        """Une page regarde le passé, ou le regardait il y a peu."""
        return bool(self._demandes)

    @property
    def memoire(self) -> int:
        """Ce que ses moteurs occupent, en octets."""
        return sum(poste.memoire for poste in self.postes)

    def demarre(self) -> None:
        self._boucle = asyncio.get_running_loop()
        self._tache = self._boucle.create_task(self._veille())

    async def arrete(self) -> None:
        if self._tache:
            self._tache.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._tache
        for poste in self.postes:
            poste.ferme()

    def range(self, changes: set[str]) -> None:
        """La configuration a changé, et avec elle les scripts de ces indicateurs."""
        self._places = self._scanner.a_tenir(self._places, changes)
        actifs = dict.fromkeys(place.actif for place in self._places.values())
        chez = {actif: rang % len(self.postes) for rang, actif in enumerate(actifs)}
        self._parts = [{c: p for c, p in self._places.items() if chez[p.actif] == n} for n in range(len(self.postes))]
        self._faits, self._dernier = {}, None
        self._reveil.set()

    def oublie(self) -> None:
        """Repart de rien : un autre compte a d'autres bougies, et une page fermée n'a plus besoin de rien."""
        self.archive.vide()
        for poste in self.postes:
            poste.libere()
        self._places = {}
        self.range(set())

    # --- bougies -----------------------------------------------------------------------------------

    def _lit(self, nom: str, unite: str, de: int, a: int) -> list[tuple]:
        """Appelé par l'archive, depuis le fil d'un moteur."""
        assert self._boucle is not None
        return asyncio.run_coroutine_threadsafe(self._broker.entre(nom, unite, de, a), self._boucle).result(90)

    async def pas(self, date: int, unite: str, sens: int, actif: str) -> int:
        """Quand se ferme la bougie d'après (`sens` 1), d'avant (-1), ou la dernière fermée à cette date
        (0). Les fermetures du marché se sautent."""
        if unite not in PERIODES:
            raise Refus(f"Unité de temps inconnue : {unite}")
        if not self._broker.connecte:
            raise PasConnecte
        connus = [a for a in [actif, *self._scanner.actifs()] if a in self._broker.symboles]
        if not connus:
            raise Refus("Aucun actif à scanner.")
        periode, duree = PERIODES[unite], UNITES[unite]
        heure = (await self._scanner.moments(to_server=[date // 1000]))["server"][0]
        autour = max(12 * JOUR, 3 * duree)
        ouvertures = await asyncio.to_thread(self.archive.ouvertures, connus[0], periode, heure - autour, heure + autour)
        fins = [t + duree for t in ouvertures if t + duree <= self._broker.heure()]
        voulues = {1: [f for f in fins if f > heure][:1], 0: [f for f in fins if f <= heure][-1:], -1: [f for f in fins if f < heure][-1:]}[sens]
        return (await self._scanner.moments(to_utc=voulues))["utc"][0] * 1000 if voulues else date

    # --- calcul ------------------------------------------------------------------------------------

    def _connues(self, places: dict) -> list[Place]:
        """Ce qu'il y a à calculer là-dedans, l'actif que la page regarde d'abord."""
        connues = [p for p in places.values() if p.actif in self._broker.symboles]
        return sorted(connues, key=lambda p: p.actif != self._devant)

    def _voulue(self) -> int | None:
        """La date à calculer : la dernière arrivée, puis celles que d'autres pages attendent encore."""
        if not self._scanner.peut():
            return None
        maintenant = time.monotonic()
        arrivees = sorted(self._demandes.items(), key=lambda d: -d[1][0])
        return next((
            date for rang, (date, (_, vue)) in enumerate(arrivees)
            if date not in self._faits and (rang == 0 or maintenant - vue < 10)
        ), None)

    def _suite(self, date: int) -> bool:
        """Un petit pas en avant de scripts gardés en vie : le tableau d'avant tient jusqu'au nouveau."""
        dernier = self._dernier
        if dernier is None or dernier not in self._faits or not dernier < date:
            return False
        return date - dernier <= PAS * 1000 * self._scanner.plus_petite() and all(
            p.gardee or p.erreur or p.releve and p.releve["error"] for p in self._connues(self._places)
        )

    async def _veille(self) -> None:
        while True:
            try:
                date = self._voulue()
                if date is None:
                    self._menage()
                    self._reveil.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._reveil.wait(), 2)
                    continue
                await self._passe(date)
                self.panne = ""
            except asyncio.CancelledError:
                raise
            except (PasConnecte, ConnexionEnCours):
                await asyncio.sleep(2)
            except Exception as erreur:  # noqa: BLE001 - le scanner continue quoi qu'il arrive
                journal.exception("backtest")
                self.panne = str(erreur)
                await asyncio.sleep(5)

    def _menage(self) -> None:
        silence = time.monotonic() - self._vu
        if self._demandes and silence > (CEDE_S if self._scanner.visite() else OUBLI_S):
            self._demandes.clear()
            self.oublie()

    async def _passe(self, date: int) -> None:
        """Tous les calculs à cette date, chaque moteur les siens, puis son tableau."""
        places, petit = self._places, self._suite(date)
        tours = [self._tour(poste, part, date, petit) for poste, part in zip(self.postes, self._parts) if part]
        # Tous finis, même si l'un échoue : le passage suivant ne doit pas les trouver au travail.
        finis = await asyncio.gather(*tours, return_exceptions=True)
        for fini in finis:
            if isinstance(fini, BaseException):
                raise fini
        if not all(finis):
            return
        lignes = await self._scanner.lignes(places, self._cours(places, date))
        if self._places is places:
            self._faits = dict(list(self._faits.items())[1 - GARDES :])
            self._faits[date] = zlib.compress(json.dumps(lignes).encode(), 1)
            self._dernier = date
            self._fini.set()

    async def _tour(self, poste: Poste, part: dict, date: int, petit: bool) -> bool:
        """La part d'un moteur. Une autre date voulue entre-temps l'arrête, et il rend faux, sauf pendant un
        petit pas : un replay qui avance vite n'aurait jamais de tableau."""
        for essai in range(2):
            for place in self._connues(part):
                if place.calcule == date / 1000 and not (essai and place.rates):
                    continue
                voulue = self._voulue()
                if voulue != date and not (petit and voulue is not None and voulue > date):
                    return False
                await poste.prepare()
                await self._scanner.tient(poste, part)
                if not any(part is actuelle for actuelle in self._parts):
                    return False  # d'autres réglages
                await self._calcule(poste, part, place, date)
        return True

    async def _calcule(self, poste: Poste, part: dict, place: Place, date: int) -> None:
        garde = place.gardee or self._scanner.a_de_la_place()
        place.calcule, place.releve, place.rates, place.erreur = 0.0, None, 0, ""
        place.zones.clear()
        try:
            releve, place.cout = await poste.scanne({**self._scanner.question(place), "past_ms": date, "keep": garde})
        except Panne as erreur:
            journal.error("le moteur du backtest s'est arrêté, je le relance : %s", erreur)
            self._scanner.deborde(poste)
            for autre in part.values():
                autre.gardee = False
            place.rates, place.erreur = 1, "Le moteur s'est arrêté sur cet indicateur."
        else:
            if poste.echec or releve["data"] != "ready":
                place.gardee = False
                place.rates, place.erreur = 1, poste.echec or "Ton broker n'a pas ces bougies à cette date."
            else:
                place.releve, place.gardee = releve, garde and not releve["error"]
        place.calcule = date / 1000

    # --- ce que la page montre ---------------------------------------------------------------------

    @staticmethod
    def _cours(places: dict, date: int) -> dict[str, float]:
        """Le prix de chaque actif à cette date : la clôture la plus récente de ses calculs."""
        trouves: dict[str, tuple] = {}
        for place in places.values():
            if place.releve and not place.releve["error"] and place.calcule == date / 1000:
                vu = (min(place.releve["close_time"], date), -UNITES[place.unite], place.releve["close"])
                trouves[place.actif] = max(trouves.get(place.actif, vu), vu)
        return {actif: vu[2] for actif, vu in trouves.items()}

    async def etat(self, date: int, neuve: bool, actif: str) -> dict:
        """Le tableau à cette date, ou ce qui en est déjà calculé. `neuve` : la page vient d'y arriver."""
        if date > time.time() * 1000:
            raise Refus("Cette date n'est pas encore passée.")
        config, self._vu = self._scanner.exige_config(), time.monotonic()
        demande = self._demandes.setdefault(date, [self._vu, self._vu])
        demande[:] = [self._vu if neuve else demande[0], self._vu]
        self._demandes = dict(sorted(self._demandes.items(), key=lambda d: d[1][1])[-20:])
        self._devant = actif or self._devant
        if not self._places:
            self.range(set())
        self._reveil.set()
        fin = self._vu + ATTENTE_S
        while date not in self._faits and self._scanner.peut() and (reste := fin - time.monotonic()) > 0:
            self._fini.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._fini.wait(), reste)
        places, connues = self._places, self._connues(self._places)
        faites = connues if date in self._faits else [p for p in connues if p.calcule == date / 1000]
        montree = self._dernier if date not in self._faits and self._suite(date) else date
        if montree in self._faits:
            lignes = json.loads(zlib.decompress(self._faits[montree]))
        else:
            vues = {p.cle: p if p.calcule == date / 1000 else type(p)(*p.cle) for p in places.values()}
            lignes = await self._scanner.lignes(vues, self._cours(vues, date))
        return {
            **self._scanner.commun(config, connues), "marche": True, "panne": self.panne, "faits": len(faites), "total": len(connues),
            "lignes": lignes, "replay": {"date": montree, "voulue": date},
        }


__all__ = ["Archive", "Replay"]
