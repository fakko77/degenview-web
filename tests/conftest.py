import pytest

from serveur import terminal_web
from serveur.broker import Broker

from .faux_terminal import FauxTerminal

DEMO = "VantageInternational-Demo"


@pytest.fixture
async def terminal(monkeypatch):
    faux = FauxTerminal()
    port = await faux.demarre()
    monkeypatch.setattr(Broker, "_uri", staticmethod(lambda hote: f"ws://127.0.0.1:{port}/terminal"))

    async def verifie(self, hote, serveur):
        reponse = await self.client.get(f"http://127.0.0.1:{port}/terminal")
        return terminal_web.annonce(reponse.text, serveur)

    monkeypatch.setattr(terminal_web.Annuaire, "_verifie", verifie)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    yield faux
    await faux.arrete()


@pytest.fixture
async def broker(terminal):
    b = Broker()
    await b.connexion(12345678, "motdepasse", DEMO, "demo")
    yield b
    await b.deconnexion()
