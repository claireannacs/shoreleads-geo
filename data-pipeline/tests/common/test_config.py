"""config.py must load .env without overriding an already-set shell variable.

Mocks `load_dotenv` and checks how it is called, trusting python-dotenv's own
contract for what "don't override" does.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from unittest.mock import patch

from src.common import config


def test_config_loads_dotenv_without_overriding_shell_env() -> None:
    # Patched at the source: reload() re-imports the name from dotenv.
    with patch("dotenv.load_dotenv") as mock_load_dotenv:
        importlib.reload(config)

    mock_load_dotenv.assert_called_once()
    (called_path,), kwargs = mock_load_dotenv.call_args
    assert called_path == Path(config.__file__).resolve().parents[2] / ".env"
    # python-dotenv defaults override=False (shell env wins); config.py
    # must not pass override=True, which would flip that.
    assert kwargs.get("override", False) is False
