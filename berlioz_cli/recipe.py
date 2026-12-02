"""
Recette et vérifications d'un chantier (`berlioz project`, `recipe`,
`verify`) : ce que la commande lit dans le dossier
de travail pour une montée de version ou une refonte.

Tout vit sous .berlioz/, jamais envoyé ni déployé comme fichier du site :

    .berlioz/recipe.json          étapes rejouables en base, dans l'ordre
    .berlioz/recipe/…             scripts PHP et SQL des étapes
    .berlioz/checks.json    pages à contrôler sur la préproduction

recipe.json :

    {"steps": [
      {"name": "Cœur en 9.2.1",       "core": "9.2.1"},
      {"name": "Menu principal",      "console": "prestashop:module install ps_mainmenu"},
      {"name": "Activer le thème",    "php": "recipe/10-theme.php"},
      {"name": "Ancien menu retiré",  "sql": "recipe/20-menu.sql"},
      {"cache": true}
    ]}

checks.json :

    {"pages": [
      {"url": "/", "contains": "Fête en Folie"},
      {"url": "/panier?action=show"},
      {"url": "/page-qui-n-existe-pas", "status": 404}
    ],
     "forbidden": ["Fatal error"]}

Une page est en échec si son statut diffère de celui attendu (200 par
défaut), si un texte attendu manque, ou si un texte interdit apparaît
(« 500 Server Error », « Fatal error » et « Parse error » le sont toujours).
"""
import base64
import http.cookiejar
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from berlioz_cli import project

RECIPE_FILE = os.path.join(project.CONFIG_DIR, "recipe.json")
CHECKS_FILE = os.path.join(project.CONFIG_DIR, "checks.json")

# Clé du fichier -> type d'étape de l'API
KINDS = {"core": "core", "console": "console", "php": "php", "sql": "sql",
         "cache": "cache"}
ALWAYS_FORBIDDEN = ("500 Server Error", "Fatal error", "Parse error")
CHECK_TIMEOUT_SECONDS = 60


class RecipeError(Exception):
    """Fichier de recette ou de vérifications incorrect (message en français)"""


def _read_json(root: str, rel: str):
    path = os.path.join(root, rel)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise RecipeError(f"{rel} n'est pas un JSON valide : {e}")


def load_recipe(root: str) -> list:
    """Étapes au format de l'API, scripts joints en base64"""
    data = _read_json(root, RECIPE_FILE)
    if data is None:
        raise RecipeError(
            f"Aucune recette : créez {RECIPE_FILE} (`berlioz help recipe` "
            "montre le format).")
    raw_steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(raw_steps, list) or not raw_steps:
        raise RecipeError(f"{RECIPE_FILE} : la liste « steps » est vide ou absente.")
    steps = []
    for index, raw in enumerate(raw_steps, start=1):
        if not isinstance(raw, dict):
            raise RecipeError(f"{RECIPE_FILE}, étape {index} : objet attendu.")
        found = [key for key in KINDS if key in raw]
        if len(found) != 1:
            raise RecipeError(
                f"{RECIPE_FILE}, étape {index} : une seule des clés "
                f"{', '.join(KINDS)} attendue.")
        key = found[0]
        step = {"name": str(raw.get("name") or ""), "kind": KINDS[key]}
        value = raw[key]
        if key in ("php", "sql"):
            rel = os.path.normpath(os.path.join(project.CONFIG_DIR, str(value)))
            if not rel.startswith(project.CONFIG_DIR + os.sep):
                raise RecipeError(
                    f"{RECIPE_FILE}, étape {index} : le script doit être rangé "
                    f"sous {project.CONFIG_DIR}/.")
            path = os.path.join(root, rel)
            if not os.path.isfile(path):
                raise RecipeError(f"{RECIPE_FILE}, étape {index} : {rel} introuvable.")
            with open(path, "rb") as fh:
                step["content_b64"] = base64.b64encode(fh.read()).decode("ascii")
            step["value"] = str(value)
        elif key != "cache":
            step["value"] = str(value)
        steps.append(step)
    return steps


def step_label(step: dict) -> str:
    kind = step.get("kind")
    value = step.get("value") or ""
    what = {"core": f"cœur {value}", "console": value, "php": value,
            "sql": value, "cache": "vidage du cache"}.get(kind, kind)
    return f"{step['name']} ({what})" if step.get("name") else what


def load_checks(root: str) -> dict:
    data = _read_json(root, CHECKS_FILE)
    if data is None:
        return {"pages": [{"url": "/"}], "forbidden": []}
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, list) or not pages:
        raise RecipeError(f"{CHECKS_FILE} : la liste « pages » est vide ou absente.")
    for index, page in enumerate(pages, start=1):
        if not isinstance(page, dict) or not str(page.get("url", "")).startswith("/"):
            raise RecipeError(
                f"{CHECKS_FILE}, page {index} : « url » doit commencer par /.")
    forbidden = data.get("forbidden") or []
    if not isinstance(forbidden, list):
        raise RecipeError(f"{CHECKS_FILE} : « forbidden » doit être une liste.")
    return {"pages": pages, "forbidden": [str(f) for f in forbidden]}


def opener_for(access_url: str):
    """Navigateur minimal : échange le lien d'accès contre le cookie de la
    préproduction, puis le réutilise pour chaque page"""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", "berlioz-verify")]
    with opener.open(access_url, timeout=CHECK_TIMEOUT_SECONDS) as response:
        response.read()
    return opener


def fetch(opener, url: str) -> tuple:
    """(statut, texte) ; une erreur HTTP est un résultat, pas une exception"""
    try:
        with opener.open(url, timeout=CHECK_TIMEOUT_SECONDS) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def check_page(page: dict, status: int, body: str, forbidden: list) -> list:
    """Problèmes d'une page (liste vide : la page est conforme)"""
    problems = []
    expected = int(page.get("status", 200))
    if status != expected:
        problems.append(f"statut {status} au lieu de {expected}")
    wanted = page.get("contains") or []
    for text in [wanted] if isinstance(wanted, str) else wanted:
        if text not in body:
            problems.append(f"« {text} » absent")
    for text in tuple(forbidden) + ALWAYS_FORBIDDEN:
        if text in body:
            problems.append(f"« {text} » présent")
    return problems


def run_checks(base_url: str, access_url: str, checks: dict, fetcher=None) -> list:
    """[(url, statut, problèmes)] pour chaque page"""
    if fetcher is None:
        opener = opener_for(access_url)
        fetcher = lambda url: fetch(opener, url)  # noqa: E731
    results = []
    for page in checks["pages"]:
        url = urllib.parse.urljoin(base_url, page["url"])
        try:
            status, body = fetcher(url)
        except (urllib.error.URLError, OSError) as e:
            results.append((page["url"], None, [f"injoignable ({getattr(e, 'reason', e)})"]))
            continue
        results.append((page["url"], status,
                        check_page(page, status, body, checks["forbidden"])))
    return results
