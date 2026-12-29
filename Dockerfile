FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /degenview-web

COPY requirements.txt requirements-broker.txt ./
RUN pip install -r requirements.txt && pip install --no-deps -r requirements-broker.txt

COPY serveur ./serveur
COPY moteur ./moteur
COPY site ./site

# Le serveur tourne sans droits particuliers et n'écrit que dans /donnees.
RUN useradd --system --uid 10001 --no-create-home degenview-web && mkdir /donnees && chown degenview-web /donnees && chmod 700 /donnees
USER degenview-web
VOLUME /donnees
ENV DEGENVIEW_DONNEES=/donnees DEGENVIEW_ECOUTE=0.0.0.0 DEGENVIEW_PORT=8080
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/sante', timeout=4)"]
CMD ["python", "-m", "serveur"]
