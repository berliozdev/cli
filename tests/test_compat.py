"""Analyse de compatibilité avant une mise à jour majeure (berlioz_cli/compat.py)."""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from berlioz_cli import compat  # noqa: E402


def write(root, rel, content):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def rules(findings):
    return [f.rule for f in findings]


def by_rule(findings, rule):
    found = [f for f in findings if f.rule == rule]
    assert found, f"{rule} absent de {rules(findings)}"
    return found[0]


# --- Règles fixes -----------------------------------------------------------

@pytest.mark.parametrize("code, rule, fixed", [
    ("$h = Tools::encrypt($x);", "tools-encrypt", "$h = Tools::hash($x);"),
    ("$u = \\Tools::link_rewrite($n);", "tools-link-rewrite", "$u = \\Tools::str2url($n);"),
    ("Tools::redirectLink($url);", "tools-redirect-link", "Tools::redirect($url);"),
    ("$id = Order::getOrderByCartId((int) $c);", "order-get-order-by-cart-id",
     "$id = Order::getIdByCartId((int) $c);"),
    ("use PrestaShop\\PrestaShop\\Core\\Product\\ProductListingPresenter;",
     "presenter-produit",
     "use PrestaShop\\PrestaShop\\Adapter\\Presenter\\Product\\ProductListingPresenter;"),
    ("$p = new \\PrestaShop\\PrestaShop\\Core\\Product\\ProductPresenter($a);",
     "presenter-produit",
     "$p = new \\PrestaShop\\PrestaShop\\Adapter\\Presenter\\Product\\ProductPresenter($a);"),
    ("$c = 'PrestaShop\\\\PrestaShop\\\\Core\\\\Product\\\\ProductPresenter';",
     "presenter-produit",
     "$c = 'PrestaShop\\\\PrestaShop\\\\Adapter\\\\Presenter\\\\Product\\\\ProductPresenter';"),
    ("use PrestaShop\\PrestaShop\\Adapter\\Order\\OrderPresenter;", "presenter-commande",
     "use PrestaShop\\PrestaShop\\Adapter\\Presenter\\Order\\OrderPresenter;"),
    ("$d = new Dotenv(true);", "dotenv-putenv",
     "$d = (method_exists(Dotenv::class, 'usePutenv') "
     "? (new Dotenv())->usePutenv(true) : new Dotenv(true));"),
    ("(new \\Symfony\\Component\\Dotenv\\Dotenv(true))->load($f);", "dotenv-putenv",
     "((method_exists(\\Symfony\\Component\\Dotenv\\Dotenv::class, 'usePutenv') "
     "? (new \\Symfony\\Component\\Dotenv\\Dotenv())->usePutenv(true) "
     ": new \\Symfony\\Component\\Dotenv\\Dotenv(true)))->load($f);"),
])
def test_regle_corrigeable(tmp_path, code, rule, fixed):
    write(tmp_path, "modules/demo/lib.php", f"<?php\n{code}\n")
    findings = compat.scan(tmp_path)
    assert rules(findings) == [rule]
    finding = findings[0]
    assert (finding.severity, finding.path, finding.line) == ("a_corriger", "modules/demo/lib.php", 2)
    assert finding.fixable and finding.suggestion and finding.owner == "modules/demo"
    assert finding.excerpt == code
    assert compat.apply_fixes(tmp_path, findings) == [("modules/demo/lib.php", 1)]
    assert (tmp_path / "modules/demo/lib.php").read_text() == f"<?php\n{fixed}\n"
    assert compat.scan(tmp_path) == []


@pytest.mark.parametrize("code, rule, severity", [
    ("echo Tools::displayPrice($p, $cur);", "tools-display-price", "a_corriger"),
    ("$v = Tools::stripslashes($v);", "tools-stripslashes", "a_corriger"),
    ("$this->context->controller->addJquery();", "add-jquery", "a_corriger"),
    ("$this->addColorsToProductList($products);", "add-colors-to-product-list", "a_corriger"),
    ("if (!defined('_CAN_LOAD_FILES_')) exit;", "can-load-files", "bloquant"),
])
def test_regle_signalee_sans_correction(tmp_path, code, rule, severity):
    path = write(tmp_path, "themes/montheme/lib.php", f"<?php\n{code}\n")
    findings = compat.scan(tmp_path)
    assert rules(findings) == [rule]
    finding = findings[0]
    assert finding.severity == severity and not finding.fixable
    assert finding.suggestion and finding.owner == "themes/montheme"
    assert compat.apply_fixes(tmp_path, findings) == []
    assert path.read_text() == f"<?php\n{code}\n"


@pytest.mark.parametrize("code", [
    "$h = $tools->encrypt($x);",
    "// $h = Tools::encrypt($x);",
    " * Tools::encrypt($x) est remplacé",
    "# Tools::displayPrice($p);",
    "$h = MyTools::encrypt($x);",
    "$h = Vendor\\Tools::encrypt($x);",
    "$h = Tools::encryptIV($x);",
    "public function addColorsToProductList(&$products)",
    "$jquery = $this->addJqueryUI('ui.datepicker');",
    "use PrestaShop\\PrestaShop\\Adapter\\Presenter\\Product\\ProductPresenter;",
    "use PrestaShop\\PrestaShop\\Core\\Product\\ProductPresenterFactory;",
    "$d = new Dotenv();",
    "$k = $product->meta_keywords;",
    "$label = 'meta_keywords';",
])
def test_faux_amis_ignores(tmp_path, code):
    write(tmp_path, "modules/demo/lib.php", f"<?php\n{code}\n")
    assert compat.scan(tmp_path) == []


def test_gabarit_smarty(tmp_path):
    write(tmp_path, "themes/montheme/templates/prix.tpl",
          "{* {Tools::displayPrice($old)} *}\n"
          "<span>{Tools::displayPrice($product.price)}</span>\n"
          "<p>_CAN_LOAD_FILES_ et addJquery() ne veulent rien dire ici</p>\n")
    findings = compat.scan(tmp_path)
    assert [(f.rule, f.line) for f in findings] == [("tools-display-price", 2)]


def test_dossiers_ignores_et_extrait_coupe(tmp_path):
    bad = "<?php\nTools::encrypt($x);\n"
    write(tmp_path, "modules/demo/vendor/lib/a.php", bad)
    write(tmp_path, "modules/demo/node_modules/b.php", bad)
    write(tmp_path, "modules/ps_natif/ps_natif.php", bad)
    write(tmp_path, "classes/Tools.php", bad)
    write(tmp_path, "modules/demo/long.php",
          "<?php\n    Tools::encrypt('" + "x" * 300 + "');\n")
    findings = compat.scan(tmp_path, skip_modules=["ps_natif"])
    assert [f.path for f in findings] == ["modules/demo/long.php"]
    assert len(findings[0].excerpt) == 160 and findings[0].excerpt.startswith("Tools::encrypt")


@pytest.mark.parametrize("code, severity", [
    ("$sql = 'SELECT pl.name, pl.meta_keywords FROM '._DB_PREFIX_.'product_lang pl';",
     "a_corriger"),
    ("$sql = 'SELECT meta_keywords FROM '._DB_PREFIX_.'monblog_post_lang';", "a_verifier"),
    ("Db::getInstance()->update('category_lang', [\n    'meta_keywords' => pSQL($k),\n]);",
     "a_corriger"),
    ("Db::getInstance()->insert('monblog', [\n    'meta_keywords' => pSQL($k),\n]);",
     "a_verifier"),
])
def test_meta_keywords_dans_une_requete(tmp_path, code, severity):
    write(tmp_path, "modules/demo/sql.php", f"<?php\n{code}\n")
    findings = compat.scan(tmp_path)
    assert rules(findings) == ["meta-keywords"]
    assert findings[0].severity == severity and not findings[0].fixable


def test_meta_keywords_hors_requete(tmp_path):
    write(tmp_path, "modules/demo/form.php",
          "<?php\n$fields = [\n    'meta_keywords' => ['type' => 'text'],\n];\n")
    write(tmp_path, "modules/demo/views/templates/x.tpl", "{$category.meta_keywords}\n")
    assert compat.scan(tmp_path) == []


# --- Fichiers appelés en direct ---------------------------------------------

AJAX = "<?php\nrequire_once dirname(__FILE__) . '/../../config/config.inc.php';\necho 1;\n"


def test_acces_direct_signale_et_corrige(tmp_path):
    write(tmp_path, "modules/demo/ajax.php", AJAX)
    write(tmp_path, "modules/demo/cron/run.php",
          "<?php\ninclude('../../../config/config.inc.php');\n")
    write(tmp_path, "modules/demo/demo.php", "<?php\nclass Demo extends Module {}\n")
    write(tmp_path, "themes/montheme/ajax.php", AJAX)
    findings = compat.scan(tmp_path)
    assert [(f.rule, f.path, f.line, f.severity) for f in findings] == [
        ("acces-direct", "modules/demo/ajax.php", 2, "a_corriger"),
        ("acces-direct", "modules/demo/cron/run.php", 2, "a_corriger"),
    ]
    assert '<Files "ajax.php">' in findings[0].suggestion and "403" in findings[0].message
    assert compat.apply_fixes(tmp_path, findings) == [
        ("modules/demo/.htaccess", 1), ("modules/demo/cron/.htaccess", 1)]
    created = (tmp_path / "modules/demo/.htaccess").read_text()
    assert created.startswith("# Appel direct autorisé")
    assert '<Files "ajax.php">' in created and "Require all granted" in created
    assert compat.scan(tmp_path) == []
    assert compat.apply_fixes(tmp_path, findings) == []
    assert (tmp_path / "modules/demo/.htaccess").read_text() == created


def test_acces_direct_htaccess_complete(tmp_path):
    write(tmp_path, "modules/demo/ajax.php", AJAX)
    write(tmp_path, "modules/demo/autre.php", AJAX)
    write(tmp_path, "modules/demo/.htaccess",
          'Options -Indexes\r\n<Files "autre.php">\r\n  Require all granted\r\n</Files>')
    findings = compat.scan(tmp_path)
    assert [f.path for f in findings] == ["modules/demo/ajax.php"]
    assert compat.apply_fixes(tmp_path, findings) == [("modules/demo/.htaccess", 1)]
    content = (tmp_path / "modules/demo/.htaccess").read_bytes().decode()
    assert content.startswith('Options -Indexes\r\n<Files "autre.php">')
    assert '</Files>\r\n\r\n# Appel direct' in content
    assert '<Files "ajax.php">\r\n' in content and "\n" not in content.replace("\r\n", "")
    assert compat.scan(tmp_path) == []


@pytest.mark.parametrize("htaccess, allowed", [
    ('<Files "ajax.php">\nRequire all granted\n</Files>', True),
    ("<Files ajax.php>\n  Allow from all\n</Files>", True),
    ('<FilesMatch "^(ajax|cron)\\.php$">\n<IfModule mod_authz_core.c>\n'
     "Require all granted\n</IfModule>\n</FilesMatch>", True),
    ('<Files "*.php">\nRequire all granted\n</Files>', True),
    ('<Files "autre.php">\nRequire all granted\n</Files>', False),
    ('<Files "ajax.php">\nRequire all denied\n</Files>', False),
    ("Require all granted\n", False),
])
def test_htaccess_autorise(htaccess, allowed):
    assert compat.htaccess_allows(htaccess, "ajax.php") is allowed


# --- API du cœur ------------------------------------------------------------

TOOLS_8 = """<?php
/**
 * class Fantome { public function absent() {} }
 */
class ToolsCore
{
    const X = 'function piege($a) { }';

    public static function encrypt($passwd)
    {
        $f = function ($x) { return $x; };
        if ($passwd) { return "{$passwd} } function autre("; }
    }

    public static function displayPrice($price, $currency = null, $no_utf8 = false, Context $context = null)
    {
    }

    public static function hash(
        string $passwd,
        array $options = array(1, 2),
        ...$rest
    ): string {
    }

    static function sansVisibilite(&$a, $b = ',') {}
    public function &parReference(?int $a): ?object;
    protected function interne($a) {}
    private static function secret() {}
    // public function commentee() {}
}

abstract class ObjectModelCore
{
    public function save($null_values = false, $auto_date = true) {}
    abstract public function definition(): array;
}
"""


def core(root, name, files):
    for rel, content in files.items():
        write(root, f"{name}/{rel}", content)
    for top in ("classes", "controllers", "src"):
        (root / name / top).mkdir(parents=True, exist_ok=True)
    return compat.extract_api(str(root / name))


def test_extract_api_classes(tmp_path):
    api = core(tmp_path, "8", {
        "classes/Tools.php": TOOLS_8,
        "classes/order/Order.php": "<?php\nclass OrderCore extends ObjectModel\n{\n"
                                   "    public static function getOrderByCartId($id) {}\n}\n",
        "classes/PrestaShopException.php": "<?php\nclass PrestaShopException extends Exception {}\n",
        "classes/Espace.php": "<?php\nnamespace PrestaShop\\Legacy;\nclass Rangee {}\n",
        "classes/vide.php": "",
        "classes/binaire.php": "\xff\xfe<?php class {{{ function (",
        "controllers/front/CategoryController.php":
            "<?php\nclass CategoryControllerCore extends ProductListingFrontController\n{\n"
            "    public function initContent()\n    {\n    }\n}\n",
    })
    classes = api["classes"]
    assert set(classes) == {"Tools", "ObjectModel", "Order", "PrestaShopException",
                            "CategoryController"}
    tools = classes["Tools"]["methods"]
    assert set(tools) == {"encrypt", "displayPrice", "hash", "sansVisibilite", "parReference"}
    assert tools["encrypt"] == {"static": True, "params": 1, "required": 1, "returns": None}
    assert tools["displayPrice"] == {"static": True, "params": 4, "required": 1, "returns": None}
    assert tools["hash"] == {"static": True, "params": 3, "required": 1, "returns": "string"}
    assert tools["sansVisibilite"] == {"static": True, "params": 2, "required": 1, "returns": None}
    assert tools["parReference"] == {"static": False, "params": 1, "required": 1,
                                     "returns": "?object"}
    assert set(classes["Tools"]["protected"]) == {"interne"}
    assert classes["Order"]["extends"] == "ObjectModel"
    assert classes["ObjectModel"]["methods"]["definition"]["returns"] == "array"
    assert classes["CategoryController"]["extends"] == "ProductListingFrontController"
    assert api["src"] == ["PrestaShop\\Legacy\\Rangee"]


def test_extract_api_src(tmp_path):
    api = core(tmp_path, "9", {
        "src/Core/Product/ProductPresenter.php":
            "<?php\n/**\n * class Leurre\n */\nnamespace PrestaShop\\PrestaShop\\Core\\Product;\n\n"
            "final class ProductPresenter\n{\n    public function present() { return Foo::class; }\n}\n",
        "src/Core/Foo/BarInterface.php":
            "<?php\nnamespace PrestaShop\\PrestaShop\\Core\\Foo;\ninterface BarInterface {}\n"
            "trait BazTrait {}\nabstract class AbstractBar {}\n",
        "src/sans-espace.php": "<?php\nclass Globale {}\n",
        "src/vendor/x/Y.php": "<?php\nnamespace V;\nclass Y {}\n",
    })
    assert api == {"classes": {}, "src": [
        "PrestaShop\\PrestaShop\\Core\\Foo\\AbstractBar",
        "PrestaShop\\PrestaShop\\Core\\Foo\\BarInterface",
        "PrestaShop\\PrestaShop\\Core\\Foo\\BazTrait",
        "PrestaShop\\PrestaShop\\Core\\Product\\ProductPresenter",
    ]}


def test_extract_api_dossier_absent(tmp_path):
    assert compat.extract_api(str(tmp_path / "rien")) == {"classes": {}, "src": []}


CORE_8 = {
    "classes/Tools.php":
        "<?php\nclass ToolsCore\n{\n"
        "    public static function encrypt($p) {}\n"
        "    public static function hash($p) {}\n"
        "    public static function getValue($k, $d = false) {}\n"
        "    public static function deplacee() {}\n"
        "    public static function jsonEncode($d) {}\n"
        "    protected static function reservee() {}\n}\n",
    "classes/ObjectModel.php":
        "<?php\nabstract class ObjectModelCore\n{\n    public static function existsInDatabase($id, $t) {}\n}\n",
    "classes/Product.php":
        "<?php\nclass ProductCore extends ObjectModel\n{\n"
        "    public static function getProductName($id) {}\n"
        "    public static function ancienne($id) {}\n}\n",
    "classes/Exotique.php":
        "<?php\nclass ExotiqueCore extends \\Symfony\\Truc\n{\n    public static function perdue() {}\n}\n",
    "classes/Ancienne.php": "<?php\nclass AncienneCore\n{\n    public static function get() {}\n}\n",
    "classes/module/Module.php":
        "<?php\nabstract class ModuleCore\n{\n"
        "    public function get($name) {}\n"
        "    public function install() {}\n"
        "    public function retiree($a) {}\n"
        "    protected function interne($a, $b) {}\n}\n",
    "classes/controller/FrontController.php":
        "<?php\nclass FrontControllerCore\n{\n"
        "    public function initContent() {}\n"
        "    public function init() {}\n"
        "    public function setMedia() {}\n}\n",
    "controllers/front/CategoryController.php":
        "<?php\nclass CategoryControllerCore extends FrontController\n{\n"
        "    public function initContent() {}\n}\n",
    "src/Core/Vieux/Service.php": "<?php\nnamespace PrestaShop\\PrestaShop\\Core\\Vieux;\nclass Service {}\n",
    "src/Core/Stable/Service.php": "<?php\nnamespace PrestaShop\\PrestaShop\\Core\\Stable;\nclass Service {}\n",
    "src/Core/Product/ProductPresenter.php":
        "<?php\nnamespace PrestaShop\\PrestaShop\\Core\\Product;\nclass ProductPresenter {}\n",
}
CORE_9 = {
    "classes/Tools.php":
        "<?php\nclass ToolsCore extends ToolsBase\n{\n"
        "    public static function hash($p) {}\n"
        "    public static function getValue($k, $d = false) {}\n"
        "    private static function jsonEncode($d) {}\n}\n",
    "classes/ToolsBase.php": "<?php\nclass ToolsBaseCore\n{\n    public static function deplacee() {}\n}\n",
    "classes/ObjectModel.php": CORE_8["classes/ObjectModel.php"],
    "classes/Product.php":
        "<?php\nclass ProductCore extends ObjectModel\n{\n    public static function getProductName($id) {}\n}\n",
    "classes/Exotique.php": "<?php\nclass ExotiqueCore extends \\Symfony\\Truc\n{\n}\n",
    "classes/module/Module.php":
        "<?php\nabstract class ModuleCore\n{\n"
        "    public function get(string $name): ?object {}\n"
        "    public function install() {}\n"
        "    protected function interne($a, $b, $c) {}\n}\n",
    "classes/controller/FrontController.php":
        "<?php\nclass FrontControllerCore\n{\n"
        "    public function initContent(): void {}\n"
        "    public function init() {}\n"
        "    public function setMedia(bool $force) {}\n}\n",
    "controllers/front/CategoryController.php":
        "<?php\nclass CategoryControllerCore extends FrontController\n{\n}\n",
    "src/Core/Stable/Service.php": CORE_8["src/Core/Stable/Service.php"],
}


@pytest.fixture
def apis(tmp_path):
    return core(tmp_path, "coeur-8", CORE_8), core(tmp_path, "coeur-9", CORE_9)


def test_methodes_supprimees(tmp_path, apis):
    source, target = apis
    site = tmp_path / "site"
    write(site, "modules/demo/lib.php", "<?php\n"
          "$a = Tools::encrypt($x);\n"                       # règle fixe : pas de doublon
          "$b = Tools::getValue('b') . Tools::hash($x);\n"   # toujours là
          "$c = Tools::deplacee();\n"                        # héritée en cible
          "$d = Tools::jsonEncode($x);\n"                    # devenue privée
          "$e = Product::ancienne(1) . product::Ancienne(2);\n"
          "$f = Product::existsInDatabase(1, 'product');\n"  # héritée des deux côtés
          "$g = Exotique::perdue();\n"                       # parent inconnu : pas de certitude
          "$h = MaClasse::ancienne() . self::ancienne() . parent::encrypt();\n"
          "$i = Tools::reservee() . Tools::inconnue();\n"    # jamais publique au départ
          "// Product::ancienne(3);\n")
    write(site, "themes/montheme/templates/a.tpl", "{Product::ancienne($id)}\n")
    findings = compat.scan(site, target_api=target, source_api=source)
    assert [(f.rule, f.path, f.line) for f in findings] == [
        ("tools-encrypt", "modules/demo/lib.php", 2),
        ("api-methode-supprimee", "modules/demo/lib.php", 5),
        ("api-methode-supprimee", "modules/demo/lib.php", 6),
        ("api-methode-supprimee", "modules/demo/lib.php", 6),
        ("api-methode-supprimee", "themes/montheme/templates/a.tpl", 1),
    ]
    assert "Tools::jsonEncode()" in findings[1].message
    assert "Product::ancienne()" in findings[2].message
    assert all(f.severity == "a_corriger" and not f.fixable for f in findings[1:])
    assert rules(compat.scan(site)) == ["tools-encrypt"]
    assert rules(compat.scan(site, target_api=target)) == ["tools-encrypt"]


def test_classes_supprimees(tmp_path, apis):
    source, target = apis
    site = tmp_path / "site"
    write(site, "modules/demo/lib.php", "<?php\n"
          "use PrestaShop\\PrestaShop\\Core\\Vieux\\Service;\n"
          "use PrestaShop\\PrestaShop\\Core\\Stable\\Service as Stable;\n"
          "use PrestaShop\\PrestaShop\\Core\\Vieux\\Service\\Autre;\n"
          "$a = new Ancienne();\n"
          "$b = \\Ancienne::get() . Ancienne::X;\n"
          "class Mienne extends AncienneCore {}\n"
          "$c = new \\PrestaShop\\PrestaShop\\Core\\Vieux\\Service();\n"
          "$d = 'PrestaShop\\\\PrestaShop\\\\Core\\\\Vieux\\\\Service';\n"
          "$e = new AncienneFactory() . $ancienne->Ancienne . new Mon\\Ancienne();\n"
          "use PrestaShop\\PrestaShop\\Core\\Product\\ProductPresenter;\n")
    findings = compat.scan(site, target_api=target, source_api=source)
    assert [(f.rule, f.line) for f in findings] == [
        ("api-classe-supprimee", 2),
        ("api-classe-supprimee", 5),
        ("api-classe-supprimee", 6),
        ("api-classe-supprimee", 7),
        ("api-classe-supprimee", 8),
        ("api-classe-supprimee", 9),
        ("presenter-produit", 11),
    ]
    assert "PrestaShop\\PrestaShop\\Core\\Vieux\\Service" in findings[0].message
    assert "Ancienne" in findings[1].message


# --- Overrides --------------------------------------------------------------

def test_overrides(tmp_path, apis):
    source, target = apis
    site = tmp_path / "site"
    write(site, "override/controllers/front/CategoryController.php", "<?php\n"
          "class CategoryController extends CategoryControllerCore\n{\n"
          "    public function initContent()\n    {\n        parent::initContent();\n    }\n"
          "    public function init(): void {}\n"
          "    public function setMedia() {}\n"
          "    private function aMoi() {}\n}\n")
    write(site, "override/classes/module/Module.php", "<?php\n"
          "abstract class Module extends ModuleCore\n{\n"
          "    public function get($name) {}\n"
          "    public function install($force) {}\n"       # déjà incompatible en 8
          "    public function retiree($a) {}\n"
          "    protected function interne($a, $b) {}\n"
          "    public function __construct($a, $b, $c) {}\n"
          "    public function nouvelle() {}\n}\n")
    write(site, "override/classes/Tools.php", "<?php\n"
          "class Tools extends ToolsCore\n{\n"
          "    public static function hash($p): string {}\n"
          "    public static function getValue($k, $d = false, $plus = null) {}\n}\n")
    write(site, "override/classes/Inconnue.php",
          "<?php\nclass Inconnue extends InconnueCore\n{\n    public function x() {}\n}\n")
    findings = compat.scan(site, target_api=target, source_api=source)
    assert [(f.path.rsplit("/", 1)[1], f.line) for f in findings] == [
        ("Module.php", 4), ("Module.php", 6), ("Module.php", 7),
        ("CategoryController.php", 4), ("CategoryController.php", 9),
    ]
    assert {f.rule for f in findings} == {"override-signature"}
    assert all(f.severity == "bloquant" and f.owner == "override" and not f.fixable
               for f in findings)
    get, removed, internal, init_content, set_media = findings
    assert "« ?object »" in get.message and "get(…): ?object" in get.suggestion
    assert "compatible avec la 8" in get.suggestion
    assert "n'existe plus" in removed.message
    assert "3 paramètre(s)" in internal.message
    assert "« void »" in init_content.message and "return" in init_content.suggestion
    assert init_content.excerpt == "public function initContent()"
    assert "1 obligatoire(s)" in set_media.message
    assert compat.scan(site) == []


# --- Escalade back-office ---------------------------------------------------

def test_escalade_back_office(tmp_path):
    write(tmp_path, "modules/demo/demo.php", "<?php\nclass Demo extends Module\n{\n"
          "    public function HookDisplayBackOfficeHeader($params)\n    {\n"
          "        return Tools::encrypt('x');\n    }\n"
          "    public function install() { return Tools::getValue('meta_keywords'); }\n}\n")
    write(tmp_path, "modules/demo/classes/lib.php", "<?php\nTools::encrypt($x);\n")
    write(tmp_path, "modules/calme/calme.php", "<?php\nclass Calme extends Module\n{\n"
          "    // public function hookDisplayBackOfficeHeader() {}\n"
          "    public function hookHeader() { Tools::encrypt('x'); }\n}\n")
    findings = compat.scan(tmp_path)
    assert [(f.path, f.severity) for f in findings] == [
        ("modules/demo/demo.php", "bloquant"),
        ("modules/calme/calme.php", "a_corriger"),
        ("modules/demo/classes/lib.php", "a_corriger"),
    ]
    assert "exécuté sur chaque page du back-office" in findings[0].message
    assert findings[0].fixable
    assert "back-office" not in findings[1].message
    assert compat.summarize(findings) == [
        {"owner": "modules/demo", "bloquant": 1, "a_corriger": 1, "a_verifier": 0, "fixable": 2},
        {"owner": "modules/calme", "bloquant": 0, "a_corriger": 1, "a_verifier": 0, "fixable": 1},
    ]
    assert findings[0].as_dict() == {
        "rule": "tools-encrypt", "severity": "bloquant", "path": "modules/demo/demo.php",
        "line": 6, "excerpt": "return Tools::encrypt('x');", "message": findings[0].message,
        "suggestion": findings[0].suggestion, "fixable": True, "owner": "modules/demo"}


# --- Modules natifs ---------------------------------------------------------

def config_xml(author):
    return (f'<?xml version="1.0" encoding="UTF-8" ?>\n<module>\n<name>x</name>\n'
            f"<author><![CDATA[{author}]]></author>\n</module>\n")


def test_modules_natifs(tmp_path):
    write(tmp_path, "modules/ps_mainmenu/config.xml", config_xml("PrestaShop"))
    write(tmp_path, "modules/ps_facetedsearch/config.xml", config_xml("PrestaShop SA"))
    write(tmp_path, "modules/ps_tiers/config.xml", config_xml("Agence Tartempion"))
    write(tmp_path, "modules/ps_sansconfig/ps_sansconfig.php",
          "<?php\nclass Ps_Sansconfig extends Module {\n"
          "  function __construct() { $this->author = 'PrestaShop'; }\n}\n")
    write(tmp_path, "modules/ps_muet/ps_muet.php", "<?php\n")
    write(tmp_path, "modules/monmodule/config.xml", config_xml("PrestaShop"))
    write(tmp_path, "modules/autoupgrade/autoupgrade.php", "<?php\n")
    write(tmp_path, "modules/statsdata/statsdata.php", "<?php\n")
    write(tmp_path, "modules/gsitemap/config.xml", config_xml("PrestaShop"))
    write(tmp_path, "modules/index.php", "<?php\n")
    assert compat.native_modules(tmp_path) == {
        "ps_mainmenu", "ps_facetedsearch", "ps_sansconfig", "autoupgrade",
        "statsdata", "gsitemap"}
    assert compat.native_modules(tmp_path / "ailleurs") == set()

    write(tmp_path, "modules/ps_mainmenu/ps_mainmenu.php", "<?php\nTools::encrypt($x);\n")
    write(tmp_path, "modules/monmodule/monmodule.php", "<?php\nTools::encrypt($x);\n")
    findings = compat.scan(tmp_path, skip_modules=compat.native_modules(tmp_path))
    assert [f.owner for f in findings] == ["modules/monmodule"]


# --- Corrections ------------------------------------------------------------

def test_corrections_fins_de_ligne_et_encodage(tmp_path):
    original = (b"<?php\r\n// caf\xe9 en latin-1\r\n"
                b"$a = Tools::encrypt($x) . Tools::encrypt($y);\r\n"
                b"$b = Tools::displayPrice($p);\r\n"
                b"use PrestaShop\\PrestaShop\\Adapter\\Order\\OrderPresenter;\r\n")
    path = tmp_path / "modules/demo/lib.php"
    path.parent.mkdir(parents=True)
    path.write_bytes(original)
    intact = write(tmp_path, "modules/demo/intact.php", "<?php\n$a = Tools::stripslashes($a);\n")
    stamp = os.stat(intact).st_mtime_ns
    findings = compat.scan(tmp_path)
    assert len(findings) == 5
    assert compat.apply_fixes(tmp_path, findings) == [("modules/demo/lib.php", 3)]
    assert path.read_bytes() == (
        b"<?php\r\n// caf\xe9 en latin-1\r\n"
        b"$a = Tools::hash($x) . Tools::hash($y);\r\n"
        b"$b = Tools::displayPrice($p);\r\n"
        b"use PrestaShop\\PrestaShop\\Adapter\\Presenter\\Order\\OrderPresenter;\r\n")
    assert os.stat(intact).st_mtime_ns == stamp
    assert rules(compat.scan(tmp_path)) == ["tools-stripslashes", "tools-display-price"]
    assert compat.apply_fixes(tmp_path, findings) == []


def test_corrections_fichier_modifie_entre_temps(tmp_path):
    path = write(tmp_path, "modules/demo/lib.php", "<?php\nTools::encrypt($x);\n")
    findings = compat.scan(tmp_path)
    path.write_text("<?php\n\n// déplacé\nTools::encrypt($x);\n")
    assert compat.apply_fixes(tmp_path, findings) == []
    assert "Tools::encrypt" in path.read_text()
    os.remove(path)
    assert compat.apply_fixes(tmp_path, findings) == []


def test_tri_par_severite(tmp_path):
    write(tmp_path, "modules/b/x.php", "<?php\nTools::encrypt($x);\ndefined('_CAN_LOAD_FILES_');\n")
    write(tmp_path, "modules/a/x.php",
          "<?php\n$q = 'SELECT meta_keywords FROM t';\n\nTools::encrypt($x);\nTools::encrypt($y);\n")
    findings = compat.scan(tmp_path)
    assert [(f.severity, f.path, f.line) for f in findings] == [
        ("bloquant", "modules/b/x.php", 3),
        ("a_corriger", "modules/a/x.php", 4),
        ("a_corriger", "modules/a/x.php", 5),
        ("a_corriger", "modules/b/x.php", 2),
        ("a_verifier", "modules/a/x.php", 2),
    ]
    assert [row["owner"] for row in compat.summarize(findings)] == ["modules/b", "modules/a"]
    assert compat.summarize([]) == []


# --- Cœur de référence ------------------------------------------------------

class FakeGit:
    def __init__(self, fail_at=None, incomplete=False, error=None):
        self.calls = []
        self.fail_at = fail_at
        self.incomplete = incomplete
        self.error = error

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        if self.error:
            raise self.error
        if len(self.calls) == self.fail_at:
            return SimpleNamespace(returncode=128, stdout="",
                                   stderr="warning: x\nfatal: Remote branch 99.0.0 not found")
        if command[1] == "clone":
            os.makedirs(os.path.join(command[-1], ".git"))
        else:
            dirs = command[command.index("set") + 1:]
            for name in dirs[:1] if self.incomplete else dirs:
                os.makedirs(os.path.join(command[2], name))
        return SimpleNamespace(returncode=0, stdout="", stderr="")


def test_coeur_de_reference_clone_puis_cache(tmp_path):
    git = FakeGit()
    cache = tmp_path / "cache"
    dest = compat.core_reference("9.0.0", cache_dir=cache, runner=git)
    assert dest == str(cache / "9.0.0")
    assert sorted(os.listdir(dest)) == ["classes", "controllers", "modules", "src"]
    assert os.listdir(cache) == ["9.0.0"]
    clone, sparse = git.calls
    assert clone[:2] == ["git", "clone"] and clone[-2] == compat.CORE_REPOSITORY
    for option in ("--depth", "1", "--branch", "9.0.0", "--filter=blob:none", "--sparse"):
        assert option in clone
    assert sparse[3:] == ["sparse-checkout", "set", "classes", "controllers", "src", "modules"]
    assert compat.core_reference("9.0.0", cache_dir=cache, runner=git) == dest
    assert len(git.calls) == 2
    compat.core_reference("8.2.3", cache_dir=cache, runner=git)
    assert len(git.calls) == 4 and sorted(os.listdir(cache)) == ["8.2.3", "9.0.0"]


def test_coeur_de_reference_cache_incomplet_refait(tmp_path):
    (tmp_path / "9.0.0" / "classes").mkdir(parents=True)
    git = FakeGit()
    dest = compat.core_reference("9.0.0", cache_dir=tmp_path, runner=git)
    assert len(git.calls) == 2 and os.path.isdir(os.path.join(dest, "src"))


@pytest.mark.parametrize("git, message", [
    (FakeGit(fail_at=1), "Impossible de télécharger PrestaShop 99.0.0.*Remote branch"),
    (FakeGit(fail_at=2), "Impossible de télécharger"),
    (FakeGit(incomplete=True), "incomplet"),
    (FakeGit(error=FileNotFoundError("git")), "git est introuvable"),
    (FakeGit(error=compat.subprocess.TimeoutExpired("git", 1)), "délai dépassé"),
])
def test_coeur_de_reference_echec(tmp_path, git, message):
    with pytest.raises(compat.CompatError, match=message):
        compat.core_reference("99.0.0", cache_dir=tmp_path, runner=git)
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize("version", ["", "main", "9.0.0; rm -rf /", "../9.0.0", "--upload-pack=x"])
def test_coeur_de_reference_version_refusee(tmp_path, version):
    git = FakeGit()
    with pytest.raises(compat.CompatError, match="numéro de version"):
        compat.core_reference(version, cache_dir=tmp_path, runner=git)
    assert git.calls == []


# --- Affinages tirés du code réel de Fête en Folie ---------------------------

def test_classe_principale_d_un_module_n_est_pas_un_point_d_entree(tmp_path):
    """axepta.php inclut config.inc.php mais c'est PrestaShop qui le charge :
    ni 403 à craindre, ni blocage du back-office"""
    write(tmp_path, "modules/axepta/axepta.php",
          "<?php\nrequire_once(_PS_CONFIG_DIR_ . '/config.inc.php');\n"
          "class axepta extends PaymentModule {\n"
          "    public function hookDisplayBackOfficeHeader() {}\n}\n")
    write(tmp_path, "modules/axepta/ajax.php",
          "<?php\nrequire_once dirname(__FILE__) . '/../../config/config.inc.php';\n")
    findings = compat.scan(tmp_path)
    assert [(f.rule, f.path, f.severity) for f in findings] == [
        ("acces-direct", "modules/axepta/ajax.php", "a_corriger")]


def test_appel_deja_garde_par_un_test_a_verifier_seulement(tmp_path):
    write(tmp_path, "modules/berliozdev/classes/Sitemap.php",
          "<?php\n$useHash = method_exists('Tools', 'hash');\n"
          "$key = $useHash ? Tools::hash('x') : Tools::encrypt('x');\n")
    write(tmp_path, "modules/dor/dor.php", "<?php\n$key = Tools::encrypt('x');\n")
    findings = {f.path: f for f in compat.scan(tmp_path)}
    guarded = findings["modules/berliozdev/classes/Sitemap.php"]
    assert guarded.severity == "a_verifier" and not guarded.fixable
    assert "peut-être déjà protégé" in guarded.message
    assert findings["modules/dor/dor.php"].severity == "a_corriger"
    # --fix ne touche pas à un appel gardé
    assert compat.apply_fixes(tmp_path, list(findings.values())) == [("modules/dor/dor.php", 1)]
    assert "Tools::encrypt('x')" in (tmp_path / "modules/berliozdev/classes/Sitemap.php").read_text()


def test_methode_heritee_supprimee(tmp_path):
    """$this->l() dans un contrôleur d'administration : la méthode vient de
    AdminController en 8 et n'existe plus en 9"""
    origin = {"classes": {
        "AdminController": {"extends": "Controller", "methods": {},
                            "protected": {"l": {"static": False, "params": 5,
                                                "required": 1, "returns": ""}}},
        "ModuleAdminController": {"extends": "AdminController", "methods": {},
                                  "protected": {}},
        "Controller": {"extends": None, "methods": {}, "protected": {}}}, "src": []}
    target = {"classes": {
        "AdminController": {"extends": "Controller", "methods": {}, "protected": {}},
        "ModuleAdminController": {"extends": "AdminController", "methods": {},
                                  "protected": {}},
        "Controller": {"extends": None, "methods": {}, "protected": {}}}, "src": []}
    admin = tmp_path / "modules" / "demo" / "controllers" / "admin"
    admin.mkdir(parents=True)
    (admin / "AdminDemo.php").write_text(
        "<?php\nclass AdminDemoController extends ModuleAdminController\n{\n"
        "    public function __construct()\n    {\n"
        "        $this->fields = ['id' => ['title' => $this->l('Id')]];\n"
        "        parent::__construct();\n    }\n}\n")
    (admin / "AdminOwn.php").write_text(
        "<?php\nclass AdminOwnController extends ModuleAdminController\n{\n"
        "    protected function l($s) { return $s; }\n"
        "    public function run() { return $this->l('Id'); }\n}\n")
    found = [f for f in compat.scan(str(tmp_path), target, origin)
             if f.rule == "api-methode-supprimee"]
    assert [(f.path, f.line) for f in found] == [
        ("modules/demo/controllers/admin/AdminDemo.php", 6)]
    assert "module->l" in found[0].suggestion
