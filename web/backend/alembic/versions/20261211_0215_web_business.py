"""Add scoped project participation and explicit task handling."""

from alembic import op
import sqlalchemy as sa

revision = "20261211_0215"
down_revision = "20261024_0214"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("managed", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("projects", sa.Column("team_name", sa.String(160)))
    op.add_column("survey_tasks", sa.Column("assignee_user_uid", sa.String(32)))
    op.create_table(
        "business_grants",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_uid", sa.String(32), sa.ForeignKey("users.user_uid"), nullable=False),
        sa.Column("project_id", sa.BigInteger(), sa.ForeignKey("projects.id", ondelete="RESTRICT")),
        sa.Column("role", sa.String(24), nullable=False),
        sa.Column("unit_uid", sa.String(32)),
        sa.Column("granted_by", sa.String(32), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("revoked_by", sa.String(32)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_business_grants_user_project", "business_grants", ["user_uid", "project_id"])
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.create_check_constraint("ck_users_role", "users", "role IN ('admin','manager','reviewer','viewer','participant')")
    op.drop_constraint("ck_survey_tasks_status", "survey_tasks", type_="check")
    op.create_check_constraint(
        "ck_survey_tasks_status", "survey_tasks",
        "status IN ('draft','issued','downloaded','in_progress','result_received','pending_close','closed','cancelled')",
    )


def downgrade() -> None:
    op.execute("LOCK TABLE business_grants, projects, survey_tasks, users IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM business_grants)
                OR EXISTS (SELECT 1 FROM projects WHERE managed OR team_name IS NOT NULL)
                OR EXISTS (SELECT 1 FROM survey_tasks WHERE assignee_user_uid IS NOT NULL
                           OR status IN ('draft','in_progress','pending_close'))
                OR EXISTS (SELECT 1 FROM users WHERE role = 'participant')
            THEN RAISE EXCEPTION 'Cannot downgrade while B05-A business data exists';
            END IF;
        END $$;
    """)
    op.drop_constraint("ck_survey_tasks_status", "survey_tasks", type_="check")
    op.create_check_constraint(
        "ck_survey_tasks_status", "survey_tasks", "status IN ('issued','downloaded','result_received','closed','cancelled')",
    )
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.create_check_constraint("ck_users_role", "users", "role IN ('admin','manager','reviewer','viewer')")
    op.drop_table("business_grants")
    op.drop_column("survey_tasks", "assignee_user_uid")
    op.drop_column("projects", "team_name")
    op.drop_column("projects", "managed")
