"""Isolamento do material de assinatura em toda a suíte de licenciamento."""
import secrets
from unittest.mock import patch

import pytest
import src.core.licenca as lic


@pytest.fixture(autouse=True)
def assinatura_efemera():
    with patch.object(lic, "_SECRET", secrets.token_bytes(32)):
        yield
