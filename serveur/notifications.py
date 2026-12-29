"""Notifications push sur iPhone, Android et ordinateur (norme Web Push).

L'appareil s'abonne depuis le site et reçoit une adresse chez Apple, Google ou Mozilla. Le serveur
envoie chaque message chiffré à cette adresse : l'appareil l'affiche même si le site est fermé.
Aucun compte développeur Apple n'est nécessaire.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid
from pywebpush import WebPushException, webpush

journal = logging.getLogger("degenview-web.push")

# On n'envoie qu'aux services de push connus : une adresse d'abonnement vient du navigateur, et le
# serveur ne doit pas pouvoir être dirigé vers une machine interne.
SERVICES = (
    ".push.apple.com",
    "fcm.googleapis.com",
    "updates.push.services.mozilla.com",
    ".notify.windows.com",
)


# Un téléphone éteint ou sans réseau reçoit encore l'alerte pendant une journée ; au-delà elle n'a
# plus d'intérêt.
DUREE_DE_GARDE_S = 24 * 3600


def _b64(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).rstrip(b"=").decode()


def service_connu(adresse: str) -> bool:
    parties = urlsplit(adresse)
    hote = (parties.hostname or "").lower()
    return parties.scheme == "https" and any(
        hote.endswith(service) if service.startswith(".") else hote == service for service in SERVICES
    )


class Notifications:
    def __init__(self, dossier: Path, contact: str, envoi=webpush, autorise=service_connu):
        self.fichier = dossier / "abonnements.json"
        self.contact = contact
        self._envoi = envoi
        self._autorise = autorise
        self._cle = self._charge_cle(dossier / "vapid.pem")
        publique = self._cle.public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        self.cle_publique = _b64(publique)
        try:
            self.abonnements: dict[str, dict] = json.loads(self.fichier.read_text("utf-8"))
        except (OSError, ValueError):
            self.abonnements = {}

    @staticmethod
    def _charge_cle(fichier: Path) -> Vapid:
        if not fichier.exists():
            cle = ec.generate_private_key(ec.SECP256R1())
            fichier.write_bytes(
                cle.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            fichier.chmod(0o600)
        return Vapid.from_file(str(fichier))

    def _garde(self) -> None:
        self.fichier.write_text(json.dumps(self.abonnements, indent=1), "utf-8")
        self.fichier.chmod(0o600)

    def abonne(self, abonnement: dict, appareil: str) -> None:
        adresse = str(abonnement.get("endpoint", ""))
        cles = abonnement.get("keys") or {}
        if not self._autorise(adresse) or not cles.get("p256dh") or not cles.get("auth"):
            raise ValueError("Abonnement refusé : ce n'est pas un service de notification connu.")
        self.abonnements[adresse] = {
            "endpoint": adresse,
            "keys": {"p256dh": cles["p256dh"], "auth": cles["auth"]},
            "appareil": appareil[:60],
            "depuis": int(time.time()),
        }
        self._garde()

    def desabonne(self, adresse: str) -> None:
        if self.abonnements.pop(adresse, None):
            self._garde()

    def _envoie_un(self, abonnement: dict, message: str) -> int:
        """Le statut HTTP du service de push ; 0 si rien n'a répondu."""
        try:
            reponse = self._envoi(
                subscription_info={"endpoint": abonnement["endpoint"], "keys": abonnement["keys"]},
                data=message,
                vapid_private_key=self._cle,
                vapid_claims={"sub": self.contact},
                ttl=DUREE_DE_GARDE_S,
                headers={"Urgency": "high"},
                timeout=10,
            )
            return getattr(reponse, "status_code", 201)
        except WebPushException as erreur:
            statut = getattr(erreur.response, "status_code", 0) or 0
            journal.warning("push refusé (%s) : %s", statut, erreur)
            return statut
        except Exception as erreur:  # noqa: BLE001 - une panne réseau se réessaie
            journal.warning("push non envoyé : %s", erreur)
            return 0

    async def envoie(self, titre: str, texte: str, etiquette: str = "", lien: str = "/", a: str = "") -> int:
        """Envoie à tous les appareils (ou au seul abonnement `a`), avec trois tentatives. Rend le
        nombre de réussites."""
        message = json.dumps(
            {"titre": titre[:120], "texte": texte[:900], "etiquette": etiquette, "lien": lien}, ensure_ascii=False
        )

        async def un(abonnement: dict) -> bool:
            for essai in range(3):
                statut = await asyncio.to_thread(self._envoie_un, abonnement, message)
                if 200 <= statut < 300:
                    return True
                if statut in (404, 410):  # l'appareil s'est désabonné
                    self.desabonne(abonnement["endpoint"])
                    return False
                if statut and statut != 429 and statut < 500:
                    return False
                await asyncio.sleep(2 * 3**essai)
            return False

        cibles = [x for x in list(self.abonnements.values()) if not a or x["endpoint"] == a]
        envois = [un(abonnement) for abonnement in cibles]
        return sum(await asyncio.gather(*envois)) if envois else 0
