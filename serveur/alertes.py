"""Les alertes de DegenView, surveillées par le serveur même quand aucun appareil n'est ouvert.

Chaque page envoie ses alertes dès qu'elles changent. Le serveur suit les prix à chaque tick, avec
les règles de DegenView, et fait tourner les alertes des scripts dans le moteur Pine de DegenView.
Il n'envoie qu'une notification par signal, quel que soit le nombre d'appareils ouverts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .broker import Broker, PasConnecte, Prix
from .moteur import Moteur, Panne
from .notifications import Notifications

journal = logging.getLogger("degenview-web.alertes")

SCHEMA = """
-- `version` monte chaque fois que l'alerte est réarmée ou changée.
CREATE TABLE IF NOT EXISTS alerte (
  genre TEXT NOT NULL, id TEXT NOT NULL, contenu TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
  depuis_ms INTEGER NOT NULL, declenchee_ms INTEGER NOT NULL DEFAULT 0,
  precedent REAL, armee INTEGER, PRIMARY KEY (genre, id)
) WITHOUT ROWID;
-- Ce que chaque appareil a dit en dernier de chaque alerte.
CREATE TABLE IF NOT EXISTS connue (
  appareil TEXT NOT NULL, genre TEXT NOT NULL, id TEXT NOT NULL, contenu TEXT NOT NULL,
  PRIMARY KEY (appareil, genre, id)
) WITHOUT ROWID;
-- `appareil` : celui qui l'a supprimée, vide pour le panneau du site.
CREATE TABLE IF NOT EXISTS supprimee (
  genre TEXT NOT NULL, id TEXT NOT NULL, appareil TEXT NOT NULL, quand_ms INTEGER NOT NULL,
  PRIMARY KEY (genre, id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS signal (cle TEXT PRIMARY KEY, quand_ms INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS journal (
  id INTEGER PRIMARY KEY AUTOINCREMENT, quand_ms INTEGER NOT NULL, titre TEXT NOT NULL,
  texte TEXT NOT NULL, appareils INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS reglage (nom TEXT PRIMARY KEY, valeur TEXT NOT NULL) WITHOUT ROWID;
"""
GENRES = ("prix", "scripts")
MAX_ALERTES = 500
PASSE_S = 1.5


def maintenant_ms() -> int:
    return int(time.time() * 1000)


# --- règles des alertes de prix (model/alert/mod.rs et engine.rs de DegenView) -------------------

HAUSSE = {"crossesAbove", "risesBy"}
BAISSE = {"crossesBelow", "fallsBy"}


def prete(tag: str, cible: float, prix: float) -> bool:
    """Vrai si le prix est du côté d'où l'alerte attend le franchissement."""
    if tag in HAUSSE:
        return prix < cible
    if tag in BAISSE:
        return prix > cible
    return tag == "crosses"


def franchit(tag: str, cible: float, avant: float, apres: float) -> bool:
    """Vrai si le prix a traversé la cible. S'y poser compte."""
    monte = avant < cible <= apres
    descend = avant > cible >= apres
    if tag in HAUSSE:
        return monte
    if tag in BAISSE:
        return descend
    return tag == "crosses" and (monte or descend)


class AlertePrix:
    def __init__(self, contenu: dict, version: int, precedent: float | None, armee: bool | None):
        self.id = contenu["id"]
        self.version = version
        self.symbole = contenu["cle"].partition(":")[2]
        self.tag, self.cible = contenu["tag"], float(contenu["cible"])
        self.une_fois = contenu.get("frequence") != "EveryTime"
        self.contenu = contenu
        self.precedent = precedent
        if armee is None:
            armee = prete(self.tag, self.cible, precedent) if precedent is not None else True
        self.armee = armee

    def juge(self, prix: float) -> bool:
        """Vrai si ce prix déclenche l'alerte."""
        declenche = False
        est_prete = prete(self.tag, self.cible, prix)
        if self.precedent is None:
            # Le premier prix dit seulement de quel côté on se trouve.
            self.armee = est_prete
        else:
            if not self.armee and est_prete:
                self.armee = True
            if self.armee and franchit(self.tag, self.cible, self.precedent, prix):
                declenche = True
                self.armee = est_prete
        self.precedent = prix
        return declenche


def nom_de(contenu: dict) -> str:
    """`EURUSD`, et non le `EUR` que DegenView donne comme nom court d'une paire."""
    source, _, symbole = contenu["cle"].partition(":")
    return symbole if source == "MT5" else contenu.get("nom") or symbole


def surveillable(contenu: dict) -> str:
    """Vide si le serveur sait suivre cette alerte de prix, sinon pourquoi il ne le peut pas."""
    if not contenu["cle"].startswith("MT5:"):
        return "Ce marché ne vient pas de ton broker : l'alerte ne marche que site ouvert."
    if contenu.get("convertie"):
        return "Un prix converti dans une autre monnaie n'est suivi que site ouvert."
    if contenu["tag"] not in HAUSSE | BAISSE | {"crosses"} or contenu.get("cible") is None:
        return "Cette condition n'est pas connue du serveur."
    return ""


DEFINITION = {
    "prix": ("cle", "tag", "cible", "pourcent", "convertie", "frequence"),
    "scripts": ("source", "inputs", "symbol_key", "timeframe"),
}
DEFINITION_SCRIPT = ("selector", "frequency", "construction", "libraries", "expiresAtMs")


def definition(genre: str, contenu: dict) -> list:
    """Ce qui décide de quand l'alerte se déclenche : ni son nom, ni sa note, ni son état."""
    champs = [contenu.get(c) for c in DEFINITION[genre]]
    if genre == "scripts":
        reglages = contenu.get("snapshot") or {}
        champs += [reglages.get(c) for c in DEFINITION_SCRIPT]
    return champs


MOTIFS = {
    "loading": "En attente des bougies du broker.",
    "market": "Ce marché ne vient pas de ton broker : l'alerte ne marche que site ouvert.",
    "timeframe": "Cette unité de temps n'est pas connue du serveur.",
    "old": "Alerte d'un ancien format : recrée-la dans DegenView.",
}


class Alertes:
    def __init__(
        self,
        fichier: Path,
        broker: Broker,
        notifications: Notifications,
        fabrique_moteur: Callable[[Callable], Moteur] | None,
    ):
        self.base = sqlite3.connect(fichier, isolation_level=None)
        self.base.execute("PRAGMA journal_mode = WAL")
        self.base.executescript(SCHEMA)
        self.broker = broker
        self.notifications = notifications
        self._fabrique = fabrique_moteur
        self._moteur: Moteur | None = None
        self._fil = ThreadPoolExecutor(1, "moteur")
        self._boucle: asyncio.AbstractEventLoop | None = None
        self._taches: set[asyncio.Task] = set()
        self._prix: dict[str, list[AlertePrix]] = {}
        self._scripts: list[tuple[dict, int]] = []
        self.etats: dict[str, dict] = {}
        self.panne = ""
        self._scripts_changes = True
        self._session_vue = None
        self._reprise = int(self._reglage("derniere_passe", "0")) or None
        self._charge()
        broker.ecoute(self._tick)

    # --- vie du service ----------------------------------------------------------------------

    def demarre(self) -> None:
        self._boucle = asyncio.get_running_loop()
        self._lance(self._veille())
        self._lance(self._garde_souvent())

    async def arrete(self) -> None:
        for tache in list(self._taches):
            tache.cancel()
        for tache in list(self._taches):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await tache
        self._garde_prix()
        self._fil.shutdown(wait=False, cancel_futures=True)

    def _lance(self, travail) -> None:
        tache = asyncio.get_running_loop().create_task(travail)
        self._taches.add(tache)
        tache.add_done_callback(self._taches.discard)

    def _reglage(self, nom: str, defaut: str = "") -> str:
        ligne = self.base.execute("SELECT valeur FROM reglage WHERE nom = ?", (nom,)).fetchone()
        return ligne[0] if ligne else defaut

    def _regle(self, nom: str, valeur: str) -> None:
        self.base.execute(
            "INSERT INTO reglage VALUES (?, ?) ON CONFLICT (nom) DO UPDATE SET valeur = excluded.valeur", (nom, valeur)
        )

    # --- ce que les pages envoient -----------------------------------------------------------

    def recoit(self, appareil: str, listes: dict[str, list[dict]]) -> dict:
        """Prend les alertes d'un appareil. Rend celles que le serveur a déclenchées ou retirées,
        pour que la page se mette à jour."""
        maintenant = maintenant_ms()
        rendu: dict[str, dict[str, list[str]]] = {"declenchees": {}, "retirees": {}}
        self.base.execute("BEGIN IMMEDIATE")
        try:
            for genre in GENRES:
                if genre not in listes:
                    continue
                recues = {str(a["id"]): a for a in listes[genre][:MAX_ALERTES]}
                avant = dict(
                    self.base.execute(
                        "SELECT id, contenu FROM connue WHERE appareil = ? AND genre = ?", (appareil, genre)
                    )
                )
                for perdue in avant.keys() - recues.keys():
                    self._supprime(genre, perdue, appareil, maintenant)
                declenchees, retirees = [], []
                for numero, contenu in recues.items():
                    sort = self._prend(genre, numero, contenu, avant.get(numero), appareil, maintenant)
                    if sort == "retiree":
                        retirees.append(numero)
                    elif sort == "declenchee":
                        declenchees.append(numero)
                rendu["declenchees"][genre] = declenchees
                rendu["retirees"][genre] = retirees
            self.base.execute("COMMIT")
        except BaseException:
            self.base.execute("ROLLBACK")
            raise
        self._charge()
        return rendu

    def _supprime(self, genre: str, numero: str, appareil: str, quand: int) -> None:
        self.base.execute("DELETE FROM alerte WHERE genre = ? AND id = ?", (genre, numero))
        self.base.execute("DELETE FROM connue WHERE genre = ? AND id = ?", (genre, numero))
        self.base.execute(
            "INSERT INTO supprimee VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET"
            " appareil = excluded.appareil, quand_ms = excluded.quand_ms",
            (genre, numero, appareil, quand),
        )

    @staticmethod
    def _active(genre: str, contenu: dict) -> bool:
        return contenu.get("etat") == "Active" if genre == "prix" else contenu.get("state") == "active"

    def _prend(self, genre: str, numero: str, contenu: dict, avant: str | None, appareil: str, maintenant: int) -> str:
        """Ce qu'un appareil dit d'une alerte. Seul ce qui a changé depuis la dernière fois compte :
        un appareil resté fermé longtemps, ou qui vient de la recevoir par la synchronisation, ne
        réarme pas une alerte déjà déclenchée."""
        precedent = contenu.pop("precedent", None)
        texte = json.dumps(contenu, ensure_ascii=False, sort_keys=True)
        active = self._active(genre, contenu)
        ligne = self.base.execute(
            "SELECT contenu, declenchee_ms FROM alerte WHERE genre = ? AND id = ?", (genre, numero)
        ).fetchone()
        if ligne is None:
            tombe = self.base.execute(
                "SELECT appareil FROM supprimee WHERE genre = ? AND id = ?", (genre, numero)
            ).fetchone()
            # L'appareil qui l'a supprimée peut la rétablir (« Annuler ») ; pour les autres, elle est partie.
            if tombe and tombe[0] != appareil:
                return "retiree"
            self.base.execute("DELETE FROM supprimee WHERE genre = ? AND id = ?", (genre, numero))
            self.base.execute(
                "INSERT INTO alerte (genre, id, contenu, depuis_ms, precedent) VALUES (?, ?, ?, ?, ?)",
                (genre, numero, texte, maintenant, precedent),
            )
        self.base.execute(
            "INSERT INTO connue VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET contenu = excluded.contenu",
            (appareil, genre, numero, texte),
        )
        if ligne is None:
            return ""
        ancien, declenchee = json.loads(ligne[0]), ligne[1]
        change = definition(genre, contenu) != definition(genre, ancien)
        if texte == avant or (avant is None and not change):
            return "declenchee" if declenchee and active else ""
        relancee = active and avant is not None and not self._active(genre, json.loads(avant))
        if change or relancee:
            self.base.execute(
                "UPDATE alerte SET contenu = ?, version = version + 1, depuis_ms = ?, declenchee_ms = 0,"
                " precedent = ?, armee = NULL WHERE genre = ? AND id = ?",
                (texte, maintenant, precedent, genre, numero),
            )
            return ""
        self.base.execute("UPDATE alerte SET contenu = ? WHERE genre = ? AND id = ?", (texte, genre, numero))
        return "declenchee" if declenchee and active else ""

    def retire(self, genre: str, numero: str) -> None:
        self._supprime(genre, numero, "", maintenant_ms())
        self._charge()

    # --- chargement et affichage -------------------------------------------------------------

    def _charge(self) -> None:
        anciens = {a.id: a for liste in self._prix.values() for a in liste}
        self._prix = {}
        scripts = []
        for genre, contenu, version, depuis, declenchee, precedent, armee in self.base.execute(
            "SELECT genre, contenu, version, depuis_ms, declenchee_ms, precedent, armee FROM alerte"
        ).fetchall():
            contenu = json.loads(contenu)
            if declenchee or not self._active(genre, contenu):
                continue
            if genre == "scripts":
                scripts.append((contenu, depuis))
            elif not surveillable(contenu):
                alerte = anciens.get(contenu["id"])
                if alerte and alerte.version == version:
                    alerte.contenu = contenu
                else:
                    alerte = AlertePrix(contenu, version, precedent, None if armee is None else bool(armee))
                self._prix.setdefault(alerte.symbole, []).append(alerte)
        if scripts != self._scripts:
            self._scripts, self._scripts_changes = scripts, True

    def liste(self) -> list[dict]:
        """Toutes les alertes connues, avec leur état, pour le panneau du site."""
        rendu = []
        for genre, numero, contenu, declenchee in self.base.execute(
            "SELECT genre, id, contenu, declenchee_ms FROM alerte ORDER BY depuis_ms DESC"
        ):
            contenu = json.loads(contenu)
            fiche = {"genre": genre, "id": numero, "declenchee_ms": declenchee, "note": contenu.get("note") or ""}
            active = self._active(genre, contenu)
            if genre == "prix":
                fiche["titre"] = f"{nom_de(contenu)} {self._condition(contenu)}"
                souci = surveillable(contenu)
            else:
                reglages = contenu.get("snapshot") or {}
                nom = (reglages.get("name") or "").strip() or contenu.get("script_name") or "Script"
                fiche["titre"] = f"{nom} · {contenu['symbol_key'].partition(':')[2]} {contenu['timeframe']}"
                etat = self.etats.get(numero, {})
                souci = etat.get("error") or MOTIFS.get(etat.get("data", ""), "") or self.panne
                if not souci and etat.get("missing"):
                    souci = "Séries que ton broker n'a pas : " + ", ".join(etat["missing"])
            if declenchee:
                fiche["etat"], fiche["detail"] = "déclenchée", ""
            elif not active:
                fiche["etat"], fiche["detail"] = "en pause", ""
            elif souci:
                fiche["etat"], fiche["detail"] = "à vérifier", souci
            elif not self.broker.connecte:
                fiche["etat"], fiche["detail"] = "en attente", "Connecte ton broker pour la surveiller."
            else:
                fiche["etat"], fiche["detail"] = "surveillée", ""
            rendu.append(fiche)
        return rendu

    def historique(self, nombre: int = 50) -> list[dict]:
        lignes = self.base.execute(
            "SELECT quand_ms, titre, texte, appareils FROM journal ORDER BY id DESC LIMIT ?", (nombre,)
        )
        return [dict(zip(("quand_ms", "titre", "texte", "appareils"), ligne)) for ligne in lignes]

    def _texte_prix(self, contenu: dict, prix: float) -> str:
        infos = self.broker.symboles.get(contenu["cle"].partition(":")[2])
        return f"{prix:.{infos['digits']}f}" if infos else f"{prix:g}"

    def _condition(self, contenu: dict) -> str:
        cible = contenu.get("cible")
        if cible is None:
            return ""
        texte = self._texte_prix(contenu, float(cible))
        pourcent = contenu.get("pourcent")
        return {
            "crossesAbove": f"passe au-dessus de {texte}",
            "crossesBelow": f"passe sous {texte}",
            "crosses": f"croise {texte}",
            "risesBy": f"monte de {pourcent:g} % ({texte})" if pourcent is not None else f"monte à {texte}",
            "fallsBy": f"baisse de {pourcent:g} % ({texte})" if pourcent is not None else f"baisse à {texte}",
        }.get(contenu["tag"], texte)

    # --- alertes de prix ---------------------------------------------------------------------

    def _tick(self, symbole: str, prix: Prix) -> None:
        alertes = self._prix.get(symbole)
        if not alertes:
            return
        finies = []
        for alerte in alertes:
            if not alerte.juge(prix.bid):
                continue
            if alerte.une_fois:
                finies.append(alerte)
                self.base.execute(
                    "UPDATE alerte SET declenchee_ms = ? WHERE genre = 'prix' AND id = ?", (maintenant_ms(), alerte.id)
                )
            contenu = alerte.contenu
            texte = f"Cours : {self._texte_prix(contenu, prix.bid)}"
            if contenu.get("note"):
                texte = f"{contenu['note']}\n{texte}"
            self._previent(f"{nom_de(contenu)} {self._condition(contenu)}", texte, f"prix-{alerte.id}")
        for alerte in finies:
            alertes.remove(alerte)

    def _garde_prix(self) -> None:
        for liste in self._prix.values():
            for alerte in liste:
                self.base.execute(
                    "UPDATE alerte SET precedent = ?, armee = ? WHERE genre = 'prix' AND id = ? AND version = ?",
                    (alerte.precedent, int(alerte.armee), alerte.id, alerte.version),
                )

    async def _garde_souvent(self) -> None:
        """Garde le dernier prix vu : un franchissement pendant un redémarrage n'est pas perdu."""
        while True:
            await asyncio.sleep(20)
            self._garde_prix()
            self.base.execute("DELETE FROM signal WHERE quand_ms < ?", (maintenant_ms() - 60 * 86400_000,))
            self.base.execute("DELETE FROM supprimee WHERE quand_ms < ?", (maintenant_ms() - 365 * 86400_000,))

    async def suit_les_symboles(self) -> None:
        """S'abonne aux prix des alertes en cours."""
        for symbole in list(self._prix):
            if symbole in self.broker.symboles:
                with contextlib.suppress(Exception):
                    await self.broker.suit(symbole)

    # --- alertes des scripts -----------------------------------------------------------------

    def _bougies(self, nom: str, unite: str, nombre: int, depuis: int | None) -> list[tuple]:
        """Appelé par le moteur, depuis son propre fil."""
        assert self._boucle is not None
        lignes = asyncio.run_coroutine_threadsafe(self.broker.bougies(nom, unite, nombre), self._boucle).result(90)
        return lignes if depuis is None else [ligne for ligne in lignes if ligne[0] >= depuis]

    async def _demande(self, question: dict) -> dict:
        assert self._boucle is not None and self._moteur is not None
        return await self._boucle.run_in_executor(self._fil, self._moteur.demande, question)

    async def _prepare(self) -> None:
        """Donne au moteur les symboles du broker, son horloge, puis les alertes."""
        assert self._boucle is not None and self._fabrique is not None
        if self._moteur is None:
            self._moteur = await self._boucle.run_in_executor(self._fil, self._fabrique, self._bougies)
            self._session_vue = None
        if self._session_vue != self.broker.session:
            symboles = list(self.broker.symboles.values())
            await self._demande({"op": "markets", "symbols": symboles})
            paire = next((s for s in ("EURUSD", "GBPUSD", "USDJPY") if s in self.broker.symboles), None) or next(
                (s["name"] for s in symboles if s["base"] and s["name"].startswith("EURUSD")), None
            ) or next((s["name"] for s in symboles if s["base"]), None)
            heures, tick = [], None
            if paire:
                heures = [b[0] for b in await self.broker.bougies(paire, "H1", 9000)]
                vu = self.broker.prix.get(paire)
                tick = vu.temps if vu else None
            horloge = await self._demande({"op": "clock", "hours": heures, "tick": tick, "now_ms": maintenant_ms()})
            journal.info("horloge du broker : %s", horloge.get("clock"))
            self._session_vue, self._scripts_changes = self.broker.session, True
        if self._scripts_changes:
            self._scripts_changes = False
            await self._demande(
                {"op": "alerts", "alerts": [{"alert": a, "since_ms": depuis} for a, depuis in self._scripts]}
            )

    async def _veille(self) -> None:
        while True:
            await asyncio.sleep(PASSE_S)
            if self._fabrique is None or not self.broker.connecte or not (self._scripts or self._scripts_changes):
                continue
            try:
                await self._prepare()
                if self._scripts:
                    await self._passe()
                self.panne = ""
            except asyncio.CancelledError:
                raise
            except PasConnecte:
                continue
            except Panne as erreur:
                journal.error("le moteur s'est arrêté, je le relance : %s", erreur)
                self.panne, self._moteur = f"Le moteur s'est arrêté : {erreur}", None
                await asyncio.sleep(10)
            except Exception as erreur:  # noqa: BLE001 - la surveillance continue quoi qu'il arrive
                journal.exception("surveillance des scripts")
                self.panne = str(erreur)
                await asyncio.sleep(10)

    async def _passe(self) -> None:
        maintenant = maintenant_ms()
        question = {
            "op": "pass",
            "now_ms": maintenant,
            "as_of_ms": maintenant if self.broker.en_ligne else min(maintenant, self.broker.vu_ms),
            "resumed_ms": self._reprise,
        }
        rapport = await self._demande(question)
        self._reprise = maintenant
        self._regle("derniere_passe", str(maintenant))
        self.etats = {str(e["id"]): e for e in rapport["status"]}
        for signal in rapport["fired"]:
            self._signale(signal)

    def _signale(self, signal: dict) -> None:
        numero = str(signal["id"])
        if signal["claim"]:
            nouveau = self.base.execute(
                "INSERT OR IGNORE INTO signal VALUES (?, ?)", (signal["claim"], maintenant_ms())
            ).rowcount
            if not nouveau:
                return
        if signal["only_once"]:
            pris = self.base.execute(
                "UPDATE alerte SET declenchee_ms = ? WHERE genre = 'scripts' AND id = ? AND declenchee_ms = 0",
                (maintenant_ms(), numero),
            ).rowcount
            if not pris:
                return
            self._charge()
        titre = f"{signal['name'] or signal['script'] or 'Script'} · {signal['symbol']} {signal['timeframe']}"
        self._previent(titre, signal["message"] or signal["note"] or "Signal", f"script-{numero}-{signal['time']}")

    # --- envoi -------------------------------------------------------------------------------

    def _previent(self, titre: str, texte: str, etiquette: str) -> None:
        numero = self.base.execute(
            "INSERT INTO journal (quand_ms, titre, texte, appareils) VALUES (?, ?, ?, 0)",
            (maintenant_ms(), titre, texte),
        ).lastrowid
        self.base.execute("DELETE FROM journal WHERE id <= ?", (numero - 1000,))
        journal.info("alerte : %s", titre)

        async def envoie() -> None:
            recus = await self.notifications.envoie(titre, texte, etiquette)
            self.base.execute("UPDATE journal SET appareils = ? WHERE id = ?", (recus, numero))

        self._lance(envoie())


