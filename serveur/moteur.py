"""Le moteur Pine de DegenView, compilé en WebAssembly, qui fait vivre les alertes de tes scripts.

Le module n'a accès à rien : il demande ses bougies et l'heure, et rend les signaux. Il tourne dans
son propre fil, un appel à la fois.
"""

from __future__ import annotations

import array
import hashlib
import json
import logging
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from importlib.metadata import version
from pathlib import Path

import wasmtime

journal = logging.getLogger("degenview-web.moteur")
MEMOIRE_MAX = 1536 * 1024 * 1024
# Les alertes et le scanner ont chacun leur moteur : un seul compile le module, les autres le relisent.
_COMPILATION = threading.Lock()

Bougies = Callable[[str, str, int, int | None], list[tuple]]


class Panne(Exception):
    """Le module s'est arrêté : il faut en créer un nouveau."""


class Moteur:
    def __init__(self, fichier: Path, cache: Path, bougies: Bougies, heure: Callable[[], float] = time.time):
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
        i32, i64, f64 = wasmtime.ValType.i32(), wasmtime.ValType.i64(), wasmtime.ValType.f64()
        lien.define_func("host", "now_ms", wasmtime.FuncType([], [f64]), lambda: self._heure() * 1000.0)
        lien.define_func("host", "bars", wasmtime.FuncType([i32, i32], [i64]), self._donne, access_caller=True)
        lien.define_func("host", "log", wasmtime.FuncType([i32, i32], []), self._note, access_caller=True)
        exports = lien.instantiate(self._magasin, self._module).exports(self._magasin)
        self._memoire, self._alloue = exports["memory"], exports["alloc"]
        self._libere, self._appelle = exports["free"], exports["call"]
        exports["start"](self._magasin)

    def _note(self, appelant, adresse: int, longueur: int) -> None:
        texte = bytes(appelant["memory"].read(appelant, adresse, adresse + longueur)).decode("utf-8", "replace")
        self.derniere_ligne = texte
        journal.warning("%s", texte)

    def _donne(self, appelant, adresse: int, longueur: int) -> int:
        """Répond au module qui demande des bougies : six nombres par bougie."""
        memoire = appelant["memory"]
        question = json.loads(bytes(memoire.read(appelant, adresse, adresse + longueur)))
        try:
            lignes = self._bougies(question["name"], question["period"], question["count"], question.get("since"))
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
