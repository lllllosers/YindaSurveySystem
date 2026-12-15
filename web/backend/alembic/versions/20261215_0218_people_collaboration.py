"""Extend personnel profiles, invitations and internal notifications."""
from alembic import op
import sqlalchemy as sa

revision = "20261215_0218"
down_revision = "20261212_0217"
branch_labels = None
depends_on = None

PROFILE = {"department_uid": 32, "gender": 12, "job_title": 80, "phone": 32,
           "standing_duty": 20, "requested_duty": 20}
INVITE = {"department_uid": 32, "standing_duty": 20, "project_uid": 32,
          "project_role": 24, "project_unit_uid": 32}


def upgrade():
    for name, length in PROFILE.items():
        op.add_column("users", sa.Column(name, sa.String(length)))
    op.create_index("ix_users_department_uid", "users", ["department_uid"])
    for name, length in INVITE.items():
        op.add_column("registration_invites", sa.Column(name, sa.String(length)))
    op.drop_constraint("ck_registration_invites_role", "registration_invites", type_="check")
    op.create_check_constraint("ck_registration_invites_role", "registration_invites",
                               "role IN ('manager','reviewer','viewer','participant')")
    op.create_table(
        "business_notices",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("recipient_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_key", sa.String(160), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("object_uid", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("recipient_id", "event_key", name="uq_business_notice_recipient_event"),
    )
    op.create_index("ix_business_notices_recipient_id", "business_notices", ["recipient_id", "id"])


def downgrade():
    connection = op.get_bind()
    if any(connection.scalar(sa.text(query)) for query in (
        "SELECT EXISTS (SELECT FROM business_notices)",
        "SELECT EXISTS (SELECT FROM registration_invites WHERE role='participant' OR " +
        " OR ".join(f"{name} IS NOT NULL" for name in INVITE) + ")",
        "SELECT EXISTS (SELECT FROM users WHERE " + " OR ".join(f"{name} IS NOT NULL" for name in PROFILE) + ")",
    )):
        raise RuntimeError("人员或消息已有新数据，请使用经核验的升级前安全备份回退。")
    op.drop_table("business_notices")
    op.drop_constraint("ck_registration_invites_role", "registration_invites", type_="check")
    op.create_check_constraint("ck_registration_invites_role", "registration_invites",
                               "role IN ('manager','reviewer','viewer')")
    for name in INVITE:
        op.drop_column("registration_invites", name)
    op.drop_index("ix_users_department_uid", table_name="users")
    for name in PROFILE:
        op.drop_column("users", name)
