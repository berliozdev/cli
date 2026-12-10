"""
Compatibilité du code d'un site avec une version majeure de PrestaShop
(8 → 9), par lecture des fichiers : rien n'est exécuté.

Deux familles de constats sur modules/, themes/ et override/ :

    règles fixes      cassures connues du passage en 9 (Tools::encrypt,
                      presenters déplacés, _CAN_LOAD_FILES_, fichiers PHP
                      appelés en direct sous modules/…), toujours cherchées
    différence d'API  méthodes et classes du cœur présentes dans la version
                      de départ et absentes de la version cible, et
                      signatures des overrides ; il faut pour cela l'API des
                      deux cœurs (`extract_api` sur le dossier rendu par
                      `core_reference`)

Trois sévérités : « bloquant » (le site ou le back-office ne répond plus),
« a_corriger » (une fonction casse), « a_verifier » (doute, à relire).

Limites : l'analyse ne connaît pas le type des variables, donc un appel
`$objet->methode()` vers une méthode supprimée n'est pas vu (seuls les appels
`Classe::methode()` le sont) ; les commentaires sur plusieurs lignes sans
étoile en début de ligne ne sont pas écartés.
"""
import bisect
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass

SEVERITIES = ("bloquant", "a_corriger", "a_verifier")

CORE_REPOSITORY = "https://github.com/PrestaShop/PrestaShop"
CORE_DIRS = ("classes", "controllers", "src", "modules")
DEFAULT_CACHE_DIR = os.path.join("~", ".cache", "berlioz", "prestashop-core")
GIT_TIMEOUT_SECONDS = 900

SCANNED_DIRS = ("modules", "themes", "override")
IGNORED_DIRS = {"vendor", "node_modules", ".git"}
EXCERPT_LENGTH = 160

# Modules livrés avec PrestaShop 8 et 9 (type « prestashop-module » du
# composer.lock des versions 8.2.3 et 9.0.0) dont le nom ne commence pas par
# ps_, plus autoupgrade : la mise à jour les remplace par sa propre version.
KNOWN_NATIVE_MODULES = frozenset((
    "autoupgrade", "blockreassurance", "blockwishlist", "contactform",
    "dashactivity", "dashgoals", "dashproducts", "dashtrends", "graphnvd3",
    "gridhtml", "gsitemap", "pagesnotfound", "productcomments", "psgdpr",
    "statsbestcategories", "statsbestcustomers", "statsbestmanufacturers",
    "statsbestproducts", "statsbestsuppliers", "statsbestvouchers",
    "statscarrier", "statscatalog", "statscheckup", "statsdata",
    "statsforecast", "statsnewsletter", "statspersonalinfos", "statsproduct",
    "statsregistrations", "statssales", "statssearch", "statsstock",
))
NATIVE_AUTHORS = ("prestashop", "prestashop sa")

# Tables du cœur qui perdent la colonne meta_keywords en 9
META_KEYWORDS_TABLES = ("category_lang", "cms_lang", "cms_category_lang",
                        "manufacturer_lang", "product_lang", "supplier_lang")

BACK_OFFICE_NOTE = "Ce fichier est exécuté sur chaque page du back-office."


class CompatError(Exception):
    """Analyse impossible (message en français)"""


@dataclass
class Finding:
    rule: str
    severity: str
    path: str
    line: int
    excerpt: str
    message: str
    suggestion: str
    fixable: bool
    owner: str

    def as_dict(self) -> dict:
        return asdict(self)


# --- Règles fixes -----------------------------------------------------------

def _static_call(name: str):
    cls, method = name.split("::")
    return re.compile(r"(?<![\w\\$>])\\?%s::%s\s*\(" % (cls, method))


def _renamed(rule: str, old: str, new: str, why: str) -> dict:
    cls, old_method = old.split("::")
    return {
        "rule": rule, "severity": "a_corriger", "tpl": True,
        "pattern": _static_call(old),
        "message": f"{old}() n'existe plus en PrestaShop 9 : {why}",
        "suggestion": f"{new}() (existe aussi en 8, même résultat)",
        "fix": (re.compile(r"(?<![\w\\$>])(\\?%s::)%s(\s*\()" % (cls, old_method)),
                r"\g<1>%s\g<2>" % new.split("::")[1]),
    }


_SEP = r"(\\{1,2})"
_PRODUCT_PRESENTER = re.compile(
    r"PrestaShop%sPrestaShop\1Core\1Product\1(ProductListingPresenter|ProductPresenter)\b"
    % _SEP)
_ORDER_PRESENTER = re.compile(
    r"PrestaShop%sPrestaShop\1Adapter\1Order\1OrderPresenter\b" % _SEP)
_DOTENV = re.compile(
    r"(?<!\) : )\bnew\s+((?:\\?Symfony\\Component\\Dotenv\\)?Dotenv)\s*\(\s*true\s*\)")
_DOTENV_FIX = (r"(method_exists(\g<1>::class, 'usePutenv') "
               r"? (new \g<1>())->usePutenv(true) : new \g<1>(true))")
_DIRECT_INCLUDE = re.compile(
    r"\b(?:include|require)(?:_once)?\b[^;\n]*config\.inc\.php")

FIXED_RULES = (
    _renamed("tools-encrypt", "Tools::encrypt", "Tools::hash",
             "l'appel arrête la page sur une erreur fatale."),
    _renamed("tools-link-rewrite", "Tools::link_rewrite", "Tools::str2url",
             "l'appel arrête la page sur une erreur fatale."),
    _renamed("tools-redirect-link", "Tools::redirectLink", "Tools::redirect",
             "l'appel arrête la page sur une erreur fatale."),
    _renamed("order-get-order-by-cart-id", "Order::getOrderByCartId",
             "Order::getIdByCartId",
             "l'appel arrête la page sur une erreur fatale."),
    {
        "rule": "tools-display-price", "severity": "a_corriger", "tpl": True,
        "pattern": _static_call("Tools::displayPrice"),
        "message": "Tools::displayPrice() n'existe plus en PrestaShop 9 : "
                   "l'appel arrête la page sur une erreur fatale.",
        "suggestion": "Context::getContext()->getCurrentLocale()"
                      "->formatPrice($prix, $codeIsoDevise) (existe aussi en 8)",
    },
    {
        "rule": "tools-stripslashes", "severity": "a_corriger", "tpl": True,
        "pattern": _static_call("Tools::stripslashes"),
        "message": "Tools::stripslashes() n'existe plus en PrestaShop 9 : "
                   "l'appel arrête la page sur une erreur fatale.",
        "suggestion": "Garder la valeur telle quelle, sans appel : en 8 la "
                      "fonction la renvoyait sans la modifier (ce n'est pas le "
                      "stripslashes de PHP)",
    },
    {
        "rule": "presenter-produit", "severity": "a_corriger", "tpl": False,
        "pattern": _PRODUCT_PRESENTER,
        "message": "Les presenters de produit ont quitté "
                   "PrestaShop\\PrestaShop\\Core\\Product en PrestaShop 9 : "
                   "classe introuvable.",
        "suggestion": "PrestaShop\\PrestaShop\\Adapter\\Presenter\\Product\\… "
                      "(existe aussi en 8)",
        "fix": (_PRODUCT_PRESENTER,
                r"PrestaShop\1PrestaShop\1Adapter\1Presenter\1Product\1\2"),
    },
    {
        "rule": "presenter-commande", "severity": "a_corriger", "tpl": False,
        "pattern": _ORDER_PRESENTER,
        "message": "PrestaShop\\PrestaShop\\Adapter\\Order\\OrderPresenter "
                   "n'existe plus en PrestaShop 9 : classe introuvable.",
        "suggestion": "PrestaShop\\PrestaShop\\Adapter\\Presenter\\Order\\"
                      "OrderPresenter (existe aussi en 8)",
        "fix": (_ORDER_PRESENTER,
                r"PrestaShop\1PrestaShop\1Adapter\1Presenter\1Order\1OrderPresenter"),
    },
    {
        "rule": "dotenv-putenv", "severity": "a_corriger", "tpl": False,
        "pattern": _DOTENV,
        "message": "new Dotenv(true) n'est plus accepté par le Symfony de "
                   "PrestaShop 9 : le constructeur ne prend plus ce paramètre.",
        "suggestion": "(new Dotenv())->usePutenv(true) en 9 ; le correctif "
                      "appliqué teste la présence de usePutenv, absent du "
                      "Symfony 4.4 de PrestaShop 8",
        "fix": (_DOTENV, _DOTENV_FIX),
    },
    {
        "rule": "add-jquery", "severity": "a_corriger", "tpl": False,
        "pattern": re.compile(r"->\s*addJquery\s*\("),
        "message": "addJquery() est supprimé des contrôleurs en PrestaShop 9 : "
                   "l'appel arrête la page sur une erreur fatale.",
        "suggestion": "Entourer l'appel de "
                      "if (method_exists($controller, 'addJquery')) { … } : "
                      "jQuery est déjà chargé en 9",
    },
    {
        "rule": "add-colors-to-product-list", "severity": "a_corriger", "tpl": False,
        "pattern": re.compile(r"(?<!function\s)\baddColorsToProductList\s*\("),
        "message": "addColorsToProductList() est supprimé en PrestaShop 9 : "
                   "l'appel arrête la page sur une erreur fatale.",
        "suggestion": "Entourer l'appel de if (method_exists($controller, "
                      "'addColorsToProductList')) { … }",
    },
    {
        "rule": "can-load-files", "severity": "bloquant", "tpl": False,
        "pattern": re.compile(r"\b_CAN_LOAD_FILES_\b"),
        "message": "La constante _CAN_LOAD_FILES_ n'est plus définie en "
                   "PrestaShop 9 : un test du type "
                   "if (!defined('_CAN_LOAD_FILES_')) exit; arrête la page "
                   "sans erreur ni trace dans les journaux.",
        "suggestion": "Tester _PS_VERSION_ à la place : "
                      "if (!defined('_PS_VERSION_')) { exit; }",
    },
)
_RULES_BY_ID = {rule["rule"]: rule for rule in FIXED_RULES}

DIRECT_ACCESS_RULE = "acces-direct"
META_KEYWORDS_RULE = "meta-keywords"

_SQL_HINT = re.compile(
    r"\b(?:SELECT|INSERT|UPDATE|REPLACE|WHERE)\b|_lang\b|\bDb::"
    r"|->\s*(?:insert|update|execute|executeS|getValue|getRow)\s*\(", re.I)
_CORE_TABLE = re.compile(r"(?:%s)\b" % "|".join(META_KEYWORDS_TABLES))
_OWN_TABLE = re.compile(r"\w_lang\b")
_META_KEYWORDS = re.compile(r"(?<![\w$>])meta_keywords\b")
_ARRAY_KEY = re.compile(r"['\"]meta_keywords['\"]\s*=>")


# --- Lecture des fichiers ---------------------------------------------------

def _read(path: str) -> str:
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", "surrogateescape")


def _write(path: str, text: str) -> None:
    with open(path, "wb") as fh:
        fh.write(text.encode("utf-8", "surrogateescape"))


class _Source:
    """Texte d'un fichier et correspondance position → ligne"""

    def __init__(self, text: str, is_tpl: bool = False):
        self.text = text
        self.is_tpl = is_tpl
        self.lines = text.split("\n")
        self.starts = [0]
        for line in self.lines[:-1]:
            self.starts.append(self.starts[-1] + len(line) + 1)

    def line_of(self, pos: int) -> int:
        return bisect.bisect_right(self.starts, pos)

    def line(self, number: int) -> str:
        return self.lines[number - 1].rstrip("\r")

    def is_comment(self, number: int) -> bool:
        return _is_comment(self.line(number), self.is_tpl)

    def window(self, number: int, before: int, after: int) -> str:
        return "\n".join(self.lines[max(0, number - 1 - before):number + after])


def _is_comment(line: str, is_tpl: bool = False) -> bool:
    stripped = line.lstrip()
    if is_tpl:
        return stripped.startswith("{*")
    if stripped.startswith("#"):
        return not stripped.startswith("#[")
    return stripped.startswith(("//", "*", "/*"))


def _excerpt(line: str) -> str:
    return line.strip()[:EXCERPT_LENGTH]


def _owner(rel: str) -> str:
    parts = rel.split("/")
    if parts[0] == "override" or len(parts) < 3:
        return parts[0]
    return f"{parts[0]}/{parts[1]}"


def _files(root: str, skip_modules=()):
    """Chemins relatifs (séparateur /) des fichiers .php et .tpl à analyser"""
    skipped = {name.lower() for name in skip_modules}
    for top in SCANNED_DIRS:
        base = os.path.join(root, top)
        if not os.path.isdir(base):
            continue
        for current, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
            if top == "modules" and current == base:
                dirs[:] = [d for d in dirs if d.lower() not in skipped]
            for name in sorted(names):
                if name.endswith((".php", ".tpl")):
                    full = os.path.join(current, name)
                    yield os.path.relpath(full, root).replace(os.sep, "/")


# --- Analyse du PHP du cœur -------------------------------------------------

_PHP_NOISE = re.compile(r"""
      //[^\n]*
    | \#(?!\[)[^\n]*
    | /\*.*?\*/
    | '(?:\\.|[^'\\])*'
    | "(?:\\.|[^"\\])*"
    | <<<[ \t]*(['"]?)(\w+)\1\r?\n.*?\n[ \t]*\2\b
""", re.S | re.X)
_NOT_NEWLINE = re.compile(r"[^\r\n]")
_NAMESPACE = re.compile(r"^[ \t]*namespace[ \t]+([\w\\]+)[ \t]*[;{]", re.M)
_CLASS = re.compile(
    r"(?<![\w$>:\\])(?:(?:abstract|final|readonly)\s+)*"
    r"(?:class|interface|trait|enum)\s+(?!extends\b|implements\b)(\w+)"
    r"(?:\s+extends\s+([\w\\]+))?[^{;(]*\{", re.I)
_DECLARATION = re.compile(
    r"^[ \t]*(?:(?:abstract|final|readonly)[ \t]+)*"
    r"(?:class|interface|trait|enum)[ \t]+(\w+)", re.M | re.I)
_FUNCTION_OR_BRACE = re.compile(
    r"[{}]|((?:\b(?:public|protected|private|static|abstract|final)\s+)*)"
    r"\bfunction\s*&?\s*(\w+)\s*\(", re.I)
_RETURN_TYPE = re.compile(r"\s*(?::\s*([^{;]+?))?\s*[{;]")


def _blank(match) -> str:
    text = match.group()
    if text[0] in "'\"":
        return text[0] + _NOT_NEWLINE.sub(" ", text[1:-1]) + text[-1]
    return _NOT_NEWLINE.sub(" ", text)


def _strip_php(text: str) -> str:
    """Le même texte, commentaires et contenu des chaînes remplacés par des
    espaces (positions et lignes conservées)"""
    return _PHP_NOISE.sub(_blank, text)


def _split_params(params: str) -> list:
    parts, depth, current = [], 0, []
    for char in params:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return [part for part in parts if part.strip()]


def _signature(code: str, open_paren: int):
    """(paramètres, obligatoires, type de retour, variadique) d'une fonction
    dont la parenthèse ouvrante est à open_paren"""
    depth, pos = 0, open_paren
    while pos < len(code):
        if code[pos] == "(":
            depth += 1
        elif code[pos] == ")":
            depth -= 1
            if depth == 0:
                break
        pos += 1
    params = _split_params(code[open_paren + 1:pos])
    variadic = any("..." in param for param in params)
    required = sum(1 for param in params if "=" not in param and "..." not in param)
    returns = None
    found = _RETURN_TYPE.match(code, pos + 1)
    if found and found.group(1):
        returns = re.sub(r"\s+", "", found.group(1))
    return len(params), required, returns, variadic


def parse_classes(text: str) -> list:
    """Classes déclarées dans un fichier PHP :
    [{"name", "namespace", "extends", "line", "methods": {nom: {...}}}], chaque
    méthode avec "static", "params", "required", "returns", "visibility",
    "variadic" et "line"."""
    code = _strip_php(text)
    namespace = _NAMESPACE.search(code)
    starts = [0]
    for line in code.split("\n")[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    classes = []
    pos = 0
    while True:
        declared = _CLASS.search(code, pos)
        if not declared:
            break
        methods = {}
        depth, end = 1, len(code)
        for token in _FUNCTION_OR_BRACE.finditer(code, declared.end()):
            if token.group() == "{":
                depth += 1
            elif token.group() == "}":
                depth -= 1
                if depth == 0:
                    end = token.end()
                    break
            elif depth == 1:
                modifiers = token.group(1).lower().split()
                visibility = next(
                    (m for m in modifiers if m in ("private", "protected")), "public")
                params, required, returns, variadic = _signature(code, token.end() - 1)
                methods[token.group(2)] = {
                    "static": "static" in modifiers, "params": params,
                    "required": required, "returns": returns,
                    "visibility": visibility, "variadic": variadic,
                    "line": bisect.bisect_right(starts, token.start(2)),
                }
        classes.append({
            "name": declared.group(1),
            "namespace": namespace.group(1) if namespace else "",
            "extends": declared.group(2),
            "line": bisect.bisect_right(starts, declared.start(1)),
            "methods": methods,
        })
        pos = end
    return classes


def _php_files(base: str):
    for current, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
        for name in sorted(names):
            if name.endswith(".php"):
                yield os.path.join(current, name)


def _public(info: dict) -> dict:
    return {key: info[key] for key in ("static", "params", "required", "returns")}


def _alias(name: str) -> str:
    """ToolsCore est connu du code sous le nom Tools"""
    name = name.lstrip("\\")
    return name[:-4] if name.endswith("Core") and len(name) > 4 else name


def extract_api(core_dir: str) -> dict:
    """API publique d'un cœur PrestaShop.

    {"classes": {"Tools": {"extends": nom ou None,
                           "methods":   {nom: {"static", "params", "required", "returns"}},
                           "protected": {nom: idem}}},
     "src": [noms complets des classes, interfaces et traits de src/, triés]}

    Les classes de classes/ et controllers/ sont rangées sous leur nom d'usage
    (ToolsCore → Tools). « protected » sert au contrôle des overrides. Un
    fichier illisible ou inattendu est ignoré."""
    classes, names = {}, set()
    for top in ("classes", "controllers"):
        for path in _php_files(os.path.join(core_dir, top)):
            try:
                parsed = parse_classes(_read(path))
            except OSError:
                continue
            for cls in parsed:
                if cls["namespace"]:
                    names.add(f"{cls['namespace']}\\{cls['name']}")
                    continue
                entry = {"extends": cls["extends"].lstrip("\\") if cls["extends"] else None,
                         "methods": {}, "protected": {}}
                for name, info in cls["methods"].items():
                    if info["visibility"] != "private":
                        key = "methods" if info["visibility"] == "public" else "protected"
                        entry[key][name] = _public(info)
                classes[_alias(cls["name"])] = entry
    for path in _php_files(os.path.join(core_dir, "src")):
        try:
            text = _read(path)
        except OSError:
            continue
        namespace = _NAMESPACE.search(text)
        if not namespace:
            continue
        for declared in _DECLARATION.finditer(text):
            names.add(f"{namespace.group(1)}\\{declared.group(1)}")
    return {"classes": classes, "src": sorted(names)}


class _Api:
    """Recherche insensible à la casse dans le résultat de extract_api, en
    suivant l'héritage"""

    def __init__(self, api: dict):
        self.classes = {}
        for name, entry in (api.get("classes") or {}).items():
            self.classes[name.lower()] = {
                "name": name,
                "extends": entry.get("extends"),
                "methods": {m.lower(): dict(info, name=m)
                            for m, info in (entry.get("methods") or {}).items()},
                "protected": {m.lower(): dict(info, name=m)
                              for m, info in (entry.get("protected") or {}).items()},
            }
        self.src = set(api.get("src") or ())

    def get(self, name: str):
        name = name.lstrip("\\").lower()
        if name in self.classes:
            return self.classes[name]
        if name.endswith("core"):
            return self.classes.get(name[:-4])
        return None

    def method(self, cls_name: str, method: str, protected: bool = False):
        """(signature ou None, True si toute la chaîne d'héritage est connue)"""
        seen = set()
        entry = self.get(cls_name)
        while entry is not None and entry["name"] not in seen:
            seen.add(entry["name"])
            found = entry["methods"].get(method.lower())
            if found is None and protected:
                found = entry["protected"].get(method.lower())
            if found is not None:
                return found, True
            if not entry["extends"]:
                return None, True
            parent = self.get(entry["extends"])
            if parent is None:
                return None, False
            entry = parent
        return None, entry is not None


# --- Règles -----------------------------------------------------------------

def _fixed_findings(rel: str, source: _Source) -> list:
    """[(constat, début, fin)] des règles fixes d'un fichier"""
    found = []
    for rule in FIXED_RULES:
        if source.is_tpl and not rule["tpl"]:
            continue
        for match in rule["pattern"].finditer(source.text):
            number = source.line_of(match.start())
            if source.is_comment(number):
                continue
            finding = Finding(
                rule=rule["rule"], severity=rule["severity"], path=rel, line=number,
                excerpt=_excerpt(source.line(number)), message=rule["message"],
                suggestion=rule["suggestion"], fixable="fix" in rule,
                owner=_owner(rel))
            found.append((finding, match.start(), match.end()))
    return found


def _meta_keywords_findings(rel: str, source: _Source) -> list:
    findings, seen = [], set()
    for match in _META_KEYWORDS.finditer(source.text):
        number = source.line_of(match.start())
        if number in seen or source.is_comment(number):
            continue
        line = source.line(number)
        around = source.window(number, 6, 6)
        sql_line = bool(_SQL_HINT.search(line))
        array_key = bool(_ARRAY_KEY.search(line)) and bool(_SQL_HINT.search(around))
        if not sql_line and not array_key:
            continue
        seen.add(number)
        if _CORE_TABLE.search(around):
            severity = "a_corriger"
            message = ("La colonne meta_keywords est supprimée des tables "
                       "category_lang, cms_lang, cms_category_lang, "
                       "manufacturer_lang, product_lang et supplier_lang en "
                       "PrestaShop 9 : la requête échoue.")
        else:
            severity = "a_verifier"
            message = ("La colonne meta_keywords est supprimée des tables du "
                       "cœur (produits, catégories, pages, marques, "
                       "fournisseurs) en PrestaShop 9 : la requête échoue si "
                       "elle vise l'une d'elles. Une table propre au module "
                       "n'est pas concernée.")
        findings.append(Finding(
            rule=META_KEYWORDS_RULE, severity=severity, path=rel, line=number,
            excerpt=_excerpt(line), message=message,
            suggestion="Retirer meta_keywords de la requête",
            fixable=False, owner=_owner(rel)))
    return findings


_HTACCESS_BLOCK = re.compile(
    r"<Files(Match)?\s+\"?([^\">]+)\"?\s*>(.*?)</Files(?:Match)?>", re.S | re.I)
_GRANTED = re.compile(r"^\s*(?:Require\s+all\s+granted|Allow\s+from\s+all)\b",
                      re.M | re.I)


def htaccess_allows(htaccess: str, filename: str) -> bool:
    """Vrai si ce contenu de .htaccess autorise l'accès direct au fichier"""
    for block in _HTACCESS_BLOCK.finditer(htaccess):
        target = block.group(2).strip()
        if block.group(1):
            try:
                matches = re.search(target, filename) is not None
            except re.error:
                matches = False
        else:
            matches = re.fullmatch(
                re.escape(target).replace(r"\*", ".*").replace(r"\?", "."),
                filename) is not None
        if matches and _GRANTED.search(block.group(3)):
            return True
    return False


def htaccess_block(filename: str, newline: str = "\n") -> str:
    lines = (
        "# Appel direct autorisé : PrestaShop 9 interdit les .php sous modules/",
        f'<Files "{filename}">',
        "    <IfModule !mod_authz_core.c>",
        "        Order allow,deny",
        "        Allow from all",
        "    </IfModule>",
        "    <IfModule mod_authz_core.c>",
        "        Require all granted",
        "    </IfModule>",
        "</Files>",
    )
    return newline.join(lines) + newline


def _direct_access_findings(root: str, rel: str, source: _Source) -> list:
    parts = rel.split("/")
    if parts[0] != "modules" or len(parts) < 3 or source.is_tpl:
        return []
    if len(parts) == 3 and parts[2] == parts[1] + ".php":
        # Classe principale du module : chargée par PrestaShop, jamais
        # appelée par son adresse, même si elle inclut la configuration
        return []
    for match in _DIRECT_INCLUDE.finditer(source.text):
        number = source.line_of(match.start())
        if source.is_comment(number):
            continue
        filename = parts[-1]
        htaccess = os.path.join(root, *parts[:-1], ".htaccess")
        if os.path.isfile(htaccess) and htaccess_allows(_read(htaccess), filename):
            return []
        return [Finding(
            rule=DIRECT_ACCESS_RULE, severity="a_corriger", path=rel, line=number,
            excerpt=_excerpt(source.line(number)),
            message="Ce fichier charge PrestaShop lui-même : il est fait pour "
                    "être appelé par son adresse. PrestaShop 9 interdit tout "
                    "fichier .php sous modules/ : l'appel répondra 403 (un "
                    "script lancé en ligne de commande n'est pas concerné).",
            suggestion=f"Dans {'/'.join(parts[:-1])}/.htaccess : "
                       f"<Files \"{filename}\"> Require all granted </Files>",
            fixable=True, owner=_owner(rel))]
    return []


_STATIC_CALL = re.compile(r"(?<![\w\\$>])\\?([A-Za-z_]\w*)::([A-Za-z_]\w*)\s*\(")
_CLASS_USE = re.compile(
    r"(?<![\w\\$>])(?:(?:new|extends)\s+\\?([A-Za-z_]\w*)(?![\w\\])"
    r"|\\?([A-Za-z_]\w*)::)")
_QUALIFIED = re.compile(r"(?<![\w\\])\\{0,2}((?:[A-Za-z_]\w*\\{1,2})+[A-Za-z_]\w*)")
_RESERVED = {"self", "static", "parent"}


_OWN_CALL = re.compile(r"(?:\$this->|(?<![\w\\$>])(?:parent|self|static)::)([A-Za-z_]\w*)\s*\(")
_TRAIT_USE = re.compile(r"^\s+use\s+[\w\\, ]+;", re.M)
_INHERITED_HINTS = {
    "l": "Dans un contrôleur de module : $this->module->l('…', '<nom du fichier "
         "sans .php>') ; ailleurs : $this->trans('…', [], 'Modules.Nom.Admin')",
    "ajaxDie": "Remplacer par $this->ajaxRender(…) suivi de exit;",
}


def _inherited_calls(text: str, target: _Api, origin: _Api):
    """(appel, classe parente, méthode de départ) des appels à une méthode
    héritée du cœur que la version cible n'a plus : $this->l() dans un
    contrôleur d'administration, par exemple. Une classe qui emploie un trait
    est laissée de côté : la méthode peut en venir."""
    classes = parse_classes(text)
    if not classes:
        return
    code = _strip_php(text)
    starts = [0]
    for line in code.split("\n")[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    for index, cls in enumerate(classes):
        parent = cls["extends"]
        if not parent or target.get(parent) is None:
            continue
        begin = starts[cls["line"] - 1]
        end = (starts[classes[index + 1]["line"] - 1]
               if index + 1 < len(classes) else len(code))
        if _TRAIT_USE.search(code, begin, end):
            continue
        own = {name.lower() for name in cls["methods"]}
        for match in _OWN_CALL.finditer(code, begin, end):
            name = match.group(1)
            if name.lower() in own or name.startswith("__"):
                continue
            before, _ = origin.method(parent, name, protected=True)
            if before is None:
                continue
            after, known = target.method(parent, name, protected=True)
            if after is None and known:
                yield match, parent, before


def _api_findings(rel: str, source: _Source, target: _Api, origin: _Api) -> list:
    found = []
    owner = _owner(rel)

    def add(rule, match, message, suggestion=""):
        number = source.line_of(match.start())
        if source.is_comment(number):
            return
        found.append((Finding(
            rule=rule, severity="a_corriger", path=rel, line=number,
            excerpt=_excerpt(source.line(number)), message=message,
            suggestion=suggestion, fixable=False, owner=owner),
            match.start(), match.end()))

    for match in _STATIC_CALL.finditer(source.text):
        cls, method = match.group(1), match.group(2)
        if cls.lower() in _RESERVED or target.get(cls) is None:
            continue
        before, _ = origin.method(cls, method)
        if before is None:
            continue
        after, known = target.method(cls, method)
        if after is None and known:
            name = f"{_alias(cls)}::{before['name']}"
            add("api-methode-supprimee", match,
                f"{name}() existe dans la version de départ et plus dans la "
                "version cible : l'appel arrête la page sur une erreur fatale.")

    if not source.is_tpl:
        for match, parent, before in _inherited_calls(source.text, target, origin):
            hint = _INHERITED_HINTS.get((before["name"]), "")
            add("api-methode-supprimee", match,
                f"{before['name']}() est héritée de {_alias(parent)} dans la "
                "version de départ et n'existe plus dans la version cible : "
                "l'appel arrête la page sur une erreur fatale.", hint)

    seen = set()
    for match in _CLASS_USE.finditer(source.text):
        cls = match.group(1) or match.group(2)
        if cls.lower() in _RESERVED:
            continue
        before = origin.get(cls)
        if before is None or target.get(cls) is not None:
            continue
        number = source.line_of(match.start())
        if (number, before["name"]) in seen:
            continue
        seen.add((number, before["name"]))
        add("api-classe-supprimee", match,
            f"La classe {before['name']} existe dans la version de départ et "
            "plus dans la version cible : classe introuvable.")

    if not source.is_tpl:
        removed = origin.src - target.src
        for match in _QUALIFIED.finditer(source.text):
            name = match.group(1).replace("\\\\", "\\")
            if name not in removed:
                continue
            number = source.line_of(match.start())
            if (number, name) in seen:
                continue
            seen.add((number, name))
            add("api-classe-supprimee", match,
                f"La classe {name} existe dans la version de départ et plus "
                "dans la version cible : classe introuvable.")
    return found


def _incompatible_params(method: dict, reference: dict) -> bool:
    if method["required"] > reference["required"]:
        return True
    return method["params"] < reference["params"] and not method["variadic"]


def _override_findings(rel: str, source: _Source, target: _Api, origin: _Api) -> list:
    findings = []
    classes = parse_classes(source.text)

    def add(info, message, suggestion):
        findings.append(Finding(
            rule="override-signature", severity="bloquant", path=rel,
            line=info["line"], excerpt=_excerpt(source.line(info["line"])),
            message=message, suggestion=suggestion, fixable=False, owner="override"))

    for cls in classes:
        parent = cls["extends"]
        if not parent or target.get(parent) is None:
            continue
        core = target.get(parent)["name"]
        for name, info in cls["methods"].items():
            if info["visibility"] == "private" or name.lower() == "__construct":
                continue
            after, known = target.method(parent, name, protected=True)
            before, _ = origin.method(parent, name, protected=True)
            if after is None:
                if before is not None and known:
                    add(info,
                        f"{core}::{name}() n'existe plus dans la version cible : "
                        "cette redéfinition n'est plus jamais appelée, son "
                        "comportement disparaît.",
                        "Reporter ce comportement ailleurs (hook ou autre "
                        "méthode), puis retirer la méthode de l'override")
                continue
            if after["returns"] and not info["returns"]:
                hint = (" et retirer la valeur des « return »"
                        if after["returns"] == "void" else "")
                add(info,
                    f"{core}::{name}() déclare le type de retour "
                    f"« {after['returns']} » dans la version cible : sans ce "
                    "type, l'override provoque une erreur fatale sur toutes "
                    "les pages.",
                    f"Écrire « function {name}(…): {after['returns']} »{hint} "
                    "(compatible avec la 8)")
            elif _incompatible_params(info, after) and not (
                    before is not None and _incompatible_params(info, before)):
                add(info,
                    f"{core}::{name}() attend {after['params']} paramètre(s) "
                    f"dont {after['required']} obligatoire(s) dans la version "
                    f"cible, l'override en déclare {info['params']} dont "
                    f"{info['required']} obligatoire(s) : erreur fatale sur "
                    "toutes les pages.",
                    "Reprendre les paramètres de la version cible, avec une "
                    "valeur par défaut pour ceux que la 8 n'a pas")
    return findings


_BACK_OFFICE_HOOK = re.compile(
    r"\bfunction\s+hook(?:Display)?BackOfficeHeader\s*\(", re.I)


def _escalate(root: str, findings: list) -> None:
    """Un constat « a_corriger » dans la classe principale d'un module qui
    s'exécute sur chaque page du back-office devient bloquant"""
    hooked = {}
    for finding in findings:
        parts = finding.path.split("/")
        if (finding.severity != "a_corriger" or len(parts) != 3
                or parts[0] != "modules" or parts[2] != parts[1] + ".php"
                or finding.rule == DIRECT_ACCESS_RULE):
            continue
        if finding.path not in hooked:
            try:
                text = _read(os.path.join(root, *parts))
            except OSError:
                text = ""
            hooked[finding.path] = any(
                _BACK_OFFICE_HOOK.search(line) and not _is_comment(line)
                for line in text.split("\n"))
        if hooked[finding.path]:
            finding.severity = "bloquant"
            finding.message = f"{finding.message} {BACK_OFFICE_NOTE}"


_GUARD = re.compile(
    r"\b(?:method_exists|is_callable|class_exists|function_exists)\s*\("
    r"|version_compare\s*\(\s*_PS_VERSION_")
GUARD_LINES = 3
GUARD_NOTE = ("Un test (method_exists, version_compare…) précède l'appel : il "
              "est peut-être déjà protégé.")


def _soften_guarded(findings: list, source: _Source) -> None:
    """Un appel précédé de près par un test d'existence ou de version est
    sans doute déjà écrit pour les deux versions : à vérifier, pas à corriger"""
    for finding in findings:
        if (finding.severity == "a_verifier"
                or finding.rule in (DIRECT_ACCESS_RULE, "override-signature",
                                    "can-load-files")):
            continue
        first = max(1, finding.line - GUARD_LINES)
        if any(_GUARD.search(source.line(number))
               for number in range(first, finding.line + 1)):
            finding.severity = "a_verifier"
            finding.fixable = False
            finding.message = f"{finding.message} {GUARD_NOTE}"


def scan(root, target_api=None, source_api=None, skip_modules=()) -> list:
    """Constats de compatibilité du dossier d'un site, triés par sévérité,
    chemin puis ligne.

    Sans target_api et source_api (résultats de `extract_api`), seules les
    règles fixes s'appliquent. Les modules de skip_modules sont ignorés, comme
    les dossiers vendor/ et node_modules/."""
    root = str(root)
    with_api = target_api is not None and source_api is not None
    target = _Api(target_api) if with_api else None
    origin = _Api(source_api) if with_api else None
    findings = []
    for rel in _files(root, skip_modules):
        try:
            source = _Source(_read(os.path.join(root, *rel.split("/"))),
                             is_tpl=rel.endswith(".tpl"))
        except OSError:
            continue
        fixed = _fixed_findings(rel, source)
        found = [finding for finding, _, _ in fixed]
        if not source.is_tpl:
            found.extend(_meta_keywords_findings(rel, source))
            found.extend(_direct_access_findings(root, rel, source))
        if with_api:
            taken = [(start, end) for _, start, end in fixed]
            for finding, start, end in _api_findings(rel, source, target, origin):
                if not any(start < other_end and other_start < end
                           for other_start, other_end in taken):
                    found.append(finding)
            if rel.startswith("override/") and not source.is_tpl:
                found.extend(_override_findings(rel, source, target, origin))
        _soften_guarded(found, source)
        findings.extend(found)
    _escalate(root, findings)
    findings.sort(key=lambda f: (SEVERITIES.index(f.severity), f.path, f.line, f.rule))
    return findings


# --- Modules natifs ---------------------------------------------------------

_CONFIG_AUTHOR = re.compile(
    r"<author>\s*(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?\s*</author>", re.S | re.I)
_CLASS_AUTHOR = re.compile(r"->author\s*=\s*['\"]([^'\"]*)['\"]")


def _module_author(module_dir: str, name: str) -> str:
    for filename, pattern in (("config.xml", _CONFIG_AUTHOR),
                              (name + ".php", _CLASS_AUTHOR)):
        try:
            found = pattern.search(_read(os.path.join(module_dir, filename)))
        except OSError:
            continue
        if found:
            return found.group(1).strip()
    return ""


def native_modules(root) -> set:
    """Modules du dossier que la mise à jour remplace de toute façon, à
    passer à `scan` dans skip_modules : ceux dont le nom commence par ps_ et
    dont l'auteur déclaré (config.xml, à défaut la classe principale) est
    PrestaShop, et ceux de KNOWN_NATIVE_MODULES."""
    base = os.path.join(str(root), "modules")
    found = set()
    if not os.path.isdir(base):
        return found
    for name in sorted(os.listdir(base)):
        module_dir = os.path.join(base, name)
        if not os.path.isdir(module_dir):
            continue
        if name.lower() in KNOWN_NATIVE_MODULES:
            found.add(name)
        elif (name.lower().startswith("ps_")
              and _module_author(module_dir, name).lower() in NATIVE_AUTHORS):
            found.add(name)
    return found


# --- Corrections ------------------------------------------------------------

def _fix_htaccess(root: str, directory: str, filenames: list) -> int:
    path = os.path.join(root, *directory.split("/"), ".htaccess")
    existing = _read(path) if os.path.isfile(path) else ""
    newline = "\r\n" if "\r\n" in existing else "\n"
    added = ""
    count = 0
    for filename in filenames:
        if htaccess_allows(existing, filename):
            continue
        added += newline + htaccess_block(filename, newline)
        count += 1
    if not count:
        return 0
    if not existing:
        added = added[len(newline):]
    elif not existing.endswith("\n"):
        added = newline + added
    _write(path, existing + added)
    return count


def apply_fixes(root, findings) -> list:
    """Applique les remplacements sûrs (constats « fixable ») et renvoie
    [(chemin, nombre de corrections)]. Un fichier dont la ligne a changé
    depuis l'analyse est laissé tel quel ; encodage et fins de ligne sont
    conservés."""
    root = str(root)
    by_file, by_dir = {}, {}
    for finding in findings:
        if not finding.fixable:
            continue
        if finding.rule == DIRECT_ACCESS_RULE:
            directory, _, filename = finding.path.rpartition("/")
            names = by_dir.setdefault(directory, [])
            if filename not in names:
                names.append(filename)
        elif "fix" in _RULES_BY_ID.get(finding.rule, {}):
            by_file.setdefault(finding.path, set()).add((finding.line, finding.rule))
    done = []
    for rel in sorted(by_file):
        path = os.path.join(root, *rel.split("/"))
        try:
            text = _read(path)
        except OSError:
            continue
        lines = text.split("\n")
        count = 0
        for number, rule in sorted(by_file[rel]):
            if not 1 <= number <= len(lines):
                continue
            pattern, replacement = _RULES_BY_ID[rule]["fix"]
            lines[number - 1], changed = pattern.subn(replacement, lines[number - 1])
            count += changed
        fixed = "\n".join(lines)
        if count and fixed != text:
            _write(path, fixed)
            done.append((rel, count))
    for directory in sorted(by_dir):
        count = _fix_htaccess(root, directory, by_dir[directory])
        if count:
            done.append((f"{directory}/.htaccess", count))
    return done


def summarize(findings) -> list:
    """Décompte par propriétaire, les plus bloqués d'abord :
    [{"owner", "bloquant", "a_corriger", "a_verifier", "fixable"}]"""
    owners = {}
    for finding in findings:
        row = owners.setdefault(finding.owner, {
            "owner": finding.owner, "bloquant": 0, "a_corriger": 0,
            "a_verifier": 0, "fixable": 0})
        row[finding.severity] += 1
        if finding.fixable:
            row["fixable"] += 1
    return sorted(owners.values(), key=lambda row: (
        -row["bloquant"], -row["a_corriger"], -row["a_verifier"], row["owner"]))


# --- Cœur de référence ------------------------------------------------------

_VERSION = re.compile(r"^\d+(?:\.\d+){1,3}(?:-[A-Za-z0-9.]+)?$")


def _complete(path: str) -> bool:
    return all(os.path.isdir(os.path.join(path, name))
               for name in ("classes", "controllers", "src"))


def core_reference(version, cache_dir=None, runner=subprocess.run) -> str:
    """Dossier contenant classes/, controllers/, src/ et modules/ de
    PrestaShop <version>, téléchargé une fois depuis le dépôt officiel puis
    gardé dans ~/.cache/berlioz/prestashop-core/<version>.

    modules/ n'y contient pas les modules natifs (composer les installe) :
    voir `native_modules`."""
    version = str(version).strip()
    if not _VERSION.match(version):
        raise CompatError(f"« {version} » n'est pas un numéro de version de "
                          "PrestaShop (exemple : 9.0.0).")
    cache_dir = os.path.expanduser(str(cache_dir or DEFAULT_CACHE_DIR))
    dest = os.path.join(cache_dir, version)
    if _complete(dest):
        return dest
    partial = f"{dest}.partiel-{os.getpid()}"
    shutil.rmtree(partial, ignore_errors=True)
    os.makedirs(cache_dir, exist_ok=True)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    commands = (
        ["git", "clone", "--quiet", "--depth", "1", "--branch", version,
         "--filter=blob:none", "--sparse", CORE_REPOSITORY, partial],
        ["git", "-C", partial, "sparse-checkout", "set", *CORE_DIRS],
    )
    try:
        for command in commands:
            try:
                done = runner(command, capture_output=True, text=True, env=env,
                              timeout=GIT_TIMEOUT_SECONDS)
            except FileNotFoundError:
                raise CompatError("git est introuvable : installez-le pour "
                                  "télécharger le cœur de PrestaShop.")
            except subprocess.TimeoutExpired:
                raise CompatError(
                    f"Le téléchargement de PrestaShop {version} n'aboutit pas "
                    "(délai dépassé) : vérifiez la connexion et relancez.")
            if done.returncode != 0:
                detail = (getattr(done, "stderr", "") or "").strip().splitlines()
                raise CompatError(
                    f"Impossible de télécharger PrestaShop {version} depuis "
                    f"{CORE_REPOSITORY} : vérifiez le numéro de version et la "
                    "connexion." + (f" ({detail[-1]})" if detail else ""))
        if not _complete(partial):
            raise CompatError(
                f"Le téléchargement de PrestaShop {version} est incomplet "
                "(classes/, controllers/ ou src/ manquant).")
        shutil.rmtree(os.path.join(partial, ".git"), ignore_errors=True)
        shutil.rmtree(dest, ignore_errors=True)
        os.replace(partial, dest)
    finally:
        shutil.rmtree(partial, ignore_errors=True)
    return dest
