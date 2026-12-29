#!/usr/bin/env bash
# Installe DegenView Web sur ce serveur : pose deux questions, puis lance le site en https.
set -euo pipefail
cd "$(dirname "$0")"

if ! docker compose version >/dev/null 2>&1; then
  echo "Il faut Docker avec Compose : https://docs.docker.com/engine/install/" >&2
  exit 1
fi

if [[ -f .env ]]; then
  echo "Réglages existants gardés (.env)."
else
  read -rp "Domaine qui pointe vers ce serveur (ex. degenview.exemple.fr) : " domaine
  domaine="${domaine#http*://}"; domaine="${domaine%%/*}"
  if [[ ! "$domaine" =~ ^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]]; then
    echo "Ce n'est pas un nom de domaine : $domaine" >&2; exit 1
  fi
  while true; do
    read -rsp "Mot de passe du site (10 caractères au moins, vide pour en créer un) : " mot; echo
    if [[ -z "$mot" ]]; then
      mot="$(LC_ALL=C tr -dc 'A-HJ-NP-Za-km-z2-9' </dev/urandom | head -c 20 || true)"
      echo "Mot de passe créé, note-le : $mot"
    fi
    if [[ ${#mot} -lt 10 ]]; then echo "Trop court."; continue; fi
    if [[ "$mot" == *"'"* ]]; then echo "Sans apostrophe, s'il te plaît."; continue; fi
    break
  done
  (umask 077; printf "DEGENVIEW_DOMAINE=%s\nDEGENVIEW_MOT_DE_PASSE='%s'\n" "$domaine" "$mot" > .env)
fi

docker compose up -d --build
echo "Attente du serveur…"
for _ in $(seq 60); do
  if docker compose exec -T degenview-web python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/sante', timeout=2)" >/dev/null 2>&1; then
    echo "Prêt : https://$(sed -n 's/^DEGENVIEW_DOMAINE=//p' .env)"
    echo "Si la page ne s'ouvre pas, attends une minute (certificat https), puis regarde : docker compose logs caddy"
    exit 0
  fi
  sleep 2
done
echo "Le serveur ne répond pas. Regarde : docker compose logs degenview-web" >&2
exit 1
