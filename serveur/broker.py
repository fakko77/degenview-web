"""Le compte MetaTrader 5, lu directement sur le serveur du broker, sans MetaTrader installé.

On passe par le terminal web que le broker met à disposition de ses clients. Le protocole n'est pas
documenté : c'est la bibliothèque `mt5-web-client` (import `pymt5`) qui le parle. Ce module ne fait
que lire des cours : les commandes qui passent un ordre ou changent le compte sont retirées de la
liste des commandes que la bibliothèque a le droit d'envoyer.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import struct
import time
import types
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import pymt5.transport as _transport
import websockets
from pymt5 import MT5WebClient
from pymt5.exceptions import PyMT5Error

journal = logging.getLogger("degenview-web.broker")

IDENTITE = "DegenView-Web/1.0 (lecteur de cours personnel)"

# Ouverture, déconnexion, symboles, abonnement aux prix, bougies, fiche d'un symbole, connexion,
# signe de vie. Ni ordre (12), ni mot de passe (24), ni ouverture de compte (30, 39).
LECTURE_SEULE = frozenset({0, 2, 6, 7, 11, 18, 28, 34, 51})
_transport.VALID_COMMANDS = LECTURE_SEULE


def _ouvre_ws(adresse: str, **options):
    """La bibliothèque se présente comme un navigateur Chrome venu du site de MetaQuotes. Le serveur
    dit ce qu'il est : si le broker ne veut pas d'un programme, c'est à lui d'en décider."""
    options["user_agent_header"] = IDENTITE
    options["additional_headers"] = {"Origin": f"https://{urlsplit(adresse).netloc}"}
    return websockets.connect(adresse, **options)


_transport.websockets = types.SimpleNamespace(connect=_ouvre_ws)

MINUTES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440, "W1": 10080, "MN1": 43200}
# Les unités que le terminal web ne sert pas se plient à partir d'une unité plus fine.
PLIAGE = {
    "M2": ("M1", 2), "M3": ("M1", 3), "M4": ("M1", 4), "M6": ("M1", 6), "M10": ("M5", 10),
    "M12": ("M1", 12), "M20": ("M5", 20), "H2": ("H1", 120), "H3": ("H1", 180), "H6": ("H1", 360),
    "H8": ("H4", 480), "H12": ("H4", 720),
}
DEVISES = {
    "USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "SGD", "HKD", "NOK", "SEK", "DKK", "PLN",
    "CZK", "HUF", "TRY", "ZAR", "MXN", "CNH", "THB", "ILS", "XAU", "XAG", "XPT", "XPD", "BTC", "ETH",
}
# Le serveur du broker est souvent en avance sur l'heure UTC : on demande toujours assez loin.
AVANCE_S = 16 * 3600
MAX_BOUGIES = 60_000
# Une bougie : heure, ouverture, haut, bas, clôture, volume en ticks, spread, et parfois volume réel.
FORMATS = (struct.Struct("<i4dqi"), struct.Struct("<i4dqiq"))

Bougie = tuple[int, float, float, float, float, int, int]


class PasConnecte(Exception):
    pass


class ConnexionEnCours(Exception):
    pass


class Refus(Exception):
    """Une erreur à montrer telle quelle."""


@dataclass
class Serie:
    """Les bougies d'un symbole dans une unité servie par le broker."""

    bougies: list[Bougie] = field(default_factory=list)
    lue_a: float = 0.0
    debut_atteint: bool = False
    verrou: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class Prix:
    temps: int
    bid: float
    ask: float


def paire(nom: str) -> tuple[str, str]:
    """Les deux devises d'un symbole (`EURUSD+` -> EUR, USD), vides si ce n'est pas une paire."""
    lettres = re.sub(r"[^A-Z]", "", nom.upper())[:6]
    base, cotation = lettres[:3], lettres[3:6]
    return (base, cotation) if base in DEVISES and cotation in DEVISES else ("", "")


def decode(corps: bytes, de: int, a: int) -> list[Bougie]:
    """Les bougies d'une réponse. Deux formats existent et la longueur ne suffit pas toujours à les
    distinguer (6 longues font 7 courtes) : on garde celui dont les heures et les prix se tiennent."""
    if not corps:
        return []
    for forme in FORMATS:
        if len(corps) % forme.size:
            continue
        lignes = list(forme.iter_unpack(corps))
        heures = [ligne[0] for ligne in lignes]
        if any(b <= a_ for a_, b in zip(heures, heures[1:])) or heures[0] < de - 31 * 86400 or heures[-1] > a + 31 * 86400:
            continue
        if any(not (0 < bas <= min(o, c) and max(o, c) <= haut) for _, o, haut, bas, c, *_ in lignes):
            continue
        return [
            (t, o, h, b, c, max(v, 0), max(reste[1], 0) if len(reste) > 1 else 0) for t, o, h, b, c, v, *reste in lignes
        ]
    raise Refus("Le broker a envoyé des bougies dans un format inconnu.")


def echelle(prix: float, reference: float, decimales: int) -> float:
    """Le prix d'un tick à son échelle : certains serveurs l'envoient en points entiers."""
    if prix <= 0 or reference <= 0:
        return prix
    for candidat in (prix, prix / 10**decimales, prix * 10**decimales):
        if 0.5 < candidat / reference < 2:
            return candidat
    return prix


class Broker:
    """Une seule connexion, partagée par tous les appareils et par les alertes."""

    def __init__(self, fabrique: Callable[..., MT5WebClient] = MT5WebClient):
        self._fabrique = fabrique
        self.client: MT5WebClient | None = None
        self.serveur = ""
        self.hote = ""
        self.compte = 0
        self.en_connexion = False
        self.erreur = ""
        self.symboles: dict[str, dict] = {}
        self.prix: dict[str, Prix] = {}
        self._noms: dict[int, str] = {}
        self._series: dict[tuple[str, str], Serie] = {}
        # La dernière clôture lue de chaque symbole, qui donne leur échelle à ses ticks quand aucune
        # série n'est gardée ici.
        self._reperes: dict[str, float] = {}
        self._suivis: set[str] = set()
        # Ceux que le scanner écoute : leurs prix arrivent sans qu'une page les ait demandés.
        self._ecoutes: set[str] = set()
        self._abonnement = asyncio.Lock()
        self._ecoute: list[Callable[[str, Prix], None]] = []
        self._veille: asyncio.Task | None = None
        # La dernière fois que le broker a donné quelque chose de frais.
        self.vu_ms = 0
        # L'avance de l'heure du serveur sur l'heure UTC, dite par les ticks ; `None` avant le premier.
        self._avance: float | None = None
        self._identifiants: tuple[int, str, str, str] | None = None

    # --- connexion ---------------------------------------------------------------------------

    @staticmethod
    def _uri(hote: str) -> str:
        return f"wss://{hote}/terminal"

    @property
    def connecte(self) -> bool:
        return self.client is not None and bool(self.symboles)

    @property
    def en_ligne(self) -> bool:
        return self.connecte and self.client is not None and self.client.is_connected

    @property
    def session(self) -> str:
        """Change avec le compte ou le serveur, pas avec une simple reconnexion."""
        return f"{self.compte}@{self.serveur}"

    def _vu(self) -> None:
        self.vu_ms = int(time.time() * 1000)

    def etat(self) -> dict:
        numero = str(self.compte)
        return {
            "online": self.en_ligne,
            "server": self.serveur if self.connecte else "",
            "connected": self.connecte,
            "connecting": self.en_connexion,
            "login": "•" * max(0, len(numero) - 3) + numero[-3:] if self.connecte else "",
            "symbols": len(self.symboles),
            "error": self.erreur,
        }

    async def connexion(self, login: int, mot_de_passe: str, serveur: str, hote: str) -> None:
        if self.en_connexion:
            raise ConnexionEnCours
        self.en_connexion = True
        self.erreur = ""
        try:
            await self._ferme()
            await self._ouvre(login, mot_de_passe, serveur, hote)
            self._identifiants = (login, mot_de_passe, serveur, hote)
            self._veille = asyncio.create_task(self._surveille())
        except Exception as erreur:
            await self._ferme()
            self.erreur = self._en_clair(erreur)
            raise Refus(self.erreur) from erreur
        finally:
            self.en_connexion = False

    @staticmethod
    def _en_clair(erreur: Exception) -> str:
        texte = str(erreur)
        if "rejected login" in texte:
            return "Le broker a refusé la connexion. Vérifie le login, le mot de passe et le serveur."
        if isinstance(erreur, TimeoutError) or "timed out" in texte:
            return "Le serveur du broker n'a pas répondu à temps."
        return f"Connexion impossible : {texte or type(erreur).__name__}"

    async def _ouvre(self, login: int, mot_de_passe: str, serveur: str, hote: str) -> None:
        # Les prix des ticks arrivent tels quels : `echelle` les compare à la dernière bougie.
        client = self._fabrique(
            uri=self._uri(hote), timeout=30.0, auto_reconnect=False, tick_price_mode="normalized"
        )
        self.client = client
        client.on_tick(self._recoit)
        await client.connect()
        await client.login(login=login, password=mot_de_passe, url=hote.split(":")[0])
        infos = await client.load_symbols()
        if not infos:
            raise Refus("Connecté, mais le broker n'a renvoyé aucun symbole.")
        self.symboles = {}
        self._noms = {}
        for nom, info in infos.items():
            base, cotation = paire(nom)
            self._noms[info.symbol_id] = nom
            self.symboles[nom] = {
                "name": nom,
                "description": info.description,
                "path": info.path,
                "base": base,
                "currency": cotation or "USD",
                "digits": info.digits,
                "tick_size": 10.0**-info.digits,
                "visible": nom in self._suivis,
            }
        self.serveur, self.hote, self.compte = serveur, hote, login
        self._vu()
        if self._suivis | self._ecoutes:
            await self._abonne(self._suivis | self._ecoutes)
        journal.info("connecté à %s : %d symboles", serveur, len(self.symboles))

    async def deconnexion(self) -> None:
        self._identifiants = None
        await self._ferme()
        self.symboles = {}
        self._reperes.clear()
        self.serveur = ""
        self.erreur = ""

    async def _ferme(self) -> None:
        veille, self._veille = self._veille, None
        if veille and veille is not asyncio.current_task():
            veille.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await veille
        client, self.client = self.client, None
        self._series.clear()
        self.prix.clear()
        self._avance = None
        if client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.close(), 10)

    async def _surveille(self) -> None:
        """Se reconnecte tout seul, sans limite de temps, avec une attente qui s'allonge."""
        attente = 2.0
        while True:
            await asyncio.sleep(attente if not self.en_ligne else 2.0)
            if self.en_ligne:
                attente = 2.0
                continue
            if self._identifiants is None:
                return
            try:
                ancien, self.client = self.client, None
                if ancien is not None:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(ancien.close(), 10)
                await self._ouvre(*self._identifiants)
                # Les bougies du temps de coupure manquent : tout se relit.
                self._series.clear()
                self.erreur = ""
                attente = 2.0
            except Exception as erreur:  # noqa: BLE001 - on réessaie quoi qu'il arrive
                self.erreur = self._en_clair(erreur)
                attente = min(attente * 2, 120.0)
                journal.warning("reconnexion dans %.0f s : %s", attente, self.erreur)

    def _exige(self) -> MT5WebClient:
        if self.en_connexion:
            raise ConnexionEnCours
        if self.client is None or not self.symboles:
            raise PasConnecte
        return self.client

    # --- prix en direct ----------------------------------------------------------------------

    def ecoute(self, rappel: Callable[[str, Prix], None]) -> None:
        self._ecoute.append(rappel)

    def _recoit(self, ticks) -> None:
        self._vu()
        for tick in ticks if isinstance(ticks, list) else [ticks]:
            nom = tick.get("symbol") or self._noms.get(tick.get("symbol_id", -1))
            infos = self.symboles.get(nom or "")
            if not infos:
                continue
            reference = self._derniere_cloture(nom)
            bid = echelle(float(tick.get("bid") or 0), reference, infos["digits"])
            ask = echelle(float(tick.get("ask") or 0), reference, infos["digits"])
            avant = self.prix.get(nom)
            if bid <= 0:
                if avant is None:
                    continue
                bid = avant.bid
            prix = Prix(int(tick.get("tick_time") or 0), bid, ask if ask > 0 else (avant.ask if avant else bid))
            if prix.temps <= 0:
                continue
            # Un tick rassis (marché fermé) donne une avance trop petite : la plus grande est la bonne.
            avance = prix.temps - time.time()
            if avance <= AVANCE_S and (self._avance is None or avance > self._avance):
                self._avance = avance
            self.prix[nom] = prix
            self._applique(nom, prix)
            for rappel in self._ecoute:
                try:
                    rappel(nom, prix)
                except Exception:  # noqa: BLE001 - une alerte fautive n'arrête pas les prix
                    journal.exception("alerte sur %s", nom)

    def _derniere_cloture(self, nom: str) -> float:
        for unite in ("M1", "M5", "M15", "M30", "H1", "H4", "D1"):
            serie = self._series.get((nom, unite))
            if serie and serie.bougies:
                return serie.bougies[-1][4]
        avant = self.prix.get(nom)
        return avant.bid if avant else self._reperes.get(nom, 0.0)

    def _applique(self, nom: str, prix: Prix) -> None:
        """Fait vivre la dernière bougie de chaque série entre deux lectures (MT5 trace le bid)."""
        for (symbole, unite), serie in self._series.items():
            if symbole != nom or not serie.bougies or MINUTES[unite] > 1440:
                continue
            duree = MINUTES[unite] * 60
            ouverture, o, h, b, _, volume, reel = serie.bougies[-1]
            debut = prix.temps - prix.temps % duree
            if debut == ouverture:
                serie.bougies[-1] = (ouverture, o, max(h, prix.bid), min(b, prix.bid), prix.bid, volume + 1, reel)
            elif debut > ouverture:
                serie.bougies.append((debut, prix.bid, prix.bid, prix.bid, prix.bid, 1, 0))
                serie.lue_a = 0.0  # la bougie qui vient de fermer se relit chez le broker

    async def suit(self, nom: str) -> bool:
        client = self._exige()
        if nom not in self.symboles:
            return False
        if nom not in self._suivis or client._subscribed_ids == []:
            await self.bougies(nom, "M1", 2)  # une référence pour l'échelle des ticks
            await self._abonne({nom})
        self._suivis.add(nom)
        self.symboles[nom]["visible"] = True
        return True

    async def ecoute_les_prix(self, noms: set[str]) -> None:
        """S'abonne aux prix de symboles dont une bougie a déjà été lue, sans rien garder d'autre."""
        client = self._exige()
        abonnes = self._suivis | self._ecoutes if client._subscribed_ids else set()
        nouveaux = {nom for nom in noms - abonnes if nom in self.symboles and self._derniere_cloture(nom) > 0}
        if nouveaux:
            await self._abonne(nouveaux)
            self._ecoutes |= nouveaux

    async def _abonne(self, noms: set[str]) -> None:
        client = self.client
        if client is None:
            raise PasConnecte
        async with self._abonnement:
            connus = {nom: numero for numero, nom in self._noms.items()}
            await client.subscribe_ticks([connus[nom] for nom in noms if nom in connus])

    async def tick(self, nom: str) -> tuple[int, float] | None:
        if not await self.suit(nom):
            return None
        prix = self.prix.get(nom)
        if prix is None:
            dernieres = await self.bougies(nom, "M1", 1)
            return (dernieres[-1][0], dernieres[-1][4]) if dernieres else None
        return (prix.temps, prix.bid)

    # --- bougies -----------------------------------------------------------------------------

    async def bougies(self, nom: str, unite: str, nombre: int, jusqua: int | None = None) -> list[Bougie]:
        """Les `nombre` dernières bougies, de la plus ancienne à la plus récente, ouvertes à
        `jusqua` au plus tard (heure du serveur du broker, comme dans MetaTrader)."""
        self._exige()
        if nom not in self.symboles:
            return []
        nombre = max(1, min(int(nombre), MAX_BOUGIES))
        if unite in PLIAGE:
            source, minutes = PLIAGE[unite]
            facteur = minutes // MINUTES[source]
            fines = await self.bougies(nom, source, (nombre + 1) * facteur, None if jusqua is None else jusqua + minutes * 60 - 1)
            return [b for b in plie(fines, minutes * 60) if jusqua is None or b[0] <= jusqua][-nombre:]
        if unite not in MINUTES:
            raise Refus(f"Unité de temps inconnue : {unite}")
        serie = self._series.setdefault((nom, unite), Serie())
        async with serie.verrou:
            await self._rafraichit(nom, unite, serie)
            await self._remonte(nom, unite, serie, nombre, jusqua)
        liste = serie.bougies
        if jusqua is not None:
            liste = [b for b in liste if b[0] <= jusqua]
        return liste[-nombre:]

    async def parcourt(self, nom: str, unite: str, nombre: int, depuis: int | None = None) -> list[Bougie]:
        """Comme `bougies`, sans rien garder : le scanner lit des dizaines de symboles et son moteur a
        sa propre copie de leur histoire. Avec `depuis`, seulement les bougies ouvertes à partir de là."""
        self._exige()
        if nom not in self.symboles:
            return []
        if unite in PLIAGE:
            source, minutes = PLIAGE[unite]
            facteur = minutes // MINUTES[source]
            fines = await self.parcourt(nom, source, (nombre + 1) * facteur, depuis)
            return plie(fines, minutes * 60)[-nombre:]
        if unite not in MINUTES:
            raise Refus(f"Unité de temps inconnue : {unite}")
        gardee = self._series.get((nom, unite))
        if gardee and len(gardee.bougies) >= nombre:
            lues = await self.bougies(nom, unite, nombre)
        elif depuis is not None:
            lues = await self._lit(nom, unite, depuis, int(time.time()) + AVANCE_S)
        else:
            serie = Serie()
            await self._rafraichit(nom, unite, serie)
            await self._remonte(nom, unite, serie, max(1, min(int(nombre), MAX_BOUGIES)), None)
            lues = serie.bougies[-nombre:]
        if lues:
            self._reperes[nom] = lues[-1][4]
        return lues if depuis is None else [b for b in lues if b[0] >= depuis]

    async def entre(self, nom: str, unite: str, de: int, a: int) -> list[Bougie]:
        """Les bougies ouvertes entre deux heures du serveur, sans rien garder : le backtest du scanner
        lit loin dans le passé."""
        self._exige()
        return await self._lit(nom, unite, de, a) if nom in self.symboles else []

    def heure(self) -> float:
        """L'heure du serveur du broker, jamais en avance sur la vraie : tant qu'aucun prix ne l'a dite,
        bien avant."""
        return time.time() + (-AVANCE_S if self._avance is None else self._avance)

    async def _lit(self, nom: str, unite: str, de: int, a: int) -> list[Bougie]:
        """Les bougies ouvertes entre `de` et `a`. Si le broker en rend moins que demandé, la suite
        est relue à partir de la dernière reçue, pour ne laisser aucun trou."""
        client = self._exige()
        lues: dict[int, Bougie] = {}
        depart = max(0, de)
        for _ in range(60):
            try:
                corps = await client.get_rates_raw(nom, MINUTES[unite], depart, min(a, 2**31 - 1))
            except PyMT5Error as erreur:
                raise Refus(f"Le broker n'a pas donné les bougies de {nom} : {erreur}") from erreur
            self._vu()
            nouvelles = [b for b in decode(corps, depart, a) if de <= b[0] <= a and b[0] not in lues]
            if not nouvelles:
                break
            lues.update((b[0], b) for b in nouvelles)
            derniere = nouvelles[-1][0]
            maintenant = time.time() + (AVANCE_S if self._avance is None else self._avance)
            if min(a, maintenant) - derniere < 2 * MINUTES[unite] * 60:
                break
            depart = derniere + 1
        return [lues[t] for t in sorted(lues)]

    async def _rafraichit(self, nom: str, unite: str, serie: Serie) -> None:
        """Relit la fin de la série : toutes les 5 s, et dès qu'une bougie vient de fermer."""
        maintenant = time.monotonic()
        if serie.bougies and maintenant - serie.lue_a < 5:
            return
        fin = int(time.time()) + AVANCE_S
        duree = MINUTES[unite] * 60
        debut = serie.bougies[-1][0] - 3 * duree if serie.bougies else fin - AVANCE_S - max(500 * duree, 5 * 86400)
        nouvelles = await self._lit(nom, unite, debut, fin)
        if nouvelles:
            serie.bougies = [b for b in serie.bougies if b[0] < nouvelles[0][0]] + nouvelles
        serie.lue_a = maintenant

    async def _remonte(self, nom: str, unite: str, serie: Serie, nombre: int, jusqua: int | None) -> None:
        """Complète la série vers le passé jusqu'à en avoir assez, ou jusqu'à son début."""
        duree = MINUTES[unite] * 60
        vides = 0
        while not serie.debut_atteint and len(serie.bougies) < MAX_BOUGIES * 4:
            assez = serie.bougies if jusqua is None else [b for b in serie.bougies if b[0] <= jusqua]
            manque = nombre - len(assez)
            if manque <= 0:
                return
            fin = serie.bougies[0][0] - 1 if serie.bougies else int(time.time()) + AVANCE_S
            etendue = int(max(manque, 1000) * duree * 1.6) + 4 * 86400 * (vides + 1)
            anciennes = await self._lit(nom, unite, fin - etendue, fin)
            if anciennes:
                serie.bougies = anciennes + serie.bougies
                vides = 0
            else:
                vides += 1
                if vides >= 3 or fin - etendue <= 0:
                    serie.debut_atteint = True


def plie(bougies: list[Bougie], duree: int) -> list[Bougie]:
    """Regroupe des bougies fines en bougies de `duree` secondes, sur l'horloge du broker."""
    pliees: list[Bougie] = []
    for t, o, h, b, c, v, r in bougies:
        debut = t - t % duree
        if pliees and pliees[-1][0] == debut:
            _, o0, h0, b0, _, v0, r0 = pliees[-1]
            pliees[-1] = (debut, o0, max(h0, h), min(b0, b), c, v0 + v, r0 + r)
        else:
            pliees.append((debut, o, h, b, c, v, r))
    return pliees
