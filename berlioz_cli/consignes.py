"""
Configuration des assistants de code pour un dossier de travail
(`berlioz setup <assistant>` ; `berlioz pull` configure Claude Code).

Les mêmes consignes pour tous, posées là où chaque assistant les lit :

- claude : CLAUDE.md, et .claude/settings.json — les commandes berlioz sans
  effet sur le site réel passent sans demande d'autorisation, `deploy` et
  `abandon` en exigent toujours une ;
- codex : AGENTS.md, format commun que lisent aussi d'autres assistants ;
- cursor : .cursor/rules/berlioz.mdc, règle toujours appliquée ;
- vscode : .vscode/tasks.json — pas un assistant mais l'éditeur lui-même :
  `watch` démarre à l'ouverture du dossier et les actions courantes sont
  dans la palette de commandes, sans rien taper dans un terminal.

Les consignes suivent la plateforme du site (project.platform_of) : un site
WordPress reçoit des consignes WordPress, sans rien de PrestaShop.

Dans CLAUDE.md et AGENTS.md, les consignes tiennent dans un bloc délimité que
la commande remplace à chaque mise à jour, sans toucher à ce que le
développeur écrit autour. Aucun de ces fichiers n'est jamais envoyé
(project.EXCLUDED_TOP).
"""
import json
import os
import re

from berlioz_cli import project
from berlioz_cli.project import ProjectError

BLOCK_BEGIN = "<!-- berlioz : début (bloc géré par `berlioz setup`, ne pas modifier) -->"
BLOCK_END = "<!-- berlioz : fin -->"
# Tout début de bloc, quelle que soit la version de la commande qui l'a écrit
_BLOCK_RE = re.compile(r"<!-- berlioz : début[^\n]*-->.*?<!-- berlioz : fin -->", re.S)
# Première ligne du CLAUDE.md écrit par les versions sans bloc délimité
_LEGACY_MARK = "boutique PrestaShop suivie par Berlioz Dev"

CONSIGNES = """# {site_name} — boutique PrestaShop suivie par Berlioz Dev

Ce dossier est une copie du code de la boutique {site_url}, téléchargée avec
la commande `berlioz`. Tu y travailles en local ; la commande envoie ensuite
les fichiers modifiés sur une **préproduction** (copie de la boutique, base
anonymisée), puis sur le site réel quand le développeur le décide.

## Commandes

| Commande | Effet |
|---|---|
| `berlioz status` | État de la préproduction, fichiers en attente d'envoi |
| `berlioz push` | Envoie sur la préproduction tout ce qui diffère du site |
| `berlioz watch` | Envoie chaque fichier dès qu'il est enregistré (laisser tourner) |
| `berlioz open --print` | Lien d'accès à la préproduction (valable 60 s, ouvre 6 h) |
| `berlioz open --admin --print` | Idem vers le back-office, déjà connecté quand c'est possible ; l'e-mail et le mot de passe du compte de la préproduction sont affichés en secours |
| `berlioz logs` / `berlioz logs --follow` | Journaux du serveur web de la préproduction |
| `berlioz cache` | Vide le cache PrestaShop de la préproduction |
| `berlioz deploy -m "message"` | Applique les modifications au site réel |
| `berlioz abandon` | Annule tout sur la préproduction (les fichiers locaux restent) |
| `berlioz project open --days N` | Chantier (montée de version, refonte) : garde la préproduction et la session jusqu'à N jours |
| `berlioz recipe` / `--from N` | Exécute `.berlioz/recipe.json` (cœur, modules, scripts PHP et SQL) sur la base de la préproduction |
| `berlioz verify` | Contrôle les pages de `.berlioz/checks.json` sur la préproduction |
| `berlioz project rebuild` | Rebâtit la préproduction depuis le site réel, renvoie les fichiers, rejoue la recette, vérifie |

`git diff refs/berlioz/base` montre tout ce qui diffère du site réel.

## Règles

- **Ne lance jamais `berlioz deploy` ni `berlioz abandon` de ta propre
  initiative.** Uniquement quand le développeur le demande explicitement,
  dans ce message-ci. L'option `--yes` suit la même règle.
- Après une modification, envoie-la (`berlioz push`) et vérifie le résultat
  sur la préproduction avant de dire que c'est fait.
- Le développeur laisse souvent `berlioz watch` tourner : les fichiers
  partent alors tout seuls, une à deux secondes après l'enregistrement.
  `berlioz push` reste utilisable et le signale ; il attend son tour et
  confirme ce qui est sur la préproduction. Ne lance pas un second `watch`,
  et ne supprime aucun fichier de verrou dans `.git/`.
- Pour vérifier une page avec curl, échange d'abord le lien contre un cookie :
  `curl -s -c /tmp/pp.jar -o /dev/null -L "$(berlioz open --print)"` puis
  `curl -s -b /tmp/pp.jar https://<hôte de la préproduction>/...`.
- Seuls les **fichiers** sont déployés. Une modification faite en base sur la
  préproduction (réglage du back-office, installation de module) n'arrive pas
  sur le site réel : signale-le au développeur quand ton travail en dépend.
  Pendant un chantier, écris ce changement comme une étape de
  `.berlioz/recipe.json` plutôt que de le faire à la main : la recette se
  rejoue sur une préproduction neuve (`berlioz project rebuild`).
- `berlioz project` (open, close, rebuild) suit la même règle que
  `deploy` : uniquement à la demande explicite du développeur. `rebuild`
  détruit la base de la préproduction.
- Jamais envoyés, inutile de les modifier : `app/config/parameters.php`,
  `config/settings.inc.php`, `.env`, `var/`, `cache/`, `log/`,
  `node_modules/`. Ils sont absents de ce dossier ou ignorés.
- Un fichier dont le nom contient un espace, un accent ou un caractère
  spécial, ou qui dépasse 2 Mo, ne peut pas être envoyé : renomme-le ou
  préviens le développeur.
- Si le déploiement est refusé pour « dérive », le site réel a changé depuis
  le téléchargement sur les mêmes fichiers. Ne force rien : explique-le au
  développeur.
- Un gabarit `.tpl` envoyé vide le cache Smarty automatiquement. Pour une
  classe PHP, un service ou une configuration, lance `berlioz cache`.
"""

# Préproduction locale (`berlioz pull --local`) : le site tourne sur le poste
CONSIGNES_LOCAL = """# {site_name} — boutique PrestaShop suivie par Berlioz Dev, préproduction locale

Ce dossier est une copie du code de la boutique {site_url}, téléchargée avec
`berlioz pull --local`. La boutique **tourne sur ce poste**, dans Docker,
directement depuis ce dossier : un fichier enregistré est servi tout de
suite. Sa base est une copie dont les données personnelles ont été réécrites
(clients, adresses, e-mails factices). Le site réel n'est touché que par
`berlioz deploy`.

## Commandes

| Commande | Effet |
|---|---|
| `berlioz up` / `berlioz down` | Démarre / arrête la boutique locale (Docker) |
| `berlioz status` | Adresse locale, fichiers qui diffèrent du site réel |
| `berlioz open --print` | Adresse de la boutique locale |
| `berlioz open --admin --print` | Adresse du back-office local, e-mail et mot de passe du compte |
| `berlioz logs` / `berlioz logs --follow` | Journaux du serveur web local |
| `berlioz cache` | Vide le cache PrestaShop du dossier |
| `berlioz deploy -m "message"` | Applique les modifications au site réel |

`git diff refs/berlioz/base` montre tout ce qui diffère du site réel.

## Règles

- **Ne lance jamais `berlioz deploy` de ta propre initiative.** Uniquement
  quand le développeur le demande explicitement, dans ce message-ci.
  L'option `--yes` suit la même règle.
- Il n'y a rien à envoyer pour essayer : `berlioz push` et `berlioz watch`
  ne servent pas ici. Vérifie ton travail sur la boutique locale
  (`curl -s "$(berlioz open --print)"`) avant de dire que c'est fait.
- Seuls les **fichiers** sont déployés. Une modification faite en base sur la
  boutique locale (réglage du back-office, installation de module) n'arrive
  pas sur le site réel : signale-le au développeur quand ton travail en dépend.
- PrestaShop écrit dans ce dossier en fonctionnant. Avant un déploiement,
  `berlioz status` liste ce qui partirait : si un fichier que personne n'a
  modifié y figure (cache, fichier généré), préviens le développeur au lieu
  de le déployer. Ne partent jamais : `img/`, `upload/`, `download/`,
  `var/`, `cache/`, `log/`, `config/xml/`, les caches de thème,
  `node_modules/`.
- N'édite pas `app/config/parameters.php`, `config/settings.inc.php` ni
  `.env` : ils pointent vers la base locale et ne sont jamais déployés. Ne
  touche pas à `.berlioz/`.
- Les images des produits ne sont pas dans la copie : la boutique locale les
  demande au site réel. Une image absente n'est pas un bogue de ton code.
- Aucun e-mail ne part de la boutique locale et les paiements y sont
  désactivés : c'est voulu.
- Un fichier dont le nom contient un espace, un accent ou un caractère
  spécial, ou qui dépasse 2 Mo, ne peut pas être déployé : renomme-le ou
  préviens le développeur.
- Si le déploiement est refusé pour « dérive », le site réel a changé depuis
  le téléchargement sur les mêmes fichiers. Ne force rien : explique-le au
  développeur.
- Pour une classe PHP, un service ou une configuration qui ne semble pas
  pris en compte, lance `berlioz cache`.
"""

# Boutique en construction (`berlioz init`) : pas encore de site en ligne
CONSIGNES_BUILDING = """# {site_name} — boutique PrestaShop en construction, suivie par Berlioz Dev

Ce dossier porte le code d'une boutique créée avec `berlioz init`. Elle
n'est pas encore en ligne : elle vit dans une **préproduction** durable
({site_url}), qui fait référence. Tu y travailles en local ; la commande
envoie les fichiers modifiés sur cette préproduction.

## Commandes

| Commande | Effet |
|---|---|
| `berlioz status` | État de la préproduction, fichiers en attente d'envoi |
| `berlioz push` | Envoie sur la préproduction tout ce qui a changé depuis le dernier envoi |
| `berlioz watch` | Envoie chaque fichier dès qu'il est enregistré (laisser tourner) |
| `berlioz open --print` | Lien d'accès à la préproduction (valable 60 s, ouvre 6 h) |
| `berlioz open --admin --print` | Idem vers le back-office, déjà connecté quand c'est possible |
| `berlioz logs` / `berlioz logs --follow` | Journaux du serveur web de la préproduction |
| `berlioz cache` | Vide le cache PrestaShop de la préproduction |

`berlioz status` liste ce qui n'est pas encore envoyé. `git diff
refs/berlioz/origine` montre ce qui diffère du PrestaShop d'origine, pour
les fichiers suivis par git.

## Règles

- Après une modification, envoie-la (`berlioz push`) et vérifie le résultat
  sur la préproduction avant de dire que c'est fait.
- Le développeur laisse souvent `berlioz watch` tourner : les fichiers
  partent alors tout seuls, une à deux secondes après l'enregistrement.
  Ne lance pas un second `watch`, et ne supprime aucun fichier de verrou
  dans `.git/`.
- Il n'y a ni `berlioz deploy` ni `berlioz abandon` sur une boutique en
  construction : un envoi ne s'annule pas depuis la commande. Avant de
  supprimer ou de réécrire beaucoup de fichiers, demande au développeur.
- Pour vérifier une page avec curl, échange d'abord le lien contre un cookie :
  `curl -s -c /tmp/pp.jar -o /dev/null -L "$(berlioz open --print)"` puis
  `curl -s -b /tmp/pp.jar https://<hôte de la préproduction>/...`.
- La base de données de la préproduction fait partie de la boutique : un
  réglage du back-office ou un module installé y reste. Seuls les fichiers
  de ce dossier sont sous git : signale au développeur ce qui a été fait
  en base.
- Jamais envoyés, inutile de les modifier : `app/config/parameters.php`,
  `config/settings.inc.php`, `.env`, `var/`, `cache/`, `log/`,
  `node_modules/`. Ils sont absents de ce dossier ou ignorés.
- Un fichier dont le nom contient un espace, un accent ou un caractère
  spécial, ou qui dépasse 2 Mo, ne peut pas être envoyé : renomme-le ou
  préviens le développeur.
- Un gabarit `.tpl` envoyé vide le cache Smarty automatiquement. Pour une
  classe PHP, un service ou une configuration, lance `berlioz cache`.
"""

CONSIGNES_WORDPRESS = """# {site_name} — site WordPress suivi par Berlioz Dev

Ce dossier est une copie du code du site WordPress {site_url}, téléchargée
avec la commande `berlioz`. Tu y travailles en local ; la commande envoie
ensuite les fichiers modifiés sur une **préproduction** (copie du site, base
anonymisée), puis sur le site réel quand le développeur le décide.

## Commandes

| Commande | Effet |
|---|---|
| `berlioz status` | État de la préproduction, fichiers en attente d'envoi |
| `berlioz push` | Envoie sur la préproduction tout ce qui diffère du site |
| `berlioz watch` | Envoie chaque fichier dès qu'il est enregistré (laisser tourner) |
| `berlioz open --print` | Lien d'accès à la préproduction (valable 60 s, ouvre 6 h) |
| `berlioz open --admin --print` | Idem vers l'administration (`/wp-admin/`), déjà connecté quand c'est possible ; l'identifiant (l'e-mail) et le mot de passe du compte de la préproduction sont affichés en secours |
| `berlioz logs` / `berlioz logs --follow` | Journaux du serveur web de la préproduction |
| `berlioz cache` | Vide les caches de la préproduction (cache objet, OPcache, extensions de cache) |
| `berlioz deploy -m "message"` | Applique les modifications au site réel |
| `berlioz abandon` | Annule tout sur la préproduction (les fichiers locaux restent) |

`git diff refs/berlioz/base` montre tout ce qui diffère du site réel.

## Règles

- **Ne lance jamais `berlioz deploy` ni `berlioz abandon` de ta propre
  initiative.** Uniquement quand le développeur le demande explicitement,
  dans ce message-ci. L'option `--yes` suit la même règle.
- Après une modification, envoie-la (`berlioz push`) et vérifie le résultat
  sur la préproduction avant de dire que c'est fait.
- Le développeur laisse souvent `berlioz watch` tourner : les fichiers
  partent alors tout seuls, une à deux secondes après l'enregistrement.
  `berlioz push` reste utilisable et le signale ; il attend son tour et
  confirme ce qui est sur la préproduction. Ne lance pas un second `watch`,
  et ne supprime aucun fichier de verrou dans `.git/`.
- Pour vérifier une page avec curl, échange d'abord le lien contre un cookie :
  `curl -s -c /tmp/pp.jar -o /dev/null -L "$(berlioz open --print)"` puis
  `curl -s -b /tmp/pp.jar https://<hôte de la préproduction>/...`.
- Seuls les **fichiers** sont déployés. Une modification faite en base sur la
  préproduction (réglage de l'administration, extension ou thème activé,
  page modifiée) n'arrive pas sur le site réel : signale-le au développeur
  quand ton travail en dépend.
- Jamais envoyés, inutile de les modifier : `wp-config.php`, `.env`,
  `wp-content/uploads/`, `wp-content/cache/`, `wp-content/upgrade/`,
  `node_modules/`. Ils sont absents de ce dossier ou ignorés.
- Un fichier dont le nom contient un espace, un accent ou un caractère
  spécial, ou qui dépasse 2 Mo, ne peut pas être envoyé : renomme-le ou
  préviens le développeur.
- Si le déploiement est refusé pour « dérive », le site réel a changé depuis
  le téléchargement sur les mêmes fichiers. Ne force rien : explique-le au
  développeur.
{wordpress}"""

# Site en construction (`berlioz init wordpress:…`) : pas encore en ligne
CONSIGNES_WORDPRESS_BUILDING = """# {site_name} — site WordPress en construction, suivi par Berlioz Dev

Ce dossier porte le code d'un site WordPress créé avec `berlioz init`. Il
n'est pas encore en ligne : il vit dans une **préproduction** durable
({site_url}), qui fait référence. Tu y travailles en local ; la commande
envoie les fichiers modifiés sur cette préproduction.

## Commandes

| Commande | Effet |
|---|---|
| `berlioz status` | État de la préproduction, fichiers en attente d'envoi |
| `berlioz push` | Envoie sur la préproduction tout ce qui a changé depuis le dernier envoi |
| `berlioz watch` | Envoie chaque fichier dès qu'il est enregistré (laisser tourner) |
| `berlioz open --print` | Lien d'accès à la préproduction (valable 60 s, ouvre 6 h) |
| `berlioz open --admin --print` | Idem vers l'administration (`/wp-admin/`), déjà connecté quand c'est possible |
| `berlioz logs` / `berlioz logs --follow` | Journaux du serveur web de la préproduction |
| `berlioz cache` | Vide les caches de la préproduction (cache objet, OPcache, extensions de cache) |

`berlioz status` liste ce qui n'est pas encore envoyé. `git diff
refs/berlioz/origine` montre ce qui diffère du WordPress d'origine, pour
les fichiers suivis par git.

## Règles

- Après une modification, envoie-la (`berlioz push`) et vérifie le résultat
  sur la préproduction avant de dire que c'est fait.
- Le développeur laisse souvent `berlioz watch` tourner : les fichiers
  partent alors tout seuls, une à deux secondes après l'enregistrement.
  Ne lance pas un second `watch`, et ne supprime aucun fichier de verrou
  dans `.git/`.
- Il n'y a ni `berlioz deploy` ni `berlioz abandon` sur un site en
  construction : un envoi ne s'annule pas depuis la commande. Avant de
  supprimer ou de réécrire beaucoup de fichiers, demande au développeur.
- Pour vérifier une page avec curl, échange d'abord le lien contre un cookie :
  `curl -s -c /tmp/pp.jar -o /dev/null -L "$(berlioz open --print)"` puis
  `curl -s -b /tmp/pp.jar https://<hôte de la préproduction>/...`.
- La base de données de la préproduction fait partie du site : un réglage
  de l'administration, une extension activée ou une page créée y reste.
  Seuls les fichiers de ce dossier sont sous git : signale au développeur
  ce qui a été fait en base.
- Jamais envoyés, inutile de les modifier : `wp-config.php`, `.env`,
  `wp-content/uploads/`, `wp-content/cache/`, `wp-content/upgrade/`,
  `node_modules/`. Ils sont absents de ce dossier ou ignorés.
- Un fichier dont le nom contient un espace, un accent ou un caractère
  spécial, ou qui dépasse 2 Mo, ne peut pas être envoyé : renomme-le ou
  préviens le développeur.
{wordpress}"""

# Commun aux deux consignes WordPress : où mettre le code, ce qui ne se touche pas
_WORDPRESS_RULES = """
## Travailler dans WordPress

- Le code du site vit dans `wp-content/` : extensions dans
  `wp-content/plugins/<extension>/`, thèmes dans `wp-content/themes/<thème>/`,
  code toujours chargé dans `wp-content/mu-plugins/`.
- **Ne modifie jamais le cœur** : `wp-admin/`, `wp-includes/` et les fichiers
  `wp-*.php` de la racine sont remplacés à chaque mise à jour de WordPress.
  Ne touche pas non plus à `wp-config.php` : il n'est jamais envoyé.
- Pas de modification directe d'une extension ou d'un thème tiers : une mise
  à jour l'effacerait. Passe par les crochets (`add_action`, `add_filter`)
  depuis le thème enfant, une extension du site ou un fichier de
  `wp-content/mu-plugins/`.
- Pour adapter l'apparence, utilise un **thème enfant**
  (`wp-content/themes/<thème>-child/`, avec `style.css` et `functions.php`).
  S'il n'existe pas encore, préviens le développeur : l'activer est un
  réglage en base, fait dans l'administration.
- Une nouvelle extension doit être activée dans l'administration (réglage en
  base). Un fichier posé dans `wp-content/mu-plugins/` est chargé sans
  activation : c'est le bon endroit pour un petit code propre au site.
- Ce dossier n'a ni base de données ni `wp-config.php` : si WP-CLI (`wp`)
  est installé sur le poste, il ne sert ici qu'aux commandes qui n'ont pas
  besoin de la base (`wp i18n make-pot`, par exemple).
- Si une page ne reflète pas un fichier envoyé (PHP, CSS, JS), lance
  `berlioz cache` : il vide le cache objet, OPcache et les extensions de
  cache connues (WP Rocket, W3 Total Cache, LiteSpeed Cache, WP Super Cache,
  Autoptimize).
"""

# Sans effet sur le site réel : aucune demande d'autorisation
ALLOWED_COMMANDS = ("status", "push", "watch", "open", "logs", "cache",
                    "preprod", "sites", "list", "ls", "whoami", "help",
                    # Préproduction locale : démarrer et arrêter Docker
                    "up", "down",
                    # Chantier : la recette ne touche que la préproduction
                    "recipe", "verify")
# Touchent le site réel ou défont le travail en cours : toujours demandées
# (project rebuild détruit la base de la préproduction)
CONFIRMED_COMMANDS = ("deploy", "abandon", "project")


def _rule(command: str) -> str:
    return f"Bash(berlioz {command}:*)"


def render(site_name: str, site_url: str, building: bool = False,
           platform: str = project.DEFAULT_PLATFORM, local: bool = False) -> str:
    if local:
        return CONSIGNES_LOCAL.format(site_name=site_name, site_url=site_url)
    if project.normalize_platform(platform) == project.WORDPRESS:
        template = CONSIGNES_WORDPRESS_BUILDING if building else CONSIGNES_WORDPRESS
        return template.format(site_name=site_name, site_url=site_url,
                               wordpress=_WORDPRESS_RULES)
    template = CONSIGNES_BUILDING if building else CONSIGNES
    return template.format(site_name=site_name, site_url=site_url)


def merge_block(existing: str, block: str) -> str:
    """Contenu d'un fichier de consignes avec le bloc berlioz posé ou remplacé"""
    managed = f"{BLOCK_BEGIN}\n{block.rstrip()}\n{BLOCK_END}"
    if _BLOCK_RE.search(existing):
        # Fonction de remplacement : le bloc est repris tel quel, sans que ses
        # « \ » soient lus comme des références de groupe
        return _BLOCK_RE.sub(lambda match: managed, existing, count=1)
    first_line = existing.lstrip().split("\n", 1)[0]
    if not existing.strip() or _LEGACY_MARK in first_line:
        return managed + "\n"
    return existing.rstrip("\n") + "\n\n" + managed + "\n"


def merge_settings(settings: dict) -> dict:
    """Réglages Claude Code avec les autorisations berlioz ajoutées"""
    settings = dict(settings or {})
    permissions = dict(settings.get("permissions") or {})
    wanted = {"allow": [_rule(c) for c in ALLOWED_COMMANDS],
              "ask": [_rule(c) for c in CONFIRMED_COMMANDS]}
    for key, rules in wanted.items():
        current = list(permissions.get(key) or [])
        permissions[key] = current + [r for r in rules if r not in current]
    # Une règle « ask » ne doit pas être court-circuitée par un « allow »
    permissions["allow"] = [r for r in permissions["allow"] if r not in wanted["ask"]]
    settings["permissions"] = permissions
    return settings


def _write_block(root: str, name: str, block: str) -> None:
    path = os.path.join(root, name)
    existing = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            existing = fh.read()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(merge_block(existing, block))


def _setup_claude(root: str, block: str, platform: str) -> list:
    _write_block(root, "CLAUDE.md", block)
    settings_path = os.path.join(root, ".claude", "settings.json")
    settings = {}
    if os.path.exists(settings_path):
        try:
            with open(settings_path, encoding="utf-8") as fh:
                settings = json.load(fh)
        except ValueError:
            raise ProjectError(
                f"{settings_path} n'est pas un JSON valide : corrigez-le ou "
                "supprimez-le, puis relancez `berlioz setup claude`.")
    os.makedirs(os.path.dirname(settings_path), exist_ok=True)
    with open(settings_path, "w", encoding="utf-8") as fh:
        json.dump(merge_settings(settings), fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return [
        "CLAUDE.md : consignes d'utilisation de la commande berlioz",
        ".claude/settings.json : status, push, watch, open, logs et cache sans "
        "demande d'autorisation ; deploy et abandon toujours avec",
    ]


def _setup_codex(root: str, block: str, platform: str) -> list:
    _write_block(root, "AGENTS.md", block)
    return ["AGENTS.md : consignes d'utilisation de la commande berlioz"]


CURSOR_RULE_PATH = os.path.join(".cursor", "rules", "berlioz.mdc")
_CURSOR_FRONTMATTER = (
    "---\n"
    "description: Commande berlioz — préproduction et déploiement de {ce_site}\n"
    "alwaysApply: true\n"
    "---\n\n")


def _setup_cursor(root: str, block: str, platform: str) -> list:
    # Fichier de règle dédié, entièrement géré par la commande
    path = os.path.join(root, CURSOR_RULE_PATH)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        ce_site = ("ce site WordPress" if platform == project.WORDPRESS
                   else "cette boutique")
        fh.write(_CURSOR_FRONTMATTER.format(ce_site=ce_site) + block)
    return [f"{CURSOR_RULE_PATH} : règle toujours appliquée, avec les consignes "
            "d'utilisation de la commande berlioz"]


VSCODE_TASKS_PATH = os.path.join(".vscode", "tasks.json")
TASK_PREFIX = "Berlioz : "


def _task(label: str, command: str, reveal: str = "always", **extra) -> dict:
    return {
        "label": TASK_PREFIX + label,
        "type": "shell",
        "command": command,
        "problemMatcher": [],
        "presentation": {"reveal": reveal, "panel": "dedicated", "clear": True},
        **extra,
    }


def vscode_tasks(platform: str = project.DEFAULT_PLATFORM) -> list:
    """Tâches VS Code (reprises par Cursor) pour les actions courantes"""
    admin = ("l'administration" if project.normalize_platform(platform) == project.WORDPRESS
             else "le back-office")
    return [
        # Démarre à l'ouverture du dossier, une fois les tâches automatiques
        # autorisées dans VS Code ; discrète tant qu'il n'y a rien à dire
        _task("surveiller et envoyer (watch)", "berlioz watch", reveal="silent",
              isBackground=True, runOptions={"runOn": "folderOpen"}),
        _task("ouvrir la préproduction", "berlioz open", reveal="silent"),
        _task(f"ouvrir {admin} de la préproduction", "berlioz open --admin"),
        _task("état", "berlioz status"),
        _task("envoyer maintenant (push)", "berlioz push"),
        _task("journaux de la préproduction", "berlioz logs --follow", isBackground=True),
        _task("vider le cache de la préproduction", "berlioz cache"),
        # Terminal interactif : la commande demande le titre puis confirmation
        _task("déployer sur le site réel", "berlioz deploy",
              presentation={"reveal": "always", "panel": "dedicated",
                            "clear": True, "focus": True}),
    ]


def merge_tasks(existing: dict, platform: str = project.DEFAULT_PLATFORM) -> dict:
    """tasks.json avec les tâches berlioz posées ou remplacées, les autres gardées"""
    merged = dict(existing or {})
    others = [t for t in merged.get("tasks") or []
              if not str(t.get("label", "")).startswith(TASK_PREFIX)]
    merged.setdefault("version", "2.0.0")
    merged["tasks"] = others + vscode_tasks(platform)
    return merged


def _setup_vscode(root: str, block: str, platform: str) -> list:
    path = os.path.join(root, VSCODE_TASKS_PATH)
    existing = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                existing = json.load(fh)
        except ValueError:
            # VS Code y tolère des commentaires, que json ne sait pas lire :
            # plutôt refuser que réécrire le fichier en les perdant
            raise ProjectError(
                f"{VSCODE_TASKS_PATH} existe et contient des commentaires ou "
                "une erreur de syntaxe : je ne le modifie pas. Retirez les "
                "commentaires, ou renommez le fichier, puis relancez "
                "`berlioz setup vscode`.")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(merge_tasks(existing, platform), fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return [
        f"{VSCODE_TASKS_PATH} : {len(vscode_tasks(platform))} tâches « Berlioz : … » "
        "(palette de commandes, « Tâches : Exécuter la tâche »)",
        "watch démarrera à l'ouverture du dossier : à la première fois, "
        "acceptez les tâches automatiques quand VS Code le propose "
        "(ou « Tâches : Gérer les tâches automatiques »)",
    ]


# Outil -> (nom affiché, installation)
ASSISTANTS = {
    "claude": ("Claude Code", _setup_claude),
    "codex": ("Codex", _setup_codex),
    "cursor": ("Cursor", _setup_cursor),
    "vscode": ("VS Code (tâches, reprises par Cursor)", _setup_vscode),
}


def install(root: str, site_name: str, site_url: str, assistant: str = "claude",
            building: bool = False, platform: str = None, local: bool = None) -> list:
    """
    Configure un assistant pour le dossier de travail.

    Args:
        platform: 'prestashop' ou 'wordpress' ; absente, celle enregistrée
            dans le dossier (PrestaShop par défaut)
        local: préproduction locale ; absent, ce que dit le dossier

    Returns:
        Une ligne par fichier écrit, à afficher

    Raises:
        ProjectError: assistant inconnu
    """
    if assistant not in ASSISTANTS:
        raise ProjectError(
            f"Outil inconnu : {assistant}. Disponibles : {', '.join(ASSISTANTS)}.")
    # Les fichiers posés ne doivent ni partir ni encombrer `git status`
    if os.path.isdir(os.path.join(root, ".git")):
        project.ensure_git_excludes(root)
    platform = project.normalize_platform(platform or project.platform_of(root))
    if local is None:
        local = project.local_of(root)
    return ASSISTANTS[assistant][1](
        root, render(site_name, site_url, building, platform, local), platform)
