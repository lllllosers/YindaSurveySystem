"""Preserve submitted online survey versions and staged review decisions."""

import sqlalchemy as sa
from alembic import op

revision = "20261212_0216"
down_revision = "20261211_0215"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("office_review_required", sa.Boolean(), server_default=sa.false(), nullable=False))
    for name, length in (
        ("engineering_asset_uid", 32), ("review_stage", 20),
        ("modified_by_user_uid", 32), ("modified_by_username", 80),
        ("submitted_by_user_uid", 32), ("submitted_by_username", 80),
    ):
        op.add_column("online_survey_entries", sa.Column(name, sa.String(length)))
    op.add_column("online_survey_entries", sa.Column(
        "review_cycles_json", sa.JSON(), server_default=sa.text("'[]'"), nullable=False,
    ))
    op.execute("""
        UPDATE online_survey_entries AS entry SET review_stage = 'department'
        FROM projects AS project
        WHERE project.project_uid = entry.project_uid AND project.managed AND entry.status = 'submitted'
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE online_survey_entries, projects IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM online_survey_entries WHERE engineering_asset_uid IS NOT NULL
                    OR review_cycles_json::text <> '[]' OR modified_by_user_uid IS NOT NULL
                    OR submitted_by_user_uid IS NOT NULL)
                OR EXISTS (SELECT 1 FROM projects WHERE office_review_required)
            THEN RAISE EXCEPTION 'Cannot downgrade while B05-B survey data exists';
            END IF;
        END $$;
    """)
    for name in (
        "review_cycles_json", "submitted_by_username", "submitted_by_user_uid",
        "modified_by_username", "modified_by_user_uid", "review_stage", "engineering_asset_uid",
    ):
        op.drop_column("online_survey_entries", name)
    op.drop_column("projects", "office_review_required")
