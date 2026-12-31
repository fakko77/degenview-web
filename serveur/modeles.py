"""Les indicateurs fournis avec le scanner, chacun avec les critères qu'il propose.

Ce sont des scripts Pine ordinaires (`serveur/indicateurs/`). Tes propres indicateurs s'ajoutent
depuis la page et ne quittent pas le dossier de données.
"""

from __future__ import annotations

from pathlib import Path

from . import criteres

DOSSIER = Path(__file__).resolve().parent / "indicateurs"


def _signal(achat: str, vente: str, fenetre: int, formation: bool = False, oppose: bool = True) -> dict:
    cotes = {}
    for sens, nom in (("achat", achat), ("vente", vente)):
        cotes[sens] = {"noms": [nom], "formation": [f"{nom} en formation"] if formation else [], "mots": []}
    return {"genre": "signal", "fenetre": fenetre, "oppose": oppose, **cotes}


def _seuil(courbe: str, bas: float, haut: float, fenetre: int, marge: float) -> dict:
    return {
        "genre": "valeur", "fenetre": fenetre, "marge": marge,
        "achat": {"courbe": courbe, "test": "<=", "seuil": bas},
        "vente": {"courbe": courbe, "test": ">=", "seuil": haut},
    }


# Clé, nom, ce qu'il apporte, puis ses critères : nom, poids, règle.
MODELES = (
    (
        "divergence_rsi", "Divergence RSI",
        "Le prix marque un nouvel extrême et le RSI non, avec un RSI en excès. Dite dès qu'elle se forme, puis confirmée.",
        [("Divergence RSI avec excès", 40, _signal("Divergence haussière", "Divergence baissière", 6, formation=True))],
    ),
    (
        "supports_resistances", "Supports et résistances",
        "Les zones où le prix a fait demi-tour plusieurs fois.",
        [("Zone de support ou résistance", 30, {
            "genre": "zone", "camp": "mots", "distance": 0.25, "approche": 1.5, "fenetre": 8,
            "achat": {"mots": ["Support"]}, "vente": {"mots": ["Résistance"]},
        })],
    ),
    (
        "order_blocks", "Order blocks et breakers",
        "La dernière bougie contraire avant une cassure de structure, et les order blocks traversés.",
        [("Order block ou breaker", 30, {
            "genre": "zone", "camp": "mots", "distance": 0.25, "approche": 1.5, "fenetre": 8,
            "achat": {"mots": ["OB haussier", "Breaker haussier"]}, "vente": {"mots": ["OB baissier", "Breaker baissier"]},
        })],
    ),
    (
        "bollinger", "Bandes de Bollinger",
        "Le prix près d'une bande, ou sorti des bandes.",
        [("Bollinger : proche ou en excès", 20, {
            "genre": "courbe", "place": "proche_exces", "distance": 0.2, "approche": 1.0, "fenetre": 3,
            "achat": {"courbes": ["Bande basse"]}, "vente": {"courbes": ["Bande haute"]},
        })],
    ),
    (
        "rsi", "RSI en excès", "Le RSI en survente à l'achat, en surachat à la vente.",
        [("RSI en excès", 20, _seuil("RSI", 30, 70, 5, 5))],
    ),
    (
        "stochastique", "Stochastique", "%K en survente ou en surachat, et ses croisements avec %D.",
        [("Stochastique en excès", 15, _seuil("%K", 20, 80, 3, 5))],
    ),
    (
        "macd", "MACD", "Les croisements du MACD avec son signal.",
        [("Croisement du MACD", 15, _signal("Croisement haussier", "Croisement baissier", 5))],
    ),
    (
        "moyenne_mobile", "Moyenne mobile", "Le prix du bon côté d'une moyenne : acheter au-dessus, vendre en dessous.",
        [("Tendance de fond", 15, {
            "genre": "courbe", "place": "cote", "approche": 0.5,
            "achat": {"courbes": ["Moyenne"]}, "vente": {"courbes": ["Moyenne"]},
        })],
    ),
)
# Ceux d'une configuration neuve.
DEPART = ("divergence_rsi", "supports_resistances", "order_blocks")


def source(cle: str) -> str | None:
    """Le script d'un modèle ; `None` s'il n'existe pas."""
    if cle not in {m[0] for m in MODELES}:
        return None
    return (DOSSIER / f"{cle}.pine").read_text(encoding="utf-8")


def catalogue() -> list[dict]:
    return [
        {
            "cle": cle, "nom": nom, "description": description,
            # Complétées : la page attend toutes les clés d'une règle.
            "criteres": [{"nom": n, "poids": poids, "regle": criteres.propre(regle)} for n, poids, regle in siens],
        }
        for cle, nom, description, siens in MODELES
    ]
