"""Give every private row the person it belongs to.

Revision ID: 0053
Revises: 0052

Every existing private row goes to the owner. No row is removed and no other
column changes. A mark's key becomes person and job, and three "only once"
rules become once per person, so two people may apply to the same job.

PostgreSQL adds a column with a constant default without rewriting the
table, so this is quick even on the large score table. Only the indexes on
the new column are built from the rows.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PRIVATE_TABLES = (
    "application_answers",
    "application_events",
    "career_fact_events",
    "career_facts",
    "extension_answer_memory",
    "external_applications",
    "gmail_messages",
    "history_entries",
    "job_marks",
    "job_resume_scores",
    "resume_assessments",
    "resume_documents",
    "resume_versions",
    "resumes",
)

# table, constraint, the column that was unique on its own
ONCE_PER_PERSON = (
    ("external_applications", "uq_external_applications_match_key", "match_key"),
    ("application_events", "uq_application_events_dedupe", "dedupe_key"),
)


def _owner() -> int:
    found = op.get_bind().execute(
        sa.text("SELECT min(id) FROM users WHERE role = 'owner'")
    ).scalar()

    return 1 if found is None else int(found)


def _one_column_unique(table: str, column: str) -> str:
    """The name the database gave an unnamed unique rule."""

    for rule in sa.inspect(op.get_bind()).get_unique_constraints(table):
        if rule["column_names"] == [column] and rule["name"]:
            return rule["name"]

    raise RuntimeError(f"no unique rule on {table}.{column}")


def _primary_key(table: str) -> str:
    return sa.inspect(op.get_bind()).get_pk_constraint(table)["name"]


def upgrade() -> None:
    owner = _owner()

    for table in PRIVATE_TABLES:
        op.add_column(
            table,
            sa.Column("user_id", sa.Integer(), nullable=False, server_default=str(owner)),
        )
        # The default was only for the rows already here. A new row that
        # names nobody must fail, not land with the owner.
        op.alter_column(table, "user_id", server_default=None)
        op.create_index(f"ix_{table}_user_id", table, ["user_id"])

    op.drop_index("ix_job_marks_user_id", table_name="job_marks")
    op.drop_constraint(_primary_key("job_marks"), "job_marks", type_="primary")
    op.create_primary_key("job_marks_pkey", "job_marks", ["user_id", "job_id"])
    # The old key also answered "who marked this job"; joins still ask that.
    op.create_index("ix_job_marks_job_id", "job_marks", ["job_id"])

    for table, name, column in ONCE_PER_PERSON:
        op.drop_constraint(name, table, type_="unique")
        op.create_unique_constraint(name, table, ["user_id", column])

    op.drop_constraint(
        _one_column_unique("extension_answer_memory", "concept"),
        "extension_answer_memory",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_extension_answer_memory_concept",
        "extension_answer_memory",
        ["user_id", "concept"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    owner = _owner()

    # The older version has one shared pile. Never pour a second person's
    # rows into it.
    for table in PRIVATE_TABLES:
        others = bind.execute(
            sa.text(f"SELECT count(*) FROM {table} WHERE user_id <> :owner"),  # noqa: S608 - fixed names above
            {"owner": owner},
        ).scalar_one()

        if others:
            raise RuntimeError(
                f"{table} holds rows of other people. Export and remove them first."
            )

    op.drop_constraint("uq_extension_answer_memory_concept", "extension_answer_memory", type_="unique")
    op.create_unique_constraint(
        "extension_answer_memory_concept_key", "extension_answer_memory", ["concept"]
    )

    for table, name, column in ONCE_PER_PERSON:
        op.drop_constraint(name, table, type_="unique")
        op.create_unique_constraint(name, table, [column])

    op.drop_index("ix_job_marks_job_id", table_name="job_marks")
    op.drop_constraint("job_marks_pkey", "job_marks", type_="primary")
    op.create_primary_key("job_marks_pkey", "job_marks", ["job_id"])

    for table in PRIVATE_TABLES:
        if table != "job_marks":
            op.drop_index(f"ix_{table}_user_id", table_name=table)
        op.drop_column(table, "user_id")
