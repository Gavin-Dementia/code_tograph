"""The plugin, the skill and the Python package must agree on name and
version: the skill runs `uvx --from code-tograph==<version>`, so a release
that bumps one but not the others would run the wrong package."""
import json
import re
import tomllib
from pathlib import Path

import code_tograph

REPO = Path(__file__).resolve().parent.parent


def test_versions_agree():
    plugin = json.loads((REPO / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    skill = (REPO / "skills/code-tograph/SKILL.md").read_text(encoding="utf-8")
    pins = set(re.findall(r"code-tograph==([\w.]+)", skill))
    assert plugin["version"] == code_tograph.__version__
    assert pins == {code_tograph.__version__}


def test_names_agree():
    plugin = json.loads((REPO / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    market = json.loads((REPO / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    skill = (REPO / "skills/code-tograph/SKILL.md").read_text(encoding="utf-8")
    assert plugin["name"] == "code-tograph"
    assert [p["name"] for p in market["plugins"]] == ["code-tograph"]
    assert re.search(r"^name: code-tograph$", skill, re.M)
    # PyPI normalizes code_tograph -> code-tograph, which is what uvx --from uses
    assert re.sub(r"[-_.]+", "-", project["name"]).lower() == "code-tograph"
    assert set(project["scripts"]) == {"code-tograph", "code-tograph-query"}
