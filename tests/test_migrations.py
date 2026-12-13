from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from conftest import make_settings
from paperbrief.config import PROJECT_ROOT
from paperbrief.db import make_engine
from paperbrief.models import Base

MEMORY_TABLES = {
    "paper_pages",
    "paper_sections",
    "paper_chunks",
    "paper_captions",
    "chunk_embeddings",
    "quote_spans",
    "concepts",
    "concept_relations",
    "concept_quote_links",
    "relation_quote_links",
    "notes",
}


def _cfg(connection) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.attributes["connection"] = connection
    return cfg


def test_migration_matches_models_and_downgrades():
    engine = make_engine(make_settings())
    with engine.connect() as conn:
        command.upgrade(_cfg(conn), "head")
        conn.commit()
        tables = set(inspect(conn).get_table_names())
        assert set(Base.metadata.tables) <= tables
        assert MEMORY_TABLES <= tables
        command.downgrade(_cfg(conn), "base")
        conn.commit()
        assert set(inspect(conn).get_table_names()) <= {"alembic_version"}


def test_private_content_is_scoped_to_papers_that_cascade():
    # Every table that holds paper content must delete with its paper.
    # Link tables reach a paper through concepts or relations, which cascade in turn.
    for name in MEMORY_TABLES - {"notes"}:
        fks = Base.metadata.tables[name].foreign_keys
        parents = {"papers", "concepts", "concept_relations", "paper_chunks", "quote_spans"}
        owning = [f for f in fks if f.column.table.name in parents and f.parent.name != "chunk_id"]
        if name == "chunk_embeddings":
            owning = [f for f in fks if f.column.table.name == "paper_chunks"]
        assert owning and all(f.ondelete == "CASCADE" for f in owning), name


def test_papers_have_owner_and_no_pdf_blob_column():
    cols = Base.metadata.tables["papers"].columns
    assert "owner_user_id" in cols and "pdf_deleted_at" in cols
    for table in Base.metadata.tables.values():
        for col in table.columns:
            assert "blob" not in col.name and col.name not in ("pdf", "pdf_bytes", "file_data")


def test_pipeline_migration_steps_up_and_back_down():
    engine = make_engine(make_settings())
    with engine.connect() as conn:
        cfg = _cfg(conn)
        command.upgrade(cfg, "0001")
        conn.commit()
        before = {c["name"] for c in inspect(conn).get_columns("quote_spans")}
        assert "is_translated" not in before
        command.upgrade(cfg, "0002")
        conn.commit()
        insp = inspect(conn)
        assert "is_translated" in {c["name"] for c in insp.get_columns("quote_spans")}
        assert {"char_start", "char_end"} <= {c["name"] for c in insp.get_columns("paper_chunks")}
        assert {"heading_original", "char_start"} <= {
            c["name"] for c in insp.get_columns("paper_sections")
        }
        assert {"refunded", "stages_done", "attempts"} <= {
            c["name"] for c in insp.get_columns("jobs")
        }
        command.downgrade(cfg, "0001")
        conn.commit()
        insp = inspect(conn)
        assert "is_translated" not in {c["name"] for c in insp.get_columns("quote_spans")}
        assert "stages_done" not in {c["name"] for c in insp.get_columns("jobs")}
        command.downgrade(cfg, "base")
        conn.commit()
