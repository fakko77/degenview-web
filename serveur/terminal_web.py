"""Trouve et vérifie l'adresse du terminal web MT5 d'un broker.

Chaque broker héberge son propre terminal web, et une adresse ne sert qu'un serveur de trading.
La page `https://<hôte>/terminal` annonce ce serveur. On la lit avant toute connexion : un mot de
passe ne part jamais vers un hôte qui n'annonce pas exactement le serveur demandé.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

# Domaines sur lesquels un broker héberge ses terminaux web, avec quelques noms d'hôte courants à
# essayer. Un essai n'est retenu que si la page annonce le bon serveur.
DOMAINES = {"vantageinternational": ["vtgmt5web.com"], "vantagemarkets": ["vtgmt5web.com"]}
# Vantage numérote ses terminaux (www, www2, www14...), sans suivre le numéro du serveur.
NUMEROS = range(1, 41)

IDENTITE = "DegenView-Web/1.0 (lecteur de cours personnel)"


class AdresseInconnue(Exception):
    """Aucune adresse vérifiée pour ce serveur."""


class MauvaisServeur(Exception):
    """L'adresse donnée n'annonce pas le serveur demandé."""


def hote_de(adresse: str) -> str:
    """L'hôte (et le port s'il y en a un) d'une adresse collée depuis un navigateur."""
    adresse = adresse.strip()
    if "://" not in adresse:
        adresse = "https://" + adresse
    parties = urlsplit(adresse)
    if parties.scheme not in ("https", "wss") or not parties.hostname or parties.username:
        raise MauvaisServeur("L'adresse doit commencer par https://")
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", parties.hostname.lower()):
        raise MauvaisServeur("Cette adresse n'est pas valable.")
    return parties.hostname.lower() + (f":{parties.port}" if parties.port else "")


def annonce(page: str, serveur: str) -> bool:
    """Vrai si la page du terminal web annonce exactement ce serveur."""
    debut = page.find("__terminal_params")
    if debut < 0:
        return False
    bloc = page[debut : debut + 20_000]
    noms = re.findall(r"[\"']([^\"'\\]{2,64})[\"']", bloc)
    return any(nom.strip().lower() == serveur.strip().lower() for nom in noms)


def candidats(serveur: str) -> list[str]:
    prefixe, _, suite = serveur.partition("-")
    suite = re.sub(r"[^a-z0-9]", "", suite.lower())  # Demo, Live 5 -> demo, live5
    noms = []
    for domaine in DOMAINES.get(prefixe.lower(), []):
        for nom in (suite, f"mt5{suite}", f"mt5-{suite}", f"{suite}-mt5", f"web{suite}", f"{prefixe.lower()}-{suite}"):
            if nom:
                noms.append(f"{nom}.{domaine}")
        noms += [domaine, f"www.{domaine}"] + [f"www{n}.{domaine}" for n in NUMEROS]
    return list(dict.fromkeys(noms))


class Annuaire:
    """Les adresses déjà vérifiées, gardées dans `terminaux.json`."""

    def __init__(self, fichier: Path, client: httpx.AsyncClient):
        self.fichier = fichier
        self.client = client
        try:
            self.connus: dict[str, str] = json.loads(fichier.read_text("utf-8"))
        except (OSError, ValueError):
            self.connus = {}

    async def _verifie(self, hote: str, serveur: str) -> bool:
        try:
            reponse = await self.client.get(
                f"https://{hote}/terminal",
                headers={"User-Agent": IDENTITE},
                follow_redirects=False,
                timeout=8,
            )
        except httpx.HTTPError:
            return False
        return reponse.status_code == 200 and annonce(reponse.text, serveur)

    async def trouve(self, serveur: str, adresse: str = "") -> str:
        """L'hôte vérifié du serveur. Lève une erreur claire sinon."""
        if adresse.strip():
            hote = hote_de(adresse)
            if not await self._verifie(hote, serveur):
                raise MauvaisServeur(
                    f"La page https://{hote}/terminal n'annonce pas le serveur {serveur}. "
                    "Vérifie le nom du serveur, ou l'adresse du terminal web."
                )
            return self._retient(serveur, hote)
        connu = self.connus.get(serveur.lower())
        if connu and await self._verifie(connu, serveur):
            return connu
        # Quelques-uns à la fois : l'un après l'autre, les hôtes muets feraient attendre des minutes.
        hotes, lot = candidats(serveur), 8
        for debut in range(0, len(hotes), lot):
            groupe = hotes[debut : debut + lot]
            bons = await asyncio.gather(*(self._verifie(hote, serveur) for hote in groupe))
            for hote, bon in zip(groupe, bons):
                if bon:
                    return self._retient(serveur, hote)
        raise AdresseInconnue(
            f"Je n'ai pas trouvé le terminal web du serveur {serveur}. Ouvre le terminal web MT5 "
            "depuis le site de ton broker, copie l'adresse de la page et colle-la ici, une seule fois."
        )

    def _retient(self, serveur: str, hote: str) -> str:
        if self.connus.get(serveur.lower()) != hote:
            self.connus[serveur.lower()] = hote
            self.fichier.write_text(json.dumps(self.connus, indent=2), "utf-8")
        return hote
