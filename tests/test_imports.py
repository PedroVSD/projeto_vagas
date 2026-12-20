"""Cada módulo precisa funcionar como porta de entrada, sem depender da ordem dos imports."""

import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "module",
    ["app.scoring", "app.services.ingestion", "app.notifications", "app.sources.registry"],
)
def test_module_imports_alone(module):
    result = subprocess.run([sys.executable, "-c", f"import {module}"], capture_output=True)
    assert result.returncode == 0, result.stderr.decode()[-500:]
