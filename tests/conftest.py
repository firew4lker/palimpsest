import os

# Run Qt without a display (CI, headless tests). Must be set before Qt is imported.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from fixtures.make_fixtures import build_all


@pytest.fixture(scope="session")
def pdfs(tmp_path_factory) -> dict:
    """All generated test PDFs, keyed by fixture name."""
    return build_all(tmp_path_factory.mktemp("pdfs"))
