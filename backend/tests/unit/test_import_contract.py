from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]


def _lint_imports(cwd: Path) -> subprocess.CompletedProcess[str]:
    exe = Path(sys.executable).with_name("lint-imports")
    exe_path = str(exe) if exe.exists() else str(exe.with_suffix(".exe"))
    return subprocess.run(  # noqa: S603 - fixed arguments, no user input
        [exe_path], cwd=cwd, capture_output=True, text=True, check=False
    )


def test_real_codebase_satisfies_the_mcp_contract() -> None:
    result = _lint_imports(BACKEND)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "INV-4" in result.stdout


def test_contract_catches_a_violation(tmp_path: Path) -> None:
    """Prove the guard has teeth: a forbidden import must turn the check red."""
    shutil.copy(BACKEND / "pyproject.toml", tmp_path / "pyproject.toml")
    for pkg in (
        "app", "app/mcp_server", "app/db", "app/models", "app/repositories", "app/api",
        "app/api/v1", "app/services",
    ):  # fmt: skip
        (tmp_path / pkg).mkdir(parents=True, exist_ok=True)
        (tmp_path / pkg / "__init__.py").write_text("")
    (tmp_path / "sqlalchemy").mkdir()
    (tmp_path / "sqlalchemy" / "__init__.py").write_text("")
    (tmp_path / "app/mcp_server/tool.py").write_text("from app.db import session\n")
    result = _lint_imports(tmp_path)
    assert result.returncode != 0
    assert "BROKEN" in result.stdout
