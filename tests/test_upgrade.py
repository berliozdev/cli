"""Montée de version côté commande : écart entre le dossier et une
préproduction mise à jour (divergence, fetch, déploiement partiel), journaux,
diagnose, vérification approfondie et `berlioz upgrade`."""
import base64
import hashlib
import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from berlioz_cli import cli, compat, progress, project  # noqa: E402


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def write(root, rel, content="x"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


@pytest.fixture
def site(tmp_path, monkeypatch):
    write(tmp_path, "index.php", "<?php // accueil")
    write(tmp_path, "classes/Tools.php", "<?php class ToolsCore { public static function encrypt($p) {} }")
    write(tmp_path, "modules/colissimo/colissimo.php", "<?php // 2.0")
    write(tmp_path, "modules/colissimo/ancien.php", "<?php // retiré en 3.0")
    write(tmp_path, "modules/dor/dor.php", "<?php class dor { function a() { return Tools::encrypt('x'); } }")
    project.save_config(tmp_path, {"site_id": 8, "site_url": "https://fete-en-folie.fr",
                                   "site_name": "Fête en Folie"})
    project.init_repository(str(tmp_path), "Référence")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)
    return tmp_path


class Preprod:
    """Faux serveur : fichiers de la préproduction, session, outillage"""

    def __init__(self, files=None, tracked=(), tools=None):
        self.files = dict(files or {})
        self.tracked = list(tracked)
        self.tools = tools or {}
        self.calls = []
        self.token = "jeton"

    def get(self, path, **params):
        self.calls.append(("GET", path, params))
        if "/recipe/runs/" in path:
            return {"recipe_run": self.run}
        if path.endswith("/logs"):
            return {"file": "var/logs/prod.log", "offset": 42,
                    "lines": [{"ts": None, "line": "PHP Fatal error: x"}]}
        raise AssertionError(path)

    def post(self, path, body=None, timeout=120):
        self.calls.append(("POST", path, body))
        if path.endswith("/files/list"):
            return {"files": [{"path": p, "sha256": sha(c)} for p, c in self.files.items()],
                    "missing": [p for p in body["paths"]
                                if not any(f == p or f.startswith(p + "/") for f in self.files)],
                    "tracked": self.tracked}
        if path.endswith("/files/read"):
            return {"files": {p: b64(self.files[p]) for p in body["paths"]}, "skipped": []}
        if path.endswith("/recipe/runs"):
            step = body["steps"][0]
            result = self.tools[step["kind"]]
            self.run = {"id": 7, "status": "succeeded" if result["status"] == "ok" else "failed",
                        "steps": [{"index": 1, "kind": step["kind"], **result}]}
            return {"recipe_run": {**self.run, "status": "running"}}
        if path.endswith("/project"):
            return {"project": {"name": body["name"], "until": "2027-01-08T00:00:00",
                                "user_email": "dev@berlioz.dev"}}
        raise AssertionError(path)


def use(monkeypatch, site, client):
    monkeypatch.setattr(cli, "open_project", lambda: (str(site), project.load_config(str(site)), client))


# ---------------------------------------------------------------------------
# Référence du dossier
# ---------------------------------------------------------------------------
def test_manifeste_porte_l_empreinte_de_la_reference(site):
    write(site, "index.php", "<?php // v2")
    write(site, "neuf.php", "<?php")
    (site / "modules/colissimo/ancien.php").unlink()
    manifest, _, _ = project.build_manifest(str(site))
    assert {m["path"]: (m["sha256"], m["base_sha256"]) for m in manifest} == {
        "index.php": (sha("<?php // v2"), sha("<?php // accueil")),
        "neuf.php": (sha("<?php"), None),
        "modules/colissimo/ancien.php": (None, sha("<?php // retiré en 3.0"))}


def test_adoption_de_fichiers_dans_la_reference(site):
    write(site, "index.php", "<?php // v2")
    write(site, "modules/colissimo/colissimo.php", "<?php // 3.0.5")
    (site / "modules/colissimo/ancien.php").unlink()
    project.adopt_into_base(str(site), ["modules/colissimo/colissimo.php",
                                        "modules/colissimo/ancien.php"], "Rapatriement")
    manifest, _, _ = project.build_manifest(str(site))
    # Seul l'écart du développeur reste à envoyer
    assert [m["path"] for m in manifest] == ["index.php"]
    assert project.base_files(str(site), "modules/colissimo") == \
        ["modules/colissimo/colissimo.php"]


# ---------------------------------------------------------------------------
# Envoi : fichier que la préproduction porte dans une autre version
# ---------------------------------------------------------------------------
class DivergingApi:
    def __init__(self):
        self.pushes = []

    def post(self, path, body=None, timeout=120):
        if path.endswith("/plan"):
            return {"errors": [], "session": None, "deleted": [], "reverted": [],
                    "need": [m["path"] for m in body["manifest"]]}
        self.pushes.append(body)
        diverged = [m["path"] for m in body["manifest"] if m["path"] == "classes/Tools.php"]
        if diverged and not body["accept_diverged"]:
            return {"aborted": True, "errors": [], "need": [], "overwritten": ["index.php"],
                    "diverged": [{"path": p, "preprod_sha256": "9" * 64} for p in diverged]}
        return {"aborted": False, "written": sorted(body["files"]), "deleted": [],
                "reverted": [], "errors": [], "need": [], "conflicts": [],
                "cache_cleared": None, "preprod": None}


def test_fichier_divergent_non_envoye_les_autres_partent(site, capsys):
    write(site, "classes/Tools.php", "<?php // ma retouche de la version 8")
    write(site, "modules/dor/dor.php", "<?php // corrigé")
    client = DivergingApi()
    report, skipped, _ = cli.sync(str(site), {"site_id": 8}, client)
    assert report["written"] == ["modules/dor/dor.php"]
    assert [path for path, _ in skipped] == ["classes/Tools.php"]
    assert "berlioz fetch" in skipped[0][1] and "--force" in skipped[0][1]
    assert report["overwritten"] == ["index.php"]
    assert cli.print_report(report, skipped) is False
    assert "Remplacés sur la préproduction par la mise à jour du cœur" in capsys.readouterr().err


def test_envoi_force(site):
    write(site, "classes/Tools.php", "<?php // voulu")
    client = DivergingApi()
    report, skipped, _ = cli.sync(str(site), {"site_id": 8}, client, force=True)
    assert report["written"] == ["classes/Tools.php"] and skipped == []
    assert client.pushes[0]["accept_diverged"] is True


# ---------------------------------------------------------------------------
# fetch
# ---------------------------------------------------------------------------
def test_fetch_rapatrie_et_fait_reference(site, monkeypatch, capsys):
    write(site, "modules/dor/dor.php", "<?php // mon correctif")
    client = Preprod({"modules/colissimo/colissimo.php": "<?php // 3.0.5",
                      "modules/colissimo/neuf.php": "<?php // arrivé en 3.0",
                      "classes/Tools.php": "<?php // Tools de la 9"})
    use(monkeypatch, site, client)
    cli.cmd_fetch(SimpleNamespace(paths=["modules/colissimo", "classes/Tools.php",
                                         "modules/absent"], force=False))
    assert (site / "modules/colissimo/colissimo.php").read_text() == "<?php // 3.0.5"
    assert (site / "modules/colissimo/neuf.php").exists()
    assert (site / "classes/Tools.php").read_text() == "<?php // Tools de la 9"
    # Retiré par la mise à jour : retiré du dossier
    assert not (site / "modules/colissimo/ancien.php").exists()
    # Rien de rapatrié ne compte comme une modification à envoyer
    manifest, _, _ = project.build_manifest(str(site))
    assert [m["path"] for m in manifest] == ["modules/dor/dor.php"]
    out = capsys.readouterr()
    assert "3 fichier(s) rapatrié(s), 1 retiré(s)" in out.out
    assert "absent de la préproduction : modules/absent" in out.err


def test_fetch_garde_les_modifications_locales_et_la_session(site, monkeypatch, capsys):
    write(site, "modules/colissimo/colissimo.php", "<?php // retouche locale")
    write(site, "modules/colissimo/ancien.php", "<?php // retouché aussi")
    client = Preprod({"modules/colissimo/colissimo.php": "<?php // 3.0.5",
                      "modules/dor/dor.php": "<?php // ma version déjà envoyée"},
                     tracked=["modules/dor/dor.php"])
    use(monkeypatch, site, client)
    cli.cmd_fetch(SimpleNamespace(paths=["modules/colissimo", "modules/dor"], force=False))
    assert (site / "modules/colissimo/colissimo.php").read_text() == "<?php // retouche locale"
    assert (site / "modules/colissimo/ancien.php").exists()
    assert "Tools::encrypt" in (site / "modules/dor/dor.php").read_text()
    err = capsys.readouterr().err
    assert "modules/colissimo/colissimo.php" in err and "--force" in err
    cli.cmd_fetch(SimpleNamespace(paths=["modules/colissimo"], force=True))
    assert (site / "modules/colissimo/colissimo.php").read_text() == "<?php // 3.0.5"
    assert not (site / "modules/colissimo/ancien.php").exists()


def test_fetch_refuse_tout_le_site(site, monkeypatch):
    use(monkeypatch, site, Preprod())
    with pytest.raises(cli.CliError, match="pas tout le site"):
        cli.cmd_fetch(SimpleNamespace(paths=["."], force=False))
    with pytest.raises(cli.CliError, match="hors du dossier"):
        cli.cmd_fetch(SimpleNamespace(paths=["../ailleurs"], force=False))


# ---------------------------------------------------------------------------
# Déploiement partiel
# ---------------------------------------------------------------------------
class DeployApi:
    def __init__(self, session_files, pending=()):
        self.session_files, self.pending, self.deployed = session_files, list(pending), None

    def post(self, path, body=None, timeout=120):
        if path.endswith("/plan"):
            return {"errors": [], "need": self.pending, "deleted": [], "reverted": [],
                    "session": {"files": [{"path": p, "action": "replace"}
                                          for p in self.session_files]}}
        self.deployed = body
        return {"deployment": {"id": 31, "status": "applied", "title": "Bandeau",
                               "error": None}}


def test_deploiement_partiel_n_avance_que_ses_fichiers(site, monkeypatch, capsys):
    write(site, "index.php", "<?php // bandeau, vaut pour la 8")
    write(site, "modules/dor/dor.php", "<?php // correctif pour la 9")
    # Un fichier pas encore envoyé, hors du lot : il ne bloque pas
    client = DeployApi(["index.php", "modules/dor/dor.php"], pending=["classes/Tools.php"])
    use(monkeypatch, site, client)
    cli.cmd_deploy(SimpleNamespace(message="Bandeau", yes=True, only=["index.php"]))
    assert client.deployed == {"message": "Bandeau", "only": ["index.php"]}
    manifest, _, _ = project.build_manifest(str(site))
    assert [m["path"] for m in manifest] == ["modules/dor/dor.php"]
    assert "1 fichier(s)" in capsys.readouterr().out


def test_deploiement_partiel_exige_ses_fichiers_a_jour(site, monkeypatch):
    write(site, "index.php", "<?php // v2")
    use(monkeypatch, site, DeployApi(["index.php"], pending=["index.php"]))
    with pytest.raises(cli.CliError, match="berlioz push"):
        cli.cmd_deploy(SimpleNamespace(message="", yes=True, only=["index.php"]))
    use(monkeypatch, site, DeployApi(["index.php"]))
    with pytest.raises(cli.CliError, match="Aucun fichier modifié ne correspond"):
        cli.cmd_deploy(SimpleNamespace(message="", yes=True, only=["themes/absent"]))


# ---------------------------------------------------------------------------
# Journaux, diagnose, vérification approfondie
# ---------------------------------------------------------------------------
def test_journaux_php(site, monkeypatch, capsys):
    client = Preprod()
    use(monkeypatch, site, client)
    cli.cmd_logs(SimpleNamespace(php=True, app=False, follow=False, lines=20))
    assert client.calls[0][2] == {"source": "php", "lines": 20, "offset": None}
    out = capsys.readouterr().out
    assert "# var/logs/prod.log" in out and "PHP Fatal error: x" in out


def test_diagnose(site, monkeypatch, capsys):
    broken = {"status": "failed", "output": "2 module(s) chargé(s), 1 en échec.\n"
                                            "  dor [actif] — TUE LA REQUÊTE : arrêt silencieux"}
    use(monkeypatch, site, Preprod(tools={"diagnose": broken}))
    with pytest.raises(cli.CliError, match="berlioz logs --php"):
        cli.cmd_diagnose(SimpleNamespace())
    assert "dor [actif] — TUE LA REQUÊTE" in capsys.readouterr().out
    use(monkeypatch, site, Preprod(tools={"diagnose": {"status": "ok", "output": "ok"}}))
    cli.cmd_diagnose(SimpleNamespace())


def _verify_report(front=(), backoffice=(), cart_ok=True, bo_error=None):
    return {"front": {"failures": [{"url": u} for u in front]},
            "endpoints": {"failures": []},
            "backoffice": {"failures": [{"url": u} for u in backoffice], "error": bo_error},
            "cart": [{"name": "Ajout au panier", "ok": cart_ok}]}


def test_verification_approfondie_ne_retient_que_les_nouveaux_echecs(site, monkeypatch, capsys):
    before = {"status": "failed", "output": "Front : 336 page(s)",
              "report": _verify_report(front=["/lien-mort"])}
    use(monkeypatch, site, Preprod(tools={"verify": before}))
    cli._deep_verify(str(site), {"site_id": 8}, cli.open_project()[2], as_baseline=True)
    assert json.loads((site / ".berlioz/verify-baseline.json").read_text())["failing"] == \
        ["front:/lien-mort"]
    # Après la mise à jour : le lien mort d'avant ne compte pas, AdminOrders si
    after = {"status": "failed", "output": "x",
             "report": _verify_report(front=["/lien-mort"], backoffice=["AdminOrders"])}
    use(monkeypatch, site, Preprod(tools={"verify": after}))
    with pytest.raises(cli.CliError) as error:
        cli._deep_verify(str(site), {"site_id": 8}, cli.open_project()[2], as_baseline=False)
    assert "1 nouvel(s) échec(s)" in str(error.value)
    assert "backoffice:AdminOrders" in str(error.value) and "lien-mort" not in str(error.value)
    assert "1 échec(s) existaient déjà" in capsys.readouterr().out
    # Tout corrigé : seul l'échec d'avant reste
    use(monkeypatch, site, Preprod(tools={"verify": before}))
    cli._deep_verify(str(site), {"site_id": 8}, cli.open_project()[2], as_baseline=False)
    assert "aucun nouvel échec" in capsys.readouterr().out


def test_back_office_non_verifie_n_est_pas_un_succes(site, monkeypatch):
    report = {"status": "failed", "output": "x",
              "report": _verify_report(bo_error="connexion au back-office impossible")}
    use(monkeypatch, site, Preprod(tools={"verify": report}))
    with pytest.raises(cli.CliError, match="Back-office non vérifié"):
        cli._deep_verify(str(site), {"site_id": 8}, cli.open_project()[2], False)


# ---------------------------------------------------------------------------
# berlioz upgrade
# ---------------------------------------------------------------------------
@pytest.fixture
def core9(tmp_path_factory, monkeypatch):
    """Cœur cible factice : Tools n'a plus encrypt()"""
    core = tmp_path_factory.mktemp("core9")
    write(core, "classes/Tools.php", "<?php class ToolsCore { public static function hash($p) {} }")
    monkeypatch.setattr(compat, "core_reference", lambda version: str(core))
    return core


PRECHECK = {"status": "ok", "output": "PrestaShop 8.2.8 → 9.2.1 (majeure)\nMise à jour possible.",
            "report": {"usage": {"payment": {}, "carrier": {"colissimo": 87, "dor": 12}}}}


def upgrade_args(**overrides):
    return SimpleNamespace(**{"action": "check", "version": "9.2.1", "fix": False,
                              "all": False, "offline": False, "days": None, **overrides})


def test_upgrade_check_code_et_preproduction(site, core9, monkeypatch, capsys):
    use(monkeypatch, site, Preprod(tools={"precheck": PRECHECK}))
    cli.cmd_upgrade(upgrade_args())
    out = capsys.readouterr().out
    assert "Analyse du code : 1 constat(s)." in out
    # Le module en cause est pesé par les commandes qu'il porte
    assert "modules/dor" in out and "porte 12 commande(s) sur 12 mois (transport)" in out
    assert "1 corrigeable(s) par --fix" in out and "Mise à jour possible." in out
    saved = json.loads((site / ".berlioz/compat-9.2.1.json").read_text())
    assert saved["findings"][0]["rule"] == "tools-encrypt"
    assert saved["preprod"]["usage"]["carrier"]["dor"] == 12


def test_upgrade_check_fix_applique_les_remplacements_surs(site, core9, monkeypatch, capsys):
    use(monkeypatch, site, Preprod())
    cli.cmd_upgrade(upgrade_args(fix=True, offline=True))
    assert "Tools::hash('x')" in (site / "modules/dor/dor.php").read_text()
    out = capsys.readouterr().out
    assert "corrigé     modules/dor/dor.php (1)" in out
    assert "aucune incompatibilité connue trouvée" in out


def test_upgrade_check_bloquant_ou_preproduction_refusee(site, core9, monkeypatch):
    write(site, "modules/dor/classes/Menu.php", "<?php if (!defined('_CAN_LOAD_FILES_')) exit;")
    use(monkeypatch, site, Preprod())
    with pytest.raises(cli.CliError, match="1 constat\\(s\\) bloquant"):
        cli.cmd_upgrade(upgrade_args(offline=True))
    (site / "modules/dor/classes/Menu.php").unlink()
    refused = {"status": "failed", "output": "Mise à jour impossible en l'état : PHP 7.4",
               "report": {}}
    use(monkeypatch, site, Preprod(tools={"precheck": refused}))
    with pytest.raises(cli.CliError, match="ne peut pas être mise à jour"):
        cli.cmd_upgrade(upgrade_args())


def test_modules_de_prestashop_analyses_mais_ranges_a_part(site, core9, monkeypatch, capsys):
    """La mise à jour ne remplace pas tous les modules de PrestaShop : leurs
    constats sont montrés, sans compter comme bloquants du code du site"""
    write(site, "modules/ps_edition_basic/ps_edition_basic.php",
          "<?php if (!defined('_CAN_LOAD_FILES_')) exit;")
    write(site, "modules/ps_edition_basic/config.xml",
          "<module><author><![CDATA[PrestaShop]]></author></module>")
    use(monkeypatch, site, Preprod())
    cli.cmd_upgrade(upgrade_args(offline=True))
    out = capsys.readouterr().out
    assert "modules/ps_edition_basic" in out and "la mise à jour peut le remplacer" in out
    saved = json.loads((site / ".berlioz/compat-9.2.1.json").read_text())
    assert {f["owner"]: f["native"] for f in saved["findings"]} == {
        "modules/ps_edition_basic": True, "modules/dor": False}


def test_upgrade_check_sans_le_coeur_cible(site, monkeypatch, capsys):
    def offline(version):
        raise compat.CompatError("github.com injoignable")
    monkeypatch.setattr(compat, "core_reference", offline)
    use(monkeypatch, site, Preprod())
    cli.cmd_upgrade(upgrade_args(offline=True))
    captured = capsys.readouterr()
    assert "seules les incompatibilités connues" in captured.err
    assert "1 constat(s)" in captured.out


def test_upgrade_init_ouvre_le_chantier_et_pose_la_recette(site, monkeypatch, capsys):
    client = Preprod()
    use(monkeypatch, site, client)
    cli.cmd_upgrade(upgrade_args(action="init"))
    assert client.calls[0][2] == {"days": None, "name": "PrestaShop 9.2.1"}
    assert json.loads((site / ".berlioz/recipe.json").read_text()) == {
        "steps": [{"name": "Cœur en 9.2.1", "core": "9.2.1"}]}
    assert "berlioz verify --baseline" in capsys.readouterr().out
    # Recette existante : jamais écrasée
    (site / ".berlioz/recipe.json").write_text('{"steps": []}')
    cli.cmd_upgrade(upgrade_args(action="init"))
    assert (site / ".berlioz/recipe.json").read_text() == '{"steps": []}'


def test_commandes_au_menu():
    parser = cli.build_parser()
    args = parser.parse_args(["upgrade", "check", "9.2.1", "--fix"])
    assert args.handler is cli.cmd_upgrade and args.fix
    assert parser.parse_args(["deploy", "--only", "themes/x", "a.php"]).only == ["themes/x", "a.php"]
    assert parser.parse_args(["logs", "--php", "-f"]).php
    assert parser.parse_args(["verify", "--deep"]).deep
    assert parser.parse_args(["fetch", "modules/x"]).paths == ["modules/x"]
    assert parser.parse_args(["push", "--force"]).force
    with pytest.raises(SystemExit):
        parser.parse_args(["logs", "--php", "--app"])


def test_suivi_de_recette_survit_a_une_coupure_de_l_api(monkeypatch):
    from berlioz_cli import cli
    from berlioz_cli.api import ApiError
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    answers = [ApiError(502, "Erreur 502 de l'API."), ApiError(0, "API injoignable"),
               {"recipe_run": {"id": 4, "status": "succeeded", "steps": []}}]

    class Client:
        def get(self, path):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
    run = cli._follow_run(Client(), 8, {"id": 4, "status": "running", "steps": []})
    assert run["status"] == "succeeded" and answers == []
