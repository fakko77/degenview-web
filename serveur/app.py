"""Le serveur DegenView Web : le site DegenView, la connexion au broker, la synchronisation, les alertes et le
scanner.

Se lance avec `python -m serveur`. Réglages par variables d'environnement (voir `exemple.env`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import mimetypes
import os
import sqlite3
from collections.abc import Callable
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

from . import modeles, reglages_scan, relais
from .acces import COOKIE, DUREE_S, Acces, Coffre
from .alertes import Alertes
from .broker import PRESSEE, Broker, ConnexionEnCours, PasConnecte, Refus
from .moteur import Moteur
from .notifications import Notifications
from .scanner import Scanner
from .synchro import Synchro
from .terminal_web import AdresseInconnue, Annuaire, MauvaisServeur

journal = logging.getLogger("degenview-web")
RACINE = Path(__file__).resolve().parent.parent

ENTETES = {
    # Sans les trois premiers, le navigateur refuse les fils de calcul dont DegenView a besoin.
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
# Ce qu'un navigateur doit pouvoir lire avant d'être entré : la page d'entrée et l'icône.
LIBRES = {"/entrer", "/api/entrer", "/manifest.webmanifest", "/icone-180.png", "/icone-192.png", "/icone-512.png", "/badge-96.png", "/sante"}
MAX_CORPS = 48 * 1024 * 1024


class Reglages:
    def __init__(self, env=os.environ):
        self.mot_de_passe = env.get("DEGENVIEW_MOT_DE_PASSE", "")
        self.donnees = Path(env.get("DEGENVIEW_DONNEES", RACINE / "donnees"))
        self.site = Path(env.get("DEGENVIEW_SITE", RACINE / "site"))
        self.moteur = Path(env.get("DEGENVIEW_MOTEUR", RACINE / "moteur" / "alertes.wasm"))
        self.contact = env.get("DEGENVIEW_CONTACT") or "mailto:degenview-web@example.org"
        self.port = int(env.get("DEGENVIEW_PORT", "8080"))
        self.ecoute = env.get("DEGENVIEW_ECOUTE", "127.0.0.1")
        if len(self.mot_de_passe) < 10:
            raise SystemExit("Règle DEGENVIEW_MOT_DE_PASSE avec au moins 10 caractères : c'est ce qui protège ton site.")


class Service:
    """Tout ce que les routes partagent."""

    def __init__(self, reglages: Reglages):
        self.reglages = reglages
        reglages.donnees.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.coffre = Coffre(reglages.donnees)
        self.acces = Acces(reglages.mot_de_passe, self.coffre)
        self.http = httpx.AsyncClient(limits=httpx.Limits(max_connections=50), timeout=15)
        self.annuaire = Annuaire(reglages.donnees / "terminaux.json", self.http)
        self.broker = Broker()
        self.notifications = Notifications(reglages.donnees, reglages.contact)
        self.synchro = Synchro(reglages.donnees / "synchro.db", self.coffre.signature.hex())
        fabrique = None
        if reglages.moteur.exists():
            fabrique = lambda bougies: Moteur(reglages.moteur, reglages.donnees, bougies)  # noqa: E731
        else:
            journal.warning("moteur des scripts absent (%s) : seules les alertes de prix marchent", reglages.moteur)
        self.alertes = Alertes(reglages.donnees / "alertes.db", self.broker, self.notifications, fabrique)
        self.scanner = Scanner(reglages.donnees, self.broker, self.synchro, fabrique)
        self._compte = reglages.donnees / "broker"
        self._reprise: asyncio.Task | None = None

    async def demarre(self) -> None:
        self.alertes.demarre()
        self.scanner.demarre()
        self._reprise = asyncio.create_task(self._reprend())

    async def arrete(self) -> None:
        if self._reprise:
            self._reprise.cancel()
        await self.scanner.arrete()
        await self.alertes.arrete()
        await self.broker._ferme()
        await self.http.aclose()

    # --- compte du broker ----------------------------------------------------------------------

    def compte_garde(self) -> dict | None:
        try:
            clair = self.coffre.ouvre(self._compte.read_bytes())
        except OSError:
            return None
        return json.loads(clair) if clair else None

    def garde_compte(self, compte: dict | None) -> None:
        if compte is None:
            self._compte.unlink(missing_ok=True)
            return
        self._compte.touch(mode=0o600)
        self._compte.write_bytes(self.coffre.ferme(json.dumps(compte)))

    async def connecte(self, login: int, mot_de_passe: str, serveur: str, adresse: str) -> None:
        hote = await self.annuaire.trouve(serveur, adresse)
        await self.broker.connexion(login, mot_de_passe, serveur, hote)
        await self.alertes.suit_les_symboles()

    async def _reprend(self) -> None:
        """Après un redémarrage, reprend la connexion gardée, et insiste jusqu'à y arriver."""
        attente = 5
        while (compte := self.compte_garde()) and not self.broker.connecte:
            try:
                await self.connecte(compte["login"], compte["mot_de_passe"], compte["serveur"], "")
                return
            except (Refus, AdresseInconnue, MauvaisServeur, ConnexionEnCours) as erreur:
                journal.warning("reprise de la connexion au broker : %s", erreur)
                if "refusé" in str(erreur):
                    return
            await asyncio.sleep(attente)
            attente = min(attente * 2, 300)


def service(requete: Request | WebSocket) -> Service:
    return requete.app.state.service


async def corps_json(requete: Request) -> dict:
    octets = await requete.body()
    if not octets:
        return {}
    contenu = json.loads(octets)
    if not isinstance(contenu, dict):
        raise ValueError("objet attendu")
    return contenu


def refus(statut: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, statut)


# --- entrée sur le site --------------------------------------------------------------------------


def adresse_client(requete: Request) -> str:
    # Caddy ajoute l'adresse réelle à la fin ; ce qui précède vient du visiteur et ne prouve rien.
    relayee = requete.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return relayee or (requete.client.host if requete.client else "?")


async def entrer(requete: Request) -> Response:
    s = service(requete)
    adresse = adresse_client(requete)
    if s.acces.bloque(adresse):
        return refus(429, "Trop d'essais. Réessaie dans un quart d'heure.")
    corps = await corps_json(requete)
    cookie = s.acces.entre(str(corps.get("mot_de_passe") or ""), adresse)
    if cookie is None:
        await asyncio.sleep(0.5)
        return refus(401, "Mot de passe incorrect.")
    reponse = JSONResponse({"ok": True})
    pose_session(requete, reponse, cookie)
    return reponse


def pose_session(requete: Request, reponse: Response, cookie: str) -> None:
    local = requete.url.hostname in ("localhost", "127.0.0.1")
    # « lax » et non « strict » : sur téléphone, revenir au site depuis une autre application, un lien
    # ou une notification n'envoie pas un cookie strict, et le mot de passe était redemandé. Les envois
    # venus d'un autre site restent sans cookie, et leur origine est refusée (voir Garde).
    reponse.set_cookie(COOKIE, cookie, max_age=DUREE_S, httponly=True, secure=not local, samesite="lax", path="/")


async def sortir(requete: Request) -> Response:
    reponse = JSONResponse({"ok": True})
    reponse.delete_cookie(COOKIE, path="/")
    return reponse


async def sante(requete: Request) -> Response:
    return JSONResponse({"ok": True})


# --- broker : ce que DegenView demande (src/service/metatrader/remote.rs) ------------------------


async def broker_lit(requete: Request) -> Response:
    b = service(requete).broker
    route = requete.path_params["route"]
    if route == "state":
        return JSONResponse(b.etat())
    corps = await corps_json(requete)
    nom = str(corps.get("name") or "")
    PRESSEE.set(True)
    try:
        if route == "symbols":
            b._exige()
            return JSONResponse(list(b.symboles.values()))
        if route == "select":
            return JSONResponse(await b.suit(nom))
        if route == "tick":
            return JSONResponse(await b.tick(nom))
        if route == "bars":
            jusqua = corps.get("until")
            lignes = await b.bougies(nom, str(corps.get("period")), int(corps.get("count") or 1), jusqua)
            return Response(json.dumps(lignes, separators=(",", ":")), media_type="application/json")
    except PasConnecte:
        return refus(409, "Connecte ton compte de trading.")
    except ConnexionEnCours:
        return refus(425, "Connexion au broker en cours.")
    except TimeoutError:
        return refus(504, "Le broker met trop de temps à répondre.")
    except Refus as erreur:
        return refus(502, str(erreur))
    return refus(404, "Route inconnue.")


async def broker_connexion(requete: Request) -> Response:
    s = service(requete)
    corps = await corps_json(requete)
    login = str(corps.get("login") or "").strip()
    mot_de_passe = str(corps.get("mot_de_passe") or "")
    serveur = str(corps.get("serveur") or "").strip()
    if not login.isdigit() or not mot_de_passe or not serveur:
        return refus(400, "Remplis le login (des chiffres), le mot de passe et le serveur.")
    try:
        await s.connecte(int(login), mot_de_passe, serveur, str(corps.get("adresse") or ""))
    except AdresseInconnue as erreur:
        return JSONResponse({"detail": str(erreur), "adresse_requise": True}, 422)
    except (MauvaisServeur, Refus) as erreur:
        return refus(422, str(erreur))
    except ConnexionEnCours:
        return refus(425, "Une connexion est déjà en cours.")
    if corps.get("retenir", True):
        s.garde_compte({"login": int(login), "mot_de_passe": mot_de_passe, "serveur": serveur})
    else:
        s.garde_compte(None)
    return JSONResponse(s.broker.etat())


async def broker_deconnexion(requete: Request) -> Response:
    s = service(requete)
    s.garde_compte(None)
    await s.broker.deconnexion()
    return JSONResponse(s.broker.etat())


async def broker_etat(requete: Request) -> Response:
    s = service(requete)
    compte = s.compte_garde() or {}
    return JSONResponse({**s.broker.etat(), "retenu": bool(compte), "dernier_serveur": compte.get("serveur", "")})


# --- alertes et notifications --------------------------------------------------------------------


async def alertes_etat(requete: Request) -> Response:
    s = service(requete)
    corps = await corps_json(requete)
    appareil = str(corps.get("appareil") or "")[:80]
    if not appareil:
        return refus(400, "Appareil manquant.")
    listes = {genre: corps[genre] for genre in ("prix", "scripts") if isinstance(corps.get(genre), list)}
    rendu = s.alertes.recoit(appareil, listes)
    if s.broker.connecte:
        asyncio.get_running_loop().create_task(s.alertes.suit_les_symboles())
    return JSONResponse(rendu)


async def alertes_liste(requete: Request) -> Response:
    s = service(requete)
    return JSONResponse({"alertes": s.alertes.liste(), "journal": s.alertes.historique()})


async def alertes_retire(requete: Request) -> Response:
    corps = await corps_json(requete)
    if corps.get("genre") not in ("prix", "scripts"):
        return refus(400, "Alerte inconnue.")
    service(requete).alertes.retire(corps["genre"], str(corps.get("id")))
    return JSONResponse({"ok": True})


async def push_cle(requete: Request) -> Response:
    n = service(requete).notifications
    return JSONResponse({"cle": n.cle_publique, "appareils": len(n.abonnements)})


async def push_abonne(requete: Request) -> Response:
    corps = await corps_json(requete)
    try:
        service(requete).notifications.abonne(corps.get("abonnement") or {}, str(corps.get("appareil") or ""))
    except ValueError as erreur:
        return refus(400, str(erreur))
    return JSONResponse({"ok": True})


async def push_desabonne(requete: Request) -> Response:
    corps = await corps_json(requete)
    service(requete).notifications.desabonne(str(corps.get("adresse") or ""))
    return JSONResponse({"ok": True})


async def push_essai(requete: Request) -> Response:
    corps = await corps_json(requete)
    recus = await service(requete).notifications.envoie(
        "DegenView Web", "Les notifications fonctionnent sur cet appareil.", "essai", a=str(corps.get("adresse") or "")
    )
    return JSONResponse({"recus": recus})


# --- scanner -------------------------------------------------------------------------------------


def en_clair(route: Callable) -> Callable:
    """Une route qui dit ses refus à la page, au lieu d'une erreur du serveur."""

    async def dit(requete: Request) -> Response:
        try:
            return await route(requete)
        except PasConnecte:
            return refus(409, "Connecte ton compte de trading.")
        except ConnexionEnCours:
            return refus(425, "Connexion au broker en cours.")
        except TimeoutError:
            return refus(504, "Le broker met trop de temps à répondre.")
        except Refus as erreur:
            return refus(422, str(erreur))

    return dit


def moment(valeur) -> int | None:
    """Une date de la page, en ms UTC."""
    try:
        lue = int(valeur)
    except (TypeError, ValueError, OverflowError):
        return None
    return lue if 0 < lue < 1 << 53 else None


@en_clair
async def scanner_etat(requete: Request) -> Response:
    """Le tableau, en direct ; avec `date`, tel qu'il aurait été à ce moment-là."""
    scanner, recu = service(requete).scanner, requete.query_params
    if "date" not in recu:
        return JSONResponse(await scanner.etat())
    date = moment(recu["date"])
    if date is None:
        return refus(400, "Cette date est illisible.")
    return JSONResponse(await scanner.replay.etat(date, "neuve" in recu, recu.get("actif", "")))


@en_clair
async def scanner_pas(requete: Request) -> Response:
    """La clôture de bougie d'avant, d'après, ou la dernière à cette date."""
    scanner, recu = service(requete).scanner, requete.query_params
    date, sens = moment(recu.get("date")), {"-1": -1, "0": 0, "1": 1}.get(recu.get("sens", ""))
    if date is None or sens is None:
        return refus(400, "Cette date est illisible.")
    PRESSEE.set(True)
    return JSONResponse({"date": await scanner.replay.pas(date, recu.get("unite", ""), sens, recu.get("actif", ""))})


async def scanner_config(requete: Request) -> Response:
    scanner = service(requete).scanner
    if requete.method == "GET":
        return JSONResponse(scanner.config_page())
    try:
        recue = await corps_json(requete)
        # Un fichier importé se relit d'abord, sans rien enregistrer.
        return JSONResponse(reglages_scan.propre(recue) if "essai" in requete.query_params else scanner.regle(recue))
    except json.JSONDecodeError:
        raise
    except ValueError as erreur:
        return refus(400, str(erreur))


def script_demande(scanner: Scanner, corps: dict) -> str:
    """Le script dont parle la page : le sien, un modèle du site, ou un script de Pine Studio."""
    trouve = str(corps.get("source") or "") or modeles.source(str(corps.get("modele") or ""))
    trouve = trouve or scanner.synchro.scripts().get(str(corps.get("fiche") or ""), {}).get("source")
    if not trouve:
        raise Refus("Ce script est introuvable.")
    return trouve


@en_clair
async def scanner_script(requete: Request) -> Response:
    """Un script, ses réglages, et ce qu'il sait dire."""
    scanner, corps = service(requete).scanner, await corps_json(requete)
    source = script_demande(scanner, corps)
    return JSONResponse({"source": source, **await scanner.decrit(source, corps.get("reglages"))})


@en_clair
async def scanner_apercu(requete: Request) -> Response:
    """Ce qu'un script dit et dessine sur un actif, maintenant ou à une date passée."""
    scanner, corps = service(requete).scanner, await corps_json(requete)
    regles = corps.get("regles")
    return JSONResponse(await scanner.apercu(
        script_demande(scanner, corps), corps.get("reglages") or {}, str(corps.get("actif") or ""),
        str(corps.get("unite") or ""), regles if isinstance(regles, list) else [], moment(corps.get("date")),
    ))


# --- autres marchés et synchronisation -----------------------------------------------------------


async def relais_http(requete: Request) -> Response:
    try:
        enveloppe = await corps_json(requete)
    except ValueError:
        return JSONResponse({"error": "bad_request"}, 400)
    statut, rendu = await relais.http(service(requete).http, enveloppe)
    return JSONResponse(rendu, statut)


async def relais_config(requete: Request) -> Response:
    return JSONResponse({"secrets": [], "oanda_account": None, "oanda_practice": False})


async def relais_ws(ws: WebSocket) -> None:
    s = service(ws)
    origine = ws.headers.get("origin", "").partition("://")[2]
    if origine != ws.headers.get("host") or not s.acces.valide(ws.cookies.get(COOKIE)):
        await ws.close(1008)
        return
    await relais.ws(ws, ws.query_params.get("url", ""))


async def synchronise(requete: Request) -> Response:
    statut, rendu = service(requete).synchro.repond(requete.path_params["route"], await corps_json(requete))
    return JSONResponse(rendu, statut)


# --- fichiers du site ----------------------------------------------------------------------------

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")


async def fichier(requete: Request) -> Response:
    s = service(requete)
    chemin = requete.path_params.get("chemin", "") or "index.html"
    if chemin in ("entrer", "scanner"):
        chemin += ".html"
    racine = s.reglages.site.resolve()
    voulu = (racine / chemin).resolve()
    if not voulu.is_relative_to(racine):
        return refus(404, "Page introuvable.")
    genre = mimetypes.guess_type(voulu.name)[0] or "application/octet-stream"
    entetes = {"Vary": "Accept-Encoding"}
    # Le dossier de DegenView porte une empreinte dans son nom : le reste se vérifie à chaque visite.
    durable = voulu.relative_to(racine).as_posix().startswith("pkg-")
    entetes["Cache-Control"] = "private, max-age=31536000, immutable" if durable else "no-cache"
    if voulu.name == "index.html":
        # Safari ne garde pas la page quittée en réserve, avec ses centaines de Mo.
        entetes["Cache-Control"] = "no-store"
    # Le module n'est livré que compressé : tous les navigateurs savent lire l'une de ces formes.
    accepte = requete.headers.get("accept-encoding", "")
    for codage, suffixe in (("br", ".br"), ("gzip", ".gz")):
        serre = voulu.with_name(voulu.name + suffixe)
        if codage in accepte and await run_in_threadpool(serre.is_file):
            entetes["Content-Encoding"] = codage
            voulu = serre
            break
    else:
        if not await run_in_threadpool(voulu.is_file):
            return refus(404, "Page introuvable.")
    reponse = FileResponse(voulu, media_type=genre, headers=entetes)
    # Chaque ouverture du site prolonge la session : on ne retape le mot de passe qu'après une longue
    # absence.
    if chemin in ("index.html", "scanner.html") and s.acces.valide(requete.cookies.get(COOKIE)):
        pose_session(requete, reponse, s.acces.nouvelle_session())
    return reponse


# --- assemblage ----------------------------------------------------------------------------------


class Garde:
    """Demande une session pour tout sauf la page d'entrée, et pose les en-têtes de sécurité."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, portee, recoit, envoie):
        if portee["type"] != "http":
            return await self.app(portee, recoit, envoie)
        requete = Request(portee)

        async def avec_entetes(message):
            if message["type"] == "http.response.start":
                poses = {n.lower() for n, _ in message["headers"]}
                message["headers"] = list(message["headers"]) + [
                    (n.lower().encode(), v.encode()) for n, v in ENTETES.items() if n.lower().encode() not in poses
                ]
                if requete.url.path.startswith(("/api/", "/broker/", "/alertes/", "/sync/", "/relay/")):
                    message["headers"].append((b"cache-control", b"no-store"))
            await envoie(message)

        reponse = self._controle(requete)
        await (reponse or self.app)(portee, recoit, avec_entetes)

    @staticmethod
    def _controle(requete: Request) -> Response | None:
        chemin = requete.url.path
        if requete.method == "POST":
            # Une autre page ouverte dans le même navigateur ne doit pouvoir envoyer aucun ordre ici.
            origine = requete.headers.get("origin")
            if origine and origine.partition("://")[2] != requete.headers.get("host"):
                return refus(403, "Origine refusée.")
            if int(requete.headers.get("content-length") or 0) > MAX_CORPS:
                return refus(413, "Trop volumineux.")
        if chemin in LIBRES or service(requete).acces.valide(requete.cookies.get(COOKIE)):
            return None
        if chemin == "/":
            return RedirectResponse("/entrer", 302)
        if chemin == "/scanner":
            return RedirectResponse("/entrer?vers=scanner", 302)
        return refus(401, "Entre d'abord le mot de passe du site.")


async def erreur_interne(requete: Request, erreur: Exception) -> Response:
    journal.error("%s %s", requete.method, requete.url.path, exc_info=erreur)
    return refus(500, "Erreur du serveur. Le détail est dans son journal.")


async def mauvaise_requete(requete: Request, erreur: Exception) -> Response:
    return refus(400, "Requête illisible.")


# Le tableau du scanner se relit toutes les quelques secondes, et ses lignes se ressemblent beaucoup.
COMPRESSE = [Middleware(GZipMiddleware, minimum_size=2000, compresslevel=5)]


def cree(reglages: Reglages | None = None, avant=None) -> Starlette:
    reglages = reglages or Reglages()

    @contextlib.asynccontextmanager
    async def vie(app: Starlette):
        app.state.service = Service(reglages)
        if avant:
            avant(app.state.service)
        await app.state.service.demarre()
        yield
        await app.state.service.arrete()

    app = Starlette(
        lifespan=vie,
        routes=[
            Route("/sante", sante),
            Route("/api/entrer", entrer, methods=["POST"]),
            Route("/api/sortir", sortir, methods=["POST"]),
            Route("/api/broker", broker_etat),
            Route("/api/broker/connexion", broker_connexion, methods=["POST"]),
            Route("/api/broker/deconnexion", broker_deconnexion, methods=["POST"]),
            Route("/broker/{route}", broker_lit, methods=["POST"]),
            Route("/alertes/etat", alertes_etat, methods=["POST"]),
            Route("/api/alertes", alertes_liste),
            Route("/api/alertes/retirer", alertes_retire, methods=["POST"]),
            Route("/api/push", push_cle),
            Route("/api/push/abonner", push_abonne, methods=["POST"]),
            Route("/api/push/desabonner", push_desabonne, methods=["POST"]),
            Route("/api/push/essai", push_essai, methods=["POST"]),
            Route("/api/scanner", scanner_etat, middleware=COMPRESSE),
            Route("/api/scanner/pas", scanner_pas),
            Route("/api/scanner/config", scanner_config, methods=["GET", "POST"], middleware=COMPRESSE),
            Route("/api/scanner/script", scanner_script, methods=["POST"]),
            Route("/api/scanner/apercu", scanner_apercu, methods=["POST"]),
            Route("/relay/http", relais_http, methods=["POST"]),
            Route("/relay/config", relais_config),
            WebSocketRoute("/relay/ws", relais_ws),
            Route("/sync/v1/{route}", synchronise, methods=["POST"]),
            Route("/", fichier),
            Route("/{chemin:path}", fichier),
        ],
        exception_handlers={ValueError: mauvaise_requete, sqlite3.Error: erreur_interne, Exception: erreur_interne},
    )
    app.add_middleware(Garde)
    return app


__all__ = ["Reglages", "Service", "cree"]
