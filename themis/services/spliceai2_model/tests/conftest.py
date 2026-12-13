"""Every test of the SpliceAI2 model service runs in the environment its offline authorizer is read from."""

from __future__ import annotations

import pytest

from themis.services.spliceai2_model.tests import harness


@pytest.fixture(autouse=True)
def _authorizer_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    harness.authorizer_environment(monkeypatch)
