# DegenView Web

DegenView dans le navigateur et sur iPhone, avec les cours de ton broker MetaTrader 5 et des
notifications d'alertes, servi par un petit serveur que tu héberges toi-même.

## Projet d'origine

Ce dépôt est une version modifiée de **[DegenView](https://github.com/degenview/degenview)**
([degenview.app](https://degenview.app)), l'application de graphiques libre et open source écrite en
Rust, sous licence GPL-3.0. Le mérite de l'application revient à ses auteurs.

La base utilisée est DegenView `v0.6.0-rc.62`, fusionnée dans le portage web de produhgy, puis
adaptée : broker MT5 relayé par le serveur, alertes surveillées jour et nuit, synchronisation entre
appareils et interface pour téléphone. Ce dépôt n'est pas une version officielle de DegenView : les
problèmes propres au site sont à signaler ici, pas au projet d'origine.

## Sur téléphone

Sous 700 px de large, l'interface passe en mode téléphone, inspiré de l'application mobile de
TradingView :

| Bouton (barre du bas) | Ce qu'il fait |
| --- | --- |
| Watchlist | Ouvre la liste de symboles en plein écran |
| Chart | Ferme tout ce qui recouvre le graphique |
| Draw | Affiche les outils de dessin, rangés dès qu'un outil est choisi |
| Indicators | Ouvre le choix des indicateurs |
| Menu | Alertes, replay, annuler, réglages, objets, Market Flow, portefeuille, Pine Studio… |

La barre du haut garde le symbole, l'unité de temps et le type de graphique ; elle défile avec le
doigt pour le reste. Un téléphone tenu en paysage reste en mode téléphone, et un appui sur un outil
de dessin à plusieurs variantes ouvre sa liste.

## Scanner de set-ups

La page `/scanner` (bouton radar, à côté du bouton éclair) fait tourner des indicateurs Pine sur les
actifs que tu choisis. Elle montre pour chacun une note en %, les critères validés, en formation et
manquants, et un bouton pour ouvrir l'actif dans DegenView. Pendant un replay, le tableau suit sa date et
montre ce que le scan aurait dit à ce moment-là.

Huit indicateurs sont fournis : divergence RSI, supports et résistances, order blocks et breakers,
bandes de Bollinger, RSI, stochastique, MACD et moyenne mobile. Les tiens s'ajoutent depuis Pine Studio,
depuis tes graphiques, ou en collant leur code. Tous leurs réglages se changent dans la page. Ils restent
dans le dossier de données de ton serveur. Le mode d'emploi est dans
[LISEZMOI.md](LISEZMOI.md#scanner-de-set-ups).

## Démarrer

```bash
cp exemple.env .env
```

Choisis un mot de passe de 10 caractères ou plus dans `.env`, puis :

```bash
docker compose up --build degenview-web
```

Le site est sur http://localhost:8080. L'installation sur un serveur, la connexion au broker, les
notifications et les alertes sont expliquées dans [LISEZMOI.md](LISEZMOI.md).

## Contenu du dépôt

| Dossier | Contenu |
| --- | --- |
| `serveur/` | Le serveur Python : accès, broker, alertes, scanner, notifications, synchronisation |
| `site/` | Le site compilé (WebAssembly) et les pages autour |
| `moteur/` | Le moteur Pine des alertes de script et du scanner |
| `tests/` | Les tests du serveur et un faux terminal MT5 |
| `degenview-source.tar.xz` | Le code source de DegenView tel que modifié ici |

## Reconstruire le site

```bash
tar -xJf degenview-source.tar.xz
```

Puis, dans `degenview/`, avec Rust stable (`rust-src` et la cible `wasm32-unknown-unknown`),
`wasm-bindgen-cli` 0.2.129 et `wasm-opt` :

```bash
scripts/build-web.sh --release
```

Le résultat est dans `web/dist` ; `degenview/web/README.md` détaille les modifications. Les fichiers
du dossier `pkg-…` sont servis compressés (`.br` et `.gz`).

## Licence

[GPL-3.0](LICENCE.txt), comme DegenView. Si tu donnes accès au site à quelqu'un, donne-lui aussi le
code source.
