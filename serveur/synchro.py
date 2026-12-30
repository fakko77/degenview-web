"""La synchronisation de DegenView entre tes appareils : graphiques, dessins, scripts, alertes.

C'est le service du portage web d'origine (`web/worker/src/sync`), sur SQLite au lieu de Cloudflare.
Chaque appareil garde sa propre base ; celle-ci ne fait que passer les changements.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import secrets
import sqlite3
from pathlib import Path

PAGE = 200
MAX_CONTENU = 1_000_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS zone (seule INTEGER PRIMARY KEY CHECK (seule = 1), presente INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS fiche (
  name TEXT PRIMARY KEY, schema_version INTEGER NOT NULL, revision INTEGER NOT NULL,
  origin_device TEXT NOT NULL, modified_ms INTEGER NOT NULL, payload BLOB NOT NULL, tag INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS changement (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, writer TEXT NOT NULL, kind TEXT NOT NULL
);
"""
CHAMPS = "name, schema_version, revision, origin_device, modified_ms, payload, tag"


class Synchro:
    def __init__(self, fichier: Path, compte: str):
        self.base = sqlite3.connect(fichier, isolation_level=None)
        self.base.execute("PRAGMA journal_mode = WAL")
        self.base.executescript(SCHEMA)
        self.compte = hashlib.sha256(f"degenview-sync:{compte}".encode()).hexdigest()

    @property
    def rang(self) -> int:
        """Grandit à chaque changement reçu."""
        return self.base.execute("SELECT MAX(seq) FROM changement").fetchone()[0] or 0

    def scripts(self) -> dict[str, dict]:
        """Les scripts enregistrés dans Pine Studio : leur nom et leur code, par nom de fiche."""
        lus = {}
        for fiche, contenu in self.base.execute("SELECT name, payload FROM fiche WHERE name LIKE 'script.%'").fetchall():
            with contextlib.suppress(ValueError, KeyError, TypeError):
                script = json.loads(contenu)
                lus[fiche] = {"nom": str(script["name"]), "source": str(script["source"])}
        return lus

    def repond(self, route: str, corps: dict) -> tuple[int, dict]:
        if route == "account":
            return 200, {"status": "available", "user_hash": self.compte}
        if route == "zone":
            self._zone(corps.get("op") == "delete")
            return 200, {}
        if route == "send":
            changements = corps.get("changes")
            return 200, self._envoi(str(corps.get("device") or ""), changements if isinstance(changements, list) else [])
        if route == "fetch":
            return 200, self._lecture(
                str(corps.get("device") or ""), int(corps.get("token") or 0), bool(corps.get("catch_up"))
            )
        return 404, {"error": "not found"}

    def _zone(self, supprime: bool) -> None:
        self.base.execute("BEGIN IMMEDIATE")
        if supprime:
            self.base.execute("DELETE FROM fiche")
            self.base.execute("DELETE FROM changement")
            self.base.execute("INSERT INTO changement (name, writer, kind) VALUES ('', '', 'zone_deleted')")
        self.base.execute(
            "INSERT INTO zone VALUES (1, ?) ON CONFLICT (seule) DO UPDATE SET presente = excluded.presente",
            (0 if supprime else 1,),
        )
        self.base.execute("COMMIT")

    @staticmethod
    def _fil(ligne: tuple) -> dict:
        noms = CHAMPS.split(", ")
        fiche = dict(zip(noms, ligne))
        fiche["payload"] = base64.b64encode(fiche["payload"]).decode()
        return fiche

    def _envoi(self, appareil: str, changements: list[dict]) -> dict:
        sauves, supprimes, rates = [], [], []

        def rate(c: dict, genre: str, message: str, **reste) -> None:
            rates.append({"seq": c.get("seq"), "name": c.get("name"), "kind": genre, "message": message, **reste})

        presente = self.base.execute("SELECT presente FROM zone").fetchone()
        if presente and not presente[0]:
            for c in changements:
                rate(c, "zone_not_found", "The zone does not exist.")
            return {"saved": sauves, "deleted": supprimes, "failed": rates}
        for c in changements:
            nom = str(c.get("name"))
            if c.get("op") == "delete":
                self.base.execute("BEGIN IMMEDIATE")
                self.base.execute("DELETE FROM fiche WHERE name = ?", (nom,))
                self.base.execute("INSERT INTO changement (name, writer, kind) VALUES (?, ?, 'deleted')", (nom, appareil))
                self.base.execute("COMMIT")
                supprimes.append({"seq": c.get("seq"), "name": nom})
                continue
            fiche = c.get("record")
            if not fiche:
                rate(c, "unknown", "A save without a record.")
                continue
            contenu = base64.b64decode(fiche["payload"])
            if len(contenu) > MAX_CONTENU:
                rate(c, "too_large", "The record is too large.")
                continue
            marque = secrets.randbelow(2**53 - 1) + 1
            champs = (
                fiche["schema_version"], fiche["revision"], fiche["origin_device"], fiche["modified_ms"], contenu, marque,
            )
            self.base.execute("BEGIN IMMEDIATE")
            if c.get("tag") is None:
                ecrit = self.base.execute(
                    f"INSERT INTO fiche ({CHAMPS}) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (name) DO NOTHING",
                    (nom, *champs),
                ).rowcount
            else:
                ecrit = self.base.execute(
                    "UPDATE fiche SET schema_version = ?, revision = ?, origin_device = ?, modified_ms = ?,"
                    " payload = ?, tag = ? WHERE name = ? AND tag = ?",
                    (*champs, nom, c["tag"]),
                ).rowcount
            if ecrit:
                self.base.execute("INSERT INTO changement (name, writer, kind) VALUES (?, ?, 'saved')", (nom, appareil))
            self.base.execute("COMMIT")
            if ecrit:
                sauves.append({"seq": c.get("seq"), "name": nom, "tag": marque})
                continue
            existante = self.base.execute(f"SELECT {CHAMPS} FROM fiche WHERE name = ?", (nom,)).fetchone()
            if existante:
                rate(c, "server_record_changed", "The record changed in the cloud.", server_record=self._fil(existante))
            else:
                rate(c, "unknown_item", "The record no longer exists in the cloud.")
        return {"saved": sauves, "deleted": supprimes, "failed": rates}

    def _lecture(self, appareil: str, jeton: int, rattrapage: bool) -> dict:
        lignes = self.base.execute(
            "SELECT seq, name, writer, kind FROM changement WHERE seq > ? ORDER BY seq LIMIT ?", (jeton, PAGE * 4)
        ).fetchall()
        noms: dict[str, None] = {}
        dernier, encore, zone_a, evenement = jeton, False, -1, None
        for seq, nom, auteur, genre in lignes:
            if len(noms) >= PAGE and nom not in noms:
                encore = True
                break
            dernier = seq
            if genre == "zone_deleted":
                zone_a, evenement = seq, "deleted"
                continue
            if genre == "saved" and seq > zone_a:
                evenement = None
            if auteur == appareil and not rattrapage:
                continue
            noms[nom] = None
        if not encore and len(lignes) == PAGE * 4:
            encore = True
        fiches, supprimees = [], []
        for nom in noms:
            ligne = self.base.execute(f"SELECT {CHAMPS} FROM fiche WHERE name = ?", (nom,)).fetchone()
            if ligne:
                fiches.append(self._fil(ligne))
            else:
                supprimees.append(nom)
        return {"records": fiches, "deletions": supprimees, "zone_event": evenement, "token": dernier, "more": encore}
