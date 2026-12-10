"""
Commande `berlioz` : travailler en local sur le code d'un site (boutique
PrestaShop ou site WordPress), l'essayer sur sa préproduction, puis le
déployer sur le site réel.

    berlioz login                      (autorisation depuis le navigateur)
    berlioz pull <site> [dossier] [--local]
    berlioz up | down                  (préproduction locale, Docker)
    berlioz init prestashop:<version>|wordpress:<version> <nom> [dossier]
    berlioz push | watch | status | open [--admin] | logs | cache
    berlioz setup claude|codex|cursor|vscode   (assistant de code, tâches de l'éditeur)
    berlioz deploy -m "message"
    berlioz project [open|close|rebuild] | recipe [run|status] | verify
                                       (montée de version, refonte)
"""
import argparse
import base64
import getpass
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
import webbrowser

from berlioz_cli import (__version__, api as api_module, compat, consignes, local,
                         progress, project, recipe)
from berlioz_cli.api import Api, ApiError
from berlioz_cli.project import ProjectError

# Volume de contenu par requête d'envoi (l'entrée de l'API accepte 8 Mo)
BATCH_B64_CHARS = 3 * 1024 * 1024
WATCH_INTERVAL_SECONDS = 1.0
PREPROD_POLL_SECONDS = 10
DEPLOY_POLL_SECONDS = 3
DEPLOY_WAIT_SECONDS = 600
TERMINAL_DEPLOY_STATUSES = ("applied", "failed", "rejected")
RECIPE_POLL_SECONDS = 5
STEP_MARKS = {"ok": "ok     ", "failed": "ÉCHEC  ", "skipped": "passée ",
              "pending": "       ", "running": "…      "}
# Le serveur n'accepte qu'un envoi à la fois par site : un push lancé pendant
# que watch envoie attend son tour
PUSH_BUSY_RETRIES = 15
WATCH_LOCK_FILE = os.path.join(project.CONFIG_DIR, "watch.lock")


class CliError(Exception):
    """Erreur à afficher telle quelle, code de sortie 1"""


def say(message: str = "") -> None:
    print(message, flush=True)


def warn(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def connect(require_token: bool = True) -> Api:
    credentials = api_module.load_credentials()
    if require_token and not credentials.get("token"):
        raise CliError("Non connecté. Lancez `berlioz login`.")
    return Api(credentials["api_url"], credentials.get("token"))


def open_project():
    """(racine, configuration, api) du dossier de travail courant"""
    root = project.find_root()
    return root, project.load_config(root), connect()


def confirm(question: str, assume_yes: bool) -> None:
    """
    Accord explicite avant une action sur le site réel. Sans terminal
    interactif (commande lancée par un agent), --yes est obligatoire.
    """
    if assume_yes:
        return
    if not sys.stdin.isatty():
        raise CliError(
            "Confirmation requise : relancez avec --yes, uniquement si le "
            "développeur l'a demandé explicitement.")
    if input(f"{question} [oui/N] ").strip().lower() not in ("oui", "o", "yes", "y"):
        raise CliError("Annulé.")


# ---------------------------------------------------------------------------
# Plateforme du site : le vocabulaire suit (contrat WordPress, « Plateforme »)
# ---------------------------------------------------------------------------
PLATFORM_LABELS = {project.PRESTASHOP: "PrestaShop", project.WORDPRESS: "WordPress"}


def _platform(source: dict) -> str:
    """Plateforme d'un site de l'API ou d'une configuration ; absente : PrestaShop"""
    return project.normalize_platform((source or {}).get("platform"))


def _wordpress(source: dict) -> bool:
    return _platform(source) == project.WORDPRESS


def _admin_label(source: dict) -> str:
    """« l'administration » (WordPress) ou « le back-office » (PrestaShop)"""
    return "l'administration" if _wordpress(source) else "le back-office"


def _site_noun(source: dict) -> str:
    """« ce site » (WordPress) ou « cette boutique » (PrestaShop)"""
    return "ce site" if _wordpress(source) else "cette boutique"


# ---------------------------------------------------------------------------
# Connexion
# ---------------------------------------------------------------------------
def _login_with_browser(client: Api, name: str) -> dict:
    """
    Connexion par le navigateur : le développeur autorise ce poste depuis sa
    session de l'espace client. Aucun mot de passe ne passe par le terminal.
    """
    started = client.post("/device", {"name": name})
    url = started["verification_url"]
    say(f"Code de ce poste : {started['user_code']}")
    if sys.stdout.isatty() and webbrowser.open(url):
        say("Votre navigateur s'ouvre : vérifiez que le même code s'y affiche, "
            "puis autorisez.")
    say(f"Lien à ouvrir si rien ne s'affiche : {url}")
    deadline = time.monotonic() + started["expires_in"]
    with progress.spinner("En attente de votre autorisation dans le navigateur") as task:
        while time.monotonic() < deadline:
            time.sleep(started["interval"])
            response = client.post("/device/token",
                                   {"device_code": started["device_code"]})
            if response.get("status") != "pending":
                task.done("Poste autorisé")
                return response
        task.fail("Délai dépassé")
    raise CliError("Délai dépassé sans autorisation. Relancez `berlioz login`.")


def _login_with_password(client: Api, name: str, email: str = None) -> dict:
    """Secours sans navigateur : mot de passe, puis code reçu par email"""
    email = email or input("Email : ").strip()
    password = getpass.getpass("Mot de passe : ")
    response = client.post("/login", {"email": email, "password": password,
                                      "name": name})
    if response.get("step") == "code":
        say(response.get("message") or "Un code vous a été envoyé par email.")
        code = input("Code reçu par email : ").strip()
        response = client.post("/login/verify", {
            "challenge_token": response["challenge_token"], "code": code,
            "name": name})
    return response


def cmd_login(args) -> None:
    credentials = api_module.load_credentials()
    api_url = (args.api or credentials["api_url"]).rstrip("/")
    client = Api(api_url)
    name = f"berlioz sur {socket.gethostname()}"[:100]
    if args.password:
        response = _login_with_password(client, name, args.email)
    else:
        response = _login_with_browser(client, name)
    api_module.save_credentials({"api_url": api_url, "token": response["token"],
                                 "email": response.get("email")})
    say(f"Connecté : {response.get('email')} "
        f"(jeton valable jusqu'au {str(response.get('expires_at'))[:10]}).")


def cmd_logout(args) -> None:
    try:
        connect().post("/logout")
    except (ApiError, CliError):
        pass  # jeton déjà invalide : il reste à l'oublier localement
    api_module.clear_credentials()
    say("Déconnecté.")


def cmd_whoami(args) -> None:
    me = connect().get("/me")
    say(f"{me['email']} ({me['role']})")


# ---------------------------------------------------------------------------
# Sites, préproduction, téléchargement
# ---------------------------------------------------------------------------
def cmd_sites(args) -> None:
    sites = connect().get("/sites")["sites"]
    if not sites:
        say("Aucun site accessible avec ce compte.")
    for site in sites:
        say(f"{site['id']:>5}  {site['name']}  {site['url']}"
            + ("  (WordPress)" if _wordpress(site) else "")
            + ("  (en construction)" if site.get("stage") == "building" else ""))


def resolve_site(client: Api, wanted: str) -> dict:
    sites = client.get("/sites")["sites"]
    if wanted.isdigit():
        matches = [s for s in sites if s["id"] == int(wanted)]
    else:
        needle = wanted.lower()
        matches = [s for s in sites
                   if needle in s["name"].lower() or needle in s["url"].lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise CliError(f"Aucun site ne correspond à « {wanted} ». "
                       "Voir `berlioz sites`.")
    listed = "\n".join(f"  {s['id']}  {s['name']}  {s['url']}" for s in matches)
    raise CliError(f"Plusieurs sites correspondent à « {wanted} » :\n"
                   f"{listed}\nPrécisez avec le numéro.")


def wait_for_preprod(client: Api, site_id: int) -> dict:
    """Attend que la préproduction soit prête (création à la demande)"""
    ensured = client.post(f"/sites/{site_id}/preprod")
    if ensured["state"] == "running":
        say(ensured["message"])
        return ensured["preprod"]
    # Chaque étape annoncée par le serveur est cochée quand la suivante arrive
    with progress.spinner(ensured["message"]) as task:
        while not ensured["final"] and ensured["state"] != "running":
            time.sleep(PREPROD_POLL_SECONDS)
            ensured = client.post(f"/sites/{site_id}/preprod")
            task.update(ensured["message"])
        if ensured["state"] == "running":
            return ensured["preprod"]
        task.fail(ensured["message"])
    if ensured["state"] == "install_failed":
        # Le message dit comment reprendre : il est déjà affiché
        raise CliError("L'installation n'a pas abouti.")
    raise CliError("La préproduction n'a pas pu être préparée.")


def cmd_preprod(args) -> None:
    _, config, client = open_project()
    if local.is_local(config):
        say("La préproduction de ce dossier tourne sur votre poste : `berlioz up`.")
        return
    preprod = wait_for_preprod(client, config["site_id"])
    say(f"{preprod['url']}{_expiry(preprod, ' — ')}")


def _expiry(preprod: dict, prefix: str = "") -> str:
    """« expire le … », ou rien pour une préproduction durable"""
    if not preprod.get("expires_at"):
        return ""
    return f"{prefix}expire le {str(preprod['expires_at'])[:16]}"


def _building(config: dict) -> bool:
    return config.get("stage") == "building"


def building_refusal(config: dict) -> str:
    return (f"{_site_noun(config).capitalize()} est en construction : il n'y a pas "
            "encore de site en ligne. La mise en ligne se fera avec `berlioz golive`.")


def _download(url: str, dest: str, task=None) -> None:
    """Télécharge vers dest ; task (barre d'avancement) suit les octets reçus"""
    with urllib.request.urlopen(url, timeout=300) as response, \
            open(dest, "wb") as out:
        if task:
            task.start_part(int(response.headers.get("Content-Length") or 0) or None)
        while True:
            block = response.read(256 * 1024)
            if not block:
                break
            out.write(block)
            if task:
                task.advance(len(block))


def _download_parts(label: str, parts: list, destination, extract=None) -> int:
    """
    Télécharge les archives une à une derrière une seule barre d'avancement.
    extract(chemin) traite chaque archive reçue et retourne un nombre de
    fichiers ; la somme est retournée.
    """
    files = 0
    with progress.bar(label, len(parts)) as task:
        for part in parts:
            path = destination(part)
            try:
                _download(part["url"], path, task)
            except OSError as e:
                raise CliError(f"Téléchargement interrompu : {e}")
            if extract:
                files += extract(path)
            task.step()
    return files


def cmd_pull(args) -> None:
    client = connect()
    site = resolve_site(client, args.site)
    target = _target_dir(args.directory, site)
    if args.local:
        _checkout_local(client, site, target, args.port, args.fresh)
    else:
        _checkout(client, site, target)


def site_dirname(site: dict) -> str:
    """
    Dossier par défaut d'un site : son nom sans accents, en minuscules, mots
    séparés par des tirets (« Fête En Folie » -> fete-en-folie). Nom sans
    lettre ni chiffre : site-<numéro>.
    """
    name = unicodedata.normalize("NFKD", str(site.get("name") or ""))
    name = name.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-")[:60].rstrip("-")
    return slug or f"site-{site['id']}"


def _target_dir(directory, site: dict) -> str:
    target = os.path.abspath(directory or site_dirname(site))
    if os.path.exists(target) and os.listdir(target):
        raise CliError(
            f"{target} existe déjà et n'est pas vide. La mise à jour d'un "
            "dossier existant n'est pas encore prise en charge : indiquez "
            "un nouveau dossier en dernier argument (par exemple "
            f"{os.path.basename(target)}-2).")
    return target


def _checkout(client: Api, site: dict, target: str) -> None:
    """Attend la préproduction, télécharge le code, pose le dépôt git"""
    building = site.get("stage") == "building"
    platform = _platform(site)
    wait_for_preprod(client, site["id"])
    code = client.get(f"/sites/{site['id']}/code")
    os.makedirs(target, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        def extract(archive: str) -> int:
            count = project.safe_extract(archive, target, platform)
            os.remove(archive)
            return count

        files = _download_parts(
            "Téléchargement du code", code["parts"],
            lambda part: os.path.join(tmp, f"part-{part['number']}.zip"), extract)

    project.save_config(target, {
        "api_url": client.api_url, "site_id": site["id"],
        "site_name": site["name"], "site_url": site["url"],
        "snapshot_id": code["snapshot_id"], "platform": platform,
        **({"stage": "building"} if building else {}),
    })
    consignes.install(target, site["name"], site["url"], building=building,
                      platform=platform)
    with progress.spinner("Création du dépôt git local"):
        project.init_repository(
            target, f"Référence : {site['name']} au {code['snapshot_at'][:10]}")
    if building:
        project.mark_origin(target)
    say(f"{files} fichiers dans {target}\n"
        f"Ouvrez ce dossier dans VS Code, puis `berlioz watch` pour envoyer "
        f"vos modifications sur la préproduction au fil de l'eau.\n"
        f"Le dossier est configuré pour Claude Code ; pour un autre "
        f"assistant : `berlioz setup codex` ou `berlioz setup cursor`.")


RELEASE_EXAMPLES = "prestashop:9.1.5 ou wordpress:6.8.3"


def parse_release(spec: str):
    """« prestashop:9.1.5 » -> ('prestashop', '9.1.5') ; idem wordpress:6.8.3"""
    platform, _, version = spec.partition(":")
    if not platform or not version:
        raise CliError("Version attendue sous la forme plateforme:version, "
                       f"par exemple {RELEASE_EXAMPLES}.")
    platform = platform.lower()
    if platform not in project.PLATFORMS:
        raise CliError(f"Plateforme inconnue : {platform}. Disponibles : "
                       f"{', '.join(project.PLATFORMS)} (par exemple {RELEASE_EXAMPLES}).")
    return platform, version


def cmd_init(args) -> None:
    client = connect()
    platform, version = parse_release(args.release)
    if args.demo and platform != project.PRESTASHOP:
        raise CliError("--demo (produits de démonstration) n'existe pas pour "
                       "un site WordPress.")
    created = client.post("/sites/init", {
        "platform": platform, "version": version, "name": args.name,
        "demo": args.demo})
    # Serveur plus ancien : la plateforme n'est pas renvoyée, c'est la demandée
    site = {"platform": platform, **created["site"]}
    target = _target_dir(args.directory, site)
    label = PLATFORM_LABELS[platform]
    if _wordpress(site):
        say(f"Site « {site['name']} » "
            + ("créé" if created.get("created") else "repris")
            + f" : {label} {version}, en construction.")
    else:
        say(f"Boutique « {site['name']} » "
            + ("créée" if created.get("created") else "reprise")
            + f" : {label} {version}, en construction.")
    _checkout(client, site, target)
    say(f"{_site_noun(site).capitalize()} n'est pas encore en ligne : sa "
        "préproduction fait référence et ne s'efface pas. `berlioz open "
        f"--admin` ouvre {_admin_label(site)}.")


# ---------------------------------------------------------------------------
# Préproduction locale (berlioz_cli/local.py)
# ---------------------------------------------------------------------------
COPY_POLL_SECONDS = 5
LOCAL_ONLY = ("Cette commande concerne une préproduction locale "
              "(dossier téléchargé avec `berlioz pull --local`).")


def _checkout_local(client: Api, site: dict, target: str, port: int,
                    fresh: bool) -> None:
    """
    Copie du site pour le poste : code, base aux données personnelles déjà
    réécrites sur le serveur du site, environnement Docker, dépôt git.
    """
    if _wordpress(site):
        raise CliError("La préproduction locale n'existe pas encore pour un "
                       "site WordPress.")
    if site.get("stage") == "building":
        raise CliError("Ce site est en construction : sa préproduction est "
                       "hébergée (`berlioz pull` sans --local).")
    site_id = site["id"]
    copy = client.post(f"/sites/{site_id}/copy", {"fresh": fresh})
    if not copy.get("final"):
        with progress.spinner(copy["message"]) as task:
            while not copy.get("final"):
                time.sleep(COPY_POLL_SECONDS)
                copy = client.get(f"/sites/{site_id}/copy")
                if not copy.get("final"):
                    task.update(copy["message"])
            if copy.get("state") != "ready":
                task.fail()
    if copy.get("state") != "ready":
        raise CliError(copy.get("message") or "La copie du site n'a pas abouti.")
    if copy.get("storage") == "own":
        say("La copie est dans votre bucket : elle ne passe pas par Berlioz.")
    emptied = (copy.get("db") or {}).get("emptied_tables") or []
    if emptied:
        say(f"{len(emptied)} table(s) de modules tiers arrivent vides : elles "
            "contenaient des données de clients que la réécriture ne sait pas "
            f"lire ({', '.join(emptied[:5])}{'…' if len(emptied) > 5 else ''}).")
    copy = client.get(f"/sites/{site_id}/copy", host=local.host_of(port))
    setup = copy["local"]

    os.makedirs(target, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        def extract(archive: str) -> int:
            count = project.safe_extract(archive, target, project.PRESTASHOP,
                                         keep_protected=True)
            os.remove(archive)
            return count

        files = _download_parts(
            "Téléchargement du code", copy["code"]["parts"],
            lambda part: os.path.join(tmp, f"part-{part['number']}.zip"), extract)
    dump_dir = os.path.join(local.local_dir(target), local.DUMP_DIR)
    os.makedirs(dump_dir, exist_ok=True)
    _download_parts(
        "Téléchargement de la base", copy["db"]["parts"],
        lambda part: os.path.join(dump_dir, f"part-{int(part['number']):04d}.sql.gz"))

    settings = local.write_environment(target, site, setup, port)
    local.save_statements(target, setup["statements"])
    local.point_to_local_database(target, settings["db"], settings["table_prefix"])
    local.ensure_standard_dirs(target)
    config = {
        "api_url": client.api_url, "site_id": site_id,
        "site_name": site["name"], "site_url": site["url"],
        "snapshot_id": copy["code"]["snapshot_id"],
        "platform": project.PRESTASHOP, "local": settings,
    }
    project.save_config(target, config)
    consignes.install(target, site["name"], site["url"], platform=project.PRESTASHOP,
                      local=True)
    with progress.spinner("Création du dépôt git local"):
        project.init_repository(
            target, f"Référence : {site['name']} au {copy['code']['snapshot_at'][:10]}")
    say(f"{files} fichiers dans {target}")
    if setup.get("php_version") and not setup["php_version"].startswith(settings["php"]):
        warn(f"Le site tourne en PHP {setup['php_version']} ; la boutique "
             f"locale utilisera PHP {settings['php']}, la série la plus "
             "proche encore disponible.")
    if not local.docker_available():
        say("Docker n'est pas disponible sur ce poste : installez Docker "
            "Desktop (ou Docker Engine avec le plugin compose), démarrez-le, "
            f"puis lancez `berlioz up` dans {target}.")
        return
    _up(target, config)


def _up(root: str, config: dict) -> None:
    """Démarre la boutique locale ; au premier démarrage, charge la base"""
    settings = local.settings(config)
    say("Démarrage de la boutique locale (la première fois, Docker "
        "construit l'image PHP : quelques minutes)…")
    local.compose(root, "up", "-d", "--build")
    if not settings.get("imported"):
        with progress.spinner("Démarrage de la base locale") as task:
            local.wait_for_database(root, settings["db"])
            task.update("Chargement de la base")
            local.import_database(root, settings["db"], local.load_statements(root))
            local.clear_cache(root)
        settings["imported"] = True
        config["local"] = settings
        project.save_config(root, config)
    admin = local.load_admin(root)
    say(f"Boutique locale : {local.base_url(config)}")
    if admin.get("email"):
        say(f"Back-office : `berlioz open --admin` — {admin['email']} / "
            f"{admin.get('password')}")
    say("Les données personnelles de la base ont été réécrites sur le "
        "serveur du site avant la copie. `berlioz deploy` applique vos "
        "fichiers modifiés au site réel.")


def _require_local(config: dict) -> None:
    if not local.is_local(config):
        raise CliError(LOCAL_ONLY)


# ---------------------------------------------------------------------------
# Stockage du client : son bucket, ses sauvegardes
# ---------------------------------------------------------------------------
STORAGE_HOWTO = (
    "Pour y ranger les copies et les sauvegardes de ce site, renseignez votre "
    "bucket S3 dans le back-office de la boutique : Modules > Berlioz Dev > "
    "Votre stockage. Ses clés restent sur le serveur du site.")


def _site_target(args):
    """(api, numéro, nom) du site nommé, ou de celui du dossier courant"""
    if getattr(args, "site", None):
        client = connect()
        site = resolve_site(client, args.site)
        return client, site["id"], site["name"]
    _, config, client = open_project()
    return client, config["site_id"], config.get("site_name") or str(config["site_id"])


def _storage_line(storage: dict) -> str:
    where = f"{storage['bucket']} ({storage['host']})"
    return where + (f", dossier {storage['prefix']}" if storage.get("prefix") else "")


def cmd_storage(args) -> None:
    client, site_id, name = _site_target(args)
    state = client.get(f"/sites/{site_id}/storage",
                       test="true" if args.test else "false")
    if not state.get("configured"):
        say(f"{name} : aucun bucket réglé, les copies passent par Berlioz "
            "(gardées 24 heures).")
        if not state.get("reachable"):
            warn("Le module du site n'a pas répondu, ou il est antérieur à la "
                 "version 1.3.0.")
        say(STORAGE_HOWTO)
        return
    say(f"{name} : copies et sauvegardes dans votre bucket "
        f"{_storage_line(state['storage'])}.")
    result = state.get("test")
    if result is not None:
        if not result.get("ok"):
            raise CliError(f"Essai du bucket en échec : {result.get('message')}")
        say("Essai réussi : écriture, lecture et suppression.")
    backup = state.get("backup") or {}
    last = (backup.get("last") or {}).get("db")
    say(f"Dernière sauvegarde : {str(last)[:16].replace('T', ' ')}" if last
        else "Aucune sauvegarde pour l'instant : `berlioz backup`.")


def cmd_backup(args) -> None:
    client, site_id, name = _site_target(args)
    if args.status:
        say(client.get(f"/sites/{site_id}/backup")["message"])
        return
    backup = client.post(f"/sites/{site_id}/backup")
    if backup.get("started"):
        say(f"Sauvegarde de {name} (code et base) vers votre bucket…")
    if not backup.get("final"):
        with progress.spinner(backup["message"]) as task:
            while not backup.get("final"):
                time.sleep(COPY_POLL_SECONDS)
                backup = client.get(f"/sites/{site_id}/backup")
                if not backup.get("final"):
                    task.update(backup["message"])
            if backup.get("state") != "complete":
                task.fail()
    if backup.get("state") != "complete":
        raise CliError(backup.get("message") or "La sauvegarde n'a pas abouti.")
    say(backup["message"])
    for folder in backup.get("folders") or []:
        say(f"  berlioz/{folder}/")
    say(f"Les {backup.get('retention_count', 7)} dernières sont gardées. Elles "
        "contiennent la base d'origine : elles ne se téléchargent que depuis "
        "votre bucket, avec vos clés.")


def cmd_up(args) -> None:
    root = project.find_root()
    config = project.load_config(root)
    _require_local(config)
    _up(root, config)


def cmd_down(args) -> None:
    root = project.find_root()
    config = project.load_config(root)
    _require_local(config)
    local.compose(root, "down")
    say("Boutique locale arrêtée. La base est conservée : `berlioz up` la "
        "redémarre.")


def _local_open(root: str, config: dict, args) -> None:
    url = local.base_url(config)
    interactive = sys.stdout.isatty() and not args.print
    if args.admin:
        admin = local.load_admin(root)
        directory = local.admin_dir(root)
        if directory:
            url = f"{url}/{directory}/"
        say(f"Back-office : {url}")
        say(f"E-mail : {admin.get('email') or 'inconnu'}")
        say(f"Mot de passe : {admin.get('password') or 'inconnu'}")
    if not interactive or not webbrowser.open(url):
        if not args.admin:
            say(url)
    elif not args.admin:
        say("Boutique locale ouverte dans le navigateur.")


def _local_status(root: str, config: dict, client: Api) -> None:
    say(f"Site : {config['site_name']} — {config['site_url']}")
    settings = local.settings(config)
    if not settings.get("imported"):
        say("Boutique locale : pas encore démarrée — `berlioz up`")
    else:
        say(f"Boutique locale : {local.base_url(config)} (`berlioz up` si elle "
            "ne répond pas)")
    manifest, skipped, _ = project.build_manifest(root)
    if manifest:
        say(f"Diffèrent du site réel (`berlioz deploy` les appliquerait) : "
            f"{len(manifest)} fichier(s)")
        for entry in manifest:
            say(f"  {'supprimé' if entry['sha256'] is None else 'modifié ':<8} {entry['path']}")
    else:
        say("Aucun fichier ne diffère du site réel.")
    for path, reason in skipped:
        warn(f"Ne peut pas être déployé : {path} — {reason}")
    try:
        status = client.get(f"/sites/{config['site_id']}/status")
    except ApiError as e:
        warn(f"État du site indisponible : {e.message}")
        return
    if status["site"].get("module_on_site") is False:
        warn("Déploiement impossible : le module Berlioz joint par la plateforme "
             f"est installé sur {status['site']['module_host'] or 'aucune adresse'}, "
             "pas sur ce site. Contactez le support Berlioz.")
    last = status.get("last_deployment")
    if last:
        say(f"Dernier déploiement : {last['status']} — {last['title'] or ''}"
            + (f"\n  {last['error']}" if last["error"] else ""))


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _local_batches(root: str, manifest: list) -> list:
    """
    Lots d'envoi d'un déploiement local : pour chaque fichier, son contenu et
    celui de la référence (l'état du site à la copie), sous BATCH_B64_CHARS.
    """
    batches, current, size = [], {"paths": [], "files": {}, "originals": {}}, 0
    for entry in manifest:
        path = entry["path"]
        original = project.base_content(root, path)
        original_b64 = None if original is None else _b64(original)
        content_b64 = None if entry["sha256"] is None else _read_b64(root, path)
        weight = len(original_b64 or "") + len(content_b64 or "")
        if current["paths"] and size + weight > BATCH_B64_CHARS:
            batches.append(current)
            current, size = {"paths": [], "files": {}, "originals": {}}, 0
        current["paths"].append(path)
        current["originals"][path] = original_b64
        if content_b64 is not None:
            current["files"][path] = content_b64
        size += weight
    batches.append(current)
    return batches


def _local_sync(root: str, config: dict, client: Api, manifest: list) -> dict:
    """
    Prépare le déploiement côté serveur à partir du dossier : rien n'est écrit
    nulle part, le serveur construit la liste de ce qu'il appliquera.

    Raises:
        CliError: un fichier est refusé — rien n'est alors déployé
    """
    site_id = config["site_id"]
    batches = _local_batches(root, manifest)
    report = None
    for position, batch in enumerate(batches):
        last = position == len(batches) - 1
        report = _post_push(client, site_id, {
            "manifest": (manifest if last else
                         [m for m in manifest if m["path"] in batch["paths"]]),
            "files": batch["files"], "originals": batch["originals"],
            "partial": not last, "local": True})
        if report.get("errors"):
            break
    if report.get("errors") or report.get("need"):
        try:
            client.post(f"/sites/{site_id}/abandon")
        except ApiError:
            pass  # aucune session n'a été ouverte
        refused = "\n".join(f"  {e['path']} — {e['error']}" for e in report["errors"])
        raise CliError("Le serveur refuse ces fichiers, rien n'a été déployé :\n"
                       + (refused or "  contenus manquants"))
    return report


# ---------------------------------------------------------------------------
# Envoi
# ---------------------------------------------------------------------------
def _post_push(client: Api, site_id: int, body: dict) -> dict:
    """Envoi vers la préproduction, en attendant la fin d'un envoi concurrent"""
    for attempt in range(PUSH_BUSY_RETRIES):
        try:
            return client.post(f"/sites/{site_id}/push", body, timeout=600)
        except ApiError as e:
            busy = e.status == 409 and "envoi est déjà en cours" in e.message
            if not busy or attempt == PUSH_BUSY_RETRIES - 1:
                raise
            time.sleep(1)


def acquire_watch_lock(root: str):
    """
    Verrou « un seul watch par dossier ». Retourne le fichier verrouillé (à
    garder ouvert tant que la surveillance tourne), ou None si un autre
    processus le tient.

    Verrou du système, pas un numéro de processus dans un fichier : il se
    libère tout seul quand le processus disparaît, même tué (fenêtre VS Code
    fermée), et deux lancements simultanés ne peuvent pas le prendre tous
    les deux.
    """
    handle = open(os.path.join(root, WATCH_LOCK_FILE), "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def watch_running(root: str) -> bool:
    """Vrai si un `berlioz watch` surveille déjà ce dossier"""
    handle = acquire_watch_lock(root)
    if handle is None:
        return True
    handle.close()  # relâche le verrou pris pour le test
    return False


def _read_b64(root: str, path: str) -> str:
    with open(os.path.join(root, path), "rb") as fh:
        return base64.b64encode(fh.read()).decode("ascii")


def _batches(root: str, paths: list) -> list:
    """Regroupe les contenus à envoyer en lots sous BATCH_B64_CHARS"""
    batches, current, size = [], {}, 0
    for path in paths:
        content = _read_b64(root, path)
        if current and size + len(content) > BATCH_B64_CHARS:
            batches.append(current)
            current, size = {}, 0
        current[path] = content
        size += len(content)
    batches.append(current)
    return batches


DIVERGED_REASON = ("la préproduction en porte une autre version que votre "
                   "référence (mise à jour du cœur ou d'un module) : "
                   "`berlioz fetch <chemin>` pour repartir de la sienne, ou "
                   "`berlioz push --force` pour l'écraser")


def sync(root: str, config: dict, client: Api, clear_cache: bool = False,
         force: bool = False):
    """
    Amène la préproduction à l'état du dossier.

    force : écrire même par-dessus un fichier que la préproduction porte
    dans une autre version que la référence du dossier.

    Returns:
        (report, skipped, tree) — compte rendu cumulé de l'envoi
    """
    site_id = config["site_id"]
    manifest, skipped, tree = project.build_manifest(root)
    overwritten = []

    def drop_refused(errors: list) -> list:
        # Le serveur refuse ces chemins : l'envoi se fait sans eux
        refused = {e["path"]: e["error"] for e in errors}
        skipped.extend(refused.items())
        return [m for m in manifest if m["path"] not in refused]

    for _ in range(4):
        total = {"written": [], "deleted": [], "reverted": [], "errors": [],
                 "conflicts": [], "cache_cleared": None, "preprod": None,
                 "overwritten": overwritten}
        plan = client.post(f"/sites/{site_id}/plan", {"manifest": manifest})
        if plan["errors"]:
            manifest = drop_refused(plan["errors"])
            continue
        batches = _batches(root, plan["need"])
        report = None
        for position, batch in enumerate(batches):
            last = position == len(batches) - 1
            report = _post_push(client, site_id, {
                "manifest": (manifest if last else
                             [m for m in manifest if m["path"] in batch]),
                "files": batch, "partial": not last,
                "clear_cache": clear_cache and last, "accept_diverged": force})
            overwritten += [p for p in report.get("overwritten") or []
                            if p not in overwritten]
            if report.get("aborted"):
                break
            _merge(total, report)
        if not report.get("aborted"):
            if _building(config) and not skipped and not total["errors"]:
                # Boutique en construction : la préproduction fait référence,
                # ce qui vient d'y arriver devient le nouveau point de départ
                if tree != project.base_tree(root):
                    project.set_base(root, tree, "Envoi sur la préproduction")
            return total, skipped, tree
        # Rien n'a été écrit par ce lot : sans les fichiers refusés, ou avec
        # les contenus que le serveur réclame, la passe suivante reprend tout
        manifest = drop_refused(report["errors"] + [
            {"path": d["path"], "error": DIVERGED_REASON}
            for d in report.get("diverged") or []])
    raise CliError("L'envoi n'a pas abouti après plusieurs essais.")


def _merge(total: dict, report: dict) -> None:
    for key in ("written", "deleted", "reverted", "errors"):
        total[key] += report.get(key) or []
    total["conflicts"] = report.get("conflicts") or []
    total["cache_cleared"] = report.get("cache_cleared") or total["cache_cleared"]
    total["preprod"] = report.get("preprod") or total["preprod"]


def print_report(report: dict, skipped: list, quiet_if_empty: bool = False) -> bool:
    """Affiche le compte rendu d'un envoi. Retourne True si tout est passé."""
    changed = report["written"] + report["deleted"] + report["reverted"]
    if not changed and not skipped and not report["errors"] and quiet_if_empty:
        return True
    stamp = time.strftime("%H:%M:%S")
    for path in report["written"]:
        say(f"{stamp}  envoyé      {path}")
    for path in report["deleted"]:
        say(f"{stamp}  supprimé    {path}")
    for path in report["reverted"]:
        say(f"{stamp}  d'origine   {path}")
    if not changed:
        say(f"{stamp}  la préproduction est à jour")
    if report["cache_cleared"] == "smarty":
        say(f"{stamp}  cache des gabarits vidé")
    elif report["cache_cleared"] == "full":
        say(f"{stamp}  cache vidé")
    for path, reason in skipped:
        warn(f"{stamp}  NON ENVOYÉ  {path} — {reason}")
    for error in report["errors"]:
        warn(f"{stamp}  ERREUR      {error['path']} — {error['error']}")
    if report.get("overwritten"):
        warn("Remplacés sur la préproduction par la mise à jour du cœur alors que "
             "vous les aviez modifiés (votre version n'y est plus) :\n  "
             + "\n  ".join(report["overwritten"]))
    if report["conflicts"]:
        warn("Modifiés sur le site réel depuis votre téléchargement (le "
             "déploiement serait refusé) :\n  " + "\n  ".join(report["conflicts"]))
    return not report["errors"] and not skipped


LOCAL_NO_PUSH = ("Rien à envoyer : la boutique locale tourne depuis ce dossier, "
                 "un fichier enregistré est servi tout de suite. `berlioz deploy` "
                 "applique vos modifications au site réel.")


def cmd_push(args) -> None:
    root, config, client = open_project()
    if local.is_local(config):
        say(LOCAL_NO_PUSH)
        return
    if watch_running(root):
        say("`berlioz watch` tourne déjà sur ce dossier et envoie chaque "
            "fichier enregistré ; ce push confirme seulement l'état.")
    report, skipped, _ = sync(root, config, client, clear_cache=args.clear_cache,
                              force=getattr(args, "force", False))
    ok = print_report(report, skipped)
    if report["preprod"]:
        say(f"Préproduction : {report['preprod']['url']} (`berlioz open`)")
    if not ok:
        raise CliError("Certains fichiers ne sont pas sur la préproduction.")


def cmd_watch(args) -> None:
    root, config, client = open_project()
    if local.is_local(config):
        say(LOCAL_NO_PUSH)
        return
    lock = acquire_watch_lock(root)
    if lock is None:
        # Pas une erreur : un seul watch suffit, celui-ci n'a rien à faire.
        # Cas courant : VS Code relance la tâche automatique au rechargement
        # de la fenêtre alors qu'il a gardé la précédente en vie.
        say("La surveillance est déjà active sur ce dossier : vos fichiers "
            "partent bien, rien d'autre à lancer.")
        return
    say("Surveillance du dossier — Ctrl+C pour arrêter.")
    last_tree = None
    try:
        while True:
            try:
                tree = project.snapshot_tree(root)
                if tree != last_tree:
                    report, skipped, _ = sync(root, config, client)
                    print_report(report, skipped, quiet_if_empty=last_tree is not None)
                    last_tree = tree
            except ApiError as e:
                # Erreur passagère : on réessaie au tour suivant ; sinon on
                # attend le prochain changement pour ne pas répéter l'erreur
                warn(f"{time.strftime('%H:%M:%S')}  envoi impossible : {e.message}")
                if e.status not in (0, 409, 502, 503):
                    last_tree = tree
            except (CliError, ProjectError) as e:
                # La surveillance ne s'arrête pas sur une erreur locale
                warn(f"{time.strftime('%H:%M:%S')}  {e}")
            time.sleep(WATCH_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        say("\nSurveillance arrêtée.")
    finally:
        lock.close()


def cmd_status(args) -> None:
    root, config, client = open_project()
    if local.is_local(config):
        _local_status(root, config, client)
        return
    site_id = config["site_id"]
    status = client.get(f"/sites/{site_id}/status")
    building = status["site"].get("stage") == "building"
    _remember_platform(root, config, status["site"])
    say(f"Site : {status['site']['name']} — {status['site']['url']}"
        + (" (en construction, pas encore en ligne)" if building else ""))
    if status["site"].get("module_on_site") is False:
        # Serveur plus ancien : la clé est absente, rien à signaler
        connector = "l'extension" if _wordpress(config) else "le module"
        warn(f"Déploiement impossible : {connector} Berlioz joint par la plateforme "
             f"est installé sur {status['site']['module_host'] or 'aucune adresse'}, "
             "pas sur ce site. Contactez le support Berlioz.")
    preprod = status["preprod"]
    if preprod and preprod["status"] == "running":
        say(f"Préproduction : {preprod['url']}"
            + (f" ({_expiry(preprod)})" if _expiry(preprod) else ""))
    else:
        say(f"Préproduction : {preprod['status'] if preprod else 'aucune'} "
            "— `berlioz preprod` pour la préparer")
    session = status["session"]
    if session:
        say(f"Session ouverte par {session['user_email']} : "
            f"{len(session['files'])} fichier(s) sur la préproduction")
        for entry in session["files"]:
            say(f"  {entry['action']:<8} {entry['path']}")
        if session["conflicts"]:
            warn("Modifiés sur le site réel depuis votre téléchargement :\n  "
                 + "\n  ".join(session["conflicts"]))
    elif not building:
        say("Aucune session ouverte : rien n'est en attente sur la préproduction.")
    last = status["last_deployment"]
    if last:
        say(f"Dernier déploiement : {last['status']} — {last['title'] or ''}"
            + (f"\n  {last['error']}" if last["error"] else ""))

    manifest, skipped, _ = project.build_manifest(root)
    plan = client.post(f"/sites/{site_id}/plan", {"manifest": manifest})
    pending = plan["need"] + plan["deleted"] + plan["reverted"]
    if pending:
        say(f"En attente d'envoi (`berlioz push`) : {len(pending)} fichier(s)")
        for path in pending:
            say(f"  {path}")
    for path, reason in skipped + [(e["path"], e["error"]) for e in plan["errors"]]:
        warn(f"Ne peut pas être envoyé : {path} — {reason}")


def _remember_platform(root: str, config: dict, site: dict) -> None:
    """
    Dossier téléchargé avant que la plateforme soit enregistrée : on la prend
    à l'API. Si elle change les consignes, `berlioz setup` les rafraîchit.
    """
    if "platform" not in site:
        return  # serveur plus ancien : rien à apprendre
    platform = _platform(site)
    if _platform(config) == platform and "platform" in config:
        return
    changed = _platform(config) != platform
    config["platform"] = platform
    project.save_config(root, config)
    if changed:
        warn(f"Site {PLATFORM_LABELS.get(platform, platform)} : relancez "
             "`berlioz setup claude` (et les autres outils configurés) pour "
             "mettre les consignes à jour.")


def copy_to_clipboard(text: str) -> bool:
    """Copie dans le presse-papiers (macOS, Linux, Windows) ; False si impossible"""
    for command in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"], ["clip"]):
        try:
            subprocess.run(command, input=text.encode("utf-8"), check=True,
                           timeout=5, capture_output=True)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def cmd_open(args) -> None:
    root, config, client = open_project()
    if local.is_local(config):
        _local_open(root, config, args)
        return
    opened = client.post(f"/sites/{config['site_id']}/open",
                         {"admin": True} if args.admin else None)
    url = opened["url"]
    interactive = sys.stdout.isatty() and not args.print
    if args.admin:
        admin = opened.get("admin")
        if not admin:
            raise CliError("Le serveur ne propose pas encore l'ouverture de "
                           f"{_admin_label(config)}.")
        # Compte dédié à cette préproduction, créé à sa mise en place : les
        # vrais comptes du site y sont anonymisés. WordPress : connexion
        # automatique par wp-login.php, identifiant = l'e-mail ou le login
        wordpress = _wordpress(config)
        say(f"{'Administration' if wordpress else 'Back-office'} : {admin['url']}")
        if admin.get("auto_login"):
            say(f"Connexion automatique avec le compte {admin['email']} : le "
                "lien ouvre directement le tableau de bord.")
            say(f"Si la page de connexion s'affiche quand même — mot de passe : "
                f"{admin['password']}")
        else:
            if admin.get("auto_login_error"):
                say(f"Connexion automatique indisponible ({admin['auto_login_error']}) : "
                    "connectez-vous avec ce compte.")
            say(f"{'Identifiant (e-mail)' if wordpress else 'E-mail'} : {admin['email']}")
            # Affiché en plus d'être copié : un presse-papiers écrasé entre-temps
            # donnerait un refus de connexion inexplicable
            copied = interactive and copy_to_clipboard(admin["password"] or "")
            say(f"Mot de passe : {admin['password']}"
                + (" (copié dans le presse-papiers)" if copied else ""))
    if not interactive or not webbrowser.open(url):
        say(url)
    elif not args.admin:
        say("Préproduction ouverte dans le navigateur.")


def cmd_logs(args) -> None:
    root, config, client = open_project()
    if local.is_local(config):
        try:
            local.compose(root, "logs", "--tail", str(args.lines),
                          *(["--follow"] if args.follow else []), "web", check=False)
        except KeyboardInterrupt:
            say()
        return
    path = f"/sites/{config['site_id']}/logs"
    source = "php" if args.php else "app" if args.app else "web"
    after = offset = None
    try:
        while True:
            if source == "web":
                lines = client.get(path, lines=args.lines, after=after)["lines"]
                if lines:
                    after = lines[-1]["ts"]
            else:
                # Journal de fichier : on ne relit que la suite (offset)
                page = client.get(path, source=source, lines=args.lines, offset=offset)
                if offset is None:
                    say(f"# {page['file']}" if page.get("file") else (
                        "# aucune erreur PHP enregistrée pour l'instant"
                        if source == "php" else "# aucun journal dans var/logs"))
                lines, offset = page["lines"], page["offset"]
            for entry in lines:
                say(entry["line"])
            if not args.follow:
                return
            time.sleep(2)
    except KeyboardInterrupt:
        say()


def cmd_cache(args) -> None:
    root, config, client = open_project()
    if local.is_local(config):
        local.clear_cache(root)
        say("Cache de la boutique locale vidé (la première page sera plus lente).")
        return
    client.post(f"/sites/{config['site_id']}/cache/clear")
    say("Cache de la préproduction vidé (la première page sera plus lente).")


def cmd_setup(args) -> None:
    if not args.assistants:
        say("Ce que `berlioz setup` sait configurer pour ce dossier :")
        for key, (label, _) in consignes.ASSISTANTS.items():
            say(f"  berlioz setup {key:<8} {label}")
        return
    root = project.find_root()
    config = project.load_config(root)
    for assistant in args.assistants:
        say(f"{consignes.ASSISTANTS.get(assistant, (assistant,))[0]} :")
        for line in consignes.install(root, config["site_name"],
                                      config["site_url"], assistant,
                                      building=_building(config),
                                      platform=_platform(config),
                                      local=local.is_local(config),
                                      full=args.full):
            say(f"  {line}")
    say("Ces fichiers sont lus à l'ouverture du dossier : rouvrez-le dans "
        "l'outil concerné s'il est déjà ouvert.")


def cmd_hook(args) -> None:
    """
    Appelée par Claude Code, pas à la main : les réglages posés par
    `berlioz setup claude --full` la branchent après chaque fichier écrit.
    Le code de sortie 2 renvoie le message à l'assistant.
    """
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    error = consignes.php_lint(payload)
    if error:
        warn(f"Erreur de syntaxe PHP (`php -l`, PHP de ce poste) — corrige-la "
             f"avant de continuer :\n{error}")
        sys.exit(2)


# ---------------------------------------------------------------------------
# Déploiement
# ---------------------------------------------------------------------------
def _selected(path: str, only: list) -> bool:
    """Le chemin est-il désigné par --only (fichier exact ou dossier) ?"""
    return any(path == chosen or path.startswith(chosen + "/") for chosen in only)


def cmd_deploy(args) -> None:
    root, config, client = open_project()
    if _building(config):
        raise CliError(building_refusal(config))
    site_id = config["site_id"]
    only = [p.strip().strip("/") for p in getattr(args, "only", None) or []
            if p.strip().strip("/")]
    if only and local.is_local(config):
        raise CliError("--only ne concerne que la préproduction hébergée : depuis "
                       "une préproduction locale, tout le dossier est déployé.")
    manifest, skipped, tree = project.build_manifest(root)
    if local.is_local(config):
        # Préproduction locale : le dossier EST ce qui a été essayé
        if skipped:
            raise CliError("Ces fichiers ne peuvent pas être déployés :\n"
                           + "\n".join(f"  {path} — {reason}" for path, reason in skipped)
                           + "\nRenommez-les ou retirez-les, puis relancez.")
        if not manifest:
            raise CliError("Rien à déployer : aucun fichier ne diffère du site.")
        files = [{"path": m["path"],
                  "action": "delete" if m["sha256"] is None
                  else "create" if project.base_content(root, m["path"]) is None
                  else "replace"} for m in manifest]
    else:
        plan = client.post(f"/sites/{site_id}/plan", {"manifest": manifest})
        pending = plan["need"] + plan["deleted"] + plan["reverted"]
        if only:
            # Déploiement partiel : seuls les fichiers désignés doivent être
            # à jour sur la préproduction
            pending = [p for p in pending if _selected(p, only)]
            skipped = [(p, why) for p, why in skipped if _selected(p, only)]
        if pending or plan["errors"] or skipped:
            raise CliError(
                "Le dossier et la préproduction diffèrent : lancez `berlioz push`, "
                "vérifiez la préproduction, puis relancez le déploiement.")
        session = plan["session"]
        if not session or not session["files"]:
            raise CliError("Rien à déployer : aucun fichier ne diffère du site.")
        files = session["files"]
    if only:
        files = [entry for entry in files if _selected(entry["path"], only)]
        if not files:
            raise CliError("Aucun fichier modifié ne correspond à : "
                           + ", ".join(only))

    say(f"Déploiement sur {config['site_url']} — {len(files)} fichier(s) :")
    for entry in files:
        say(f"  {entry['action']:<8} {entry['path']}")
    message = args.message
    if message is None and not args.yes and sys.stdin.isatty():
        # Lancée à la main sans -m (tâche VS Code, terminal) : on le demande
        message = input("Titre du déploiement, pour l'historique du site "
                        "(facultatif) : ").strip()
    confirm(f"Appliquer ces modifications au site réel {config['site_url']} ?",
            args.yes)
    if local.is_local(config):
        _local_sync(root, config, client, manifest)

    deployment = client.post(f"/sites/{site_id}/deploy",
                             {"message": message or "", "only": only})["deployment"]
    deadline = time.monotonic() + DEPLOY_WAIT_SECONDS
    with progress.spinner("Déploiement (sauvegarde, écriture, contrôle de santé)") as task:
        while deployment["status"] not in TERMINAL_DEPLOY_STATUSES:
            if time.monotonic() > deadline:
                task.fail("Déploiement toujours en cours")
                raise CliError("Toujours en cours après 10 minutes. Suivez l'état "
                               "avec `berlioz status`.")
            time.sleep(DEPLOY_POLL_SECONDS)
            deployment = client.get(
                f"/sites/{site_id}/deployments/{deployment['id']}")["deployment"]
        if deployment["status"] != "applied":
            task.fail("Déploiement non appliqué")

    if deployment["status"] != "applied":
        raise CliError(
            "Déploiement non appliqué, le site réel est intact.\n"
            f"{deployment['error'] or ''}\n"
            + ("Vos fichiers locaux ne sont pas touchés."
               if local.is_local(config) else
               "La préproduction est remise dans l'état du site ; vos fichiers "
               "locaux ne sont pas touchés."))
    label = f"Déploiement {deployment['id']} : {deployment['title'] or ''}".strip()
    if only:
        # Seuls ces fichiers sont sur le site réel : eux seuls entrent dans
        # la référence, le reste demeure un écart à déployer plus tard
        project.adopt_into_base(root, [entry["path"] for entry in files], label)
        say(f"Déployé sur {config['site_url']} : {len(files)} fichier(s). Les "
            "autres modifications restent sur la préproduction (`berlioz status`).")
        return
    # Le site réel porte maintenant cet état : c'est la nouvelle référence
    project.set_base(root, tree, label)
    say(f"Déployé sur {config['site_url']}.")


def cmd_abandon(args) -> None:
    _, config, client = open_project()
    if _building(config):
        raise CliError(building_refusal(config))
    if local.is_local(config):
        # Rien à défaire sur le poste : seul un déploiement interrompu laisse
        # une session ouverte côté serveur
        client.post(f"/sites/{config['site_id']}/abandon")
        say("Déploiement en attente annulé. Vos fichiers locaux ne sont pas touchés.")
        return
    confirm("Annuler toutes vos modifications sur la préproduction "
            "(vos fichiers locaux ne sont pas touchés) ?", args.yes)
    client.post(f"/sites/{config['site_id']}/abandon")
    say("Session fermée : la préproduction revient à l'état du site réel.")


# ---------------------------------------------------------------------------
# Chantier, recette, vérifications (montée de version, refonte)
# ---------------------------------------------------------------------------
def _hosted_project():
    root, config, client = open_project()
    if local.is_local(config):
        raise CliError("Le chantier et la recette tournent sur la préproduction "
                       "hébergée ; ce dossier utilise une préproduction locale.")
    return root, config, client


def _project_line(opened: dict) -> str:
    name = f"« {opened['name']} » " if opened.get("name") else ""
    return (f"Chantier {name}ouvert jusqu'au {opened['until'][:10]} "
            f"par {opened.get('user_email') or 'un développeur'}.")


def cmd_project(args) -> None:
    root, config, client = _hosted_project()
    site_id = config["site_id"]
    action = args.action or "status"
    if action == "open":
        body = {"days": args.days, "name": args.name}
        opened = client.post(f"/sites/{site_id}/project", body)["project"]
        say(_project_line(opened))
        say("La préproduction est gardée et la session reste ouverte sans envoi "
            "jusqu'à cette date. `berlioz recipe` rejoue la recette, "
            "`berlioz project rebuild` repart d'une copie fraîche du site.")
        return
    if action == "close":
        client.request("DELETE", f"/sites/{site_id}/project")
        say("Chantier fermé : la préproduction suit de nouveau le nettoyage ordinaire.")
        return
    if action == "rebuild":
        _rehearse(root, config, client, args)
        return
    state = client.get(f"/sites/{site_id}/project")
    if state["project"]:
        say(_project_line(state["project"]))
    else:
        say(f"Aucun chantier ouvert (`berlioz project open --days N`, "
            f"{state['max_days']} jours au plus).")
    if state.get("recipe_run"):
        _print_run(state["recipe_run"], header=True)


def _rehearse(root: str, config: dict, client: Api, args) -> None:
    """Répétition : préproduction neuve depuis le site réel, fichiers
    renvoyés, recette rejouée, pages vérifiées"""
    site_id = config["site_id"]
    steps = recipe.load_recipe(root)
    if watch_running(root):
        raise CliError("Arrêtez `berlioz watch` avant de répéter : il enverrait "
                       "vers une préproduction en cours de remplacement.")
    reuse = bool(getattr(args, "reuse", False))
    confirm("Détruire la préproduction et la rebâtir depuis "
            + ("les dernières sauvegardes complètes du site réel"
               if reuse else "une copie fraîche du site réel")
            + " ? (la base de la préproduction actuelle sera perdue, vos "
            "fichiers locaux ne sont pas touchés)", args.yes)
    report = client.post(f"/sites/{site_id}/project/rebuild", {"reuse": reuse})
    destroyed = "Préproduction détruite, " if report.get("destroyed_preprod_id") else ""
    if reuse:
        dates = sorted({(e.get("completed_at") or "")[:10]
                        for e in (report.get("exports") or {}).values()} - {""})
        text = destroyed + "reconstruction sur les sauvegardes existantes"
        say(text[0].upper() + text[1:] + (f" ({', '.join(dates)})." if dates else "."))
    else:
        text = destroyed + "sauvegardes fraîches du site réel demandées."
        say(text[0].upper() + text[1:])
    # La préproduction détruite peut encore répondre quelques secondes
    time.sleep(PREPROD_POLL_SECONDS)
    wait_for_preprod(client, site_id)
    say("Envoi des fichiers du dossier…")
    sent, skipped, _ = sync(root, config, client)
    if not print_report(sent, skipped):
        raise CliError("Certains fichiers ne sont pas sur la préproduction : "
                       "répétition arrêtée avant la recette.")
    run = _follow_run(client, site_id, _start_recipe(client, site_id, steps, 1))
    if run["status"] != "succeeded":
        raise CliError("Répétition arrêtée par la recette. Corrigez l'étape puis "
                       f"`berlioz recipe --from {_failed_index(run)}`.")
    _verify(root, config, client)
    say("Répétition réussie : préproduction neuve, fichiers, recette et pages vérifiées.")


def _start_recipe(client: Api, site_id: int, steps: list, from_step: int) -> dict:
    say(f"Recette : {len(steps)} étape(s)"
        + (f", reprise à l'étape {from_step}" if from_step > 1 else "") + ".")
    return client.post(f"/sites/{site_id}/recipe/runs",
                       {"steps": steps, "from_step": from_step})["recipe_run"]


def _failed_index(run: dict) -> int:
    for step in run["steps"]:
        if step["status"] == "failed":
            return step["index"]
    return 1


def _print_step(step: dict) -> None:
    failed = step["status"] == "failed"
    out = warn if failed else say
    out(f"{time.strftime('%H:%M:%S')}  {STEP_MARKS.get(step['status'], step['status'])} "
        f"{step['index']}. {recipe.step_label(step)}")
    output = (step.get("output") or "").strip()
    if step["status"] not in ("ok", "failed") or not output:
        return
    # Réussite : la dernière ligne suffit ; échec : la fin de la sortie
    for text in (output.splitlines()[-25:] if failed else output.splitlines()[-1:]):
        out(f"            {text}")


def _print_run(run: dict, header: bool = False) -> None:
    if header:
        say(f"Dernière recette ({run['status']}, lancée le "
            f"{(run.get('created_at') or '')[:16]} par {run.get('user_email') or '?'}) :")
    for step in run["steps"]:
        _print_step(step)
    if run.get("error"):
        warn(run["error"])


def _poll_run(client: Api, site_id: int, run: dict, attempts: int = 6) -> dict:
    """État d'une recette. La recette tourne côté plateforme : une coupure
    passagère de l'API (502 à 504 pendant un déploiement, réseau) ne doit pas
    faire abandonner le suivi d'une mise à jour de plusieurs minutes."""
    for attempt in range(attempts):
        try:
            return client.get(f"/sites/{site_id}/recipe/runs/{run['id']}")["recipe_run"]
        except ApiError as e:
            if e.status not in (0, 502, 503, 504) or attempt == attempts - 1:
                raise
            time.sleep(RECIPE_POLL_SECONDS)
    return run


def _follow_run(client: Api, site_id: int, run: dict) -> dict:
    """Affiche chaque étape à son départ et à sa fin, jusqu'au terme"""
    shown = {}
    while True:
        for step in run["steps"]:
            if step["status"] == "pending" or shown.get(step["index"]) == step["status"]:
                continue
            shown[step["index"]] = step["status"]
            _print_step(step)
        if run["status"] in ("succeeded", "failed"):
            if run.get("error"):
                warn(run["error"])
            return run
        time.sleep(RECIPE_POLL_SECONDS)
        run = _poll_run(client, site_id, run)


def cmd_recipe(args) -> None:
    root, config, client = _hosted_project()
    site_id = config["site_id"]
    if (args.action or "run") == "status":
        run = client.get(f"/sites/{site_id}/project").get("recipe_run")
        if not run:
            say("Aucune recette exécutée sur ce site.")
        elif run["status"] in ("queued", "running"):
            _follow_run(client, site_id, run)
        else:
            _print_run(run, header=True)
        return
    # Comme un envoi : seule la préproduction change, pas de confirmation
    steps = recipe.load_recipe(root)
    run = _follow_run(client, site_id, _start_recipe(client, site_id, steps, args.from_step))
    if run["status"] != "succeeded":
        raise CliError("Recette arrêtée. Corrigez l'étape puis relancez avec "
                       f"`berlioz recipe --from {_failed_index(run)}`, ou "
                       "repartez d'une copie fraîche avec `berlioz project rebuild`.")
    say("Recette terminée, cache vidé.")
    if not args.no_verify:
        _verify(root, config, client)


def _verify(root: str, config: dict, client: Api) -> None:
    checks = recipe.load_checks(root)
    site_id = config["site_id"]
    preprod = client.get(f"/sites/{site_id}/status").get("preprod") or {}
    if not preprod.get("url"):
        raise CliError("La préproduction n'est pas prête : `berlioz preprod`.")
    access = client.post(f"/sites/{site_id}/open")["url"]
    results = recipe.run_checks(preprod["url"], access, checks)
    failures = 0
    for url, status, problems in results:
        if problems:
            failures += 1
            warn(f"  ÉCHEC   {url} — {', '.join(problems)}")
        else:
            say(f"  ok      {url} ({status})")
    if failures:
        raise CliError(f"{failures} page(s) sur {len(results)} en échec.")
    say(f"{len(results)} page(s) vérifiée(s).")


def cmd_verify(args) -> None:
    root, config, client = _hosted_project()
    if args.deep or args.baseline:
        _deep_verify(root, config, client, args.baseline)
    _verify(root, config, client)


# ---------------------------------------------------------------------------
# Montée de version : compatibilité, diagnostic, vérification approfondie
# ---------------------------------------------------------------------------
BASELINE_FILE = os.path.join(project.CONFIG_DIR, "verify-baseline.json")
COMPAT_REPORT = os.path.join(project.CONFIG_DIR, "compat-{version}.json")
SEVERITY_LABELS = {"bloquant": "BLOQUANT", "a_corriger": "à corriger",
                   "a_verifier": "à vérifier"}
FETCH_BATCH = 50


def _tool_run(client: Api, site_id: int, step: dict, label: str) -> dict:
    """Lance une étape d'outillage seule sur la préproduction et renvoie son
    résultat ({status, output, report})"""
    run = client.post(f"/sites/{site_id}/recipe/runs",
                      {"steps": [step], "from_step": 1})["recipe_run"]
    with progress.spinner(label):
        while run["status"] not in ("succeeded", "failed"):
            time.sleep(RECIPE_POLL_SECONDS)
            run = client.get(f"/sites/{site_id}/recipe/runs/{run['id']}")["recipe_run"]
    return run["steps"][0]


def cmd_diagnose(args) -> None:
    _, config, client = _hosted_project()
    step = _tool_run(client, config["site_id"], {"kind": "diagnose"},
                     "Chargement de chaque module sur la préproduction")
    say(step.get("output") or "")
    if step["status"] != "ok":
        raise CliError("Des modules actifs cassent sur la préproduction. Le détail "
                       "d'une erreur PHP : `berlioz logs --php`.")
    say("Tous les modules actifs se chargent.")


def failing_urls(report: dict) -> set:
    """Adresses en échec d'une vérification approfondie, préfixées par leur
    partie (front, points d'entrée, back-office)"""
    urls = set()
    for part in ("front", "endpoints", "backoffice"):
        for failure in (report.get(part) or {}).get("failures") or []:
            urls.add(f"{part}:{failure['url']}")
    return urls


def _deep_verify(root: str, config: dict, client: Api, as_baseline: bool) -> None:
    """Vérification approfondie sur la préproduction. Avec `as_baseline`,
    ses échecs deviennent la référence (à lancer AVANT la mise à jour) : les
    passages suivants ne retiennent que les échecs nouveaux."""
    step = _tool_run(client, config["site_id"], {"kind": "verify"},
                     "Parcours du front, du back-office et du panier (plusieurs minutes)")
    say(step.get("output") or "")
    report = step.get("report") or {}
    failing = failing_urls(report)
    path = os.path.join(root, BASELINE_FILE)
    if as_baseline:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"at": time.strftime("%Y-%m-%d %H:%M"),
                       "failing": sorted(failing)}, fh, indent=1)
        say(f"Référence enregistrée ({len(failing)} échec(s) déjà présents avant la "
            f"mise à jour) : {BASELINE_FILE}.")
        return
    known = set()
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            baseline = json.load(fh)
        known = failing & set(baseline.get("failing") or [])
        if known:
            say(f"{len(known)} échec(s) existaient déjà avant la mise à jour "
                f"(référence du {baseline.get('at')}).")
    fresh = sorted(failing - known)
    broken_steps = [s["name"] for s in report.get("cart") or [] if s["ok"] is False]
    unchecked = (report.get("backoffice") or {}).get("error")
    if fresh or broken_steps or unchecked or (step["status"] != "ok" and not failing):
        raise CliError(
            (f"{len(fresh)} nouvel(s) échec(s) :\n  " + "\n  ".join(fresh[:40]) + "\n"
             if fresh else "")
            + (f"Panier : {', '.join(broken_steps)} en échec.\n" if broken_steps else "")
            + (f"Back-office non vérifié : {unchecked}.\n" if unchecked else "")
            + "Cause d'une page : `berlioz diagnose`, puis `berlioz logs --php` "
              "et `berlioz logs --app`.")
    say("Vérification approfondie : aucun nouvel échec.")


def _usage_note(owner: str, usage: dict) -> str:
    name = owner.split("/", 1)[1] if owner.startswith("modules/") else None
    if not name:
        return ""
    paid = (usage.get("payment") or {}).get(name, 0)
    shipped = (usage.get("carrier") or {}).get(name, 0)
    if not paid and not shipped:
        return ""
    return (f" — porte {max(paid, shipped)} commande(s) sur 12 mois "
            f"({'paiement' if paid else 'transport'})")


def _is_native(owner: str, native: set) -> bool:
    return owner.startswith("modules/") and owner.split("/", 1)[1] in native


def _print_findings(findings: list, show_all: bool, usage: dict,
                    native: set = frozenset()) -> None:
    if not findings:
        say("Analyse du code : aucune incompatibilité connue trouvée.")
        return
    say(f"Analyse du code : {len(findings)} constat(s).")
    rows = compat.summarize(findings)
    for row in [r for r in rows if not _is_native(r["owner"], native)] \
            + [r for r in rows if _is_native(r["owner"], native)]:
        counts = ", ".join(f"{row[key]} {SEVERITY_LABELS[key]}"
                           for key in compat.SEVERITIES if row[key])
        say(f"  {row['owner']:<40} {counts}"
            + (f" ({row['fixable']} corrigeable(s) par --fix)" if row["fixable"] else "")
            + _usage_note(row["owner"], usage)
            + (" — module de PrestaShop : la mise à jour peut le remplacer, à "
               "relancer après" if _is_native(row["owner"], native) else ""))
    shown = findings if show_all else [f for f in findings if f.severity == "bloquant"]
    if shown:
        say("Détail :" if show_all else "Bloquants :")
    for finding in shown:
        out = warn if finding.severity == "bloquant" else say
        out(f"  {finding.path}:{finding.line}  [{SEVERITY_LABELS[finding.severity]}] "
            f"{finding.message}")
        if finding.suggestion:
            out(f"      → {finding.suggestion}")
    if not show_all and len(shown) < len(findings):
        say("Tous les constats : `berlioz upgrade check … --all`, ou le fichier "
            "de compte rendu ci-dessous.")


def _static_check(root: str, version: str, fix: bool):
    """(constats, modules de PrestaShop, avertissement) de l'analyse du
    dossier pour `version`. Les modules de PrestaShop sont analysés comme
    les autres : la mise à jour du cœur ne les remplace pas tous (constat
    de Fête en Folie : contactform, ps_accounts, ps_edition_basic corrigés
    à la main), mais leurs constats sont rangés à part."""
    notice = None
    source_api = target_api = None
    try:
        with progress.spinner(f"Lecture du cœur de PrestaShop {version} "
                              "(téléchargé une fois, puis gardé)"):
            target_api = compat.extract_api(compat.core_reference(version))
        source_api = compat.extract_api(root)
    except compat.CompatError as e:
        notice = (f"Cœur de PrestaShop {version} non récupéré ({e}) : seules les "
                  "incompatibilités connues sont cherchées, pas les méthodes et "
                  "classes supprimées.")
    native = compat.native_modules(root)
    findings = compat.scan(root, target_api, source_api)
    if fix:
        fixed = compat.apply_fixes(root, findings)
        for path, count in fixed:
            say(f"  corrigé     {path} ({count})")
        if fixed:
            say(f"{sum(count for _, count in fixed)} remplacement(s) sûr(s) appliqué(s), "
                "compatibles avec la version actuelle comme avec la cible : "
                "`berlioz push` les envoie sur la préproduction.")
            findings = compat.scan(root, target_api, source_api)
    return findings, native, notice


def cmd_upgrade(args) -> None:
    root, config, client = open_project()
    if _wordpress(config):
        raise CliError("Les montées de version outillées ne concernent pour "
                       "l'instant que PrestaShop.")
    site_id = config["site_id"]
    version = args.version
    if args.action == "init":
        if local.is_local(config):
            raise CliError("Une montée de version se mène sur la préproduction "
                           "hébergée ; ce dossier utilise une préproduction locale.")
        opened = client.post(f"/sites/{site_id}/project",
                             {"days": args.days, "name": f"PrestaShop {version}"})["project"]
        say(_project_line(opened))
        path = os.path.join(root, recipe.RECIPE_FILE)
        if os.path.exists(path):
            say(f"{recipe.RECIPE_FILE} existe déjà : vérifiez qu'il commence par "
                f'{{"core": "{version}"}}.')
        else:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"steps": [{"name": f"Cœur en {version}", "core": version}]},
                          fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            say(f"Recette créée : {recipe.RECIPE_FILE}.")
        say("Suite : `berlioz verify --baseline` (échecs déjà présents), "
            f"`berlioz upgrade check {version} --fix`, `berlioz push`, puis "
            "`berlioz recipe` qui met le cœur à jour sur la préproduction.")
        return

    findings, native, notice = _static_check(root, version, args.fix)
    usage, precheck = {}, None
    if not args.offline and not local.is_local(config):
        try:
            precheck = _tool_run(
                client, site_id, {"kind": "precheck", "value": version},
                "Contrôle sur la préproduction (autoupgrade, PHP, usage des modules)")
            usage = (precheck.get("report") or {}).get("usage") or {}
        except ApiError as e:
            warn(f"Contrôle sur la préproduction impossible : {e.message}")
    if notice:
        warn(notice)
    _print_findings(findings, args.all, usage, native)
    report_path = os.path.join(root, COMPAT_REPORT.format(version=version))
    os.makedirs(os.path.dirname(report_path), exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump({"version": version,
                   "findings": [{**f.as_dict(), "native": _is_native(f.owner, native)}
                                for f in findings],
                   "preprod": (precheck or {}).get("report")},
                  fh, indent=1, ensure_ascii=False)
    say(f"Compte rendu complet : {COMPAT_REPORT.format(version=version)}")
    if precheck:
        say()
        say(precheck.get("output") or "")
    blocking = sum(1 for f in findings if f.severity == "bloquant"
                   and not _is_native(f.owner, native))
    if blocking or (precheck and precheck["status"] != "ok"):
        raise CliError(
            (f"{blocking} constat(s) bloquant(s) dans le code. " if blocking else "")
            + ("La préproduction ne peut pas être mise à jour en l'état."
               if precheck and precheck["status"] != "ok" else ""))


def _project_paths(root: str, raw: list) -> list:
    """Chemins donnés depuis le dossier courant -> relatifs à la racine du site"""
    paths = []
    for value in raw:
        rel = os.path.relpath(os.path.abspath(value), root).replace(os.sep, "/")
        if rel.startswith(".."):
            raise CliError(f"{value} est hors du dossier du site.")
        paths.append(rel.rstrip("/"))
    return paths


def cmd_fetch(args) -> None:
    """Rapatrie des fichiers de la préproduction (mise à jour par une
    recette : cœur, modules) dans le dossier, et en fait la référence"""
    root, config, client = _hosted_project()
    site_id = config["site_id"]
    wanted = _project_paths(root, args.paths)
    if "." in wanted or "" in wanted:
        raise CliError("Désignez des dossiers ou des fichiers précis "
                       "(modules/colissimo, classes/Tools.php), pas tout le site.")
    listing = client.post(f"/sites/{site_id}/files/list", {"paths": wanted}, timeout=330)
    for path in listing["missing"]:
        warn(f"  absent de la préproduction : {path}")
    tracked = set(listing["tracked"])
    remote = {f["path"]: f["sha256"] for f in listing["files"]}
    bases = project.base_sha256_many(root, sorted(remote))
    adopted, to_get, kept = [], [], []
    for path, sha in sorted(remote.items()):
        if path in tracked:
            continue  # la préproduction porte déjà la version du développeur
        full = os.path.join(root, path)
        current = project.file_sha256(full) if os.path.isfile(full) else None
        if current == sha:
            adopted.append(path)
        elif current is not None and current != bases.get(path) and not args.force:
            kept.append(path)
        else:
            to_get.append(path)
    # Fichiers de la référence que la préproduction n'a plus (retirés par la
    # mise à jour) : retirés du dossier s'ils n'y ont pas été modifiés
    removed = []
    for folder in (p for p in wanted if os.path.isdir(os.path.join(root, p))):
        gone = [path for path in project.base_files(root, folder)
                if path not in remote and path not in tracked]
        for path, base_sha in project.base_sha256_many(root, gone).items():
            full = os.path.join(root, path)
            if not os.path.isfile(full):
                removed.append(path)
            elif project.file_sha256(full) == base_sha or args.force:
                os.remove(full)
                removed.append(path)
            else:
                kept.append(path)
    skipped = []
    if to_get:
        with progress.bar("Rapatriement", len(to_get), unit="fichiers") as task:
            for start in range(0, len(to_get), FETCH_BATCH):
                batch = to_get[start:start + FETCH_BATCH]
                page = client.post(f"/sites/{site_id}/files/read", {"paths": batch},
                                   timeout=330)
                skipped += page["skipped"]
                for path, content in page["files"].items():
                    if content is None:
                        continue
                    full = os.path.join(root, path)
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, "wb") as fh:
                        fh.write(base64.b64decode(content))
                    adopted.append(path)
                    task.step()
    project.adopt_into_base(root, adopted + removed,
                            "Rapatriement depuis la préproduction")
    say(f"{len(to_get) - len(skipped)} fichier(s) rapatrié(s), {len(removed)} retiré(s), "
        f"{len(adopted) - (len(to_get) - len(skipped))} déjà identique(s). Ils font "
        "maintenant partie de la référence : seules vos modifications à venir "
        "partiront.")
    for entry in skipped:
        warn(f"  non rapatrié : {entry['path']} — {entry['error']}")
    if tracked:
        say(f"{len(tracked)} fichier(s) de votre session laissé(s) tels quels "
            "(la préproduction porte déjà votre version).")
    if kept:
        warn("Modifiés dans votre dossier, gardés (`--force` pour les remplacer "
             "par la version de la préproduction) :\n  " + "\n  ".join(kept[:40]))


# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="berlioz",
        description="Développer sur la préproduction d'un site Berlioz Dev "
                    "(PrestaShop ou WordPress), puis déployer.")
    parser.add_argument("--version", action="version", version=f"berlioz {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="commande")

    def add(name, handler, help_text, aliases=()):
        sub = commands.add_parser(name, help=help_text, description=help_text,
                                  aliases=list(aliases))
        sub.set_defaults(handler=handler)
        return sub

    login = add("login", cmd_login, "Se connecter en autorisant ce poste depuis le navigateur")
    login.add_argument("--password", action="store_true",
                       help="Sans navigateur : mot de passe puis code reçu par email")
    login.add_argument("--email", help="Avec --password")
    login.add_argument("--api", help="Adresse de l'API (défaut : %s)" % api_module.DEFAULT_API_URL)
    add("logout", cmd_logout, "Révoquer le jeton de ce poste")
    add("whoami", cmd_whoami, "Compte connecté")
    add("sites", cmd_sites, "Sites accessibles", aliases=("list", "ls"))

    init = add("init", cmd_init,
               "Créer un site : un PrestaShop ou un WordPress d'origine dans une "
               "préproduction durable")
    init.add_argument("release", metavar="plateforme:version",
                      help=f"Par exemple {RELEASE_EXAMPLES} (versions publiées par l'équipe)")
    init.add_argument("name", metavar="nom",
                      help="Nom court : minuscules, chiffres et tirets (mon-site)")
    init.add_argument("directory", nargs="?",
                      help="Dossier de destination (défaut : le nom)")
    init.add_argument("--demo", action="store_true",
                      help="Installer les produits de démonstration (PrestaShop seulement)")

    pull = add("pull", cmd_pull, "Télécharger le code d'un site dans un nouveau dossier")
    pull.add_argument("site", help="Numéro, nom ou adresse du site")
    pull.add_argument("directory", nargs="?",
                      help="Dossier de destination (défaut : le nom du site en "
                           "minuscules, avec des tirets)")
    pull.add_argument("--local", action="store_true",
                      help="Préproduction sur ce poste (Docker) : copie du code et "
                           "de la base, données personnelles réécrites sur le "
                           "serveur du site")
    pull.add_argument("--port", type=int, default=local.DEFAULT_PORT,
                      help="Avec --local : port de la boutique locale "
                           f"(défaut : {local.DEFAULT_PORT})")
    pull.add_argument("--fresh", action="store_true",
                      help="Avec --local : refaire la copie du site même si une "
                           "copie de moins de 24 heures existe")
    add("up", cmd_up, "Démarrer la boutique locale (dossier `pull --local`)")
    add("down", cmd_down, "Arrêter la boutique locale")

    storage = add("storage", cmd_storage,
                  "Où vont les copies et les sauvegardes : votre bucket S3 ou Berlioz")
    storage.add_argument("site", nargs="?", help="Numéro, nom ou adresse du site "
                                                 "(défaut : celui du dossier)")
    storage.add_argument("--test", action="store_true",
                         help="Faire écrire, relire et supprimer un objet d'essai")
    backup = add("backup", cmd_backup,
                 "Sauvegarder le site (code et base) dans votre bucket S3")
    backup.add_argument("site", nargs="?", help="Numéro, nom ou adresse du site "
                                                "(défaut : celui du dossier)")
    backup.add_argument("--status", action="store_true",
                        help="Afficher l'état de la dernière sauvegarde, sans en lancer")

    add("preprod", cmd_preprod, "Préparer la préproduction si elle n'existe plus")
    add("status", cmd_status, "État de la préproduction et fichiers en attente")
    push = add("push", cmd_push, "Envoyer les modifications sur la préproduction")
    push.add_argument("--clear-cache", action="store_true",
                      help="Vider aussi tous les caches du site")
    push.add_argument("--force", action="store_true",
                      help="Écraser aussi les fichiers que la préproduction porte "
                           "dans une autre version que votre référence (après "
                           "une mise à jour du cœur)")
    fetch = add("fetch", cmd_fetch,
                "Rapatrier des fichiers de la préproduction (cœur ou modules mis "
                "à jour par une recette) pour repartir de leur version")
    fetch.add_argument("paths", nargs="+", metavar="chemin",
                       help="Fichiers ou dossiers, ex. modules/colissimo classes/Tools.php")
    fetch.add_argument("--force", action="store_true",
                       help="Remplacer aussi les fichiers modifiés dans le dossier")
    add("watch", cmd_watch, "Envoyer chaque fichier dès qu'il est enregistré")
    open_cmd = add("open", cmd_open, "Ouvrir la préproduction dans le navigateur")
    open_cmd.add_argument("--print", action="store_true",
                          help="Afficher le lien au lieu d'ouvrir le navigateur")
    open_cmd.add_argument("--admin", action="store_true",
                          help="Ouvrir le back-office (PrestaShop) ou "
                               "l'administration (WordPress) de la préproduction")
    logs = add("logs", cmd_logs,
               "Journaux de la préproduction : serveur web, erreurs PHP (--php), "
               "journal du site (--app)")
    logs.add_argument("-f", "--follow", action="store_true")
    logs.add_argument("-n", "--lines", type=int, default=100)
    which = logs.add_mutually_exclusive_group()
    which.add_argument("--php", action="store_true",
                       help="Erreurs PHP, fatales comprises")
    which.add_argument("--app", action="store_true",
                       help="Journal applicatif du site (var/logs)")
    add("diagnose", cmd_diagnose,
        "Charger chaque module sur la préproduction et nommer celui qui casse "
        "(page blanche, erreur 500, réponse vide)")
    add("cache", cmd_cache, "Vider les caches de la préproduction")

    setup = add("setup", cmd_setup,
                "Configurer un assistant de code ou l'éditeur pour ce dossier "
                "(claude, codex, cursor, vscode)")
    setup.add_argument("assistants", nargs="*", metavar="outil",
                       help="claude, codex, cursor, vscode — plusieurs possibles ; aucun : les lister")
    # Pas mise en avant : absente de l'aide et du README
    setup.add_argument("--full", action="store_true", help=argparse.SUPPRESS)
    # Sans texte d'aide : `berlioz help` ne la liste pas
    hook = commands.add_parser("hook")
    hook.set_defaults(handler=cmd_hook)
    hook.add_argument("name", choices=("php-lint",))

    project_cmd = add("project", cmd_project,
                      "Chantier (montée de version, refonte) : garder la préproduction, "
                      "la rebâtir depuis le site réel")
    project_cmd.add_argument("action", nargs="?", choices=("open", "close", "rebuild", "status"),
                             help="open (ou prolonger), close, rebuild (préproduction "
                                  "neuve + fichiers + recette + vérifications) ; sans "
                                  "action : l'état")
    project_cmd.add_argument("--days", type=int,
                             help="Avec open : durée depuis maintenant (30 par défaut)")
    project_cmd.add_argument("--name", help="Avec open : libellé du chantier")
    project_cmd.add_argument("--yes", action="store_true",
                             help="Avec rebuild : ne pas demander confirmation")
    project_cmd.add_argument("--reuse", action="store_true",
                             help="Avec rebuild : repartir des dernières sauvegardes "
                                  "complètes, sans en demander au site réel (site "
                                  "injoignable depuis la plateforme)")
    recipe_cmd = add("recipe", cmd_recipe,
                     "Exécuter la recette (.berlioz/recipe.json : cœur, modules, "
                     "scripts PHP et SQL) sur la base de la préproduction")
    recipe_cmd.add_argument("action", nargs="?", choices=("run", "status"),
                            help="run (défaut) ou status de la dernière exécution")
    recipe_cmd.add_argument("--from", dest="from_step", type=int, default=1, metavar="N",
                            help="Reprendre à l'étape N")
    recipe_cmd.add_argument("--no-verify", action="store_true",
                            help="Ne pas contrôler les pages après la recette")
    verify = add("verify", cmd_verify,
                 "Contrôler les pages de .berlioz/checks.json sur la préproduction")
    verify.add_argument("--deep", action="store_true",
                        help="Vérification approfondie d'abord : parcours du front, "
                             "pages du back-office, points d'entrée des modules, panier")
    verify.add_argument("--baseline", action="store_true",
                        help="Vérification approfondie enregistrée comme référence "
                             "(avant une mise à jour) : les suivantes ne retiennent "
                             "que les échecs nouveaux")
    upgrade = add("upgrade", cmd_upgrade,
                  "Montée de version de PrestaShop : compatibilité du code et de "
                  "la préproduction (check), mise en place du chantier (init)")
    upgrade.add_argument("action", choices=("check", "init"))
    upgrade.add_argument("version", help="Version cible, ex. 9.2.1")
    upgrade.add_argument("--fix", action="store_true",
                         help="Avec check : appliquer les remplacements sûrs, "
                              "compatibles avec la version actuelle et la cible")
    upgrade.add_argument("--all", action="store_true",
                         help="Avec check : détailler tous les constats")
    upgrade.add_argument("--offline", action="store_true",
                         help="Avec check : analyser le dossier seulement, sans "
                              "interroger la préproduction")
    upgrade.add_argument("--days", type=int,
                         help="Avec init : durée du chantier (30 jours par défaut)")

    deploy = add("deploy", cmd_deploy, "Appliquer les modifications au site réel")
    deploy.add_argument("-m", "--message", help="Titre du déploiement (historique du site)")
    deploy.add_argument("--yes", action="store_true", help="Ne pas demander confirmation")
    deploy.add_argument("--only", nargs="+", metavar="chemin",
                        help="Ne déployer que ces fichiers ou dossiers ; le reste "
                             "des modifications reste sur la préproduction")
    abandon = add("abandon", cmd_abandon, "Annuler les modifications sur la préproduction")
    abandon.add_argument("--yes", action="store_true", help="Ne pas demander confirmation")

    def cmd_help(args) -> None:
        """`berlioz help` liste les commandes, `berlioz help push` détaille l'une d'elles"""
        target = commands.choices.get(args.topic) if args.topic else parser
        if target is None:
            raise CliError(f"Commande inconnue : {args.topic}. `berlioz help` les liste toutes.")
        target.print_help()

    help_cmd = add("help", cmd_help, "Lister les commandes, ou détailler l'une d'elles")
    help_cmd.add_argument("topic", nargs="?", metavar="commande")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "handler", None):
        parser.print_help()
        return 0
    try:
        args.handler(args)
        return 0
    except (CliError, ProjectError, recipe.RecipeError) as e:
        warn(str(e))
    except ApiError as e:
        warn(e.message)
    except KeyboardInterrupt:
        warn("\nInterrompu.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
