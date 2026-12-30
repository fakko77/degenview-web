"""Le scanner : fait tourner des indicateurs sur une liste d'actifs et dit où en est chaque set-up.

Il a son propre moteur Pine, dans un fil moins prioritaire que tout le reste : il ne retarde ni les
alertes ni les graphiques. Un script reste en vie d'un passage à l'autre, tant que la mémoire le
permet, et ne calcule que les bougies nouvelles. Entre deux passages, les distances suivent le prix en
direct.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import criteres, modeles, reglages_scan
from .broker import Broker, ConnexionEnCours, PasConnecte, Refus
from .criteres import SENS, Avis
from .moteur import Moteur, Panne, presente
from .reglages_scan import UNITES
from .synchro import Synchro

journal = logging.getLogger("degenview-web.scanner")

# Une bougie peut encore être corrigée un peu après sa clôture : le moteur attend autant.
REPOS_S = 61
# La part d'un cœur que le scanner s'autorise pour suivre la bougie en cours.
PART = 0.25
# Sans personne devant la page depuis ce temps, il n'attend plus que les clôtures.
VISITE_S = 90
# Une série lue sert aux autres indicateurs du même actif, s'ils passent aussitôt.
LECTURE_S = 8
ATELIER_S = 600
MO = 1024 * 1024


def memoire_machine() -> int:
    """La mémoire de la machine, ou ce que Docker en laisse au site."""
    limites = [os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")]
    with contextlib.suppress(OSError, ValueError):
        limites.append(int(Path("/sys/fs/cgroup/memory.max").read_text()))
    return min(limites)


def doucement() -> None:
    """Le fil qui appelle passe après les autres."""
    with contextlib.suppress(OSError, AttributeError):
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)


@dataclass
class Place:
    """Un indicateur sur un actif, dans une unité de temps."""

    indicateur: str
    actif: str
    unite: str
    releve: dict | None = None
    calcule: float = 0.0
    # L'heure du dernier prix connu au moment du calcul : sans prix plus récent, rien n'a changé.
    tick: int = 0
    cout: float = 0.0
    # Les échecs de suite, et l'heure du dernier.
    rates: int = 0
    rate_a: float = 0.0
    erreur: str = ""
    # Le script est resté en vie dans le moteur : le prochain passage ne calcule que les bougies neuves.
    gardee: bool = False
    # Les zones de chaque critère, triées une fois par relevé.
    zones: dict[str, dict] = field(default_factory=dict)

    @property
    def cle(self) -> tuple[str, str, str]:
        return self.indicateur, self.actif, self.unite

    def urgence(self, maintenant: float, visite: bool, intervalle: float, tick: int | None) -> tuple[int, float] | None:
        """Quand la calculer : d'abord ce qui ne l'a jamais été, puis les bougies fermées, puis la
        bougie en cours. `None` : rien à faire pour l'instant."""
        if self.rates:
            return (1, self.rate_a) if maintenant >= self.rate_a + min(10 * 3 ** (self.rates - 1), 600) else None
        if self.releve is None:
            return (0, 0.0)
        fin = self.releve["close_time"] / 1000 + REPOS_S
        # Sans prix connu, on ne sait pas : on regarde, mais de loin en loin.
        bouge = tick is None or tick > self.tick
        if self.releve["forming"]:
            if maintenant >= fin:
                return (1, fin)
        elif bouge:
            # La dernière vue était fermée : la suivante l'est aussi à la prochaine échéance.
            duree = UNITES[self.unite]
            prochaine = fin + duree * max(1, int((self.calcule - fin) // duree) + 1)
            if maintenant >= prochaine:
                return (1, prochaine)
        if visite and bouge and maintenant >= self.calcule + (intervalle if tick is not None else max(intervalle, 300)):
            return (2, self.calcule)
        return None


class Scanner:
    def __init__(
        self,
        dossier: Path,
        broker: Broker,
        synchro: Synchro,
        fabrique_moteur: Callable[[Callable], Moteur] | None,
        memoire: int | None = None,
    ):
        self._fichier = dossier / "scanner.json"
        self.broker = broker
        self.synchro = synchro
        self._fabrique = fabrique_moteur
        # Ce que les scripts gardés en vie peuvent occuper : au-delà, les autres repartent de zéro.
        self._budget = memoire or min(max(int(memoire_machine() * 0.35), 128 * MO), 1000 * MO)
        self._moteur: Moteur | None = None
        self._fil = ThreadPoolExecutor(1, "scanner", initializer=doucement)
        self._memoire = 0
        # Le compte présenté au moteur, et celui des relevés affichés.
        self._session_vue: str | None = None
        self._session_lue = ""
        self._atelier: Moteur | None = None
        self._fil_atelier = ThreadPoolExecutor(1, "atelier", initializer=doucement)
        self._atelier_session: str | None = None
        self._atelier_vu = 0.0
        self._verrou_atelier = asyncio.Lock()
        self._boucle: asyncio.AbstractEventLoop | None = None
        self._tache: asyncio.Task | None = None
        self._reveil = asyncio.Event()
        self._places: dict[tuple[str, str, str], Place] = {}
        # Les scripts à faire tourner, par indicateur, et les critères à juger, chacun avec le sien.
        self._scripts: dict[str, dict] = {}
        self._criteres: list[tuple[str, dict]] = []
        self._a_dire = True
        self._lues: dict[tuple[str, str], tuple[float, int, int | None, list[tuple]]] = {}
        self._visite = -1e9
        self.panne = ""
        self.config = reglages_scan.lit(self._fichier)
        self._range()

    # --- vie du service ----------------------------------------------------------------------------

    def demarre(self) -> None:
        self._boucle = asyncio.get_running_loop()
        self._tache = self._boucle.create_task(self._veille())

    async def arrete(self) -> None:
        if self._tache:
            self._tache.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._tache
        self._fil.shutdown(wait=False, cancel_futures=True)
        self._fil_atelier.shutdown(wait=False, cancel_futures=True)

    # --- configuration -----------------------------------------------------------------------------

    def _exige_config(self) -> dict:
        """La configuration, créée à la première visite : tant que personne n'ouvre le scanner, il ne
        coûte rien."""
        choisit = self.broker.connecte and (self.config is None or self.config["actifs"] is None)
        if self.config is None or choisit:
            self.config = self.config or reglages_scan.neuve()
            if choisit:
                self.config["actifs"] = reglages_scan.actifs_de_depart(self.broker.symboles)
            reglages_scan.ecrit(self._fichier, self.config)
            self._range()
        return self.config

    def regle(self, recue) -> dict:
        self.config = reglages_scan.propre(recue)
        reglages_scan.ecrit(self._fichier, self.config)
        self._range()
        return self.config_page()

    def config_page(self) -> dict:
        """La configuration et tout ce que la page propose pour la changer."""
        config = self._exige_config()
        scripts = {s["fiche"]: s for s in self.scripts()}
        nouveaux = [
            i["id"] for i in config["indicateurs"]
            if i["origine"] in scripts and self.script(i["origine"]) != i["source"]
        ]
        return {
            "config": config,
            "modeles": modeles.catalogue(),
            "unites": list(UNITES),
            "max_unites": reglages_scan.MAX_UNITES,
            "scripts": list(scripts.values()),
            # Ceux dont le script a changé dans Pine Studio depuis.
            "a_mettre_a_jour": nouveaux,
            "moteur": self._fabrique is not None,
        }

    def source(self, indicateur: dict) -> str:
        return indicateur["source"] or modeles.source(indicateur["modele"]) or ""

    def _range(self) -> None:
        """Refait la liste des calculs à tenir, en gardant ce qui reste bon."""
        self._a_dire = True
        anciennes, self._places = self._places, {}
        config, avant = self.config, self._scripts
        if config is None:
            return
        actifs = [i for i in config["indicateurs"] if any(c["actif"] for c in i["criteres"])]
        self._scripts = {
            i["id"]: {
                "script": {"source": self.source(i), "inputs": i["reglages"]},
                "parties": sorted(set().union(*(criteres.parties(c["regle"]) for c in i["criteres"] if c["actif"]))),
                "bougies": config["bougies"],
            }
            for i in actifs
        }
        self._criteres = [(i["id"], c) for i in actifs for c in i["criteres"] if c["actif"]]
        for unite in config["unites"]:
            for actif in config["actifs"] or []:
                for indicateur, critere in self._criteres:
                    cle = (indicateur, actif, critere["unite"] or unite)
                    if cle in self._places:
                        continue
                    ancienne = anciennes.get(cle)
                    if ancienne and avant.get(indicateur) == self._scripts[indicateur]:
                        ancienne.zones.clear()
                        self._places[cle] = ancienne
                    else:
                        self._places[cle] = Place(*cle)
        self._reveil.set()

    # --- scripts de Pine Studio --------------------------------------------------------------------

    def scripts(self) -> list[dict]:
        """Les scripts enregistrés dans Pine Studio, tels que la synchronisation les a reçus."""
        rendu = []
        for fiche, contenu in self.synchro.base.execute(
            "SELECT name, payload FROM fiche WHERE name LIKE 'script.%'"
        ).fetchall():
            with contextlib.suppress(ValueError, KeyError, TypeError):
                rendu.append({"fiche": fiche, "nom": str(json.loads(contenu)["name"])})
        return sorted(rendu, key=lambda s: s["nom"].casefold())

    def script(self, fiche: str) -> str | None:
        ligne = self.synchro.base.execute(
            "SELECT payload FROM fiche WHERE name = ? AND name LIKE 'script.%'", (fiche,)
        ).fetchone()
        with contextlib.suppress(ValueError, KeyError, TypeError):
            return str(json.loads(ligne[0])["source"]) if ligne else None
        return None

    # --- boucle ------------------------------------------------------------------------------------

    def _bougies(self, nom: str, unite: str, nombre: int, depuis: int | None) -> list[tuple]:
        """Appelé par un moteur, depuis son propre fil."""
        assert self._boucle is not None
        quand, combien, debut, lignes = self._lues.get((nom, unite), (-1e9, 0, 0, []))
        assez = debut is None and (depuis is not None or combien >= nombre) or (
            debut is not None and depuis is not None and debut <= depuis
        )
        if time.monotonic() - quand > LECTURE_S or not assez:
            lignes = asyncio.run_coroutine_threadsafe(
                self.broker.parcourt(nom, unite, nombre, depuis), self._boucle
            ).result(90)
            maintenant = time.monotonic()
            self._lues = {c: lu for c, lu in self._lues.items() if maintenant - lu[0] < LECTURE_S}
            self._lues[nom, unite] = (maintenant, nombre, depuis, lignes)
        return lignes if depuis is None else [ligne for ligne in lignes if ligne[0] >= depuis]

    async def _demande(self, question: dict) -> dict:
        assert self._boucle is not None and self._moteur is not None
        return await self._boucle.run_in_executor(self._fil, self._moteur.demande, question)

    async def _prepare(self) -> None:
        assert self._boucle is not None and self._fabrique is not None
        if self._moteur is None:
            self._moteur = await self._boucle.run_in_executor(self._fil, self._fabrique, self._bougies)
            self._session_vue = None
        if self._session_vue != self.broker.session:
            await presente(self._demande, self.broker)
            self._session_vue, self._a_dire = self.broker.session, True
        if self._a_dire:
            self._a_dire = False
            await self._demande({
                "op": "watch",
                "scripts": {cle: s["script"] for cle, s in self._scripts.items()},
                "places": [place.cle for place in self._places.values()],
            })

    def _peut(self) -> bool:
        return bool(self._fabrique and self.config and self.config["marche"] and self.broker.en_ligne)

    def _change_de_compte(self) -> None:
        """Un autre broker a d'autres bougies : rien de ce qui a été calculé ne vaut plus."""
        self._session_lue = self.broker.session
        self._lues.clear()
        self._places = {cle: Place(*cle) for cle in self._places}

    def _suivante(self) -> Place | None:
        maintenant, visite = time.time(), time.monotonic() - self._visite < VISITE_S
        charge = sum(place.cout for place in self._places.values())
        assert self.config is not None
        # Ni trop de calcul, ni plus de deux demandes par seconde au broker.
        intervalle = max(self.config["rafraichir"], charge / PART, len(self._places) / 2)
        meilleure, urgence = None, None
        for rang, place in enumerate(self._places.values()):
            if place.actif not in self.broker.symboles:
                continue
            prix = self.broker.prix.get(place.actif)
            sienne = place.urgence(maintenant, visite, intervalle, prix.temps if prix else None)
            if sienne and (urgence is None or (*sienne, rang) < urgence):
                meilleure, urgence = place, (*sienne, rang)
        return meilleure

    async def _veille(self) -> None:
        while True:
            place = None
            try:
                if self.config:
                    self._exige_config()
                if self.broker.connecte and self._session_lue != self.broker.session:
                    self._change_de_compte()
                place = self._suivante() if self._peut() else None
                if place is None:
                    await self._menage()
                    self._reveil.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._reveil.wait(), 2)
                    continue
                await self._prepare()
                # La configuration a pu changer entre-temps.
                if self._places.get(place.cle) is place:
                    await self._calcule(place)
                self.panne = ""
            except asyncio.CancelledError:
                raise
            except (PasConnecte, ConnexionEnCours):
                await asyncio.sleep(2)
            except Panne as erreur:
                journal.error("le moteur du scanner s'est arrêté, je le relance : %s", erreur)
                self._moteur = None
                for autre in self._places.values():
                    autre.gardee = False
                if self._memoire > self._budget:
                    self._budget = max(int(self._budget * 0.7), 64 * MO)
                self._rate(place, "Le moteur s'est arrêté sur cet indicateur.")
            except (Refus, TimeoutError) as erreur:
                self._rate(place, str(erreur) or "Le broker met trop de temps à répondre.")
            except Exception as erreur:  # noqa: BLE001 - le scanner continue quoi qu'il arrive
                journal.exception("scanner")
                self.panne = str(erreur)
                self._rate(place, str(erreur))
                await asyncio.sleep(5)

    @staticmethod
    def _rate(place: Place | None, erreur: str) -> None:
        if place:
            place.rates, place.rate_a, place.erreur = place.rates + 1, time.time(), erreur

    async def _menage(self) -> None:
        """Rend la mémoire de ce qui ne sert plus."""
        if self._moteur and self.config and not self.config["marche"]:
            self._moteur, self._memoire = None, 0
            for place in self._places.values():
                place.gardee = False
        if self._atelier and time.monotonic() - self._atelier_vu > ATELIER_S and not self._verrou_atelier.locked():
            self._atelier = None

    def _passe(self, moteur: Moteur, question: dict) -> tuple[dict, float, int]:
        """Dans le fil du moteur : le relevé, le temps de calcul sans l'attente du broker, la mémoire."""
        debut = time.thread_time()
        rendu = moteur.demande(question)["scan"]
        return rendu, time.thread_time() - debut, moteur.memoire()

    async def _calcule(self, place: Place) -> None:
        assert self._boucle is not None and self._moteur is not None and self.config is not None
        script = self._scripts[place.indicateur]
        prix = self.broker.prix.get(place.actif)
        tick = prix.temps if prix else 0
        garde = place.gardee or self._memoire < self._budget
        question = {
            "op": "scan", "now_ms": int(time.time() * 1000), "script": place.indicateur, "symbol": place.actif,
            "timeframe": place.unite, "bars": script["bougies"], "recent": 300, "forming": True, "keep": garde,
            "only": script["parties"],
        }
        releve, cout, self._memoire = await self._boucle.run_in_executor(self._fil, self._passe, self._moteur, question)
        if releve["data"] != "ready":
            place.gardee = False
            self._rate(place, "Le broker n'a pas encore donné ces bougies.")
            return
        place.zones.clear()
        place.releve, place.cout, place.calcule, place.tick = releve, cout, time.time(), tick
        place.gardee = garde and not releve["error"]
        place.rates, place.erreur = 0, ""
        await self.broker.ecoute_les_prix({place.actif})

    # --- ce que la page montre ---------------------------------------------------------------------

    def _avis(self, place: Place, critere: dict, sens: str, partiel: float) -> Avis | None:
        releve = place.releve
        if releve is None:
            return Avis("erreur" if place.erreur else "attente", 0.0, place.erreur or "calcul en cours")
        if releve["error"]:
            return Avis("erreur", 0.0, f"le script s'est arrêté : {releve['error']}")
        regle = critere["regle"]
        if regle["genre"] == "zone" and critere["id"] not in place.zones:
            place.zones[critere["id"]] = criteres.zones_du_critere(regle, releve)
        prix = self.broker.prix.get(place.actif)
        return criteres.juge(
            regle, sens, releve, prix.bid if prix else releve["close"], partiel, place.zones.get(critere["id"])
        )

    def _ligne(self, actif: str, unite: str, partiel: float, places: dict, voulus: list) -> dict:
        infos = self.broker.symboles.get(actif)
        ligne = {"actif": actif, "unite": unite, "titre": infos["description"] if infos else "", "erreur": ""}
        if infos is None and self.broker.connecte:
            return {**ligne, "erreur": "Ton broker n'a pas ce symbole."}
        prix = self.broker.prix.get(actif)
        decimales = infos["digits"] if infos else 5
        calcules, cotes, courant = [], {}, prix.bid if prix else None
        for sens in SENS:
            avis, notes = [], []
            for indicateur, critere in voulus:
                place = places[indicateur, actif, critere["unite"] or unite]
                lu = self._avis(place, critere, sens, partiel)
                if place.releve:
                    calcules.append(place.calcule)
                    courant = place.releve["close"] if courant is None else courant
                if lu is None:
                    continue
                notes.append((critere["poids"], lu))
                avis.append({
                    "id": critere["id"], "nom": critere["nom"], "poids": critere["poids"], "unite": critere["unite"],
                    "etat": lu.etat, "credit": round(lu.credit, 3), "detail": lu.detail,
                })
            cotes[sens] = {"note": criteres.note(notes), "criteres": avis}
        return {
            **ligne, "prix": None if courant is None else f"{courant:.{decimales}f}", **cotes,
            "pret": all(a["etat"] != "attente" for s in SENS for a in cotes[s]["criteres"]),
            "calcule_ms": int(min(calcules) * 1000) if calcules else 0,
        }

    async def etat(self) -> dict:
        self._visite = time.monotonic()
        self._reveil.set()
        config = self._exige_config()
        # Tels qu'ils sont maintenant : les réglages peuvent changer pendant que les autres passent.
        places, voulus, partiel, lignes = self._places, self._criteres, config["partiel"] / 100, []
        for unite in config["unites"]:
            for actif in config["actifs"] or []:
                lignes.append(self._ligne(actif, unite, partiel, places, voulus))
                if len(lignes) % 40 == 0:
                    await asyncio.sleep(0)  # les prix et les alertes n'attendent pas la fin d'un long tableau
        connus = [p for p in places.values() if not self.broker.connecte or p.actif in self.broker.symboles]
        return {
            "marche": config["marche"],
            "connecte": self.broker.connecte,
            "en_ligne": self.broker.en_ligne,
            "moteur": self._fabrique is not None,
            "panne": self.panne,
            "faits": sum(1 for p in connus if p.releve is not None or p.rates),
            "total": len(connus),
            "criteres": sum(1 for _, c in voulus if c["poids"]),
            # Ce qu'un script demande et que le broker n'a pas : il tourne sans.
            "manquantes": sorted({m for p in connus if p.releve for m in p.releve["missing"]})[:20],
            "lignes": lignes,
        }

    # --- atelier : essayer un script avant de l'ajouter ----------------------------------------------

    async def _essaie(self, question: dict, marche: bool) -> dict:
        """Un moteur à part, pour que la page n'attende pas la fin d'un passage."""
        if self._fabrique is None:
            raise Refus("Le moteur des scripts manque sur ce serveur.")
        assert self._boucle is not None

        async def demande(q: dict) -> dict:
            assert self._boucle is not None and self._atelier is not None
            return await self._boucle.run_in_executor(self._fil_atelier, self._atelier.demande, q)

        async with self._verrou_atelier:
            self._atelier_vu = time.monotonic()
            try:
                if self._atelier is None:
                    self._atelier = await self._boucle.run_in_executor(self._fil_atelier, self._fabrique, self._bougies)
                    self._atelier_session = None
                if marche and self._atelier_session != self.broker.session:
                    await presente(demande, self.broker)
                    self._atelier_session = self.broker.session
                return await demande(question)
            except Panne as erreur:
                self._atelier = None
                raise Refus(f"Le moteur s'est arrêté sur ce script : {erreur}") from erreur

    async def decrit(self, source: str) -> dict:
        """Les réglages d'un script, et ce qu'il sait dire."""
        return await self._essaie({"op": "describe", "source": source[: reglages_scan.MAX_SOURCE]}, False)

    async def apercu(self, source: str, reglages: dict, actif: str, unite: str, regles: list) -> dict:
        """Ce qu'un script dit et dessine en ce moment sur un actif, et ce que ces règles en pensent."""
        if unite not in UNITES:
            raise Refus(f"Unité de temps inconnue : {unite}")
        if not self.broker.connecte:
            raise PasConnecte
        if actif not in self.broker.symboles:
            raise Refus("Ton broker n'a pas ce symbole.")
        config, lues = self._exige_config(), [criteres.propre(regle) for regle in regles]
        rendu = await self._essaie({
            "op": "scan", "now_ms": int(time.time() * 1000), "symbol": actif, "timeframe": unite,
            "trial": {"source": source, "inputs": reglages_scan.reglages_propres(reglages)},
            "bars": config["bougies"], "recent": 300, "forming": True,
        }, True)
        if rendu["scan"]["data"] != "ready":
            raise Refus("Le broker n'a pas encore donné ces bougies. Réessaie dans un instant.")
        return criteres.resume(rendu["scan"], lues, config["partiel"] / 100)


__all__ = ["Scanner"]
