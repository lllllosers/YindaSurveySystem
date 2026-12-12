"""Store handover candidates, effective-result history and project closure."""

import sqlalchemy as sa
from alembic import op

revision = "20261212_0217"
down_revision = "20261212_0216"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("online_survey_entries", sa.Column("source_record_uid", sa.String(32)))
    op.add_column("online_survey_entries", sa.Column("revision_base_sha256", sa.String(64)))
    op.create_index("ix_online_survey_entries_source_record_uid", "online_survey_entries", ["source_record_uid"])
    op.add_column("survey_tasks", sa.Column("coverage_json", sa.JSON()))
    op.add_column("projects", sa.Column("report_required", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("projects", sa.Column("archive_json", sa.JSON()))
    op.add_column("projects", sa.Column("reports_json", sa.JSON()))
    op.create_table("handover_runs",
        sa.Column("uid", sa.String(32), primary_key=True),
        sa.Column("unit_uid", sa.String(32), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("database_sha256", sa.String(64), nullable=False),
        sa.Column("media_sha256", sa.String(64)),
        sa.Column("actor_uid", sa.String(32), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("summary_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table("handover_records",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("run_uid", sa.String(32), sa.ForeignKey("handover_runs.uid"), nullable=False),
        sa.Column("source_uid", sa.String(32), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("stage", sa.String(24), nullable=False),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column("action_json", sa.JSON()),
        sa.UniqueConstraint("source_uid", "source_sha256", name="uq_handover_record_version"),
    )
    op.create_index("ix_handover_records_run_uid", "handover_records", ["run_uid"])
    op.create_table("formal_versions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("record_uid", sa.String(32), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("record_uid", "content_sha256", name="uq_formal_version_identity"),
    )
    op.create_index("ix_formal_versions_record_uid", "formal_versions", ["record_uid"])


def downgrade():
    op.execute("LOCK TABLE handover_runs, handover_records, formal_versions, online_survey_entries, survey_tasks, projects IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM handover_runs) OR EXISTS (SELECT 1 FROM formal_versions)
             OR EXISTS (SELECT 1 FROM online_survey_entries WHERE source_record_uid IS NOT NULL)
             OR EXISTS (SELECT 1 FROM survey_tasks WHERE coverage_json IS NOT NULL)
             OR EXISTS (SELECT 1 FROM projects WHERE report_required OR archive_json IS NOT NULL OR reports_json IS NOT NULL)
          THEN RAISE EXCEPTION 'Cannot downgrade while B05-C business data exists'; END IF;
        END $$;
    """)
    op.drop_table("formal_versions")
    op.drop_table("handover_records")
    op.drop_table("handover_runs")
    op.drop_column("projects", "archive_json")
    op.drop_column("projects", "reports_json")
    op.drop_column("projects", "report_required")
    op.drop_column("survey_tasks", "coverage_json")
    op.drop_index("ix_online_survey_entries_source_record_uid", table_name="online_survey_entries")
    op.drop_column("online_survey_entries", "revision_base_sha256")
    op.drop_column("online_survey_entries", "source_record_uid")
