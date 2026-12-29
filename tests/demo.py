"""Lance le vrai serveur, branché sur le faux terminal : `python -m tests.demo [port]`.

Rien n'est contourné dans le serveur : seules l'adresse du terminal et la poignée de main TLS
changent, ici, dans les tests.
"""

import asyncio
import json
import logging
import os
import sys
import tempfile

import uvicorn

from serveur import app as application
from serveur import terminal_web
from serveur.broker import Broker

from .faux_terminal import FauxTerminal


async def principal(port: int) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s : %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("pymt5").setLevel(logging.WARNING)
    terminal = FauxTerminal()
    adresse = f"127.0.0.1:{await terminal.demarre()}"
    Broker._uri = staticmethod(lambda hote: f"ws://{adresse}/terminal")

    async def verifie(self, hote, serveur):
        reponse = await self.client.get(f"http://{adresse}/terminal")
        return terminal_web.annonce(reponse.text, serveur)

    terminal_web.Annuaire._verifie = verifie
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    os.environ.setdefault("DEGENVIEW_MOT_DE_PASSE", "demo-demo-demo")
    os.environ.setdefault("DEGENVIEW_DONNEES", tempfile.mkdtemp(prefix="degenview-web-demo-"))
    reglages = application.Reglages()


    async def prix_forces():
        """Pour les captures : `{"EURUSD": 1.12}` dans DEGENVIEW_PRIX fixe le prix du faux broker."""
        fichier = os.environ.get("DEGENVIEW_PRIX")
        while fichier:
            await asyncio.sleep(0.2)
            try:
                terminal.forces = json.loads(open(fichier).read())
            except (OSError, ValueError):
                terminal.forces = {}

    site = application.cree(reglages)

    async def mesure(portee, recoit, envoie):
        """Avec DEGENVIEW_ACCES, note chaque requête et sa durée."""
        debut = asyncio.get_running_loop().time()
        await site(portee, recoit, envoie)
        if portee["type"] == "http" and os.environ.get("DEGENVIEW_ACCES"):
            print(f"{debut:.2f} {asyncio.get_running_loop().time() - debut:6.2f} s {portee['method']} {portee['path']}", flush=True)

    tache = asyncio.create_task(prix_forces())
    serveur = uvicorn.Server(uvicorn.Config(mesure, host="127.0.0.1", port=port, access_log=False))
    await serveur.serve()
    tache.cancel()


asyncio.run(principal(int(sys.argv[1]) if len(sys.argv) > 1 else 8090))
