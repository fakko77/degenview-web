"""Un faux terminal web MT5, pour tester sans broker : même poignée de main chiffrée, mêmes messages.

Il sert la page `/terminal` qui annonce son serveur, accepte un compte, donne des symboles, des
bougies calculées et des ticks. Il note chaque commande reçue : les tests vérifient qu'aucun ordre
n'est jamais envoyé.
"""

from __future__ import annotations

import asyncio
import http
import json
import math
import os
import random
import struct
import time
import zlib
from itertools import groupby

from pymt5.constants import PROP_FIXED_STRING, PROP_I32, PROP_U16
from pymt5.crypto import AESCipher, initial_cipher
from pymt5.protocol import SeriesCodec, pack_outer, unpack_outer
from pymt5.schemas import SYMBOL_BASIC_SCHEMA, TICK_SCHEMA
from pymt5.types import LOGIN_RESPONSE_SCHEMA
from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.http11 import Response

PERIODES = {1: 1, 5: 5, 15: 15, 30: 30, 16385: 60, 16388: 240, 16408: 1440, 32769: 10080, 49153: 43200}
SYMBOLES = {
    "EURUSD": (1, 5, "Forex\\Majors\\EURUSD", "Euro vs US Dollar", 1.10),
    "GBPUSD": (2, 5, "Forex\\Majors\\GBPUSD", "Pound Sterling vs US Dollar", 1.27),
    "USDJPY": (3, 3, "Forex\\Majors\\USDJPY", "US Dollar vs Yen", 150.0),
    "XAUUSD": (4, 2, "Metals\\XAUUSD", "Gold vs US Dollar", 2650.0),
    "US500": (5, 2, "Indices\\US500", "US 500 Cash", 6000.0),
}
SEMAINE = 7 * 86400
# Comme chez MetaTrader, où toutes les unités viennent des mêmes prix : celles-ci s'assemblent.
ASSEMBLEES = {60: 30, 240: 30, 10080: 1440}


def decalage(utc: float) -> int:
    """GMT+2, GMT+3 pendant l'heure d'été américaine, comme la plupart des brokers de change."""
    t = time.gmtime(utc)
    mars = 8 + (6 - time.gmtime(calendrier(t.tm_year, 3, 8)).tm_wday) % 7
    novembre = 1 + (6 - time.gmtime(calendrier(t.tm_year, 11, 1)).tm_wday) % 7
    return 3 * 3600 if calendrier(t.tm_year, 3, mars) + 7 * 3600 <= utc < calendrier(t.tm_year, 11, novembre) + 6 * 3600 else 2 * 3600


def calendrier(annee: int, mois: int, jour: int) -> int:
    import calendar

    return calendar.timegm((annee, mois, jour, 0, 0, 0))


def ouvert(serveur_s: int) -> bool:
    """Le marché, à l'heure du serveur : du lundi 0 h au vendredi minuit."""
    return time.gmtime(serveur_s).tm_wday < 5


class FauxTerminal:
    def __init__(self, serveur="VantageInternational-Demo", login=12345678, mot_de_passe="motdepasse", toujours_ouvert=True, long=False):
        self.serveur, self.login, self.mot_de_passe = serveur, login, mot_de_passe
        self.commandes: list[int] = []
        self.lectures: list[tuple[str, int]] = []  # les bougies demandées : symbole, unité en minutes
        self.entetes: list[dict] = []
        self.connexions: set = set()
        self.forces: dict[str, float] = {}
        self.toujours_ouvert = toujours_ouvert
        self.long = long  # bougies à 56 octets
        self.plafond = 0  # nombre de bougies au plus par réponse
        self.muet = False
        self.port = 0

    # --- marché -------------------------------------------------------------------------------

    def prix(self, nom: str, serveur_s: float) -> float:
        base = SYMBOLES[nom][4]
        n = SYMBOLES[nom][0]
        x = serveur_s / 60
        return base * (
            1 + 0.010 * math.sin(x / 1900 + n) + 0.004 * math.sin(x / 310 + 2 * n) + 0.0012 * math.sin(x / 47 + n)
            + 0.0004 * math.sin(x / 7.3)
        )

    def maintenant(self) -> float:
        t = time.time()
        return t + decalage(t)

    def bougies(self, nom: str, minutes: int, de: int, a: int) -> list[tuple]:
        duree = minutes * 60
        a = min(a, int(self.maintenant()))
        if minutes in ASSEMBLEES:
            recul = 4 * 86400 if duree == SEMAINE else 0  # semaines ouvertes le dimanche
            fines = self.bougies(nom, ASSEMBLEES[minutes], de + -(de + recul) % duree, a - (a + recul) % duree + duree - 1)
            groupes = [(o, list(zip(*groupe))) for o, groupe in groupby(fines, lambda b: b[0] - (b[0] + recul) % duree)]
            return [(o, g[1][0], max(g[2]), min(g[3]), g[4][-1], sum(g[5]), sum(g[6])) for o, g in groupes]
        debut = None if minutes == 43200 else de + -de % duree
        lignes = []
        ouvertures = []
        if debut is None:
            t = time.gmtime(de)
            annee, mois = t.tm_year, t.tm_mon
            while (o := calendrier(annee, mois, 1)) <= a:
                if o >= de:
                    ouvertures.append((o, calendrier(annee + mois // 12, mois % 12 + 1, 1)))
                mois += 1
                if mois > 12:
                    annee, mois = annee + 1, 1
        else:
            ouvertures = [(o, o + duree) for o in range(debut, a + 1, duree)]
        decimales = SYMBOLES[nom][1]
        for o, fin in ouvertures:
            if minutes <= 1440 and not self.toujours_ouvert and not ouvert(o):
                continue
            borne = min(fin, self.maintenant())
            pas = max((borne - o) / 12, 1)
            points = [round(self.prix(nom, o + k * pas), decimales) for k in range(int((borne - o) // pas) + 1)]
            force = self.forces.get(nom)
            if force is not None and fin > self.maintenant():
                points.append(force)
            lignes.append((o, points[0], max(points), min(points), points[-1], 10 + len(points) * minutes, 3))
        return lignes

    def sert(self, nom: str, minutes: int, de: int, a: int) -> list[tuple]:
        self.lectures.append((nom, minutes))
        return self.bougies(nom, minutes, de, a)

    def prix_actuel(self, nom: str) -> float:
        return self.forces.get(nom, round(self.prix(nom, self.maintenant()), SYMBOLES[nom][1]))

    # --- protocole ----------------------------------------------------------------------------

    async def _page(self, connexion, requete):
        if "upgrade" in requete.headers.get("connection", "").lower():
            return None
        if requete.path.split("?")[0] != "/terminal":
            return Response(404, "Not Found", Headers(), b"")
        page = (
            "<!doctype html><script>window.__terminal_params = "
            + json.dumps({"trade_server": self.serveur, "build": 5000}) + ";</script>"
        ).encode()
        return Response(http.HTTPStatus.OK, "OK", Headers({"Content-Type": "text/html", "Content-Length": str(len(page)), "Connection": "close"}), page)

    async def _client(self, ws):
        self.entetes.append(dict(ws.request.headers.raw_items()))
        chiffre, abonnes = initial_cipher(), set()
        etat = {"entre": False}
        envoi = asyncio.Lock()

        async def repond(commande: int, corps: bytes, code: int = 0) -> None:
            clair = os.urandom(2) + struct.pack("<HB", commande, code) + corps
            async with envoi:
                await ws.send(pack_outer(chiffre.encrypt(clair)))

        async def ticks() -> None:
            while True:
                await asyncio.sleep(0.25)
                if self.muet or not etat["entre"]:
                    continue
                corps = b""
                for nom, (numero, *_rest) in SYMBOLES.items():
                    if numero in abonnes and (self.toujours_ouvert or ouvert(int(self.maintenant()))):
                        prix = self.prix_actuel(nom)
                        champs = [numero, int(self.maintenant()), 3, prix, prix * 1.00002, 0.0, 0, random.randrange(1000), 0]
                        corps += SeriesCodec.serialize([{**c, "propValue": v} for c, v in zip(TICK_SCHEMA, champs)])
                if corps:
                    await repond(8, corps)

        self.connexions.add(ws)
        tache = asyncio.create_task(ticks())
        try:
            async for trame in ws:
                _, _, corps = unpack_outer(trame)
                clair = chiffre.decrypt(corps)
                commande = struct.unpack_from("<H", clair, 2)[0]
                charge = clair[4:]
                self.commandes.append(commande)
                if self.muet:
                    continue
                if commande == 0:
                    cle = os.urandom(32)
                    await repond(0, struct.pack("<H", 5000) + os.urandom(64) + cle)
                    chiffre = AESCipher(cle)
                elif commande == 28:
                    texte = charge.decode("utf-16-le", "ignore")
                    bon = self.mot_de_passe in texte and struct.pack("<Q", self.login) in charge
                    if not bon:
                        await repond(28, b"", 1)
                        continue
                    etat["entre"] = True
                    valeurs = [os.urandom(LOGIN_RESPONSE_SCHEMA[0].get("propLength", 0)), 42]
                    await repond(28, SeriesCodec.serialize([{**c, "propValue": v} for c, v in zip(LOGIN_RESPONSE_SCHEMA, valeurs)]))
                elif commande in (6, 34):
                    corps = struct.pack("<I", len(SYMBOLES))
                    for nom, (numero, decimales, chemin, titre, _) in SYMBOLES.items():
                        valeurs = [nom, titre, decimales, numero, chemin, 0, "", 0]
                        corps += SeriesCodec.serialize([{**c, "propValue": v} for c, v in zip(SYMBOL_BASIC_SCHEMA, valeurs)])
                    await repond(commande, struct.pack("<I", len(corps)) + zlib.compress(corps) if commande == 34 else corps)
                elif commande == 7:
                    nombre = struct.unpack_from("<I", charge)[0]
                    abonnes.clear()
                    abonnes.update(struct.unpack_from(f"<{nombre}I", charge, 4))
                    await repond(7, b"")
                elif commande == 11:
                    nom, periode, de, a = SeriesCodec.parse(
                        charge, [(PROP_FIXED_STRING, "", 64), (PROP_U16, 0), (PROP_I32, 0), (PROP_I32, 0)]
                    )
                    lignes = self.sert(nom, PERIODES[periode], de, a)
                    if self.plafond:
                        lignes = lignes[: self.plafond]
                    forme = "<i4dqiq" if self.long else "<i4dqi"
                    await repond(11, b"".join(struct.pack(forme, *l, *([0] if self.long else [])) for l in lignes))
                else:
                    await repond(commande, b"")
        finally:
            tache.cancel()
            self.connexions.discard(ws)

    async def demarre(self, port: int = 0, ssl=None) -> int:
        self._serveur = await serve(self._client, "127.0.0.1", port, process_request=self._page, max_size=None, ssl=ssl, compression=None)
        self.port = self._serveur.sockets[0].getsockname()[1]
        return self.port

    async def coupe(self) -> None:
        for ws in list(self.connexions):
            await ws.close()

    async def arrete(self) -> None:
        self._serveur.close()
        await self._serveur.wait_closed()


__all__ = ["FauxTerminal", "SYMBOLES", "decalage"]
