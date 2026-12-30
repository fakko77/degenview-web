"""La configuration du scanner : quels actifs, quels indicateurs, quels critères.

Elle vit dans le dossier de données (`scanner.json`), scripts compris : rien d'autre ne les garde.
"""

from __future__ import annotations

import json
import math
import secrets
from pathlib import Path

from . import criteres, modeles

# Les unités proposées, comme DegenView les écrit, et leur durée en secondes.
UNITES = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400, "1D": 86400, "1W": 604800,
}
# Ce qu'une configuration neuve scanne, parmi ce que le broker propose.
PAIRES_DEPART = (
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "USDCAD", "NZDUSD", "EURJPY", "GBPJPY", "EURGBP", "XAUUSD", "XAGUSD",
)
MAX_ACTIFS, MAX_UNITES, MAX_INDICATEURS, MAX_CRITERES = 200, 4, 12, 20
MAX_SOURCE = 500_000


def numero() -> str:
    return secrets.token_hex(4)


def du_modele(modele: dict) -> dict:
    """Un indicateur fourni, prêt à être ajouté à une configuration."""
    return {
        "id": numero(), "nom": modele["nom"], "modele": modele["cle"],
        "criteres": [{"id": numero(), "actif": True, "unite": "", **c} for c in modele["criteres"]],
    }


def code(source: str) -> str:
    """Un script sans ce qui change d'un éditeur à l'autre : les fins de ligne et les blancs qui les précèdent."""
    return "\n".join(ligne.rstrip() for ligne in source.splitlines()).strip()


def neuve() -> dict:
    fournis = {m["cle"]: m for m in modeles.catalogue()}
    return propre({"indicateurs": [du_modele(fournis[cle]) for cle in modeles.DEPART]})


def actifs_de_depart(symboles: dict[str, dict]) -> list[str]:
    """Les paires connues, sous le nom que le broker leur donne (`EURUSD+`) : le plus court gagne."""
    trouves = []
    for paire in PAIRES_DEPART:
        noms = [n for n in symboles if n == paire or (n.startswith(paire) and len(n) <= len(paire) + 4)]
        if noms:
            trouves.append(min(noms, key=lambda n: (len(n), n)))
    return trouves


def _reglage(valeur) -> dict | None:
    """Un réglage de script, comme le moteur l'attend : `{"kind": "int", "value": 14}`."""
    if not isinstance(valeur, dict) or "value" not in valeur:
        return None
    genre, brut = valeur.get("kind"), valeur["value"]
    try:
        if genre == "int" and abs(entier := int(brut)) < 1 << 63:
            return {"kind": genre, "value": entier}
        if genre == "color" and 0 <= (couleur := int(brut)) < 1 << 32:
            return {"kind": genre, "value": couleur}
        if genre == "float" and math.isfinite(reel := float(brut)):
            return {"kind": genre, "value": reel}
        if genre == "bool":
            return {"kind": genre, "value": bool(brut)}
        if genre in ("string", "source"):
            return {"kind": genre, "value": str(brut)[:4000]}
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def reglages_propres(recus) -> dict:
    lus = {str(c)[:200]: _reglage(v) for c, v in (recus.items() if isinstance(recus, dict) else ())}
    return {c: v for c, v in lus.items() if v is not None}


def _nom(valeur, defaut: str) -> str:
    return " ".join(str(valeur or "").split())[:80] or defaut


def _cle(valeur, prises: set[str]) -> str:
    cle = str(valeur or "")[:24]
    if not cle.isalnum() or cle in prises:
        cle = numero()
    prises.add(cle)
    return cle


def _critere(recu: dict, prises: set[str]) -> dict:
    unite = recu.get("unite") or ""
    if unite and unite not in UNITES:
        raise ValueError(f"Unité de temps inconnue : {unite}")
    return {
        "id": _cle(recu.get("id"), prises),
        "nom": _nom(recu.get("nom"), "Critère"),
        "poids": criteres.entier(recu.get("poids"), 20, 0, 100),
        "actif": bool(recu.get("actif", True)),
        "unite": unite,
        "regle": criteres.propre(recu.get("regle")),
    }


def _indicateur(recu: dict, prises: set[str]) -> dict:
    source, modele = str(recu.get("source") or ""), str(recu.get("modele") or "")
    nom = _nom(recu.get("nom"), "Indicateur")
    if not source.strip() and modeles.source(modele) is None:
        raise ValueError(f"« {nom} » n'a pas de script.")
    if len(source) > MAX_SOURCE:
        raise ValueError(f"Le script de « {nom} » est trop long.")
    siens = [c for c in recu.get("criteres") or [] if isinstance(c, dict)][:MAX_CRITERES]
    return {
        "id": _cle(recu.get("id"), prises),
        "nom": nom,
        # Un modèle suit les mises à jour du site ; un script à soi est gardé avec la configuration.
        "modele": "" if source.strip() else modele,
        "source": source if source.strip() else "",
        # La fiche du script de Pine Studio dont il vient, s'il en vient, et s'il faut en prendre chaque
        # nouvelle version : la dernière date de `version_ms`.
        "origine": str(recu.get("origine") or "")[:200] if source.strip() else "",
        "suit": bool(recu.get("suit", True)),
        "version_ms": criteres.entier(recu.get("version_ms"), 0, 0, 1 << 53),
        "reglages": reglages_propres(recu.get("reglages")),
        "criteres": [_critere(c, prises) for c in siens],
    }


def propre(recue) -> dict:
    """La configuration telle que le scanner la garde. `ValueError`, en clair, si elle ne se tient pas."""
    if not isinstance(recue, dict):
        raise ValueError("Ce fichier n'est pas une configuration du scanner.")
    unites = [u for u in dict.fromkeys(recue.get("unites") or ["1h"]) if u in UNITES]
    if not unites:
        raise ValueError("Choisis au moins une unité de temps.")
    recus = [i for i in recue.get("indicateurs") or [] if isinstance(i, dict)]
    if len(recus) > MAX_INDICATEURS:
        raise ValueError(f"Le scanner prend {MAX_INDICATEURS} indicateurs au plus.")
    actifs = recue.get("actifs")
    if isinstance(actifs, list):
        actifs = list(dict.fromkeys(str(a).strip()[:64] for a in actifs if str(a).strip()))
        if len(actifs) > MAX_ACTIFS:
            raise ValueError(f"Le scanner prend {MAX_ACTIFS} actifs au plus.")
    else:
        actifs = None
    prises: set[str] = set()
    return {
        "version": 1,
        "marche": bool(recue.get("marche", True)),
        # `None` : ceux de départ, choisis dès que le broker est connecté.
        "actifs": actifs,
        "unites": unites[:MAX_UNITES],
        "bougies": criteres.entier(recue.get("bougies"), 1500, 300, 5000),
        "partiel": criteres.entier(recue.get("partiel"), 50, 0, 100),
        "rafraichir": criteres.entier(recue.get("rafraichir"), 60, 15, 3600),
        "indicateurs": [_indicateur(i, prises) for i in recus],
    }


def lit(fichier: Path) -> dict | None:
    try:
        return propre(json.loads(fichier.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def ecrit(fichier: Path, config: dict) -> None:
    """D'un seul coup : une coupure pendant l'écriture laisse l'ancienne."""
    provisoire = fichier.with_suffix(".tmp")
    provisoire.touch(mode=0o600)
    provisoire.write_text(json.dumps(config, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    provisoire.replace(fichier)
