"""Market price snapshots, immutable deterministic assessments and a user watchlist."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0017_market_assessments"
down_revision = "0016_ai_history_context"
branch_labels = None
depends_on = None

IMMUTABLE = """
CREATE OR REPLACE FUNCTION market_immutable_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
 RAISE EXCEPTION 'market history is immutable';
END $$;
"""


def upgrade() -> None:
    op.create_table(
        "market_snapshots",
        sa.Column("snapshot_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("provider_id", sa.String(64), nullable=False),
        sa.Column("provider_symbol", sa.String(32), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("series", JSONB, nullable=False),
        sa.Column("series_sha256", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint("series_sha256 ~ '^[a-f0-9]{64}$'", name="ck_market_snapshot_sha"),
        sa.CheckConstraint("jsonb_typeof(series) = 'object'", name="ck_market_snapshot_series"),
    )
    op.create_index(
        "ix_market_snapshot_lookup",
        "market_snapshots",
        ["provider_id", "provider_symbol", "retrieved_at"],
    )
    op.create_table(
        "market_snapshot_bodies",
        sa.Column(
            "snapshot_id",
            UUID(as_uuid=True),
            sa.ForeignKey("market_snapshots.snapshot_id"),
            primary_key=True,
        ),
        sa.Column("ordinal", sa.Integer, primary_key=True),
        sa.Column("url", sa.String(512), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("content", sa.LargeBinary, nullable=False),
        sa.CheckConstraint("ordinal BETWEEN 0 AND 7", name="ck_market_body_ordinal"),
        sa.CheckConstraint("sha256 = encode(sha256(content), 'hex')", name="ck_market_body_sha"),
    )
    op.create_table(
        "market_assessments",
        sa.Column("assessment_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("display_symbol", sa.String(32), nullable=False),
        sa.Column("provider_id", sa.String(64), nullable=False),
        sa.Column(
            "snapshot_id",
            UUID(as_uuid=True),
            sa.ForeignKey("market_snapshots.snapshot_id"),
            nullable=False,
        ),
        sa.Column(
            "benchmark_snapshot_id",
            UUID(as_uuid=True),
            sa.ForeignKey("market_snapshots.snapshot_id"),
            nullable=True,
        ),
        sa.Column("stance", sa.String(16), nullable=False),
        sa.Column("score", sa.Float, nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint(
            "stance IN ('pozytywna','neutralna','negatywna')", name="ck_market_stance"
        ),
        sa.CheckConstraint("score BETWEEN -100 AND 100", name="ck_market_score"),
        sa.CheckConstraint("checksum ~ '^[a-f0-9]{64}$'", name="ck_market_checksum"),
        sa.CheckConstraint("payload->>'checksum' = checksum", name="ck_market_payload_checksum"),
    )
    op.create_index(
        "ix_market_assessment_symbol", "market_assessments", ["display_symbol", "created_at"]
    )
    op.create_table(
        "market_watchlist",
        sa.Column("display_symbol", sa.String(32), primary_key=True),
        sa.Column("query", sa.String(60), nullable=False),
        sa.Column("provider_choice", sa.String(16), nullable=False),
        sa.Column(
            "added_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint(
            "provider_choice IN ('auto','yahoo','tiingo','binance','nbp')",
            name="ck_watch_provider",
        ),
    )
    op.execute(IMMUTABLE)
    for table in ("market_snapshots", "market_snapshot_bodies", "market_assessments"):
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION market_immutable_guard()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION market_immutable_guard()"
        )


def downgrade() -> None:
    op.drop_table("market_watchlist")
    op.drop_table("market_assessments")
    op.drop_table("market_snapshot_bodies")
    op.drop_table("market_snapshots")
    op.execute("DROP FUNCTION IF EXISTS market_immutable_guard()")
