import logging

import uvicorn

from .app import Reglages, cree


def principal() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    # Ces deux journaux nomment chaque adresse et chaque question : inutile ici.
    for bavard in ("httpx", "pymt5"):
        logging.getLogger(bavard).setLevel(logging.WARNING)
    reglages = Reglages()
    # Un seul processus : la connexion au broker et la surveillance des alertes sont uniques.
    uvicorn.run(cree(reglages), host=reglages.ecoute, port=reglages.port, access_log=False, ws_max_size=32 * 1024 * 1024)


principal()
