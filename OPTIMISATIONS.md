# Optimisations du backtest et du graphique

État au 31 décembre 2026. Objectif : que les indicateurs s'affichent au moins **5 fois plus vite**, sans rien changer
à ce qu'ils dessinent.

## En bref

| Quoi | Avant | Premières zones | Tout est calculé |
|---|---|---|---|
| Graphique, saut à une date en replay | 10,8 s | 1,5 s | 3,6 s |
| Graphique, une bougie en arrière | 9,8 s | l'ancien dessin reste affiché | 2,8 à 3,1 s |
| Graphique, changement d'actif en direct, 30 min | 21,0 s | 2,2 s | 4,6 s |
| Graphique, changement d'actif en direct, 1 h | 16,4 s | 3,7 s | 7,3 s |
| Tableau du scanner, nouvelle date, 12 actifs | 34 s | 1,5 s | 3,3 à 6,1 s |
| Attente du broker, actif jamais ouvert | 12,6 s | | 4,6 s |

- **Tout est en ligne.** Recharge la page du graphique pour avoir la nouvelle version.
- Les premières zones, celles proches du prix, arrivent 7 à 9 fois plus vite en 30 min et 4 fois plus vite en 1h. Le
  calcul complet, lui, va 2 à 4,5 fois plus vite sur le graphique, et 7 fois plus vite dans le tableau.
- Avancer d'une bougie était déjà immédiat (0,1 s) et l'est toujours.

## Pourquoi c'était lent

- **Graphique.** L'indicateur « Order blocks et breakers » calcule plus de 4 000 bougies avant de montrer quoi que ce
  soit. Le réseau et l'affichage comptent très peu.
- **Moteur des indicateurs.** Pour chaque bougie, il recherchait les variables en comparant leurs noms lettre par
  lettre, et recopiait ces noms à chaque appel de fonction.
- **Compilation.** À chaque saut de date, le graphique relisait et compilait le même script trois fois, dont une en
  bloquant l'affichage un quart de seconde.
- **Tableau du scanner.** Les 12 actifs étaient calculés l'un après l'autre, par un seul moteur.
- **Broker.** Il ne donne qu'une série de bougies à la fois. La toute première fois, il met 1,5 s pour le 30 min et
  2,5 à 2,9 s pour chacune des unités 1h, 4h, jour et semaine. Ton indicateur les demande toutes. Le scanner passait
  par la même file, donc le graphique attendait derrière lui après un redémarrage.

## Ce qui a été fait

### 1. Graphique : l'essentiel d'abord

- Quand le calcul porte sur 3 000 bougies ou plus, le graphique montre d'abord le résultat des 1 500 dernières. Le
  calcul complet tourne en même temps et le remplace. Une stratégie n'a pas d'aperçu, car son rapport doit compter
  tous les trades.
- Si tu changes de date ou d'actif pendant un calcul, il s'arrête tout de suite au lieu d'aller au bout.
- Quand tu recules de 5 bougies au plus, le dessin reste affiché pendant le nouveau calcul.
- Chaque script est compilé une seule fois, puis gardé en mémoire.

**Limite de l'aperçu :** pendant 2 à 4 secondes, il peut manquer des zones anciennes. Quand elles arrivent, l'échelle
des prix peut changer. Sur 39 cas (13 séries de bougies, 3 dates), il manquait 165 zones sur 455, dont 25 proches du
prix, et 29 étaient en trop. Le calcul complet corrige tout.

### 2. Moteur des indicateurs : 2 fois plus rapide

- Chaque nom de variable n'existe plus qu'une fois et se retrouve par son adresse, sans comparer son texte.
- Les réglages des indicateurs sont préparés une fois, au lieu d'être recherchés à chaque bougie.
- Les valeurs que personne ne lit ne sont plus copiées.

Il sert au graphique, au scanner et aux alertes. Fichiers : `moteur/alertes.wasm` et `site/pkg-3e7b5b9ea909`. Le code
source est dans `degenview-source.tar.xz`.

### 3. Tableau du scanner : 4 moteurs en parallèle

- Les actifs sont partagés entre 4 moteurs au plus (la moitié des cœurs de la machine). Chaque actif garde toujours
  le même, donc un pas en avant ne calcule que les bougies nouvelles.
- L'heure est lue directement par le moteur, sans passer par Python : 0,08 µs au lieu de 16 µs par lecture. Sans
  cela, les 4 moteurs s'attendaient les uns les autres.
- Attendre le broker pour une série ne bloque plus les autres.

Fichiers : `serveur/replay.py`, `serveur/moteur.py`.

### 4. Broker : moins d'attente

- Les bougies de 1h, 2h et 4h sont refaites à partir du 30 min, et les semaines à partir des jours. Le site n'attend
  donc plus que deux séries lentes au lieu de cinq.
- Ce que demande un graphique passe avant le scanner et les alertes, qui n'attendent jamais plus de 20 secondes.
- En backtest, un saut de date ne relit plus les dernières bougies pour rien.
- Le broker garde ce qu'il a préparé : un actif déjà ouvert répond en 0,1 s par série, même après un redémarrage du site.

Fichier : `serveur/broker.py`.

## Mesures

Graphique, dans un vrai navigateur (Chromium), avec tes deux indicateurs et tes réglages. Le site est une copie locale,
avec de vraies bougies et les délais mesurés chez ton broker. Une mesure par ligne :

| Étape | Avant | Premières zones | Tout est calculé |
|---|---|---|---|
| Saut au 15/07/2026 09:00, EURUSD 30m | 10,8 s | 1,5 s | 3,6 s |
| Saut au 23/03/2026 13:00, EURUSD 30m | 0,8 s | 0,5 s | 0,5 s |
| Passage à GBPUSD 30m, en direct | 21,0 s | 2,2 s | 4,6 s |
| Saut au 29/04/2026 21:30, GBPUSD 30m | 3,2 s | 1,3 s | 1,3 s |
| Passage à USDCAD 1h, en direct | 16,4 s | 3,7 s | 7,3 s |

Le calcul seul, avec un broker qui répond tout de suite :

| Étape | Avant | Premières zones | Tout est calculé |
|---|---|---|---|
| Saut au 15/07/2026 09:00, EURUSD 30m | 7,8 s | 1,2 à 1,7 s | 3,2 à 3,7 s |
| Une bougie en arrière | 9,8 s | dessin gardé | 2,8 à 3,1 s |
| Quatre dates choisies à la suite | 8,4 s | 1,3 s | 3,1 s |
| Passage à USDJPY 30m, en direct | 10,1 s | 1,2 s | 4,1 s |
| Passage à EURUSD 15m, en direct | 8,6 s | 1,3 s | 3,5 s |

Vrai broker, en lecture seule :

| Mesure | Avant | Après |
|---|---|---|
| Toutes les séries d'un actif jamais ouvert | 12,0 à 12,8 s | 4,6 s |
| Toutes les séries d'une date de backtest, actif déjà ouvert | pas mesuré | 0,2 à 0,8 s |

Moteur et tableau :

| Mesure | Avant | Après |
|---|---|---|
| Tableau à une nouvelle date, 12 actifs, sur la copie locale | 34,1 s | 4,7 s |
| Tableau à une nouvelle date, 12 actifs, sur ton site | pas mesuré | 3,3 à 6,1 s |
| Tableau en direct, premier calcul, broker jamais sollicité | 167 s | 52 s |
| Order blocks, 4 000 bougies | 0,87 à 0,92 ms par bougie | 0,42 à 0,43 ms par bougie |
| Divergence RSI, 4 000 bougies | 0,11 ms par bougie | 0,06 ms par bougie |

## Ce qui a été testé

| Vérification | Résultat |
|---|---|
| Tests du site, avec le nouveau moteur et le nouveau graphique | 267 sur 267 |
| Tests du moteur | 1 959 réussis, 0 échec, 5 ignorés (déjà ignorés avant) |
| Sorties complètes de tes 2 indicateurs, ancien et nouveau moteur | 78 sur 78 identiques |
| Notes du tableau, avant et après la dernière version du moteur | identiques sur les 12 actifs, aux 2 dates |
| Tests des scripts du graphique (aperçu et arrêt compris) | 148 sur 148, lancés 3 fois |
| Image finale du graphique, ancienne et nouvelle version | identique, sur 5 étapes en direct et en replay |
| Bougies refaites (1h, 4h, semaine) contre celles du vrai broker | mêmes prix sur 22 actifs : change, métaux, indices, pétrole, cacao, actions, crypto, obligation |
| Notes et détails du tableau, avec et sans ces bougies refaites | identiques sur 12 actifs, à 4 dates |
| Usage réel : 4 unités de temps, 3 actifs, lecture automatique, dates en rafale | 0 erreur |
| Aucune bougie future lue en backtest | 36 dates sur 36 |
| Sauter à une date donne la même note qu'y aller bougie par bougie | 48 dates sur 48 |

Les deux dernières lignes datent d'avant le nouveau moteur. Ses sorties sont identiques, donc je ne les ai pas
refaites.

Pas testé : le graphique accéléré sur un téléphone.

## Essayé, sans gain

- **4 moteurs sans changer la lecture de l'heure :** 87 s au lieu de 34 s, donc plus lent. Corrigé par l'horloge
  directe.
- **Compiler le graphique pour la vitesse plutôt que pour la taille :** aucun gain (11,1 s contre 9,5 à 10,3 s).

## Corrigé en même temps

- **Indices sur un très long historique.** Une seule vieille bougie abîmée faisait rejeter toute la réponse du broker.
  DJ30.r s'arrêtait en 2013 ; il remonte maintenant jusqu'en 2008.
- **Volumes absurdes.** Le broker en donne sur quelques paires entre 2014 et 2017. Ils comptent maintenant pour zéro.
- **Bougies en double après un saut de date en backtest.** Elles faussaient les notes du tableau. Un test vérifie
  maintenant ce cas.
- **Une zone mal colorée** quand on changeait de date plusieurs fois de suite sur le graphique.
- **Deux réglages ajoutés au scanner, et activés :**
  - « OB / Breaker » : le milieu (50 %) de la zone ne doit pas avoir déjà été touché ;
  - « Divergence RSI » : la divergence compte en entier dès qu'elle se forme.

## Comment tester

1. Recharge la page du graphique, puis ouvre le replay et choisis une date : les premières zones arrivent en 1 à
   2 secondes, le reste juste après. Compte 5 secondes de plus pour un actif que tu n'as jamais ouvert.
2. Clique sur ◀ : le dessin reste affiché pendant le nouveau calcul.
3. Ouvre la page `/scanner` de ton site, clique sur « Backtest » et choisis une date : le tableau doit arriver en
   quelques secondes.
