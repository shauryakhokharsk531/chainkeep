from __future__ import annotations

import pytest

from chainkeep.catalog import Catalog
from chainkeep.synth import generate_catalog


@pytest.fixture(scope="session")
def synth_catalog() -> Catalog:
    return Catalog(generate_catalog())
