"""L'accès au site : un mot de passe, puis une session gardée dans un cookie signé."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

COOKIE = "degenview_web_session"
# La durée la plus longue que les navigateurs gardent, repartie à chaque visite.
DUREE_S = 400 * 86400
# Essais ratés permis par adresse, puis pour tout le site, sur un quart d'heure.
ESSAIS_ADRESSE = 8
ESSAIS_SITE = 60
FENETRE_S = 900


class Coffre:
    """La clé secrète du serveur : elle signe les sessions et chiffre les identifiants du broker."""

    def __init__(self, dossier: Path):
        fichier = dossier / "cle"
        if not fichier.exists():
            fichier.touch(mode=0o600)
            fichier.write_bytes(Fernet.generate_key())
        cle = fichier.read_bytes().strip()
        self._chiffre = Fernet(cle)
        self.signature = hashlib.sha256(b"degenview-web session" + cle).digest()

    def ferme(self, clair: str) -> bytes:
        return self._chiffre.encrypt(clair.encode())

    def ouvre(self, chiffre: bytes) -> str | None:
        try:
            return self._chiffre.decrypt(chiffre).decode()
        except InvalidToken:
            return None


class Acces:
    def __init__(self, mot_de_passe: str, coffre: Coffre):
        self._mot = hashlib.sha256(mot_de_passe.encode()).digest()
        # Changer le mot de passe du site ferme toutes les sessions ouvertes.
        self._cle = hmac.new(coffre.signature, self._mot, hashlib.sha256).digest()
        self._rates: list[tuple[float, str]] = []

    def _signe(self, corps: str) -> str:
        return hmac.new(self._cle, corps.encode(), hashlib.sha256).hexdigest()

    def bloque(self, adresse: str) -> bool:
        limite = time.time() - FENETRE_S
        self._rates = [(quand, qui) for quand, qui in self._rates if quand > limite]
        siens = sum(1 for _, qui in self._rates if qui == adresse)
        return siens >= ESSAIS_ADRESSE or len(self._rates) >= ESSAIS_SITE

    def entre(self, mot_de_passe: str, adresse: str) -> str | None:
        """Le cookie d'une nouvelle session, ou `None` si le mot de passe est faux."""
        if not hmac.compare_digest(hashlib.sha256(mot_de_passe.encode()).digest(), self._mot):
            self._rates.append((time.time(), adresse))
            return None
        return self.nouvelle_session()

    def nouvelle_session(self) -> str:
        corps = f"{int(time.time()) + DUREE_S}.{secrets.token_hex(8)}"
        return f"{corps}.{self._signe(corps)}"

    def valide(self, cookie: str | None) -> bool:
        if not cookie or cookie.count(".") != 2:
            return False
        corps, _, signature = cookie.rpartition(".")
        if not hmac.compare_digest(self._signe(corps), signature):
            return False
        fin = corps.partition(".")[0]
        return fin.isdigit() and int(fin) > time.time()
