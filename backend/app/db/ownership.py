"""Whose private rows a database session may see.

Applications, resumes, answers, history and mail belong to one person. The
rule is applied here, to every ORM statement a session runs, instead of in
each query, so a query written later cannot forget it:

* reads, updates and deletes of a private table get "and it is this
  person's" added;
* a new private row is stamped with the person;
* writing a row that belongs to someone else is refused.

A session acts for the person given to ``act_for``. The programs with no
signed-in person (scheduler, scripts) act for the owner. A session that
serves a web request must be told who is asking; until then it finds no
private rows and may write none.

Core statements on ``Model.__table__`` and text SQL are not covered. Do not
use them on private tables without naming the person.
"""

from __future__ import annotations

from sqlalchemy import (
    Integer,
    event,
    func,
    select,
)
from sqlalchemy.orm import (
    Mapped,
    ORMExecuteState,
    Session,
    mapped_column,
    with_loader_criteria,
)

_PERSON = "ace_acting_for"

_MUST_ASK = "ace_person_required"

# The first account of an installation, used before any account exists
# (local use with sign-in switched off).
FIRST_USER_ID = 1

NOBODY = -1


class PrivateRow:
    """Mixin for a table whose rows belong to one person.

    No foreign key: an installation with sign-in switched off has private
    rows and no account. Removing an account must remove these rows itself.
    """

    user_id: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        index=True,
    )


class NotTheirs(PermissionError):
    """A write reached for another person's row, or named nobody."""


def act_for(session: Session, user_id: int) -> None:
    """Limit this session to one person's private rows.

    A session keeps its person for life: rows already loaded for one person
    must never be handed to another."""

    current = session.info.get(_PERSON)

    if current is not None and current != user_id:
        raise NotTheirs("this session already acts for someone else")

    session.info[_PERSON] = user_id


def require_person(session: Session) -> None:
    """Refuse private rows until ``act_for`` says who is asking."""

    session.info[_MUST_ASK] = True


def owner_id(session: Session) -> int:
    from backend.app.db.models import UserRecord

    with session.no_autoflush:
        found = session.scalar(
            select(UserRecord.id)
            .where(UserRecord.role == "owner")
            .order_by(UserRecord.id)
            .limit(1)
        )

    return FIRST_USER_ID if found is None else found


def people_ids(session: Session) -> list[int]:
    """Everyone background work is done for. Always at least the owner."""

    from backend.app.db.models import UserRecord

    found = session.scalars(
        select(UserRecord.id)
        .where(
            UserRecord.is_active.is_(True),
            UserRecord.role.in_(("owner", "member")),
        )
        .order_by(UserRecord.id)
    ).all()

    return list(found) or [FIRST_USER_ID]


def person(session: Session) -> int:
    """The person this session acts for."""

    found = session.info.get(_PERSON)

    if found is None:
        if session.info.get(_MUST_ASK):
            raise NotTheirs("private rows were asked for without a person")

        # Not remembered: an owner may be created later in this session.
        found = owner_id(session)

    return found


def _theirs(who: int):
    return with_loader_criteria(
        PrivateRow,
        lambda cls: cls.user_id == who,
        include_aliases=True,
    )


def _the_owners():
    """The same limit for a session with no person set: the owner is found
    inside the statement, so background work pays no extra query."""

    from backend.app.db.models import UserRecord

    owner = (
        select(func.coalesce(func.min(UserRecord.id), FIRST_USER_ID))
        .where(UserRecord.role == "owner")
        .scalar_subquery()
    )

    return with_loader_criteria(
        PrivateRow,
        lambda cls: cls.user_id == owner,
        include_aliases=True,
    )


@event.listens_for(Session, "do_orm_execute")
def _only_their_rows(state: ORMExecuteState) -> None:
    if not (state.is_select or state.is_update or state.is_delete):
        return

    if state.is_column_load:
        # Re-reading a row this session already holds.
        return

    info = state.session.info
    who = info.get(_PERSON)

    if who is None and info.get(_MUST_ASK):
        # Matches no row at all.
        who = NOBODY

    state.statement = state.statement.options(
        _the_owners() if who is None else _theirs(who)
    )


@event.listens_for(Session, "before_flush")
def _stamp_and_check(session: Session, _context, _instances) -> None:
    fresh = [row for row in session.new if isinstance(row, PrivateRow)]
    held = [
        row
        for row in (*session.dirty, *session.deleted)
        if isinstance(row, PrivateRow)
    ]

    if not fresh and not held:
        return

    who = person(session)

    for row in fresh:
        if row.user_id is None:
            row.user_id = who

    if any(row.user_id != who for row in (*fresh, *held)):
        raise NotTheirs("this row belongs to someone else")
