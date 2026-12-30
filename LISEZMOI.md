# DegenView Web

DegenView dans ton navigateur et sur ton iPhone, avec les cours de ton broker et des notifications. Le
serveur se connecte lui-même à ton compte MT5 : il n'y a ni MetaTrader à lancer, ni ordinateur à
laisser allumé.

## Essayer sur ton ordinateur

Il faut Docker, rien d'autre.

1. Copie `exemple.env` sous le nom `.env` et choisis un mot de passe de 10 caractères ou plus.
2. Lance `docker compose up --build degenview-web`.
3. Ouvre http://localhost:8080 et entre le mot de passe.

Tout marche ainsi, sauf les notifications sur iPhone : elles demandent le site en https.

## Installer sur un serveur

Il te faut un serveur Linux avec Docker et 1 Go de mémoire, et un domaine ou sous-domaine qui pointe
vers son adresse. Les ports 80 et 443 doivent être ouverts.

1. Copie ce dossier sur le serveur.
2. Lance `./installer.sh` : il demande le domaine et le mot de passe du site.
3. Ouvre l'adresse affichée à la fin. Caddy obtient et renouvelle seul le certificat https.

## Connecter ton broker

À la première ouverture, le panneau DegenView Web demande le login, le mot de passe et le serveur, comme
MetaTrader. Il se rouvre ensuite avec le bouton éclair, en haut à droite.

- **Prends un compte démo, et le mot de passe investisseur** : il lit les cours et ne peut passer
  aucun ordre. Dans MetaTrader : Outils, Options, Serveur, Modifier.
- **Si l'adresse du terminal web est demandée**, ouvre le terminal web MT5 depuis ton espace client
  Vantage et copie l'adresse de la page. Le serveur la retient.
- **La connexion n'est pas officielle.** Elle parle le langage du terminal web de MetaTrader, que
  MetaQuotes ne documente pas. Le serveur s'annonce pour ce qu'il est, un lecteur de cours personnel :
  ton broker peut donc la refuser, ou elle peut cesser de marcher après une mise à jour.

Le serveur ne sait envoyer que des demandes de lecture : aucun ordre ne peut partir d'ici.

## Rester connecté

Le mot de passe du site se tape une fois par appareil : la session reste 400 jours, et chaque visite
la prolonge. « Quitter le site », une navigation privée, l'effacement des données du navigateur ou un
changement de mot de passe la ferment. Sur iPhone, l'application de l'écran d'accueil a sa propre
session.

## Recevoir les notifications

Ce sont de vraies notifications du système (Web Push) : elles arrivent site fermé, sans compte
développeur ni magasin d'applications. Il faut le site en **https** (ce que fait `installer.sh`).
Active-les sur chaque appareil : bouton éclair, onglet Notifications, « Activer sur cet appareil »,
puis « Envoyer une notification d'essai ».

### iPhone et iPad

Il faut iOS 16.4 au minimum ; iOS 18 ou plus est conseillé.

1. Ouvre le site dans Safari, touche Partager, puis « Sur l'écran d'accueil ». Si l'iPhone propose de
   l'ouvrir comme app web, laisse cette option activée : un simple marque-page ne reçoit rien.
2. Ouvre DegenView Web depuis la nouvelle icône et entre de nouveau le mot de passe : l'application installée
   ne partage pas la session de Safari.
3. Active les notifications depuis cette application.

Si les graphiques ne s'ouvrent pas depuis l'icône, regarde-les dans Safari : le panneau, les alertes et
les notifications marchent quand même depuis l'icône.

### Android

Ouvre le site dans Chrome, Edge, Firefox ou Samsung Internet et active les notifications. « Installer
l'application » est facultatif. Si les alertes tardent, retire la restriction de batterie du
navigateur dans les réglages du téléphone.

### Ordinateur (Windows, macOS, Linux)

Chrome, Edge, Firefox ou Safari 16 au minimum. Les notifications du navigateur doivent aussi être
autorisées dans les réglages du système. Chrome et Edge doivent rester lancés (l'option « applications
en arrière-plan » suffit) ; une alerte arrivée pendant qu'ils sont fermés s'affiche à la réouverture,
pendant 24 heures.

## Créer des alertes

- **Prix** : la cloche au-dessus du graphique.
- **Script** : colle le code de ton indicateur dans Pine Studio (le bouton `<>`), enregistre-le, puis
  touche la cloche à droite de l'éditeur. Les `alertcondition()` et les `alert()` marchent tous les deux.

Le serveur surveille les alertes jour et nuit, site fermé, et envoie une seule notification par signal.
L'onglet Alertes du panneau montre ce qu'il surveille et les derniers signaux.

## Scanner de set-ups

Bouton éclair, puis « Scanner de set-ups » (ou l'adresse du site suivie de `/scanner`). Pour chaque
actif, le tableau montre :

- **la note** : la part des critères remplis, chacun compté avec son poids. Elle dit où en est le
  set-up, pas ses chances de gagner ;
- **les critères** validés, en formation et manquants, avec leur détail, comme « à 0,4 ATR de
  « Support ×3 » » (l'ATR est l'amplitude moyenne d'une bougie) ;
- **« Ouvrir »** : l'actif s'affiche dans DegenView, toujours dans le même onglet, avec les indicateurs
  du graphique que tu regardais.

Un critère en formation compte pour une partie de son poids. C'est un signal de la bougie en cours, qui
peut encore disparaître, ou un prix qui s'approche d'une zone.

### Régler le scan

L'onglet Réglages contient les unités de temps (4 au plus), les actifs (200 au plus, un par un ou par
dossier du broker) et les indicateurs. Chaque indicateur a ses réglages Pine et ses critères, avec leur
poids. « Tester » montre ce qu'il dit et dessine sur un actif, et l'avis de chaque critère, avant
d'enregistrer.

### Ajouter un indicateur

Prends-en un dans la liste fournie, choisis un de tes scripts de Pine Studio, ou colle son code. Donne-lui
ensuite un ou plusieurs critères :

| Critère | Ce qu'il cherche |
| --- | --- |
| Signal | Une `alertcondition()`, une flèche ou une `alert()` : divergence, croisement |
| Zone | Le prix dans un cadre dessiné par le script, ou proche : support, order block |
| Courbe | Le prix proche d'une courbe, au-delà, ou du bon côté : bande de Bollinger, moyenne |
| Valeur | Une courbe au-dessus ou en dessous d'un seuil : RSI sous 30 |

Pour une zone, le scanner lit le texte du cadre : indique les mots qui veulent dire achat et ceux qui
veulent dire vente. « Tester » liste les textes que ton script écrit.

### Ce qu'il fait, et ne fait pas

- Il recalcule à chaque clôture de bougie. Page ouverte, il recalcule aussi la bougie en cours, toutes
  les 60 secondes au départ. Entre deux calculs, les distances suivent le prix en direct.
- Le premier passage prend de quelques secondes à quelques minutes, selon le nombre d'actifs et la
  longueur des scripts. Les suivants ne calculent que les bougies nouvelles.
- Il n'envoie pas de notification : pour cela, crée une alerte.
- Tes réglages et tes scripts restent sur ton serveur, dans `/donnees/scanner.json`. « Exporter » en
  fait un fichier que « Importer » relit.

## À savoir

- Seuls les symboles de ton broker sont surveillés par le serveur. Une alerte sur Binance ou Yahoo ne
  marche que page ouverte.
- Les scripts doivent être en Pine v6.
- Une alerte de prix convertie dans une autre devise n'est pas surveillée : garde celle du symbole.
- Une alerte de script se modifie sur l'appareil où tu l'as créée. Le panneau permet de la supprimer
  depuis n'importe lequel.
- Tes graphiques, listes et alertes de prix se synchronisent entre tes appareils par ton serveur.
- Sur téléphone, la recherche montre les symboles de ton broker. Les onglets Crypto, Stocks et les
  suivants cherchent ailleurs.
- La première ouverture télécharge une dizaine de Mo. Ensuite, l'appareil les garde jusqu'à la
  prochaine mise à jour du site.
- L'interface de DegenView est en anglais.

## Entretenir

| | |
| --- | --- |
| Voir le journal | `docker compose logs -f degenview-web` |
| Changer le mot de passe du site | modifie `.env`, puis `docker compose up -d` |
| Mettre à jour | remplace les fichiers, puis `docker compose up -d --build` |
| Sauvegarder | `docker compose cp degenview-web:/donnees ./sauvegarde` |
| Tout arrêter | `docker compose down` |

Le dossier `/donnees` contient ton login et ton mot de passe de broker, chiffrés, avec la clé qui les
déchiffre : garde la sauvegarde pour toi.

## Pour aller plus loin

- `tests/` : `pip install -r requirements.txt -r requirements-tests.txt`, puis
  `pip install --no-deps -r requirements-broker.txt` et `pytest`. Un faux terminal MT5 y remplace le
  broker. `python -m tests.demo` lance le site avec lui sur http://localhost:8090 : mot de passe
  `demo-demo-demo`, compte `12345678`, mot de passe `motdepasse`.
- Le code de DegenView modifié est dans `degenview-source.tar.xz`. `web/README.md` y dit ce qui a
  changé et comment reconstruire le site et le moteur d'alertes.
- DegenView est sous licence GPL-3.0, et ce dossier aussi. Si tu donnes accès au site à quelqu'un,
  donne-lui aussi le code source.
