"""Initial Stock Intelligence Engine schema (SQLite & PostgreSQL compatible).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-17
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("isin", sa.String(32), nullable=False, server_default=""),
        sa.Column("bse_code", sa.String(32), nullable=False, server_default=""),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("sector", sa.String(64), nullable=False),
        sa.Column("industry", sa.String(128), nullable=False, server_default=""),
        sa.Column("mcap_bucket", sa.String(32), nullable=False, server_default="LARGE"),
        sa.Column("promoter_group", sa.String(128), nullable=False, server_default=""),
        sa.Column("is_bellwether", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("fo_eligible", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("meta_json", sa.Text(), nullable=False, server_default="{}"),
    )
    op.create_index("ix_companies_sector", "companies", ["sector"])

    op.create_table(
        "sectors",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("sensitivities_json", sa.Text(), nullable=False, server_default="{}"),
    )

    op.create_table(
        "edges",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("src_type", sa.String(32), nullable=False),
        sa.Column("src_id", sa.String(128), nullable=False),
        sa.Column("dst_type", sa.String(32), nullable=False),
        sa.Column("dst_id", sa.String(128), nullable=False),
        sa.Column("sign", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("beta", sa.Float(), nullable=False, server_default="0.5"),
        sa.Column("lag_sessions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index("ix_edges_src_type", "edges", ["src_type"])
    op.create_index("ix_edges_src_id", "edges", ["src_id"])
    op.create_index("ix_edges_dst_type", "edges", ["dst_type"])
    op.create_index("ix_edges_dst_id", "edges", ["dst_id"])

    op.create_table(
        "sources",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tier", sa.String(8), nullable=False, server_default="T2"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_ok", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("fail_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("etag", sa.String(256), nullable=True),
        sa.Column("last_modified", sa.String(256), nullable=True),
        sa.Column("avg_lag_seconds", sa.Float(), nullable=False, server_default="0.0"),
    )

    op.create_table(
        "source_cursors",
        sa.Column("source_id", sa.String(64), primary_key=True),
        sa.Column("since_id", sa.String(128), nullable=True),
        sa.Column("daily_reads", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("daily_reset_date", sa.String(16), nullable=False, server_default=""),
        sa.Column("monthly_spend_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("month_key", sa.String(16), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "raw_documents",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("source_id", sa.String(64), nullable=False),
        sa.Column("external_id", sa.String(256), nullable=False),
        sa.Column("url", sa.Text(), nullable=False, server_default=""),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lang", sa.String(16), nullable=False, server_default="en"),
        sa.Column("raw_hash", sa.String(64), nullable=False),
        sa.Column("symbol_hint", sa.String(32), nullable=True),
        sa.Column("cluster_id", sa.String(64), nullable=True),
        sa.UniqueConstraint("source_id", "external_id", name="uq_raw_source_ext"),
    )
    op.create_index("ix_raw_documents_source_id", "raw_documents", ["source_id"])
    op.create_index("ix_raw_documents_published_at", "raw_documents", ["published_at"])
    op.create_index("ix_raw_documents_raw_hash", "raw_documents", ["raw_hash"])
    op.create_index("ix_raw_documents_cluster_id", "raw_documents", ["cluster_id"])

    op.create_table(
        "events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("type", sa.String(64), nullable=False),
        sa.Column("group", sa.String(8), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False, server_default="symbol"),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("sector", sa.String(64), nullable=True),
        sa.Column("direction", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("magnitude", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("fields_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("cluster_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("tier", sa.String(8), nullable=False, server_default="T2"),
        sa.Column("n_sources", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_rumour", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("source_url", sa.Text(), nullable=False, server_default=""),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
        sa.Column("classifier", sa.String(32), nullable=False, server_default="rules"),
        sa.Column("classifier_version", sa.String(32), nullable=False, server_default="1.0.0"),
    )
    op.create_index("ix_events_type", "events", ["type"])
    op.create_index("ix_events_group", "events", ["group"])
    op.create_index("ix_events_symbol", "events", ["symbol"])
    op.create_index("ix_events_sector", "events", ["sector"])
    op.create_index("ix_events_cluster_id", "events", ["cluster_id"])
    op.create_index("ix_events_published_at", "events", ["published_at"])
    op.create_index("ix_events_symbol_published", "events", ["symbol", "published_at"])

    op.create_table(
        "calendar_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("time_ist", sa.String(16), nullable=True),
        sa.Column("scope", sa.String(16), nullable=False, server_default="market"),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("sector", sa.String(64), nullable=True),
        sa.Column("type", sa.String(64), nullable=False),
        sa.Column("importance", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("consensus", sa.Float(), nullable=True),
        sa.Column("previous", sa.Float(), nullable=True),
        sa.Column("actual", sa.Float(), nullable=True),
        sa.Column("source", sa.String(64), nullable=False, server_default=""),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index("ix_calendar_events_date", "calendar_events", ["date"])
    op.create_index("ix_calendar_events_symbol", "calendar_events", ["symbol"])
    op.create_index("ix_calendar_events_type", "calendar_events", ["type"])

    op.create_table(
        "macro_series",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("variable", sa.String(64), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.UniqueConstraint("variable", "ts", name="uq_macro_var_ts"),
    )
    op.create_index("ix_macro_series_variable", "macro_series", ["variable"])
    op.create_index("ix_macro_series_ts", "macro_series", ["ts"])

    op.create_table(
        "macro_zscores",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("variable", sa.String(64), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("delta_1d", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("delta_5d", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("z_1d", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("z_5d", sa.Float(), nullable=False, server_default="0.0"),
    )
    op.create_index("ix_macro_zscores_variable", "macro_zscores", ["variable"])
    op.create_index("ix_macro_zscores_ts", "macro_zscores", ["ts"])

    op.create_table(
        "fundamentals_snapshot",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("period", sa.String(32), nullable=False),
        sa.Column("metrics_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("filed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_fundamentals_snapshot_symbol", "fundamentals_snapshot", ["symbol"])
    op.create_index("ix_fundamentals_snapshot_filed_at", "fundamentals_snapshot", ["filed_at"])

    op.create_table(
        "flow_snapshot",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("delivery_pct", sa.Float(), nullable=True),
        sa.Column("delivery_20d_avg", sa.Float(), nullable=True),
        sa.Column("oi", sa.Float(), nullable=True),
        sa.Column("oi_change_pct", sa.Float(), nullable=True),
        sa.Column("price_change_pct", sa.Float(), nullable=True),
        sa.Column("pcr", sa.Float(), nullable=True),
        sa.Column("fii_net_cr", sa.Float(), nullable=True),
        sa.Column("dii_net_cr", sa.Float(), nullable=True),
        sa.Column("promoter_pledge_pct", sa.Float(), nullable=True),
        sa.Column("extras_json", sa.Text(), nullable=False, server_default="{}"),
        sa.UniqueConstraint("symbol", "date", name="uq_flow_symbol_date"),
    )
    op.create_index("ix_flow_snapshot_symbol", "flow_snapshot", ["symbol"])
    op.create_index("ix_flow_snapshot_date", "flow_snapshot", ["date"])

    op.create_table(
        "scorecards",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("horizon", sa.String(8), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("verdict", sa.String(32), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("json", sa.Text(), nullable=False),
        sa.Column("model_version", sa.String(32), nullable=False, server_default="1.0.0"),
        sa.Column("config_hash", sa.String(32), nullable=False),
    )
    op.create_index("ix_scorecards_symbol", "scorecards", ["symbol"])
    op.create_index("ix_scorecards_horizon", "scorecards", ["horizon"])
    op.create_index("ix_scorecards_as_of", "scorecards", ["as_of"])
    op.create_index("ix_scorecards_sym_hor_asof", "scorecards", ["symbol", "horizon", "as_of"])

    op.create_table(
        "contributions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("scorecard_id", sa.String(64), nullable=False),
        sa.Column("event_id", sa.String(64), nullable=False),
        sa.Column("group", sa.String(8), nullable=False),
        sa.Column("impact", sa.Float(), nullable=False),
        sa.Column("terms_json", sa.Text(), nullable=False, server_default="{}"),
    )
    op.create_index("ix_contributions_scorecard_id", "contributions", ["scorecard_id"])
    op.create_index("ix_contributions_event_id", "contributions", ["event_id"])

    op.create_table(
        "config_versions",
        sa.Column("hash", sa.String(32), primary_key=True),
        sa.Column("yaml_blob", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "backtest_runs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("config_hash", sa.String(32), nullable=False),
        sa.Column("params_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("summary_json", sa.Text(), nullable=False, server_default="{}"),
    )

    op.create_table(
        "backtest_results",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("horizon", sa.String(8), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("forward_return_pct", sa.Float(), nullable=False),
        sa.Column("excess_return_pct", sa.Float(), nullable=False),
    )
    op.create_index("ix_backtest_results_run_id", "backtest_results", ["run_id"])
    op.create_index("ix_backtest_results_symbol", "backtest_results", ["symbol"])


def downgrade() -> None:
    for tbl in (
        "backtest_results",
        "backtest_runs",
        "config_versions",
        "contributions",
        "scorecards",
        "flow_snapshot",
        "fundamentals_snapshot",
        "macro_zscores",
        "macro_series",
        "calendar_events",
        "events",
        "raw_documents",
        "source_cursors",
        "sources",
        "edges",
        "sectors",
        "companies",
    ):
        op.drop_table(tbl)
