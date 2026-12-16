"""Destructive reset of the explicitly configured disposable integration database.

D118 cannot safely downgrade a populated store back to source-time windows.
Tests that need a fresh schema therefore discard their disposable schema instead
of weakening the production migration's restore requirement. Earlier revision
fixtures still exercise their ordinary Alembic downgrades.
"""

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection
from sqlalchemy import create_engine
from sqlalchemy import text

from rememberstack.spine.settings import load_database_settings


def reset_database(*, config: Config) -> None:
    """Discard test data at D118; otherwise exercise the prior downgrade chain."""
    url = (
        config.get_main_option("sqlalchemy.url")
        or load_database_settings().sqlalchemy_url()
    )
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            if (
                connection.execute(
                    text("SELECT to_regclass('public.alembic_version')")
                ).scalar_one()
                is None
            ):
                return
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one_or_none()
            if (
                revision
                in {
                    "p9_30_0051",
                    "p9_31_0052",
                    "p9_32_0053",
                    "p9_33_0054",
                    "p9_34_0055",
                    "p9_35_0056",
                    "p9_36_0057",
                    "p9_37_0058",
                    "p9_38_0059",
                    "p9_39_0060",
                    "p9_40_0061",
                    "p9_41_0062",
                    "p9_42_0063",
                    "p9_43_0064",
                    "p9_44_0065",
                    "p9_45_0066",
                    "p9_46_0067",
                    "p9_47_0068",
                    "p9_48_0069",
                    "p9_49_0070",
                    "p9_50_0071",
                    "p9_51_0072",
                    "p9_52_0073",
                    "p9_53_0074",
                    "p9_54_0075",
                    "p9_55_0076",
                    "p9_56_0077",
                    "p9_57_0078",
                    "p9_58_0079",
                    "p9_59_0080",
                    "p9_60_0081",
                    "p9_61_0082",
                    "p9_62_0083",
                    "p9_63_0084",
                    "p9_64_0085",
                    "p9_65_0086",
                    "p9_66_0087",
                    "p9_67_0088",
                    "p9_68_0089",
                    "p9_69_0090",
                    "p9_70_0091",
                    "p9_71_0092",
                    "p9_72_0093",
                    "p9_73_0094",
                    "p9_74_0095",
                    "p9_75_0096",
                    "p9_76_0097",
                    "p9_77_0098",
                    "p9_78_0099",
                    "p9_79_0100",
                    "p9_80_0101",
                    "p9_81_0102",
                    "p9_82_0103",
                    "p9_83_0104",
                    "p9_84_0105",
                    "p9_85_0106",
                    "p9_86_0107",
                }
                or connection.execute(
                    text("SELECT to_regclass('public.fact_applications') IS NOT NULL")
                ).scalar_one()
            ):
                connection.execute(text("DROP SCHEMA IF EXISTS memory_v1 CASCADE"))
                connection.execute(
                    text("DROP SCHEMA IF EXISTS rememberstack_graph_internal CASCADE")
                )
                connection.execute(text("DROP EXTENSION IF EXISTS pg_partman CASCADE"))
                connection.execute(text("DROP SCHEMA IF EXISTS partman CASCADE"))
                connection.execute(text("DROP SCHEMA public CASCADE"))
                connection.execute(
                    text("CREATE SCHEMA public AUTHORIZATION pg_database_owner")
                )
                connection.execute(text("GRANT USAGE ON SCHEMA public TO PUBLIC"))
                return
    finally:
        engine.dispose()
    command.downgrade(config=config, revision="base")


def truncate_data(connection: Connection) -> None:
    """Empty every public table but ``alembic_version`` and extension-owned ones.

    Since D182 no data table references ``deployments``, so truncating that one
    row no longer cascades to the corpus; a test that reseeds a deployment
    empties every table instead. pg_partman's configuration tables belong to
    the extension and stay.
    """
    tables = connection.execute(
        text(
            "SELECT string_agg(format('%I.%I', n.nspname, c.relname), ', ')"
            " FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
            " AND NOT c.relispartition AND c.relname <> 'alembic_version'"
            " AND NOT EXISTS (SELECT FROM pg_depend AS d"
            " WHERE d.objid = c.oid AND d.deptype = 'e')"
        )
    ).scalar_one()
    connection.execute(text(f"TRUNCATE TABLE {tables}"))
