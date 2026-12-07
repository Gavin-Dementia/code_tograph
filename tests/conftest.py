import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def cpp_project(tmp_path: Path) -> Path:
    """Copy of fixtures/cpp_basic with compile_commands.json pointing at it."""
    root = tmp_path / "proj"
    shutil.copytree(FIXTURES / "cpp_basic", root)
    (root / "build").mkdir()
    tmpl = (root / "compile_commands.json.in").read_text()
    (root / "build" / "compile_commands.json").write_text(tmpl.replace("{ROOT}", root.as_posix()))
    return root
