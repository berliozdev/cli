# berlioz

Travailler en local sur le code d'un site suivi par Berlioz Dev (boutique
PrestaShop ou site WordPress), l'essayer
sur sa préproduction, puis le déployer sur le site réel. Pensée pour être
pilotée depuis VS Code avec Claude Code, utilisable à la main.

## Installation

Python 3.9 ou plus et git. Aucune autre dépendance.

```sh
pipx install git+https://github.com/berliozdev/cli
```

Depuis un clone du dépôt : `pipx install .` (ou `pip install .`).

## Parcours

```sh
berlioz login                      # affiche un code et ouvre le navigateur pour autoriser ce poste
berlioz sites                      # sites accessibles (aussi : berlioz list, berlioz ls)
berlioz pull ma-boutique           # télécharge le code dans ./ma-boutique (nom du site, minuscules et tirets)
cd ma-boutique
berlioz watch                      # envoie chaque fichier enregistré sur la préproduction
berlioz open                       # ouvre la préproduction dans le navigateur
berlioz open --admin               # ouvre son back-office (PrestaShop) ou son administration (WordPress), déjà connecté
berlioz logs --follow              # journaux du serveur web
berlioz deploy -m "Nouveau bandeau"   # applique au site réel
```

`berlioz login --password` connecte sans navigateur (mot de passe puis code
reçu par email). `berlioz push` envoie en une fois, `berlioz status` montre ce qui est en
attente, `berlioz abandon` annule tout sur la préproduction sans toucher aux
fichiers locaux.

## Préproduction locale

```sh
berlioz pull ma-boutique --local   # copie du code et de la base, boutique dans Docker
cd ma-boutique
berlioz open                       # http://localhost:8080
berlioz open --admin               # back-office local, e-mail et mot de passe affichés
berlioz deploy -m "Nouveau bandeau"   # applique vos fichiers modifiés au site réel
berlioz down                       # arrête la boutique ; `berlioz up` la redémarre
```

Avec `--local`, la préproduction tourne sur votre poste au lieu d'être
hébergée par Berlioz : c'est le mode de l'offre gratuite. Il faut Docker
(Docker Desktop, ou Docker Engine avec le plugin compose) ; PrestaShop
seulement pour l'instant.

- **Données personnelles** : la base est copiée avec les clients, adresses,
  e-mails, mots de passe et messages réécrits ou retirés *sur le serveur du
  site*, par le module Berlioz (1.3.1 ou plus), avant l'envoi. La base
  d'origine ne quitte pas ce serveur. Limite : une donnée qu'un module tiers
  range dans une colonne au nom sans rapport n'est pas reconnue.
- La boutique répond sur `127.0.0.1` seulement (`--port` pour changer de
  port). Elle n'envoie aucun e-mail, ses modules de paiement sont
  désactivés, et le module Berlioz y est coupé pour ne pas parler à la
  plateforme à la place du vrai site.
- Les images des produits ne sont pas copiées : une image absente du dossier
  est demandée au site réel.
- Il n'y a rien à envoyer pour essayer : `push` et `watch` ne servent pas.
  `berlioz deploy` part directement du dossier, avec la même sauvegarde, le
  même contrôle de santé et le même retour arrière qu'avec une préproduction
  hébergée.
- PrestaShop écrit dans le dossier en fonctionnant. `img/`, `upload/`,
  `download/`, `config/xml/` et les caches de thème ne partent jamais ;
  `berlioz status` liste ce qu'un déploiement appliquerait : relisez-le.
- Tout l'outillage vit dans `.berlioz/local/` (compose, image PHP, compte du
  back-office). `app/config/parameters.php` pointe vers la base locale et
  garde les clés du site ; il n'est ni suivi par git ni déployé.
- La copie reste disponible 24 heures : un second `pull --local` la reprend,
  `--fresh` en demande une neuve (trois par jour et par site).
- Avec votre propre bucket (ci-dessous), la copie y est rangée au lieu de
  passer par Berlioz, sans limite du nombre de copies.

### Votre bucket S3

```sh
berlioz storage ma-boutique --test   # où vont les copies ; essai réel du bucket
berlioz backup ma-boutique           # sauvegarde du code et de la base dans votre bucket
berlioz backup --status              # depuis le dossier du site : dernière sauvegarde
```

Le bucket (AWS, OVH, Scaleway, MinIO…) se règle dans le back-office de la
boutique : Modules > Berlioz Dev > Votre stockage. Ses clés restent sur le
serveur du site : ni Berlioz ni la commande ne les reçoivent. C'est le
module qui envoie les fichiers et qui signe les liens de téléchargement de
la copie, valables une heure.

`berlioz backup` est ouvert à toutes les offres, trois fois par jour et par
site ; les sept dernières sauvegardes sont gardées. Une sauvegarde contient
la base d'origine, avec les données de vos clients : elle ne se télécharge
pas par Berlioz, seulement depuis votre bucket avec vos clés.
- La version de PHP suit celle du site, dans la limite des images encore
  disponibles (7.4 à 8.4).

## Créer un site

```sh
berlioz init prestashop:9.1.5 ma-boutique      # PrestaShop d'origine, catalogue vide
berlioz init prestashop:9.1.5 ma-boutique --demo   # avec les produits de démonstration
berlioz init wordpress:6.8.3 mon-site          # WordPress d'origine (pas de --demo)
cd ma-boutique
berlioz watch
berlioz open --admin
```

`berlioz init` installe la version demandée dans une préproduction **durable**
et télécharge le code. Le site est « en construction » : il n'est pas encore
en ligne, sa préproduction fait référence (fichiers et base) et ne s'efface
pas.

- Les versions disponibles sont celles que l'équipe a publiées ; une version
  absente est refusée avec la liste des versions possibles.
- Relancer la même commande avec le même nom reprend la boutique (ou relance
  une installation qui avait échoué) au lieu d'en créer une autre.
- `push` et `watch` écrivent directement dans la préproduction, sans plafond
  de nombre de fichiers. Après un envoi complet, la référence locale avance :
  `berlioz status` liste ce qui n'est pas encore envoyé, et
  `git diff refs/berlioz/origine` ce qui diffère du PrestaShop ou du
  WordPress d'origine (fichiers suivis par git).
- L'installation de PrestaShop télécharge le pack de langue depuis
  i18n.prestashop-project.org : la préproduction doit pouvoir sortir en HTTPS.
- `deploy` et `abandon` n'existent pas pour un site en construction : la
  mise en ligne se fera avec `berlioz golive`, qui n'est pas encore disponible.
- Un nouveau `berlioz pull` de ce site rend l'état d'origine, pas ce
  qui a été envoyé depuis : gardez votre dossier, ou poussez votre dépôt git.

## WordPress

La plateforme du site (`prestashop` ou `wordpress`) est donnée par l'API et
enregistrée dans `.berlioz/config.json` au `pull` et à l'`init`. Un dossier
téléchargé par une version précédente de la commande est un dossier
PrestaShop ; `berlioz status` corrige la plateforme si l'API en donne une
autre, et demande alors de relancer `berlioz setup`.

Pour un site WordPress :

- les consignes des assistants parlent de WordPress : code dans
  `wp-content/plugins/`, `wp-content/themes/` (thème enfant) et
  `wp-content/mu-plugins/`, crochets plutôt que modifier le cœur, jamais
  `wp-admin/`, `wp-includes/` ni `wp-config.php` ;
- `berlioz open --admin` ouvre l'administration (`/wp-admin/`) ;
  l'identifiant affiché en secours est l'e-mail du compte de la préproduction ;
- `berlioz cache` vide le cache objet, OPcache et les extensions de cache
  connues ;
- ne partent jamais : `wp-config.php`, `.env`, `wp-content/uploads/`,
  `wp-content/cache/`, `wp-content/upgrade/`, `node_modules/`.

## Montée de version, refonte : chantier et recette

L'envoi de fichiers ne suffit plus quand la base doit changer aussi
(PrestaShop 8 vers 9, nouveau thème, modules remplacés). Le chantier garde
la préproduction le temps du travail, la recette décrit ce qui change en
base, et la répétition prouve que tout se rejoue depuis le site réel.

```sh
berlioz project open --days 45 --name "Refonte 9.2.1"
berlioz recipe                     # exécute .berlioz/recipe.json sur la préproduction
berlioz recipe --from 4            # reprend à l'étape 4 après correction
berlioz verify                     # contrôle les pages de .berlioz/checks.json
berlioz project rebuild            # préproduction neuve depuis le site réel + fichiers + recette + vérifications
berlioz project rebuild --reuse    # idem, sur les dernières sauvegardes complètes (site réel injoignable)
berlioz project close
```

`.berlioz/recipe.json` liste les étapes dans l'ordre ; les scripts sont
rangés sous `.berlioz/recipe/`. Rien sous `.berlioz/` n'est envoyé ni
déployé comme fichier du site.

```json
{"steps": [
  {"name": "Cœur en 9.2.1",      "core": "9.2.1"},
  {"name": "Menu principal",     "console": "prestashop:module install ps_mainmenu"},
  {"name": "Activer le thème",   "php": "recipe/10-theme.php"},
  {"name": "Ancien menu retiré", "sql": "recipe/20-menu.sql"},
  {"cache": true}
]}
```

- `core` : mise à jour par autoupgrade, avec les mêmes garde-fous que les
  mises à jour suivies par Berlioz (aucun module désinstallé) ; vers une
  autre version majeure, voir plus bas ;
- `console` : une commande de `bin/console`, sans `php bin/console` ;
- `php` : script exécuté depuis la racine du site, qui charge lui-même
  `config/config.inc.php` ;
- `sql` : requêtes, `PREFIX_` remplacé par le préfixe des tables ;
- `cache` : vidage du cache (fait aussi à la fin de toute recette réussie).

La recette s'arrête à la première étape en échec et affiche sa sortie.
`.berlioz/checks.json` (facultatif, la page d'accueil sinon) :

```json
{"pages": [{"url": "/", "contains": "Fête en Folie"},
           {"url": "/panier?action=show"},
           {"url": "/page-absente", "status": 404}],
 "forbidden": ["Warning:"]}
```

Tant que le chantier est ouvert, la préproduction n'est pas détruite à son
expiration et la session reste ouverte sans envoi. `rebuild` détruit la
base de la préproduction : la session survit, les fichiers sont renvoyés.
PrestaShop seulement, préproduction hébergée seulement.

## Avec un assistant de code ou sans terminal

`berlioz setup <outil>` configure le dossier pour un assistant de code
(consignes d'utilisation de la commande, là où il les lit) ou pour l'éditeur
(tâches VS Code). Plusieurs outils peuvent être donnés à la suite ;
`berlioz setup` seul les liste.

| Assistant | Fichiers écrits |
|---|---|
| `claude` | `CLAUDE.md`, `.claude/settings.json` |
| `codex` | `AGENTS.md` (format que lisent aussi d'autres assistants) |
| `cursor` | `.cursor/rules/berlioz.mdc` |
| `vscode` | `.vscode/tasks.json` : `watch` démarre à l'ouverture du dossier, et les actions courantes (ouvrir la préproduction, le back-office, déployer…) sont des tâches « Berlioz : … » de la palette de commandes |

- `berlioz pull` configure Claude Code ; relancez `berlioz setup claude` après
  une mise à jour de la commande pour rafraîchir les consignes.
- Dans `CLAUDE.md` et `AGENTS.md`, les consignes tiennent dans un bloc
  délimité. Ce que vous écrivez autour est conservé.
- Pour Claude Code, les commandes qui ne touchent pas le site réel (`status`,
  `push`, `watch`, `open`, `logs`, `cache`) passent sans demande. `deploy` et
  `abandon` demandent toujours votre accord.
- Aucun de ces fichiers n'est envoyé sur la préproduction.

`berlioz watch` et `berlioz push` peuvent tourner en même temps : le second
attend son tour.

### Montée de version majeure (PrestaShop 8 vers 9)

La mise à jour du cœur prend quelques minutes ; ce qui prend du temps, c'est
de trouver puis de corriger ce qu'elle casse dans les modules, le thème et
les overrides. Ces commandes servent à cela.

```sh
berlioz upgrade init 9.2.1         # ouvre le chantier, crée la recette {"core": "9.2.1"}
berlioz verify --baseline          # échecs déjà présents AVANT la mise à jour
berlioz upgrade check 9.2.1        # incompatibilités du code + contrôle de la préproduction
berlioz upgrade check 9.2.1 --fix  # applique les remplacements sûrs
berlioz push                       # les correctifs valent pour la 8 : à essayer avant le cœur
berlioz recipe                     # met le cœur à jour sur la préproduction
berlioz diagnose                   # quel module casse ?
berlioz logs --php                 # erreurs PHP, fatales comprises
berlioz logs --app                 # journal du site (var/logs)
berlioz verify --deep              # front, back-office, points d'entrée des modules, panier
```

- **`upgrade check`** lit le dossier, sans rien exécuter : cassures connues
  du passage en 9 (`Tools::encrypt`, presenters déplacés, `_CAN_LOAD_FILES_`,
  fichiers PHP appelés en direct sous `modules/`, `meta_keywords`…),
  méthodes et classes du cœur supprimées entre les deux versions (le cœur
  cible est téléchargé une fois depuis le dépôt de PrestaShop), signatures
  des overrides. Sur la préproduction, il ajoute le verdict d'autoupgrade,
  la plage PHP, et les commandes des 12 derniers mois portées par chaque
  module : un module « incompatible » sans commande ne pèse rien, celui qui
  porte les commandes passe en premier. Compte rendu complet dans
  `.berlioz/compat-<version>.json`. Les remplacements de `--fix` valent pour
  la version actuelle comme pour la cible.
- **L'étape `core` vers une autre version majeure** demande un chantier
  ouvert. Elle passe par l'archive officielle, garde tous les modules en
  place, et laisse la boutique dans la version cible même si des pages
  cassent : les corriger est le travail du chantier.
- **`diagnose`** charge chaque module et nomme celui qui tue la requête, y
  compris par un `exit` silencieux que ne montre aucun journal.
- **`verify --deep`** parcourt les liens du front, appelle les points
  d'entrée PHP des modules cités dans les pages, ouvre chaque page du menu du
  back-office et ajoute un produit au panier. Une réponse 200 sans contenu
  est un échec. Avec une référence (`--baseline`), seuls les échecs nouveaux
  comptent. La suite du tunnel (transporteurs, paiements) et les erreurs
  JavaScript restent à vérifier dans un navigateur ; les modules de paiement
  sont désactivés sur une préproduction.

Après la mise à jour du cœur, la préproduction porte des fichiers que le
dossier ne connaît pas (cœur, modules mis à jour) :

```sh
berlioz fetch modules/colissimo    # rapatrie leur version, qui devient la référence
berlioz push --force               # ou : écraser quand même
berlioz deploy --only themes/montheme/templates   # ne déployer que ces fichiers
```

Un envoi qui écraserait un fichier que la préproduction porte dans une
autre version est refusé tant qu'il n'a pas été rapatrié. Tant que la
préproduction et le site réel ne sont pas dans la même version du cœur,
`berlioz deploy` n'accepte que des fichiers choisis (`--only`) : ceux qui
valent aussi pour la version du site. La mise à jour du cœur sur le site
réel ne se fait pas avec cette commande.

## Ce qu'il faut savoir

- Le dossier téléchargé est un dépôt git ordinaire : commits et branches sont
  libres. Ce qui part est l'écart entre le dossier et le site réel, visible
  avec `git diff refs/berlioz/base`.
- Seuls les fichiers sont déployés. Un réglage fait en base sur la
  préproduction n'arrive pas sur le site réel.
- Le déploiement sauvegarde les fichiers, contrôle la santé du site et revient
  en arrière seul en cas de problème. Il est refusé si le site réel a changé
  entre-temps sur les mêmes fichiers.
- Pendant une session, la préproduction du site est réservée : les correctifs
  automatiques attendent. Elle se libère au déploiement, à l'abandon, ou après
  24 h sans envoi.
- Ne partent jamais : `app/config/parameters.php`, `config/settings.inc.php`,
  `.env`, `var/`, `cache/`, `log/`, `node_modules/` (PrestaShop ; voir plus
  haut pour WordPress). Ne peuvent pas partir :
  un fichier de plus de 2 Mo, ou dont le nom contient un espace ou un accent.
- `pull` dépose un `CLAUDE.md` qui explique ces commandes à Claude Code, dont
  la règle de ne jamais déployer sans demande explicite.

## Tests

```sh
python -m pytest tests
```

## Licence

MIT, voir [LICENSE](LICENSE).
