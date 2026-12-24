"""Dependencies shared by every router."""

from collections.abc import Iterator

from sqlalchemy.orm import Session

from backend.app.db.ownership import require_person
from backend.app.db.session import SessionLocal


def get_session() -> Iterator[Session]:
    """Provide one request-scoped session.

    It sees no private rows until sign-in says whose request this is."""

    with SessionLocal() as session:
        require_person(session)
        yield session
