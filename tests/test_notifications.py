"""Un service de push local reçoit le vrai message chiffré, le déchiffre avec la clé de l'appareil et
vérifie la signature du serveur, comme Apple et l'iPhone le font."""

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import http_ece
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from serveur.notifications import Notifications


def b64(o):
    return base64.urlsafe_b64encode(o).rstrip(b"=").decode()


def deb64(t):
    return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))


@pytest.fixture
def service():
    recus, reponses = [], []

    class Push(BaseHTTPRequestHandler):
        def do_POST(self):
            corps = self.rfile.read(int(self.headers["content-length"]))
            recus.append((dict(self.headers), corps))
            self.send_response(reponses.pop(0) if reponses else 201)
            self.end_headers()

        def log_message(self, *_):
            pass

    s = HTTPServer(("127.0.0.1", 0), Push)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    s.recus, s.reponses = recus, reponses
    yield s
    s.shutdown()


@pytest.fixture
def sans_attente(monkeypatch):
    import serveur.notifications as module

    async def vite(_):
        return None

    monkeypatch.setattr(module.asyncio, "sleep", vite)


def appareil(service, chemin="/abo"):
    cle, secret = ec.generate_private_key(ec.SECP256R1()), b"0123456789abcdef"
    publique = cle.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    adresse = f"http://127.0.0.1:{service.server_port}{chemin}"
    return cle, secret, {"endpoint": adresse, "keys": {"p256dh": b64(publique), "auth": b64(secret)}}


def cree(tmp_path):
    return Notifications(tmp_path, "mailto:essai@example.org", autorise=lambda _: True)


async def test_l_appareil_dechiffre_le_message_et_la_signature_est_valable(service, tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    n = cree(tmp_path)
    cle, secret, abonnement = appareil(service)
    n.abonne(abonnement, "iPhone")
    assert await n.envoie("EURUSD passe au-dessus de 1.10000", "résistance\nCours : 1.10012", "prix-1") == 1
    entetes, corps = service.recus[0]
    entetes = {k.lower(): v for k, v in entetes.items()}
    assert entetes["content-encoding"] == "aes128gcm" and entetes["urgency"] == "high" and entetes["ttl"] == "86400"
    clair = json.loads(http_ece.decrypt(corps, private_key=cle, auth_secret=secret, version="aes128gcm"))
    assert clair == {"titre": "EURUSD passe au-dessus de 1.10000", "texte": "résistance\nCours : 1.10012", "etiquette": "prix-1", "lien": "/"}
    # VAPID : le jeton est signé par la clé que l'appareil a reçue en s'abonnant.
    morceaux = dict(m.strip().split("=", 1) for m in entetes["authorization"].removeprefix("vapid ").split(","))
    assert morceaux["k"].rstrip("=") == n.cle_publique
    tete, charge, signature = morceaux["t"].split(".")
    publique = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), deb64(n.cle_publique))
    brute = deb64(signature)
    der = encode_dss_signature(int.from_bytes(brute[:32], "big"), int.from_bytes(brute[32:], "big"))
    publique.verify(der, f"{tete}.{charge}".encode(), ec.ECDSA(hashes.SHA256()))
    dit = json.loads(deb64(charge))
    assert dit["aud"] == f"http://127.0.0.1:{service.server_port}" and dit["sub"] == "mailto:essai@example.org"
    # Apple refuse un jeton valable plus de 24 heures.
    assert 0 < dit["exp"] - time.time() <= 86400


async def test_un_appareil_desabonne_est_oublie_et_une_panne_se_reessaie(service, tmp_path, sans_attente, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    n = cree(tmp_path)
    _, _, abonnement = appareil(service)
    n.abonne(abonnement, "iPhone")
    service.reponses += [503, 429, 201]
    assert await n.envoie("a", "b") == 1 and len(service.recus) == 3
    service.reponses += [410]
    assert await n.envoie("a", "b") == 0 and n.abonnements == {}
    # La clé et les abonnements survivent à un redémarrage : sans cela, tout serait à refaire.
    n.abonne(abonnement, "iPhone")
    m = cree(tmp_path)
    assert m.cle_publique == n.cle_publique and list(m.abonnements) == [abonnement["endpoint"]]
    assert (tmp_path / "vapid.pem").stat().st_mode & 0o077 == 0


async def test_deux_alertes_de_suite_ont_chacune_un_jeton_valable(service, tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    n = cree(tmp_path)
    n.abonne(appareil(service, "/un")[2], "iPhone")
    n.abonne(appareil(service, "/deux")[2], "PC")
    assert await n.envoie("1", "x") == 2 and await n.envoie("2", "x") == 2
    assert len(service.recus) == 4


async def test_l_essai_ne_vise_que_l_appareil_qui_le_demande(service, tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    n = cree(tmp_path)
    _, _, un = appareil(service, "/un")
    n.abonne(un, "iPhone")
    n.abonne(appareil(service, "/deux")[2], "PC")
    assert await n.envoie("essai", "x", a=un["endpoint"]) == 1 and len(service.recus) == 1
