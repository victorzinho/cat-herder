from collections.abc import Generator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from cat_herder.store.database import database_session, open_database


@pytest.fixture
def session(tmp_path: Path) -> Generator[Session]:
    with database_session(open_database(tmp_path)) as session:
        yield session
