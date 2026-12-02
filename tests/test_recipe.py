"""Recette et vérifications d'un chantier côté commande (berlioz_cli/recipe.py)."""
import base64
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from berlioz_cli import cli, recipe as recipe_module  # noqa: E402


def write(root, rel, content):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def recipe(root, steps):
    write(root, ".berlioz/recipe.json", json.dumps({"steps": steps}))


def test_recette_lue_scripts_joints(tmp_path):
    write(tmp_path, ".berlioz/recipe/10-theme.php", "<?php echo 'thème';")
    recipe(tmp_path, [
        {"name": "Cœur", "core": "9.2.1"},
        {"console": "prestashop:module install ps_mainmenu"},
        {"name": "Thème", "php": "recipe/10-theme.php"},
        {"cache": True},
    ])
    steps = recipe_module.load_recipe(str(tmp_path))
    assert [s["kind"] for s in steps] == ["core", "console", "php", "cache"]
    assert steps[0] == {"name": "Cœur", "kind": "core", "value": "9.2.1"}
    assert base64.b64decode(steps[2]["content_b64"]) == "<?php echo 'thème';".encode()
    assert "value" not in steps[3]
    assert recipe_module.step_label(steps[0]) == "Cœur (cœur 9.2.1)"


@pytest.mark.parametrize("steps, message", [
    ([], "vide ou absente"),
    ([{"name": "x"}], "une seule des clés"),
    ([{"core": "9.2.1", "console": "a:b"}], "une seule des clés"),
    ([{"php": "recipe/absent.php"}], "introuvable"),
    ([{"php": "../app/config/parameters.php"}], "rangé sous .berlioz"),
])
def test_recette_refusee(tmp_path, steps, message):
    recipe(tmp_path, steps)
    with pytest.raises(recipe_module.RecipeError, match=message):
        recipe_module.load_recipe(str(tmp_path))


def test_recette_absente_ou_illisible(tmp_path):
    with pytest.raises(recipe_module.RecipeError, match="Aucune recette"):
        recipe_module.load_recipe(str(tmp_path))
    write(tmp_path, ".berlioz/recipe.json", "{pas du json")
    with pytest.raises(recipe_module.RecipeError, match="pas un JSON valide"):
        recipe_module.load_recipe(str(tmp_path))


def test_verifications_par_defaut_et_lues(tmp_path):
    assert recipe_module.load_checks(str(tmp_path)) == {"pages": [{"url": "/"}], "forbidden": []}
    write(tmp_path, ".berlioz/checks.json", json.dumps(
        {"pages": [{"url": "/panier"}], "forbidden": ["Warning"]}))
    assert recipe_module.load_checks(str(tmp_path))["forbidden"] == ["Warning"]
    write(tmp_path, ".berlioz/checks.json", json.dumps({"pages": [{"url": "panier"}]}))
    with pytest.raises(recipe_module.RecipeError, match="commencer par /"):
        recipe_module.load_checks(str(tmp_path))


def test_controle_des_pages():
    pages = {
        "https://pp.dev/": (200, "<title>Fête en Folie</title>"),
        "https://pp.dev/panier": (500, "<h1>500 Server Error</h1>"),
        "https://pp.dev/zzz": (404, "Page introuvable"),
        "https://pp.dev/cgv": (200, "Fatal error: Uncaught Exception"),
    }
    checks = {"pages": [{"url": "/", "contains": "Fête en Folie"},
                        {"url": "/panier"},
                        {"url": "/zzz", "status": 404},
                        {"url": "/cgv", "contains": ["Conditions"]}],
              "forbidden": []}
    results = recipe_module.run_checks("https://pp.dev", None, checks, fetcher=pages.get)
    assert results[0] == ("/", 200, [])
    assert results[1] == ("/panier", 500, ["statut 500 au lieu de 200",
                                           "« 500 Server Error » présent"])
    assert results[2] == ("/zzz", 404, [])
    assert results[3][2] == ["« Conditions » absent", "« Fatal error » présent"]


class FakeApi:
    def __init__(self, runs):
        self.runs = runs
        self.posted = []

    def post(self, path, body=None, timeout=120):
        self.posted.append((path, body))
        return {"recipe_run": self.runs.pop(0)}

    def get(self, path, **params):
        return {"recipe_run": self.runs.pop(0)}


def _run(status, *states, error=None):
    return {"id": 7, "status": status, "error": error,
            "steps": [{"index": i, "name": "", "kind": "console", "value": f"a:b{i}",
                       "status": s, "output": f"sortie {i}"}
                      for i, s in enumerate(states, start=1)]}


def test_suivi_jusqu_a_l_echec(monkeypatch, capsys):
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    client = FakeApi([
        _run("queued", "pending", "pending"),
        _run("running", "ok", "running"),
        _run("failed", "ok", "failed", error="Étape 2 en échec."),
    ])
    run = cli._follow_run(client, 3, cli._start_recipe(client, 3, [{}, {}], 1))
    assert run["status"] == "failed" and cli._failed_index(run) == 2
    out, err = capsys.readouterr()
    assert out.count("1. a:b1") == 1 and "sortie 1" in out
    assert "ÉCHEC" in err and "sortie 2" in err and "Étape 2 en échec." in err
    assert client.posted == [("/sites/3/recipe/runs", {"steps": [{}, {}], "from_step": 1})]
