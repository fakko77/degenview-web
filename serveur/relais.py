"""Relais des autres marchés de DegenView (crypto, actions...).

Une page web ne peut pas interroger elle-même la plupart des bourses. La version web de DegenView
envoie donc ses questions ici. Le relais n'interroge que les hôtes de la liste, reprise du portage
web d'origine : ce n'est pas un proxy ouvert.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
from urllib.parse import urljoin, urlsplit

import httpx
import websockets

BOURSES = """
ai.vietcap.com.vn api-fxpractice.oanda.com api-fxtrade.oanda.com stream-fxpractice.oanda.com
stream-fxtrade.oanda.com api.binance.com fapi.binance.com stream.binance.com fstream.binance.com
data-api.binance.vision data-stream.binance.vision api.bitget.com ws.bitget.com api.bitvavo.com
ws.bitvavo.com api.bybit.com stream.bybit.com api.coingecko.com api.coinmarketcap.com
pro-api.coinmarketcap.com api.derivws.com api.dexscreener.com api.exchange.coinbase.com
api.frankfurter.dev api.fusion.bitpanda.com api.gateio.ws api.geckoterminal.com api.hyperliquid.xyz
api.kraken.com ws.kraken.com .kucoin.com api.mexc.com wbs-api.mexc.com api.robinhood.com
nummus.robinhood.com api.tiingo.com biquote.io clob.polymarket.com data-api.polymarket.com
gamma-api.polymarket.com external-api.kalshi.com data.alpaca.markets paper-api.alpaca.markets
api.alpaca.markets stream.data.alpaca.markets fc.yahoo.com query1.finance.yahoo.com
query2.finance.yahoo.com iss.moex.com trading.vietcap.com.vn ws.bitstamp.net www.bitstamp.net
www.nasdaqtrader.com data.sec.gov www.sec.gov www.okx.com ws.okx.com
""".split()
IMAGES = """
raw.githubusercontent.com financialmodelingprep.com assets.coingecko.com coin-images.coingecko.com
s2.coinmarketcap.com polymarket-upload.s3.us-east-2.amazonaws.com kalshi-public-docs.s3.amazonaws.com
i.ibb.co pbs.twimg.com
""".split()
ENTETES_RETIRES = {
    "host", "connection", "content-length", "transfer-encoding", "upgrade", "cf-connecting-ip",
    "x-forwarded-for", "x-real-ip", "accept-encoding",
}
MAX_CORPS = 32 * 1024 * 1024


def _dans(hote: str, liste: list[str]) -> bool:
    return any(hote.endswith(e) or hote == e[1:] if e.startswith(".") else hote == e for e in liste)


def permise(adresse: str, schema: str, image: bool = False) -> str | None:
    """`None` si l'adresse est permise, sinon le motif du refus."""
    try:
        parties = urlsplit(adresse)
        port = parties.port
    except ValueError:
        return "bad_url"
    if parties.scheme != schema:
        return "bad_scheme"
    if parties.username or parties.password or not parties.hostname:
        return "bad_url"
    if port not in (None, 443, 9443):
        return "bad_port"
    hote = parties.hostname.lower()
    return None if _dans(hote, BOURSES) or (image and _dans(hote, IMAGES)) else "host_not_allowed"


async def http(client: httpx.AsyncClient, enveloppe: dict) -> tuple[int, dict]:
    methode = str(enveloppe.get("method", "GET")).upper()
    adresse = str(enveloppe.get("url", ""))
    binaire = enveloppe.get("binary") is True
    if methode not in ("GET", "POST", "HEAD", "PUT", "PATCH", "DELETE"):
        return 400, {"error": "method_not_allowed"}
    if refus := permise(adresse, "https", binaire):
        return 403, {"error": refus, "detail": urlsplit(adresse).hostname or ""}
    limite = min(max(1, int(enveloppe.get("max_body_bytes") or 8 * 1024 * 1024)), MAX_CORPS)
    entetes = [(n, v) for n, v in enveloppe.get("headers") or [] if n.lower() not in ENTETES_RETIRES]
    if not any(n.lower() == "user-agent" for n, _ in entetes):
        entetes.append(("User-Agent", "DegenView-Web"))
    corps: bytes | None = None
    if isinstance(enveloppe.get("body_base64"), str):
        corps = base64.b64decode(enveloppe["body_base64"])
    elif enveloppe.get("body") is not None:
        corps = str(enveloppe["body"]).encode()
    for _ in range(6):
        requete = client.build_request(methode, adresse, headers=entetes, content=corps, timeout=12)
        try:
            reponse = await client.send(requete, stream=True, follow_redirects=False)
        except httpx.TimeoutException:
            return 502, {"error": "timeout"}
        except httpx.HTTPError as erreur:
            return 502, {"error": "unreachable", "detail": str(erreur)}
        try:
            suite = reponse.headers.get("location")
            if reponse.status_code in (301, 302, 303, 307, 308) and suite:
                prochaine = urljoin(adresse, suite)
                if refus := permise(prochaine, "https", binaire):
                    return 403, {"error": refus, "detail": urlsplit(prochaine).hostname or ""}
                if reponse.status_code == 303 or (reponse.status_code in (301, 302) and methode == "POST"):
                    methode, corps = "GET", None
                if urlsplit(prochaine).hostname != urlsplit(adresse).hostname:
                    entetes = [("User-Agent", "DegenView-Web")]
                adresse = prochaine
                continue
            hote = (urlsplit(adresse).hostname or "").lower()
            if not _dans(hote, BOURSES) and not reponse.headers.get("content-type", "").startswith("image/"):
                return 403, {"error": "not_an_image", "detail": hote}
            octets = b""
            async for morceau in reponse.aiter_bytes():
                octets += morceau
                if len(octets) > limite:
                    return 502, {"error": "too_large", "limit": limite}
            retour = [
                [n.lower(), v] for n, v in reponse.headers.multi_items()
                if n.lower() not in ("content-encoding", "content-length", "transfer-encoding")
            ]
            rendu = {"status": reponse.status_code, "headers": retour}
            if binaire:
                rendu["body_base64"] = base64.b64encode(octets).decode()
            else:
                rendu["body"] = octets.decode("utf-8", "replace")
            return 200, rendu
        finally:
            await reponse.aclose()
    return 502, {"error": "too_many_redirects"}


async def ws(client_ws, adresse: str) -> None:
    """Fait passer un flux WebSocket d'une bourse, dans les deux sens."""
    if permise(adresse, "wss"):
        await client_ws.close(1008)
        return
    await client_ws.accept()
    try:
        async with websockets.connect(adresse, max_size=MAX_CORPS, open_timeout=12) as bourse:

            async def monte() -> None:
                while True:
                    message = await client_ws.receive()
                    if message["type"] == "websocket.disconnect":
                        return
                    await bourse.send(message.get("text") if message.get("text") is not None else message["bytes"])

            async def descend() -> None:
                async for message in bourse:
                    if isinstance(message, str):
                        await client_ws.send_text(message)
                    else:
                        await client_ws.send_bytes(message)

            taches = {asyncio.create_task(monte()), asyncio.create_task(descend())}
            _, reste = await asyncio.wait(taches, return_when=asyncio.FIRST_COMPLETED)
            for tache in reste:
                tache.cancel()
    except (OSError, websockets.WebSocketException):
        pass
    finally:
        with contextlib.suppress(RuntimeError):
            await client_ws.close()
