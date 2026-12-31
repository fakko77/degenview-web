"""Le scanner : fait tourner des indicateurs sur une liste d'actifs et dit où en est chaque set-up.

Il a son propre moteur Pine, dans un fil moins prioritaire que tout le reste : il ne retarde ni les
alertes ni les graphiques. Un script reste en vie d'un passage à l'autre, tant que la mémoire le
permet, et ne calcule que les bougies nouvelles. Entre deux passages, les distances suivent le prix en
direct.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import criteres, modeles, reglages_scan
from .broker import Broker, ConnexionEnCours, PasConnecte, Refus
from .criteres import SENS, Avis
from .moteur import Moteur, Panne, Poste
from .reglages_scan import UNITES
from .replay import Replay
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
        self._poste = Poste("scanner", fabrique_moteur, self._bougies, broker)
        # Le compte des relevés affichés.
        self._session_lue = ""
        self._atelier = Poste("atelier", fabrique_moteur, self._bougies, broker)
        self._atelier_vu = 0.0
        self._verrou_atelier = asyncio.Lock()
        self.replay = Replay(self, fabrique_moteur)
        self._boucle: asyncio.AbstractEventLoop | None = None
        self._tache: asyncio.Task | None = None
        self._reveil = asyncio.Event()
        self._places: dict[tuple[str, str, str], Place] = {}
        # Les scripts à faire tourner, par indicateur, et les critères à juger, chacun avec le sien.
        self._scripts: dict[str, dict] = {}
        self._criteres: list[tuple[str, dict]] = []
        # Change avec eux : un moteur sait ainsi s'il connaît les bons.
        self._version = 0
        self._lues: dict[tuple[str, str], tuple[float, int, int | None, list[tuple]]] = {}
        self._visite = -1e9
        self.panne = ""
        # Ce que Pine Studio avait la dernière fois qu'on a regardé, et les versions qu'on n'a pas pu prendre :
        # par indicateur, le code et ce qui n'y va pas.
        self._vus = -1
        self._refusees: dict[str, tuple[str, str]] = {}
        self.config = reglages_scan.lit(self._fichier)
        self._range()

    # --- vie du service ----------------------------------------------------------------------------

    def demarre(self) -> None:
        self._boucle = asyncio.get_running_loop()
        self._tache = self._boucle.create_task(self._veille())
        self.replay.demarre()

    async def arrete(self) -> None:
        await self.replay.arrete()
        if self._tache:
            self._tache.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._tache
        self._poste.ferme()
        self._atelier.ferme()

    # --- configuration -----------------------------------------------------------------------------

    def exige_config(self) -> dict:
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
        avant = {i["id"]: i for i in (self.config or {}).get("indicateurs", [])}
        self.config = reglages_scan.propre(recue)
        for indicateur in self.config["indicateurs"]:
            ancien = avant.get(indicateur["id"])
            if ancien and indicateur["origine"] and indicateur["suit"] and indicateur["origine"] == ancien["origine"]:
                # La page a pu être ouverte avant la dernière version.
                indicateur["source"], indicateur["version_ms"] = ancien["source"], ancien["version_ms"]
        self._enregistre()
        return self.config_page()

    def _enregistre(self) -> None:
        reglages_scan.ecrit(self._fichier, self.config)
        self._vus = -1
        self._range()

    def config_page(self) -> dict:
        """La configuration et tout ce que la page propose pour la changer."""
        config, scripts = self.exige_config(), self.synchro.scripts()
        return {
            "config": config,
            "modeles": modeles.catalogue(),
            "unites": list(UNITES),
            "max_unites": reglages_scan.MAX_UNITES,
            "max_indicateurs": reglages_scan.MAX_INDICATEURS,
            "scripts": sorted(({"fiche": f, "nom": s["nom"]} for f, s in scripts.items()), key=lambda s: s["nom"].casefold()),
            "suivis": {i["id"]: self._suivi(i, scripts) for i in config["indicateurs"] if i["origine"]},
            "moteur": self._fabrique is not None,
        }

    def _suivi(self, indicateur: dict, scripts: dict[str, dict]) -> dict:
        """Où en est un indicateur par rapport à son script de Pine Studio."""
        script = scripts.get(indicateur["origine"])
        if script is None:
            return {"nom": "", "etat": "absent", "erreur": ""}
        if script["source"] == indicateur["source"]:
            return {"nom": script["nom"], "etat": "pareil", "erreur": ""}
        code, erreur = self._refusees.get(indicateur["id"], ("", ""))
        return {"nom": script["nom"], "etat": "change", "erreur": erreur if code == script["source"] else ""}

    def source(self, indicateur: dict) -> str:
        return indicateur["source"] or modeles.source(indicateur["modele"]) or ""

    def _range(self) -> None:
        """Refait la liste des calculs à tenir, en gardant ce qui reste bon."""
        config, avant = self.config, self._scripts
        if config is None:
            return
        self._version += 1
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
        changes = {i for i, script in self._scripts.items() if avant.get(i) != script}
        self._places = self.a_tenir(self._places, changes)
        self.replay.range(changes)
        self._reveil.set()

    def a_tenir(self, anciennes: dict, changes: set[str]) -> dict[tuple[str, str, str], Place]:
        """Les calculs que la configuration demande. Ceux d'avant restent, sauf quand leur script a changé."""
        places: dict[tuple[str, str, str], Place] = {}
        if self.config is None:
            return places
        for unite in self.config["unites"]:
            for actif in self.config["actifs"] or []:
                for indicateur, critere in self._criteres:
                    cle = (indicateur, actif, critere["unite"] or unite)
                    ancienne = anciennes.get(cle) if indicateur not in changes else None
                    if cle not in places:
                        places[cle] = ancienne or Place(*cle)
                        places[cle].zones.clear()
        return places

    # --- scripts de Pine Studio --------------------------------------------------------------------

    async def _defaut(self, source: str) -> str:
        """Pourquoi ce script ne peut pas tourner ; rien s'il le peut."""
        if not source.strip():
            return "le script est vide"
        if len(source) > reglages_scan.MAX_SOURCE:
            return "le script est trop long"
        try:
            erreurs = (await self.decrit(source))["errors"]
        except Refus as refus:
            return str(refus)
        return f"ligne {erreurs[0]['line']} : {erreurs[0]['message']}" if erreurs else ""

    async def _suit_pine_studio(self) -> None:
        """Prend la dernière version des scripts suivis, dès qu'elle est enregistrée dans Pine Studio et si
        elle tourne. Un script collé ou importé qui s'y trouve aussi est suivi à son tour."""
        rang = self.synchro.rang
        if rang == self._vus or self._fabrique is None or self.config is None:
            return
        config, scripts, change = self.config, self.synchro.scripts(), False
        for indicateur in config["indicateurs"]:
            if not indicateur["source"] or not indicateur["suit"]:
                continue
            if not indicateur["origine"]:
                sien = reglages_scan.code(indicateur["source"])
                indicateur["origine"] = next((f for f, s in scripts.items() if reglages_scan.code(s["source"]) == sien), "")
                change |= bool(indicateur["origine"])
            script = scripts.get(indicateur["origine"])
            if script is None or script["source"] == indicateur["source"]:
                continue
            erreur = await self._defaut(script["source"])
            if self.config is not config:
                return  # d'autres réglages entre-temps : on recommence avec eux
            if erreur:
                self._refusees[indicateur["id"]] = script["source"], erreur
            else:
                self._refusees.pop(indicateur["id"], None)
                indicateur["source"], indicateur["version_ms"], change = script["source"], int(time.time() * 1000), True
        if change:
            self._enregistre()
        self._vus = rang

    # --- bougies -----------------------------------------------------------------------------------

    def _bougies(self, nom: str, unite: str, nombre: int, depuis: int | None, jusqua: int | None = None) -> list[tuple]:
        """Appelé par un moteur, depuis son propre fil."""
        if jusqua is not None:
            return self.replay.archive.bougies(nom, unite, nombre, depuis, jusqua)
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

    # --- ce que partagent le direct et le backtest ---------------------------------------------------

    def peut(self) -> bool:
        return bool(self._fabrique and self.config and self.broker.en_ligne)

    def visite(self) -> bool:
        """Une page regarde le direct."""
        return time.monotonic() - self._visite < VISITE_S

    def actifs(self) -> list[str]:
        return (self.config or {}).get("actifs") or []

    def plus_petite(self) -> int:
        """La durée de la plus petite unité du scan, en secondes."""
        return min((UNITES[place.unite] for place in self._places.values()), default=3600)

    def a_de_la_place(self) -> bool:
        """Un script de plus peut rester en vie."""
        return self._poste.memoire + self.replay.memoire < self._budget

    def deborde(self, poste: Poste) -> None:
        """Un moteur s'est arrêté : le prochain gardera moins, si c'est la mémoire qui a manqué."""
        if poste.memoire > self._budget:
            self._budget = max(int(self._budget * 0.7), 64 * MO)
        poste.libere()

    async def tient(self, poste: Poste, places: dict) -> None:
        await poste.tient(self._version, {i: s["script"] for i, s in self._scripts.items()}, list(places))

    def question(self, place: Place) -> dict:
        script = self._scripts[place.indicateur]
        return {
            "now_ms": int(time.time() * 1000), "script": place.indicateur, "symbol": place.actif, "timeframe": place.unite,
            "bars": script["bougies"], "recent": 300, "forming": True, "only": script["parties"],
        }

    # --- boucle ------------------------------------------------------------------------------------

    def _change_de_compte(self) -> None:
        """Un autre broker a d'autres bougies : rien de ce qui a été calculé ne vaut plus."""
        self._session_lue = self.broker.session
        self._lues.clear()
        self._places = {cle: Place(*cle) for cle in self._places}
        self.replay.oublie()

    def _suivante(self) -> Place | None:
        maintenant, visite = time.time(), self.visite()
        if self.replay.actif and not visite:
            return None  # le backtest a la machine pour lui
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
                    self.exige_config()
                    await self._suit_pine_studio()
                if self.broker.connecte and self._session_lue != self.broker.session:
                    self._change_de_compte()
                place = self._suivante() if self.peut() and self.config["marche"] else None
                if place is None:
                    self._menage()
                    self._reveil.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._reveil.wait(), 2)
                    continue
                await self._poste.prepare()
                await self.tient(self._poste, self._places)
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
                self.deborde(self._poste)
                for autre in self._places.values():
                    autre.gardee = False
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

    def _menage(self) -> None:
        """Rend la mémoire de ce qui ne sert plus."""
        gene = self.replay.actif and self._poste.memoire > self._budget / 2
        if self._poste.moteur and self.config and (gene or not self.config["marche"]):
            self._poste.libere()
            for place in self._places.values():
                place.gardee = False
        if time.monotonic() - self._atelier_vu > ATELIER_S and not self._verrou_atelier.locked():
            self._atelier.libere()

    async def _calcule(self, place: Place) -> None:
        prix = self.broker.prix.get(place.actif)
        tick = prix.temps if prix else 0
        garde = place.gardee or self.a_de_la_place()
        releve, cout = await self._poste.scanne({**self.question(place), "keep": garde})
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

    @staticmethod
    def _avis(place: Place, critere: dict, sens: str, partiel: float, prix: float | None) -> Avis | None:
        releve = place.releve
        if releve is None:
            return Avis("erreur" if place.erreur else "attente", 0.0, place.erreur or "calcul en cours")
        if releve["error"]:
            return Avis("erreur", 0.0, f"le script s'est arrêté : {releve['error']}")
        regle = critere["regle"]
        if regle["genre"] == "zone" and critere["id"] not in place.zones:
            place.zones[critere["id"]] = criteres.zones_du_critere(regle, releve)
        return criteres.juge(
            regle, sens, releve, releve["close"] if prix is None else prix, partiel, place.zones.get(critere["id"])
        )

    def _ligne(self, actif: str, unite: str, partiel: float, places: dict, voulus: list, prix: float | None) -> dict:
        infos = self.broker.symboles.get(actif)
        ligne = {"actif": actif, "unite": unite, "titre": infos["description"] if infos else "", "erreur": ""}
        if infos is None and self.broker.connecte:
            return {**ligne, "erreur": "Ton broker n'a pas ce symbole."}
        decimales = infos["digits"] if infos else 5
        calcules, cotes, courant = [], {}, prix
        juges: dict[str, dict[str, tuple[float, Avis]]] = {sens: {} for sens in SENS}
        for sens in SENS:
            avis = []
            for indicateur, critere in voulus:
                place = places[indicateur, actif, critere["unite"] or unite]
                lu = self._avis(place, critere, sens, partiel, prix)
                if place.releve:
                    calcules.append(place.calcule)
                    courant = place.releve["close"] if courant is None else courant
                if lu is None:
                    continue
                juges[sens][critere["id"]] = critere["poids"], lu
                avis.append({
                    "id": critere["id"], "nom": critere["nom"], "poids": critere["poids"], "unite": critere["unite"],
                    "etat": lu.etat, "credit": round(lu.credit, 3), "detail": lu.detail,
                })
            cotes[sens] = {"note": criteres.note(list(juges[sens].values())), "criteres": avis}
        return {
            **ligne, "prix": None if courant is None else f"{courant:.{decimales}f}", **cotes,
            "meilleur": criteres.meilleur(juges),
            "pret": all(a["etat"] != "attente" for s in SENS for a in cotes[s]["criteres"]),
            "calcule_ms": int(min(calcules) * 1000) if calcules else 0,
        }

    async def lignes(self, places: dict, cours: dict[str, float]) -> list[dict]:
        """Le tableau que donnent ces calculs, avec ces prix."""
        # Tels qu'ils sont maintenant : les réglages peuvent changer pendant que les autres passent.
        config, voulus, rendues = self.exige_config(), self._criteres, []
        for unite in config["unites"]:
            for actif in config["actifs"] or []:
                rendues.append(self._ligne(actif, unite, config["partiel"] / 100, places, voulus, cours.get(actif)))
                if len(rendues) % 40 == 0:
                    await asyncio.sleep(0)  # les prix et les alertes n'attendent pas la fin d'un long tableau
        return rendues

    def commun(self, config: dict, connues: list[Place]) -> dict:
        """Ce que la page doit savoir du scanner, en direct comme en backtest."""
        return {
            "marche": config["marche"],
            "connecte": self.broker.connecte,
            "en_ligne": self.broker.en_ligne,
            "moteur": self._fabrique is not None,
            "criteres": sum(1 for _, c in self._criteres if c["poids"]),
            # Ce qu'un script demande et que le broker n'a pas : il tourne sans.
            "manquantes": sorted({m for p in connues if p.releve for m in p.releve["missing"]})[:20],
        }

    async def etat(self) -> dict:
        self._visite = time.monotonic()
        self._reveil.set()
        config, places = self.exige_config(), self._places
        connues = [p for p in places.values() if not self.broker.connecte or p.actif in self.broker.symboles]
        return {
            **self.commun(config, connues),
            "panne": self.panne,
            "faits": sum(1 for p in connues if p.releve is not None or p.rates),
            "total": len(connues),
            "lignes": await self.lignes(places, {nom: prix.bid for nom, prix in self.broker.prix.items()}),
        }

    # --- atelier : essayer un script avant de l'ajouter ----------------------------------------------

    async def _essaie(self, question: dict, marche: bool = True) -> dict:
        """Un moteur à part, pour que la page n'attende pas la fin d'un passage."""
        if self._fabrique is None:
            raise Refus("Le moteur des scripts manque sur ce serveur.")
        async with self._verrou_atelier:
            self._atelier_vu = time.monotonic()
            try:
                await self._atelier.prepare(marche)
                return await self._atelier.demande(question)
            except Panne as erreur:
                self._atelier.libere()
                raise Refus(f"Le moteur s'est arrêté sur ce script : {erreur}") from erreur

    async def moments(self, **heures: list[int]) -> dict:
        """Des heures UTC à l'heure du serveur du broker (`to_server`), ou l'inverse (`to_utc`), en secondes."""
        return await self._essaie({"op": "moments", **heures})

    async def decrit(self, source: str, reglages: dict | None = None) -> dict:
        """Les réglages d'un script, et ce qu'il sait dire. Certains ne se changent que selon les autres : ceux
        qu'on lui donne."""
        return await self._essaie({
            "op": "describe", "source": source[: reglages_scan.MAX_SOURCE], "inputs": reglages_scan.reglages_propres(reglages),
        }, marche=False)

    async def apercu(
        self, source: str, reglages: dict, actif: str, unite: str, regles: list, date: int | None = None
    ) -> dict:
        """Ce qu'un script dit et dessine sur un actif, maintenant ou à une date passée, et ce que ces règles
        en pensent."""
        if unite not in UNITES:
            raise Refus(f"Unité de temps inconnue : {unite}")
        if not self.broker.connecte:
            raise PasConnecte
        if actif not in self.broker.symboles:
            raise Refus("Ton broker n'a pas ce symbole.")
        config, lues = self.exige_config(), [criteres.propre(regle) for regle in regles]
        rendu = await self._essaie({
            "op": "scan", "now_ms": int(time.time() * 1000), "past_ms": date, "symbol": actif, "timeframe": unite,
            "trial": {"source": source, "inputs": reglages_scan.reglages_propres(reglages)},
            "bars": config["bougies"], "recent": 300, "forming": True,
        })
        if rendu["scan"]["data"] != "ready":
            raise Refus(
                "Ton broker n'a pas ces bougies à cette date." if date else
                "Le broker n'a pas encore donné ces bougies. Réessaie dans un instant."
            )
        return criteres.resume(rendu["scan"], lues, config["partiel"] / 100)


__all__ = ["Scanner"]
