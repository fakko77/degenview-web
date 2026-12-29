import asyncio

import pytest

from serveur.alertes import AlertePrix, Alertes
from serveur.broker import Prix

from .test_broker import attend


class FausseNotif:
    def __init__(self):
        self.envoyees = []

    async def envoie(self, titre, texte, etiquette="", lien="/"):
        self.envoyees.append((titre, texte, etiquette))
        return 1


class FauxBroker:
    def __init__(self):
        self.symboles = {"EURUSD": {"digits": 5}}
        self.connecte = self.en_ligne = True
        self.rappels, self.prix, self.vu_ms, self.session = [], {}, 0, "1@demo"

    def ecoute(self, rappel):
        self.rappels.append(rappel)

    def prix_de(self, nom, valeur):
        for rappel in self.rappels:
            rappel(nom, Prix(1, valeur, valeur))


def prix(numero="1", etat="Active", tag="crossesAbove", cible=1.1, **reste):
    return {"id": numero, "cle": "MT5:EURUSD", "nom": "EUR", "tag": tag, "cible": cible, "pourcent": None,
            "convertie": False, "frequence": "Once", "etat": etat, "note": "", "precedent": None, **reste}


@pytest.fixture
async def monde(tmp_path):
    def cree():
        broker, notif = FauxBroker(), FausseNotif()
        alertes = Alertes(tmp_path / "a.db", broker, notif, None)
        alertes.demarre()
        return alertes, broker, notif

    alertes, broker, notif = cree()
    alertes.recree = cree
    yield alertes, broker, notif
    await alertes.arrete()


@pytest.mark.parametrize(
    "tag,cible,suite,attendus",
    [
        ("crossesAbove", 10, [9, 10], [1]),  # se poser dessus compte
        ("crossesAbove", 10, [11, 12, 13], []),  # déjà au-dessus : rien
        ("crossesAbove", 10, [11, 9, 11], [2]),
        ("crossesBelow", 10, [11, 9.99], [1]),
        ("crosses", 10, [9, 11, 9], [1, 2]),
        ("risesBy", 10, [9, 10.5, 9, 10.5], [1, 3]),
        ("fallsBy", 10, [12, 11, 10], [2]),
    ],
)
def test_les_regles_sont_celles_de_degenview(tag, cible, suite, attendus):
    alerte = AlertePrix(prix(tag=tag, cible=cible), 1, None, None)
    assert [i for i, p in enumerate(suite) if alerte.juge(p)] == attendus


async def test_une_alerte_previent_une_seule_fois_et_la_page_l_apprend(monde):
    alertes, broker, notif = monde
    alertes.recoit("pc", {"prix": [prix(note="résistance")], "scripts": []})
    broker.prix_de("EURUSD", 1.09)
    broker.prix_de("EURUSD", 1.10012)
    broker.prix_de("EURUSD", 1.09)
    broker.prix_de("EURUSD", 1.11)
    await asyncio.sleep(0.05)
    assert len(notif.envoyees) == 1
    titre, texte, _ = notif.envoyees[0]
    assert titre == "EURUSD passe au-dessus de 1.10000" and texte == "résistance\nCours : 1.10012"
    assert alertes.recoit("pc", {"prix": [prix(note="résistance")], "scripts": []})["declenchees"]["prix"] == ["1"]
    assert alertes.liste()[0]["etat"] == "déclenchée"
    assert alertes.historique()[0]["appareils"] == 1


async def test_un_autre_appareil_ne_rearme_pas_une_alerte_declenchee(monde):
    alertes, broker, notif = monde
    alertes.recoit("pc", {"prix": [prix()], "scripts": []})
    broker.prix_de("EURUSD", 1.09)
    broker.prix_de("EURUSD", 1.11)
    # La page du PC en prend acte, puis l'iPhone reçoit l'alerte par la synchronisation.
    alertes.recoit("pc", {"prix": [prix(etat="Triggered")], "scripts": []})
    assert alertes.recoit("iphone", {"prix": [prix()], "scripts": []})["declenchees"]["prix"] == ["1"]
    broker.prix_de("EURUSD", 1.09)
    broker.prix_de("EURUSD", 1.11)
    await asyncio.sleep(0.05)
    assert len(notif.envoyees) == 1
    # Remise en marche à la main sur l'iPhone : elle repart.
    alertes.recoit("iphone", {"prix": [prix(etat="Triggered")], "scripts": []})
    alertes.recoit("iphone", {"prix": [prix(etat="Active", precedent=1.11)], "scripts": []})
    broker.prix_de("EURUSD", 1.12)
    broker.prix_de("EURUSD", 1.09)
    broker.prix_de("EURUSD", 1.13)
    await asyncio.sleep(0.05)
    assert len(notif.envoyees) == 2


async def test_pause_modification_et_suppression(monde):
    alertes, broker, notif = monde
    alertes.recoit("pc", {"prix": [prix()], "scripts": []})
    alertes.recoit("iphone", {"prix": [prix()], "scripts": []})
    alertes.recoit("pc", {"prix": [prix(etat="Paused")], "scripts": []})
    # L'iPhone, pas encore synchronisé, répète ce qu'il a toujours dit : la pause tient.
    alertes.recoit("iphone", {"prix": [prix()], "scripts": []})
    broker.prix_de("EURUSD", 1.09)
    broker.prix_de("EURUSD", 1.11)
    await asyncio.sleep(0.02)
    assert notif.envoyees == [] and alertes.liste()[0]["etat"] == "en pause"
    alertes.recoit("pc", {"prix": [prix(etat="Active", cible=1.2)], "scripts": []})
    broker.prix_de("EURUSD", 1.19)
    broker.prix_de("EURUSD", 1.21)
    await asyncio.sleep(0.02)
    assert [t for t, *_ in notif.envoyees] == ["EURUSD passe au-dessus de 1.20000"]
    # Supprimée sur le PC : l'iPhone doit l'oublier, le PC peut annuler.
    alertes.recoit("pc", {"prix": [], "scripts": []})
    assert alertes.liste() == []
    assert alertes.recoit("iphone", {"prix": [prix(cible=1.2)], "scripts": []})["retirees"]["prix"] == ["1"]
    assert alertes.recoit("pc", {"prix": [prix(cible=1.2)], "scripts": []})["retirees"]["prix"] == []
    assert len(alertes.liste()) == 1
    # Supprimée depuis le panneau du site : tous les appareils l'oublient.
    alertes.retire("prix", "1")
    assert alertes.recoit("pc", {"prix": [prix(cible=1.2)], "scripts": []})["retirees"]["prix"] == ["1"]


async def test_un_redemarrage_ne_perd_ni_l_alerte_ni_le_franchissement(monde):
    alertes, broker, notif = monde
    alertes.recoit("pc", {"prix": [prix(frequence="EveryTime")], "scripts": []})
    broker.prix_de("EURUSD", 1.09)
    await alertes.arrete()
    alertes, broker, notif = alertes.recree()
    broker.prix_de("EURUSD", 1.12)  # franchi pendant l'arrêt
    broker.prix_de("EURUSD", 1.13)
    await attend(lambda: notif.envoyees)
    assert len(notif.envoyees) == 1
    await alertes.arrete()


async def test_ce_que_le_serveur_ne_peut_pas_suivre_est_dit(monde):
    alertes, broker, notif = monde
    alertes.recoit("pc", {"prix": [prix("1", cle="BINANCE:BTCUSDT"), prix("2", convertie=True)], "scripts": []})
    assert [a["etat"] for a in alertes.liste()] == ["à vérifier", "à vérifier"]
    broker.connecte = False
    alertes.recoit("pc", {"prix": [prix("3")], "scripts": []})
    assert alertes.liste()[0]["etat"] == "en attente"
