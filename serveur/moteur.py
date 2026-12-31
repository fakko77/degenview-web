"""Le moteur Pine de DegenView, compilé en WebAssembly, qui fait vivre les alertes de tes scripts.

Le module n'a accès à rien : il demande ses bougies et l'heure, et rend les signaux. Il tourne dans
son propre fil, un appel à la fois.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path

import wasmtime

journal = logging.getLogger("degenview-web.moteur")
MEMOIRE_MAX = 1536 * 1024 * 1024
# Les alertes et le scanner ont chacun leur moteur : un seul compile le module, les autres le relisent.
_COMPILATION = threading.Lock()
# L'heure en millisecondes, sans passer par Python : un script qui tourne la demande des milliers de fois, et
# Python ne répond qu'à un fil à la fois. Plusieurs moteurs passeraient leur temps à s'attendre.
HORLOGE = """(module
  (import "wasi_snapshot_preview1" "clock_time_get" (func $heure (param i32 i64 i32) (result i32)))
  (memory (export "memory") 1)
  (func (export "now_ms") (result f64)
    (drop (call $heure (i32.const 0) (i64.const 1) (i32.const 0)))
    (f64.div (f64.convert_i64_u (i64.load (i32.const 0))) (f64.const 1000000))))"""

# Symbole, unité, nombre, « à partir de » ; pour un moment passé, aussi « jusqu'à ».
Bougies = Callable[..., list[tuple]]


class Panne(Exception):
    """Le module s'est arrêté : il faut en créer un nouveau."""


class Moteur:
    def __init__(self, fichier: Path, cache: Path, bougies: Bougies, heure: Callable[[], float] | None = None):
        """`heure` : une autre horloge que celle de la machine."""
        self._bougies = bougies
        self._heure = heure
        self._verrou = threading.Lock()
        self._machine = wasmtime.Engine()
        with _COMPILATION:
            self._module = self._charge(fichier, cache)
        self.derniere_ligne = ""
        self.demarre()

    def _charge(self, fichier: Path, cache: Path) -> wasmtime.Module:
        """Le module, compilé une fois puis gardé : la compilation prend plusieurs secondes."""
        octets = fichier.read_bytes()
        empreinte = hashlib.sha256(octets + version("wasmtime").encode()).hexdigest()[:20]
        garde = cache / f"moteur-{empreinte}.cwasm"
        if garde.exists():
            try:
                return wasmtime.Module.deserialize_file(self._machine, str(garde))
            except wasmtime.WasmtimeError:
                garde.unlink(missing_ok=True)
        module = wasmtime.Module(self._machine, octets)
        for ancien in cache.glob("moteur-*.cwasm"):
            ancien.unlink(missing_ok=True)
        provisoire = garde.with_suffix(".tmp")
        provisoire.write_bytes(module.serialize())
        provisoire.replace(garde)
        return module

    def demarre(self) -> None:
        self._magasin = wasmtime.Store(self._machine)
        self._magasin.set_limits(memory_size=MEMOIRE_MAX)
        lien = wasmtime.Linker(self._machine)
        i32, i64 = wasmtime.ValType.i32(), wasmtime.ValType.i64()
        lien.define(self._magasin, "host", "now_ms", self._horloge())
        lien.define_func("host", "bars", wasmtime.FuncType([i32, i32], [i64]), self._donne, access_caller=True)
        lien.define_func("host", "log", wasmtime.FuncType([i32, i32], []), self._note, access_caller=True)
        exports = lien.instantiate(self._magasin, self._module).exports(self._magasin)
        self._memoire, self._alloue = exports["memory"], exports["alloc"]
        self._libere, self._appelle = exports["free"], exports["call"]
        exports["start"](self._magasin)

    def _horloge(self) -> wasmtime.Func:
        if heure := self._heure:
            return wasmtime.Func(self._magasin, wasmtime.FuncType([], [wasmtime.ValType.f64()]), lambda: heure() * 1000.0)
        # Ce petit module a droit à l'horloge de la machine ; celui des scripts ne voit que `now_ms`.
        self._magasin.set_wasi(wasmtime.WasiConfig())
        lien = wasmtime.Linker(self._machine)
        lien.define_wasi()
        return lien.instantiate(self._magasin, wasmtime.Module(self._machine, HORLOGE)).exports(self._magasin)["now_ms"]

    def _note(self, appelant, adresse: int, longueur: int) -> None:
        texte = bytes(appelant["memory"].read(appelant, adresse, adresse + longueur)).decode("utf-8", "replace")
        self.derniere_ligne = texte
        journal.warning("%s", texte)

    def _donne(self, appelant, adresse: int, longueur: int) -> int:
        """Répond au module qui demande des bougies : six nombres par bougie."""
        memoire = appelant["memory"]
        question = json.loads(bytes(memoire.read(appelant, adresse, adresse + longueur)))
        try:
            passe = {"jusqua": question["until"]} if "until" in question else {}
            lignes = self._bougies(question["name"], question["period"], question["count"], question.get("since"), **passe)
        except Exception as erreur:  # noqa: BLE001 - une série absente n'arrête pas les autres alertes
            journal.warning("bougies de %s %s : %s", question.get("name"), question.get("period"), erreur)
            return 0
        if not lignes:
            return 0
        nombres = array.array("d")
        for t, o, h, b, c, v, *_ in lignes:
            nombres.extend((t, o, h, b, c, v))
        if sys.byteorder != "little":
            nombres.byteswap()
        octets = nombres.tobytes()
        place = appelant["alloc"](appelant, len(octets)) & 0xFFFFFFFF
        appelant["memory"].write(appelant, octets, place)
        paquet = (place << 32) | len(octets)
        return paquet - (1 << 64) if paquet >= 1 << 63 else paquet

    def demande(self, question: dict) -> dict:
        with self._verrou:
            octets = json.dumps(question, ensure_ascii=False).encode()
            try:
                adresse = self._alloue(self._magasin, len(octets)) & 0xFFFFFFFF
                self._memoire.write(self._magasin, octets, adresse)
                paquet = self._appelle(self._magasin, adresse, len(octets)) & 0xFFFFFFFFFFFFFFFF
                place, longueur = paquet >> 32, paquet & 0xFFFFFFFF
                reponse = json.loads(bytes(self._memoire.read(self._magasin, place, place + longueur)))
                self._libere(self._magasin, place, longueur)
            except (wasmtime.WasmtimeError, wasmtime.Trap) as erreur:
                raise Panne(self.derniere_ligne or str(erreur)) from erreur
        if "error" in reponse:
            raise ValueError(reponse["error"])
        return reponse

    def memoire(self) -> int:
        """Ce que le module occupe, en octets. À demander depuis le fil qui l'appelle."""
        with self._verrou:
            return self._memoire.data_len(self._magasin)


async def presente(demande: Callable[[dict], Awaitable[dict]], broker) -> None:
    """Donne à un moteur les symboles du broker et son horloge : à refaire quand le broker change."""
    symboles = list(broker.symboles.values())
    await demande({"op": "markets", "symbols": symboles})
    paire = next((s for s in ("EURUSD", "GBPUSD", "USDJPY") if s in broker.symboles), None) or next(
        (s["name"] for s in symboles if s["base"] and s["name"].startswith("EURUSD")), None
    ) or next((s["name"] for s in symboles if s["base"]), None)
    heures, tick = [], None
    if paire:
        heures = [b[0] for b in await broker.bougies(paire, "H1", 9000)]
        vu = broker.prix.get(paire)
        tick = vu.temps if vu else None
    horloge = await demande({"op": "clock", "hours": heures, "tick": tick, "now_ms": int(time.time() * 1000)})
    journal.info("horloge du broker : %s", horloge.get("clock"))


def doucement() -> None:
    """Le fil qui appelle passe après les autres."""
    with contextlib.suppress(OSError, AttributeError):
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)


class Poste:
    """Un moteur dans son propre fil, moins prioritaire que le reste du serveur : il ne retarde ni les
    alertes ni les graphiques. Il se crée au premier besoin et connaît les marchés du broker."""

    def __init__(self, nom: str, fabrique: Callable[[Bougies], Moteur] | None, bougies: Bougies, broker):
        self._fabrique, self._bougies, self._broker = fabrique, bougies, broker
        self._fil = ThreadPoolExecutor(1, nom, initializer=doucement)
        self.moteur: Moteur | None = None
        # Ce que le moteur occupe, en octets.
        self.memoire = 0
        # Les bougies qui ont manqué à son dernier calcul : le script a pu tourner sans, et ne rien en dire.
        self.echec = ""
        # Le compte qu'il connaît, et la liste des scripts qu'il garde en vie.
        self._session: str | None = None
        self._tenus: object = None
        self._verrou = asyncio.Lock()

    def _lit(self, *demande, **passe) -> list[tuple]:
        """Appelé par le moteur, depuis son fil."""
        try:
            return self._bougies(*demande, **passe)
        except Exception as erreur:
            self.echec = str(erreur) or "Le broker met trop de temps à répondre."
            raise

    async def fait(self, action: Callable, *valeurs):
        """Dans le fil du moteur, où attendre le broker ne bloque personne d'autre."""
        return await asyncio.get_running_loop().run_in_executor(self._fil, action, *valeurs)

    async def demande(self, question: dict) -> dict:
        assert self.moteur is not None
        return await self.fait(self.moteur.demande, question)

    async def prepare(self, marche: bool = True) -> None:
        """`marche` : il lui faut les symboles du broker et son horloge."""
        assert self._fabrique is not None
        async with self._verrou:
            if self.moteur is None:
                self.moteur = await self.fait(self._fabrique, self._lit)
                self._session = self._tenus = None
            if marche and self._session != self._broker.session:
                await presente(self.demande, self._broker)
                self._session, self._tenus = self._broker.session, None

    async def tient(self, liste: object, scripts: dict[str, dict], places: list[tuple]) -> None:
        """Dit au moteur quels scripts garder en vie, et où. `liste` change quand ils changent."""
        if self._tenus != liste:
            await self.demande({"op": "watch", "scripts": scripts, "places": places})
            self._tenus = liste

    async def scanne(self, question: dict) -> tuple[dict, float]:
        """Le relevé, et le temps de calcul sans l'attente du broker."""
        moteur = self.moteur
        assert moteur is not None

        def passe() -> tuple[dict, float, int]:
            self.echec, debut = "", time.thread_time()
            rendu = moteur.demande({"op": "scan", **question})["scan"]
            return rendu, time.thread_time() - debut, moteur.memoire()

        releve, cout, memoire = await self.fait(passe)
        if self.moteur is moteur:
            self.memoire = memoire
        return releve, cout

    def libere(self) -> None:
        """Rend sa mémoire : le prochain calcul repartira d'un moteur neuf."""
        self.moteur, self.memoire = None, 0

    def ferme(self) -> None:
        self._fil.shutdown(wait=False, cancel_futures=True)
