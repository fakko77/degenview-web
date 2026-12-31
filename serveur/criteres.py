"""Les critères du scanner : ce que chacun cherche dans ce qu'un indicateur a dit et dessiné sur un
actif, et à quel point il est rempli.

Un critère se juge à l'achat et à la vente. Rempli, il vaut 1 ; une partie seulement quand il se
forme ou que le prix s'en approche ; 0 quand il manque. La note d'un sens est la moyenne de ses
critères, chacun compté avec son poids : elle dit où en est le set-up, pas ses chances de réussir.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass

SENS = ("achat", "vente")
AUTRE = {"achat": "vente", "vente": "achat"}
GENRES = ("signal", "zone", "courbe", "valeur")
# Où le prix doit être par rapport à la courbe.
PLACES = ("proche_exces", "proche", "exces", "cote")
TESTS = ("<=", ">=", "<", ">")
# Ce qu'une zone demande à son milieu, son 50 % : rien, que le prix ne l'ait pas touché avant la visite en
# cours, ou jamais, même maintenant.
MILIEUX = ("libre", "avant", "jamais")

VALIDE, FORMATION, APPROCHE, MANQUANT = "valide", "formation", "approche", "manquant"


@dataclass(frozen=True)
class Avis:
    etat: str
    credit: float
    detail: str
    # Ce qui le sépare d'être rempli, dans l'unité du critère (bougies, ATR, points) ; infini si rien n'est en vue.
    manque: float = math.inf


def _nombre(valeur, defaut: float, mini: float, maxi: float) -> float:
    try:
        lu = float(valeur)
    except (TypeError, ValueError):
        return defaut
    return min(max(lu, mini), maxi) if lu == lu else defaut


def entier(valeur, defaut: int, mini: int, maxi: int) -> int:
    return round(_nombre(valeur, defaut, mini, maxi))


def _textes(valeur, combien: int = 30, longueur: int = 200) -> list[str]:
    """Des textes propres, sans vide ni doublon ; un seul texte se sépare aux virgules."""
    liste = valeur.split(",") if isinstance(valeur, str) else valeur if isinstance(valeur, list) else []
    return list(dict.fromkeys(t for t in (str(x).strip()[:longueur] for x in liste[:combien]) if t))


def _cote(regle: dict, sens: str) -> dict:
    cote = regle.get(sens)
    return cote if isinstance(cote, dict) else {}


def propre(regle) -> dict:
    """La règle telle que le scanner la garde. `ValueError` si son genre est inconnu."""
    regle = regle if isinstance(regle, dict) else {}
    genre = regle.get("genre")
    if genre == "signal":
        return {
            "genre": genre,
            "fenetre": entier(regle.get("fenetre"), 5, 1, 200),
            "oppose": bool(regle.get("oppose", False)),
            # Il compte en entier dès qu'il se forme, avant que les bougies suivantes le confirment.
            "sans_attendre": bool(regle.get("sans_attendre", False)),
            **{
                s: {c: _textes(_cote(regle, s).get(c)) for c in ("noms", "formation", "mots")}
                for s in SENS
            },
        }
    if genre == "zone":
        distance = _nombre(regle.get("distance"), 0.25, 0, 50)
        return {
            "genre": genre,
            "camp": "position" if regle.get("camp") == "position" else "mots",
            "mots": _textes(regle.get("mots")),
            "sans": _textes(regle.get("sans")),
            "lignes": bool(regle.get("lignes", False)),
            "finies": bool(regle.get("finies", False)),
            "distance": distance,
            "approche": max(_nombre(regle.get("approche"), 1.5, 0, 100), distance),
            # Combien de bougies une zone touchée reste validée ; 0 : seulement tant que le prix y est.
            "fenetre": entier(regle.get("fenetre"), 8, 0, 200),
            "milieu": regle.get("milieu") if regle.get("milieu") in MILIEUX else MILIEUX[0],
            **{s: {"mots": _textes(_cote(regle, s).get("mots"))} for s in SENS},
        }
    if genre == "courbe":
        distance = _nombre(regle.get("distance"), 0.25, 0, 50)
        place = regle.get("place")
        return {
            "genre": genre,
            "place": place if place in PLACES else PLACES[0],
            "distance": distance,
            "approche": max(_nombre(regle.get("approche"), 1.0, 0, 100), distance),
            "fenetre": entier(regle.get("fenetre"), 1, 1, 200),
            **{s: {"courbes": _textes(_cote(regle, s).get("courbes"))} for s in SENS},
        }
    if genre == "valeur":
        rendu = {
            "genre": genre,
            "fenetre": entier(regle.get("fenetre"), 1, 1, 200),
            "marge": _nombre(regle.get("marge"), 0, 0, 1e12),
        }
        for s, defaut in (("achat", "<="), ("vente", ">=")):
            cote = _cote(regle, s)
            test = cote.get("test")
            rendu[s] = {
                "courbe": str(cote.get("courbe") or "").strip()[:200],
                "test": test if test in TESTS else defaut,
                "seuil": _nombre(cote.get("seuil"), 0, -1e12, 1e12),
            }
        return rendu
    raise ValueError("Critère d'un genre inconnu.")


def parties(regle: dict) -> set[str]:
    """Ce qu'il faut demander au moteur pour juger cette règle."""
    if regle["genre"] == "signal":
        voulues = {"signals"}
        return voulues | {"labels"} if any(regle[s]["mots"] for s in SENS) else voulues
    if regle["genre"] == "zone":
        voulues = {"zones", "lines"} if regle["lignes"] else {"zones"}
        if regle["milieu"] != "libre":
            return voulues | {"history"}  # toutes les bougies, depuis la naissance de la zone
        # Le moteur donne les bougies passées avec les courbes.
        return voulues | {"plots"} if regle["fenetre"] else voulues
    return {"plots"}


# --- lecture des textes ----------------------------------------------------------------------------


def simple(texte: str) -> str:
    """Sans accent ni majuscule, pour comparer ce qui se tape à ce qu'un script écrit."""
    sans = unicodedata.normalize("NFKD", texte)
    return " ".join("".join(c for c in sans if not unicodedata.combining(c)).casefold().split())


def cherche(mots: list[str]) -> re.Pattern | None:
    """Trouve un de ces mots, ou groupes de mots, entiers : « OB » trouve « OB haussier », pas « global »."""
    voulus = [re.escape(simple(m)) for m in mots if simple(m)]
    return re.compile(rf"(?<!\w)(?:{'|'.join(voulus)})(?!\w)") if voulus else None


def _couleurs(forme: dict) -> str:
    """Les couleurs se cherchent comme des mots (`#00AA88`) : certains scripts ne disent rien d'autre."""
    codes = [forme.get(c) for c in ("fill", "border", "color")]
    return " ".join(f"#{c[:6]}" for c in codes if c)


def _touchee(zone: dict, sens: str, releve: dict, fenetre: int) -> int | None:
    """Combien de bougies fermées depuis que le prix a touché cette zone pour la dernière fois, -1 pour la
    bougie en cours ; `None` si cela fait `fenetre` bougies ou plus.

    Il doit y être entré du côté où elle l'arrête, par-dessus à l'achat, par-dessous à la vente : la bougie
    dont naît un order block est dedans d'office, et une zone traversée n'a rien arrêté."""
    en_cours = 1 if releve["forming"] else 0
    limite = fenetre + en_cours if fenetre else 0
    marge, contact = abs(zone["haut"]) * 1e-9, None
    for age, (haut, bas, _) in enumerate(releve.get("ranges", ())[: zone["from"] + 1]):
        if contact is None and age >= limite:
            return None
        if haut >= zone["bas"] - marge and bas <= zone["haut"] + marge:
            contact = age if contact is None else contact
        elif contact is not None:
            if bas > zone["haut"] if sens == "achat" else haut < zone["bas"]:
                return contact - en_cours
            contact = None
    return None


def _visites(zone: dict, sens: str, releve: dict) -> Iterator[tuple[int, int | None]]:
    """Les visites du prix dans une zone, de la plus récente à la plus ancienne : combien de bougies depuis la
    dernière qui y était, et depuis la dernière qui en a touché le milieu, s'il y en a une.

    Comme pour `_touchee`, il y entre du côté où elle l'arrête. Rien ne compte avant qu'il l'ait traversée :
    un breaker était alors un order block de l'autre sens."""
    achat, milieu, marge = sens == "achat", (zone["haut"] + zone["bas"]) / 2, abs(zone["haut"]) * 1e-9
    contact = touche = None
    for age, (haut, bas, _) in enumerate(releve.get("ranges", ())[: zone["from"] + 1]):
        dessus, dessous = bas > zone["haut"] + marge, haut < zone["bas"] - marge
        if dessous if achat else dessus:
            return
        if dessus or dessous:
            if contact is not None:
                yield contact, touche
            contact = touche = None
            continue
        contact = age if contact is None else contact
        if touche is None and (bas <= milieu + marge if achat else haut >= milieu - marge):
            touche = age


def _entamee(zone: dict, sens: str, releve: dict, regle: dict) -> int | None:
    """Combien de bougies fermées depuis que le prix a touché le milieu de cette zone, si la règle l'écarte pour
    cela ; -1 pour la bougie en cours. Une visite qui vient de finir reste celle d'où part le set-up, tant
    que la zone en est validée."""
    if regle["milieu"] == "libre" or zone["haut"] <= zone["bas"]:
        return None
    for rang, (contact, touche) in enumerate(_visites(zone, sens, releve)):
        celle_ci = rang == 0 and (contact == 0 or zone["touchee"] is not None)
        if touche is not None and not (celle_ci and regle["milieu"] == "avant"):
            return touche - (1 if releve["forming"] else 0)
    return None


def zones_du_critere(regle: dict, releve: dict) -> dict[str, list[dict]]:
    """Les zones dont parle la règle, par sens, où que soit le prix, quand il les a touchées, et si leur milieu
    les écarte. Une ligne est une zone sans hauteur."""
    formes = [{**z, "haut": z["top"], "bas": z["bottom"]} for z in releve.get("zones", ())]
    if regle["lignes"]:
        formes += [{**li, "text": "", "haut": li["price"], "bas": li["price"]} for li in releve.get("lines", ())]
    commun, exclus = cherche(regle["mots"]), cherche(regle["sans"])
    par_sens = {s: cherche(regle[s]["mots"]) for s in SENS}
    rendu: dict[str, list[dict]] = {s: [] for s in SENS}
    for forme in formes:
        if forme["ended"] > 1 and not regle["finies"]:
            continue
        texte = simple(f"{forme['text']} {_couleurs(forme)}")
        if (commun and not commun.search(texte)) or (exclus and exclus.search(texte)):
            continue
        for s in SENS:
            if regle["camp"] == "position" or (par_sens[s] and par_sens[s].search(texte)):
                zone = {**forme, "touchee": _touchee(forme, s, releve, regle["fenetre"])}
                rendu[s].append({**zone, "entamee": _entamee(zone, s, releve, regle)})
    return rendu


# --- jugement --------------------------------------------------------------------------------------


def _virgule(nombre: float, decimales: int = 1) -> str:
    return f"{nombre:.{decimales}f}".replace(".", ",")


def _il_y_a(bougies: int) -> str:
    """Compté depuis la dernière bougie fermée."""
    if bougies < 0:
        return "sur la bougie en cours"
    if bougies == 0:
        return "sur la dernière bougie fermée"
    return f"il y a {bougies} bougie{'s' if bougies > 1 else ''}"


def _nomme(texte: str) -> str:
    texte = " ".join(texte.split())
    return f"« {texte[:47]}… »" if len(texte) > 48 else f"« {texte} »"


def _approche(ecart: float, distance: float, approche: float, partiel: float) -> float:
    """Le crédit d'un prix qui s'approche : `partiel` tout près, rien à `approche`."""
    if approche <= distance:
        return 0.0
    return partiel * (approche - ecart) / (approche - distance)


def _ages(cote: dict, releve: dict, champ: str) -> list[tuple[int, str]]:
    """Depuis combien de bougies chaque signal du côté est apparu, du plus récent au plus ancien."""
    trouves = []
    noms = {simple(n) for n in cote[champ]}
    for signal in releve.get("signals", ()):
        if simple(signal["name"]) in noms:
            trouves += [(age, "") for age in signal["ages"]]
    if champ == "noms" and (mots := cherche(cote["mots"])):
        for signal in releve.get("signals", ()):
            if signal["kind"] == "alert" and mots.search(simple(signal["name"])):
                trouves += [(age, signal["name"]) for age in signal["ages"]]
        for etiquette in releve.get("labels", ()):
            if mots.search(simple(f"{etiquette['text']} {_couleurs(etiquette)}")):
                trouves.append((etiquette["age"], etiquette["text"]))
    return sorted(trouves)


def _signal(regle: dict, sens: str, releve: dict, prix: float, partiel: float) -> Avis | None:
    cote = regle[sens]
    if not (cote["noms"] or cote["mots"] or cote["formation"]):
        return None
    # La bougie en cours peut encore changer d'avis : ce qu'elle dit se forme, sans être acquis.
    en_cours = 1 if releve["forming"] else 0
    ages = _ages(cote, releve, "noms")
    surs = [(age - en_cours, texte) for age, texte in ages if age >= en_cours]
    annule = None
    if surs and surs[0][0] < regle["fenetre"]:
        age, texte = surs[0]
        contraires = [a - en_cours for a, _ in _ages(regle[AUTRE[sens]], releve, "noms") if a >= en_cours]
        if not (regle["oppose"] and contraires and contraires[0] < age):
            return Avis(VALIDE, 1.0, f"{_nomme(texte)}, {_il_y_a(age)}" if texte else f"confirmé {_il_y_a(age)}")
        annule = Avis(MANQUANT, 0.0, f"annulé par le signal opposé, {_il_y_a(contraires[0])}", age)
    if (en_cours and ages and ages[0][0] == 0) or any(age == 0 for age, _ in _ages(cote, releve, "formation")):
        if regle["sans_attendre"]:
            return Avis(VALIDE, 1.0, "en formation, compté sans attendre la confirmation")
        return Avis(FORMATION, partiel, "en formation, pas encore confirmé")
    if annule:
        return annule
    if surs:
        return Avis(MANQUANT, 0.0, f"dernier signal {_il_y_a(surs[0][0])}", surs[0][0])
    return Avis(MANQUANT, 0.0, "aucun signal récent")


def _zone(regle: dict, sens: str, releve: dict, prix: float, partiel: float, zones: dict[str, list[dict]]) -> Avis | None:
    if regle["camp"] == "mots" and not regle[sens]["mots"]:
        return None
    # Une zone sous le prix le porte, une zone au-dessus l'arrête ; celle où il est fait les deux.
    tenues = [z for z in zones[sens] if (z["bas"] <= prix if sens == "achat" else z["haut"] >= prix)]
    candidates = tenues if regle["camp"] == "position" else zones[sens]
    if not candidates:
        return Avis(MANQUANT, 0.0, "aucune zone de ce côté")
    atr = releve.get("atr")
    if not atr:
        return Avis(MANQUANT, 0.0, "pas encore assez de bougies")

    def ecart(z: dict) -> float:
        return max(z["bas"] - prix, prix - z["haut"], 0.0) / atr

    def nom(z: dict) -> str:
        return _nomme(z["text"]) if z["text"].strip() else "la zone" if z["haut"] > z["bas"] else "la ligne"

    def parmi(zones: list[dict]) -> tuple[Avis, dict]:
        """Ce que valent ces zones, et celle qui le vaut."""
        proche = min(zones, key=lambda z: (ecart(z), z["haut"] - z["bas"]))
        loin = ecart(proche)
        if loin == 0:
            return Avis(VALIDE, 1.0, f"dans {nom(proche)}" if proche["haut"] > proche["bas"] else f"sur {nom(proche)}"), proche
        if loin <= regle["distance"]:
            return Avis(VALIDE, 1.0, f"à {_virgule(loin, 2)} ATR de {nom(proche)}"), proche
        # Le prix repart souvent d'une zone avant que le reste du set-up se confirme : elle compte encore un peu,
        # tant qu'il ne l'a pas traversée.
        if touchees := [z for z in tenues if z["touchee"] is not None and z in zones]:
            derniere = min(touchees, key=lambda z: (z["touchee"], ecart(z)))
            detail = f"à {_virgule(ecart(derniere), 2)} ATR de {nom(derniere)}, touchée {_il_y_a(derniere['touchee'])}"
            return Avis(VALIDE, 1.0, detail), derniere
        if loin < regle["approche"]:
            credit = _approche(loin, regle["distance"], regle["approche"], partiel)
            return Avis(APPROCHE, credit, f"à {_virgule(loin, 2)} ATR de {nom(proche)}", loin), proche
        return Avis(MANQUANT, 0.0, f"la plus proche est à {_virgule(loin)} ATR", loin), proche

    entamees = [z for z in candidates if z["entamee"] is not None]
    intactes = [z for z in candidates if z["entamee"] is None]
    avis = parmi(intactes)[0] if intactes else None
    if entamees and (avis is None or avis.etat == MANQUANT):
        # Pourquoi une zone que le prix touche ne compte pas.
        perdu, zone = parmi(entamees)
        if avis is None or perdu.credit > 0:
            return Avis(MANQUANT, 0.0, f"50 % de {nom(zone)} déjà touché {_il_y_a(zone['entamee'])}", avis.manque if avis else math.inf)
    assert avis is not None
    return avis


def _courbe(regle: dict, sens: str, releve: dict, prix: float, partiel: float) -> Avis | None:
    voulues = {simple(n) for n in regle[sens]["courbes"]}
    if not voulues:
        return None
    courbes = [c for c in releve.get("plots", ()) if simple(c["name"]) in voulues]
    if not courbes:
        return Avis(MANQUANT, 0.0, "courbe introuvable dans l'indicateur")
    atr = releve.get("atr")
    if not atr or all(c["values"][:1] in ([], [None]) for c in courbes):
        return Avis(MANQUANT, 0.0, "pas encore assez de bougies")
    # Positif du côté cherché : sous la courbe à l'achat, au-dessus à la vente. Une courbe de
    # tendance se lit à l'inverse : on achète au-dessus.
    signe = 1 if (sens == "achat") != (regle["place"] == "cote") else -1
    en_cours, avis = 1 if releve["forming"] else 0, []
    for courbe in courbes:
        valeur = courbe["values"][0] if courbe["values"] else None
        if valeur is None:
            continue
        depasse = signe * (valeur - prix) / atr
        nom = courbe["name"]
        cote = "sous" if prix < valeur else "au-dessus de"
        if regle["place"] == "cote":
            if depasse >= 0:
                avis.append(Avis(VALIDE, 1.0, f"{cote} {nom}"))
            elif -depasse < regle["approche"]:
                avis.append(Avis(APPROCHE, _approche(-depasse, 0, regle["approche"], partiel), f"{cote} {nom}, à {_virgule(-depasse, 2)} ATR", -depasse))
            else:
                avis.append(Avis(MANQUANT, 0.0, f"{cote} {nom}", -depasse))
            continue
        exces = regle["place"] != "proche" and depasse >= 0
        pres = regle["place"] != "exces" and abs(depasse) <= regle["distance"]
        if exces or pres:
            avis.append(Avis(VALIDE, 1.0, f"{cote} {nom}" if exces else f"à {_virgule(abs(depasse), 2)} ATR de {nom}"))
            continue
        # Les bougies d'avant : une mèche suffit à avoir touché la courbe.
        touchee = None
        for age in range(1, min(regle["fenetre"], len(courbe["values"]), len(releve.get("ranges", ())))):
            passee, (haut, bas, _) = courbe["values"][age], releve["ranges"][age]
            if passee is not None and (bas <= passee if signe > 0 else haut >= passee):
                touchee = age
                break
        if touchee is not None:
            avis.append(Avis(VALIDE, 1.0, f"{nom} touchée {_il_y_a(touchee - en_cours)}"))
            continue
        limite = 0.0 if regle["place"] == "exces" else regle["distance"]
        reste = abs(depasse)
        if reste < regle["approche"]:
            avis.append(Avis(APPROCHE, _approche(reste, limite, regle["approche"], partiel), f"à {_virgule(reste, 2)} ATR de {nom}", reste))
        else:
            avis.append(Avis(MANQUANT, 0.0, f"à {_virgule(reste)} ATR de {nom}", reste))
    return max(avis, key=lambda a: (a.credit, -a.manque))


def _compare(valeur: float, test: str, seuil: float) -> bool:
    return {"<=": valeur <= seuil, ">=": valeur >= seuil, "<": valeur < seuil, ">": valeur > seuil}[test]


def _chiffre(valeur: float) -> str:
    if abs(valeur) >= 1:
        return _virgule(valeur, 1 if abs(valeur) < 1000 else 0)
    return f"{valeur:.3g}".replace(".", ",")


def _valeur(regle: dict, sens: str, releve: dict, prix: float, partiel: float) -> Avis | None:
    cote = regle[sens]
    if not cote["courbe"]:
        return None
    nom = simple(cote["courbe"])
    valeurs = next((c["values"] for c in releve.get("plots", ()) if simple(c["name"]) == nom), None)
    if valeurs is None:
        return Avis(MANQUANT, 0.0, "courbe introuvable dans l'indicateur")
    if not valeurs or valeurs[0] is None:
        return Avis(MANQUANT, 0.0, "pas encore assez de bougies")
    seuil, test = cote["seuil"], cote["test"]
    for age, valeur in enumerate(valeurs[: regle["fenetre"]]):
        if valeur is not None and _compare(valeur, test, seuil):
            quand = "" if age == 0 else f", {_il_y_a(age - (1 if releve['forming'] else 0))}"
            return Avis(VALIDE, 1.0, f"{cote['courbe']} à {_chiffre(valeur)}{quand}")
    reste = abs(valeurs[0] - seuil)
    texte = f"{cote['courbe']} à {_chiffre(valeurs[0])}, il faut {_chiffre(seuil)}"
    if reste < regle["marge"]:
        return Avis(APPROCHE, _approche(reste, 0, regle["marge"], partiel), texte, reste)
    return Avis(MANQUANT, 0.0, texte, reste)


def juge(regle: dict, sens: str, releve: dict, prix: float, partiel: float, zones: dict | None = None) -> Avis | None:
    """L'avis de la règle pour ce sens ; `None` si elle n'en dit rien. `prix` peut être plus récent que
    le relevé du moteur : les distances se mesurent avec lui."""
    if regle["genre"] == "signal":
        return _signal(regle, sens, releve, prix, partiel)
    if regle["genre"] == "zone":
        return _zone(regle, sens, releve, prix, partiel, zones if zones is not None else zones_du_critere(regle, releve))
    if regle["genre"] == "courbe":
        return _courbe(regle, sens, releve, prix, partiel)
    return _valeur(regle, sens, releve, prix, partiel)


def note(avis: list[tuple[float, Avis]]) -> int:
    """La note en %, de chaque avis avec son poids."""
    total = sum(poids for poids, _ in avis)
    return round(100 * sum(poids * a.credit for poids, a in avis) / total) if total > 0 else 0


def meilleur(juges: dict[str, dict[str, tuple[float, Avis]]]) -> str:
    """Le sens où le set-up est le plus avancé, d'après le poids et l'avis de chaque critère. À note égale,
    celui qui en a le plus de remplis, puis celui où il en manque le moins : chaque critère compte alors, avec
    son poids, pour le sens dont il est le plus près."""

    def manque(sens: str, cle: str) -> float:
        if cle not in juges[sens]:
            return math.inf
        avis = juges[sens][cle][1]
        return 0.0 if avis.etat in (VALIDE, FORMATION) else avis.manque

    def avance(sens: str) -> tuple[int, int, float]:
        siens = juges[sens]
        return (
            note(list(siens.values())),
            sum(avis.etat == VALIDE for _, avis in siens.values()),
            sum(poids for cle, (poids, _) in siens.items() if manque(sens, cle) < manque(AUTRE[sens], cle)),
        )

    return max(SENS, key=avance)


def resume(releve: dict, regles: list[dict], partiel: float) -> dict:
    """Ce qu'un script montre sur un actif, en court, et ce que ces règles en disent."""
    prix, atr = releve["close"], releve.get("atr")
    avis, sens_des_zones, entamees = [], {}, set()
    for regle in regles:
        zones = zones_du_critere(regle, releve) if regle["genre"] == "zone" and not releve["error"] else {}
        for sens, trouvees in zones.items():
            for zone in trouvees:
                cle = zone["haut"], zone["bas"], zone["text"]
                sens_des_zones.setdefault(cle, set()).add(sens)
                if zone["entamee"] is not None:
                    entamees.add(cle)
        juges = {} if releve["error"] else {s: juge(regle, s, releve, prix, partiel, zones) for s in SENS}
        avis.append({s: {"etat": a.etat, "detail": a.detail} for s, a in juges.items() if a})
    boites = [{**z, "haut": z["top"], "bas": z["bottom"]} for z in releve.get("zones", ())]
    boites.sort(key=lambda z: max(z["bas"] - prix, prix - z["haut"], 0))
    return {
        "erreur": releve["error"], "manquantes": releve["missing"], "bougies": releve["bars"],
        "en_cours": releve["forming"], "prix": prix, "atr": atr, "avis": avis,
        "signaux": [
            {"nom": s["name"], "ages": s["ages"][:3]}
            for s in sorted(releve.get("signals", ()), key=lambda s: s["ages"][0] if s["ages"] else 1e9)[:40]
            if s["ages"]
        ],
        "zones": [
            {
                "texte": z["text"], "haut": z["haut"], "bas": z["bas"], "finie": z["ended"] > 1,
                "sens": sorted(sens_des_zones.get((z["haut"], z["bas"], z["text"]), ())),
                "entamee": (z["haut"], z["bas"], z["text"]) in entamees,
            }
            for z in boites[:40]
        ],
        "etiquettes": [{"texte": e["text"], "age": e["age"]} for e in releve.get("labels", ())[:20]],
        "courbes": [{"nom": c["name"], "valeur": (c["values"] or [None])[0]} for c in releve.get("plots", ())][:40],
    }
