import asyncio
import base64
import gzip
import json
import threading
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from serveur import app as application
from serveur import terminal_web
from serveur.broker import Broker

from .conftest import DEMO
from .faux_terminal import FauxTerminal

MOT = "un-bon-mot-de-passe"
COMPTE = {"login": "12345678", "mot_de_passe": "motdepasse", "serveur": DEMO}


@pytest.fixture
def monde(tmp_path, monkeypatch):
    """Le faux terminal dans son fil, et de quoi démarrer le vrai serveur autant de fois qu'on veut."""
    faux, boucle = FauxTerminal(), asyncio.new_event_loop()
    fil = threading.Thread(target=boucle.run_forever, daemon=True)
    fil.start()
    port = asyncio.run_coroutine_threadsafe(faux.demarre(), boucle).result(5)
    monkeypatch.setattr(Broker, "_uri", staticmethod(lambda hote: f"ws://127.0.0.1:{port}/terminal"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    async def verifie(self, hote, serveur):
        reponse = await self.client.get(f"http://127.0.0.1:{port}/terminal")
        return terminal_web.annonce(reponse.text, serveur)

    monkeypatch.setattr(terminal_web.Annuaire, "_verifie", verifie)
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("accueil")
    (site / "entrer.html").write_text("entrée")
    (site / "scanner.html").write_text("scanner")
    (site / "degenview-web.js").write_text("page")
    (site / "pkg-abc").mkdir()
    (site / "pkg-abc" / "m.wasm").write_bytes(b"\0asm" + b"0" * 5000)
    env = {"DEGENVIEW_MOT_DE_PASSE": MOT, "DEGENVIEW_DONNEES": str(tmp_path / "d"), "DEGENVIEW_SITE": str(site), "DEGENVIEW_MOTEUR": str(tmp_path / "absent")}

    def ouvre():
        return TestClient(application.cree(application.Reglages(env)), base_url="https://degenview-web.test", follow_redirects=False)

    ouvre.terminal, ouvre.dossier = faux, tmp_path / "d"
    yield ouvre
    asyncio.run_coroutine_threadsafe(faux.arrete(), boucle).result(5)
    boucle.call_soon_threadsafe(boucle.stop)
    fil.join(5)


def entre(c):
    assert c.post("/api/entrer", json={"mot_de_passe": MOT}).status_code == 200


def test_rien_n_est_lisible_sans_mot_de_passe(monde):
    with monde() as c:
        assert c.get("/").headers["location"] == "/entrer"
        assert c.get("/entrer").text == "entrée"
        assert c.get("/scanner").headers["location"] == "/entrer?vers=scanner"
        for chemin in ("/pkg-abc/m.wasm", "/index.html", "/scanner.html", "/api/broker", "/api/alertes", "/api/scanner", "/api/scanner/pas", "/api/scanner/config", "/relay/config"):
            assert c.get(chemin).status_code == 401, chemin
        for chemin in ("/broker/state", "/broker/bars", "/api/broker/connexion", "/sync/v1/fetch", "/relay/http", "/alertes/etat", "/api/push/abonner", "/api/scanner/config", "/api/scanner/script", "/api/scanner/apercu"):
            assert c.post(chemin, json={}).status_code == 401, chemin
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/relay/ws?url=wss://ws.okx.com/x", headers={"origin": "https://degenview-web.test"}):
                pass


def test_les_essais_de_mot_de_passe_sont_limites(monde, monkeypatch):
    async def vite(_):
        return None

    with monde() as c:
        monkeypatch.setattr(application.asyncio, "sleep", vite)
        codes = [c.post("/api/entrer", json={"mot_de_passe": f"essai{i}"}).status_code for i in range(10)]
        assert codes == [401] * 8 + [429] * 2
        assert c.post("/api/entrer", json={"mot_de_passe": MOT}).status_code == 429


def test_une_autre_page_ne_peut_rien_envoyer_et_les_entetes_sont_poses(monde):
    with monde() as c:
        entre(c)
        cookie = c.cookies.jar
        assert any(k.name == "degenview_web_session" and k.secure and k.has_nonstandard_attr("HttpOnly") for k in cookie)
        assert c.post("/api/broker/deconnexion", json={}, headers={"origin": "https://mechant.test"}).status_code == 403
        r = c.get("/")
        assert r.text == "accueil"
        assert r.headers["cross-origin-embedder-policy"] == "require-corp" and r.headers["cross-origin-opener-policy"] == "same-origin"
        assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
        assert c.get("/degenview-web.js").headers["cache-control"] == "no-cache"
        module = c.get("/pkg-abc/m.wasm")
        assert module.headers["content-type"] == "application/wasm" and "immutable" in module.headers["cache-control"]
        assert c.get("/../serveur/app.py").status_code in (401, 404)
        assert c.get("/%2e%2e/d/cle").status_code == 404


def test_la_connexion_au_broker_puis_les_cours_puis_un_redemarrage(monde):
    with monde() as c:
        entre(c)
        assert c.post("/broker/bars", json={"name": "EURUSD", "period": "M30", "count": 5}).status_code == 409
        faux = c.post("/api/broker/connexion", json={**COMPTE, "mot_de_passe": "non"})
        assert faux.status_code == 422 and "refusé" in faux.json()["detail"]
        assert c.post("/api/broker/connexion", json={**COMPTE, "login": "abc"}).status_code == 400
        inconnu = c.post("/api/broker/connexion", json={**COMPTE, "serveur": "Inconnu-Demo"})
        assert inconnu.status_code == 422 and inconnu.json()["adresse_requise"]
        r = c.post("/api/broker/connexion", json=COMPTE)
        assert r.status_code == 200 and r.json()["online"] and "12345678" not in r.text
        assert c.post("/broker/state", json={}).json()["server"] == DEMO
        noms = {s["name"] for s in c.post("/broker/symbols", json={}).json()}
        assert {"EURUSD", "XAUUSD"} <= noms
        assert c.post("/broker/select", json={"name": "EURUSD"}).json() is True
        bougies = c.post("/broker/bars", json={"name": "EURUSD", "period": "M30", "count": 5000}).json()
        assert len(bougies) == 5000 and len(bougies[0]) == 7
        assert len(c.post("/broker/tick", json={"name": "EURUSD"}).json()) == 2
        assert c.post("/broker/bars", json={"name": "EURUSD", "period": "M7", "count": 5}).status_code == 502
    # Le mot de passe du broker n'est nulle part en clair, et la connexion reprend seule.
    for fichier in monde.dossier.iterdir():
        assert b"motdepasse" not in fichier.read_bytes(), fichier.name
    assert (monde.dossier / "broker").stat().st_mode & 0o077 == 0 and (monde.dossier / "cle").stat().st_mode & 0o077 == 0
    with monde() as c:
        entre(c)
        fin = time.monotonic() + 10
        while not c.get("/api/broker").json()["online"]:
            assert time.monotonic() < fin
            time.sleep(0.1)
        assert c.post("/api/broker/deconnexion", json={}).json()["connected"] is False
        assert not (monde.dossier / "broker").exists()


def test_changer_le_mot_de_passe_du_site_ferme_les_sessions(monde, monkeypatch):
    with monde() as c:
        entre(c)
        session = dict(c.cookies)
    monkeypatch.setattr(application.Reglages, "__init__", (lambda vrai: lambda self, env: (vrai(self, env), setattr(self, "mot_de_passe", "un-autre-mot-de-passe"))[0])(application.Reglages.__init__))
    with monde() as c:
        c.cookies.update(session)
        assert c.get("/api/broker").status_code == 401


def fiche(texte, revision=1):
    return {"schema_version": 1, "revision": revision, "origin_device": "pc", "modified_ms": 5, "payload": base64.b64encode(texte.encode()).decode()}


def test_deux_appareils_se_synchronisent_et_les_conflits_se_voient(monde):
    with monde() as c:
        entre(c)
        s = lambda route, **corps: c.post(f"/sync/v1/{route}", json=corps).json()  # noqa: E731
        assert s("account")["status"] == "available"
        s("zone", op="ensure")
        envoi = s("send", device="pc", changes=[{"seq": 1, "name": "layout.a", "op": "save", "record": fiche("un")}])
        marque = envoi["saved"][0]["tag"]
        assert s("fetch", device="pc", token=0, catch_up=False)["records"] == []
        lu = s("fetch", device="iphone", token=0, catch_up=True)
        assert [base64.b64decode(r["payload"]) for r in lu["records"]] == [b"un"] and not lu["more"]
        ok = s("send", device="iphone", changes=[{"seq": 2, "name": "layout.a", "op": "save", "tag": marque, "record": fiche("deux", 2)}])
        assert ok["saved"]
        conflit = s("send", device="pc", changes=[{"seq": 3, "name": "layout.a", "op": "save", "tag": marque, "record": fiche("trois", 2)}])
        assert conflit["failed"][0]["kind"] == "server_record_changed"
        assert base64.b64decode(conflit["failed"][0]["server_record"]["payload"]) == b"deux"
        s("send", device="pc", changes=[{"seq": 4, "name": "layout.a", "op": "delete"}])
        assert s("fetch", device="iphone", token=lu["token"], catch_up=False)["deletions"] == ["layout.a"]
        beaucoup = [{"seq": 10 + i, "name": f"d.{i}", "op": "save", "record": fiche(str(i))} for i in range(450)]
        assert len(s("send", device="pc", changes=beaucoup)["saved"]) == 450
        vus, jeton, tours = set(), 0, 0
        while True:
            page = s("fetch", device="iphone", token=jeton, catch_up=True)
            vus |= {r["name"] for r in page["records"]}
            jeton, tours = page["token"], tours + 1
            if not page["more"]:
                break
        assert len(vus) == 450 and tours >= 3
        s("zone", op="delete")
        assert s("fetch", device="iphone", token=jeton, catch_up=False)["zone_event"] == "deleted"
        assert s("send", device="pc", changes=[{"seq": 9, "name": "x", "op": "delete"}])["failed"][0]["kind"] == "zone_not_found"


def test_le_relais_refuse_ce_qui_n_est_pas_une_bourse(monde):
    with monde() as c:
        entre(c)
        for adresse, motif in [
            ("https://exemple.com/", "host_not_allowed"), ("http://api.kraken.com/", "bad_scheme"),
            ("https://127.0.0.1/", "host_not_allowed"), ("https://api.kraken.com:22/", "bad_port"),
            ("https://x:y@api.kraken.com/", "bad_url"), ("https://169.254.169.254/latest", "host_not_allowed"),
        ]:
            r = c.post("/relay/http", json={"method": "GET", "url": adresse})
            assert r.status_code == 403 and r.json()["error"] == motif, adresse


def test_l_abonnement_aux_notifications_n_accepte_que_les_vrais_services(monde):
    with monde() as c:
        entre(c)
        assert len(base64.urlsafe_b64decode(c.get("/api/push").json()["cle"] + "=")) == 65
        cles = {"p256dh": "BA", "auth": "x"}
        for adresse, code in [
            ("https://web.push.apple.com/QABC", 200), ("https://fcm.googleapis.com/fcm/send/x", 200),
            ("https://exemple.com/push", 400), ("http://web.push.apple.com/x", 400), ("https://push.apple.com.mechant.test/x", 400),
        ]:
            r = c.post("/api/push/abonner", json={"abonnement": {"endpoint": adresse, "keys": cles}, "appareil": "iPhone"})
            assert r.status_code == code, adresse
        assert c.get("/api/push").json()["appareils"] == 2
        c.post("/api/push/desabonner", json={"adresse": "https://web.push.apple.com/QABC"})
        assert c.get("/api/push").json()["appareils"] == 1


def test_le_module_livre_seulement_compresse(monde, tmp_path):
    clair = b"\0asm" + b"1" * 5000
    (tmp_path / "site" / "pkg-abc" / "n.wasm.gz").write_bytes(gzip.compress(clair))
    with monde() as c:
        entre(c)
        r = c.get("/pkg-abc/n.wasm", headers={"accept-encoding": "gzip, deflate"})
        assert r.status_code == 200 and r.content == clair and r.headers["content-encoding"] == "gzip"
        assert r.headers["content-type"] == "application/wasm" and "immutable" in r.headers["cache-control"]
        assert c.get("/pkg-abc/n.wasm", headers={"accept-encoding": "identity"}).status_code == 404
        assert c.get("/pkg-abc/m.wasm", headers={"accept-encoding": "br, gzip"}).content.startswith(b"\0asm")
        assert c.get("/..%2fd/cle").status_code == 404


@pytest.mark.parametrize("nom", ["dvWebOuvre", "dvWebEtat", "dvWebScanner", "dvWebReplay", "dvWebTelecharge"])
def test_la_page_a_ce_que_demande_l_application_livree(nom):
    """L'application les cherche par leur nom : sans eux, l'éclair, le radar ou « Download image » ne feraient rien."""
    site = Path(__file__).parents[1] / "site"
    dossier = site / json.loads((site / "version.json").read_text("utf-8"))["dossier"]
    assert nom.encode() in gzip.decompress((dossier / "degenview_web_app_bg.wasm.gz").read_bytes())
    assert f"globalThis.{nom} = " in (site / "degenview-web.js").read_text("utf-8")


def test_la_page_du_scanner_lit_et_enregistre_sa_configuration(monde):
    with monde() as c:
        entre(c)
        page = c.get("/scanner")
        assert page.text == "scanner" and "degenview_web_session=" in page.headers["set-cookie"]
        etat = c.get("/api/scanner").json()
        assert (etat["connecte"], etat["moteur"], etat["lignes"], etat["criteres"]) == (False, False, [], 3)
        reponse = c.get("/api/scanner/config")
        assert (reponse.headers["content-encoding"], reponse.headers["cache-control"]) == ("gzip", "no-store")
        lue = reponse.json()
        config = lue["config"]
        assert config["actifs"] is None and len(config["indicateurs"]) == 3 and len(lue["modeles"]) == 8
        config["actifs"] = ["EURUSD"]
        # Un essai vérifie sans enregistrer.
        assert c.post("/api/scanner/config?essai=1", json={**config, "bougies": 1}).json()["bougies"] == 300
        assert c.get("/api/scanner/config").json()["config"]["actifs"] is None
        assert c.post("/api/scanner/config", json=config).json()["config"] == config
        refus = c.post("/api/scanner/config", json={**config, "unites": ["7m"]})
        assert refus.status_code == 400 and refus.json()["detail"] == "Choisis au moins une unité de temps."
        for corps in ("pas du json", "[1]"):
            assert c.post("/api/scanner/config", content=corps, headers={"content-type": "application/json"}).status_code == 400
        assert c.post("/api/scanner/config", json=config, headers={"origin": "https://mechant.test"}).status_code == 403
        # Sans moteur, ou sans broker, la page l'apprend en clair.
        assert "moteur" in c.post("/api/scanner/script", json={"modele": "rsi"}).json()["detail"]
        assert c.post("/api/scanner/script", json={"fiche": "script.absent"}).json()["detail"] == "Ce script est introuvable."
        assert c.post("/api/scanner/apercu", json={"modele": "rsi", "actif": "EURUSD", "unite": "1h"}).status_code == 409
        # Le backtest : une date illisible, à venir, puis une vraie, mais sans broker pour la calculer.
        for adresse in ("/api/scanner?date=hier", "/api/scanner/pas?unite=1h&sens=1", "/api/scanner/pas?date=1&unite=1h&sens=2"):
            assert c.get(adresse).json()["detail"] == "Cette date est illisible.", adresse
        assert c.get("/api/scanner?date=9000000000000").json()["detail"] == "Cette date n'est pas encore passée."
        assert c.get("/api/scanner?date=1700000000000").json()["connecte"] is False
        assert c.get("/api/scanner/pas?date=1700000000000&unite=1h&sens=1").status_code == 409
    with monde() as c:
        entre(c)
        assert c.get("/api/scanner/config").json()["config"] == config


def test_la_session_survit_au_retour_sur_le_telephone_et_se_prolonge(monde):
    with monde() as c:
        r = c.post("/api/entrer", json={"mot_de_passe": MOT})
        pose = r.headers["set-cookie"].lower()
        assert "samesite=lax" in pose and f"max-age={400 * 86400}" in pose
        visite = c.get("/")
        assert visite.status_code == 200 and "degenview_web_session=" in visite.headers["set-cookie"]
