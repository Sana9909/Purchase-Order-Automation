import os
from pathlib import Path

import pytest

os.environ["PO_ENV"] = "test"
ROOT = Path(__file__).resolve().parents[1]

from helpers import Kit  # noqa: E402
from poauto.cli import migrate  # noqa: E402
from poauto.services.app import build  # noqa: E402
from poauto.shared.config import Settings  # noqa: E402
from poauto.shared.models import Base  # noqa: E402


@pytest.fixture(scope="session")
def database_url(worker_id):
    """A fresh database per test process, on one server that is kept between runs because creating it is slow."""
    import psycopg
    base = os.environ.get("PO_TEST_DATABASE_URL")
    if not base:
        import pgserver
        base = pgserver.get_server(ROOT / ".testdb", cleanup_mode=None).get_uri()
    base = base.replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0]
    name = f"test_{worker_id}"
    with psycopg.connect(f"{base}/postgres", autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        c.execute(f"CREATE DATABASE {name}")
    return f"{base}/{name}".replace("postgresql://", "postgresql+psycopg://")


@pytest.fixture(scope="session")
def shared_app(database_url, tmp_path_factory):
    root = tmp_path_factory.mktemp("files")
    app = build(Settings(env="test", database_url=database_url, storage_path=str(root / "store"), mailbox_path=str(root / "mail"),
                         sap_recheck_seconds=0, sap_recheck_window_seconds=60, trusted_authserv_id="mx.us.test", _env_file=None))
    migrate(app.db.kw["bind"])
    return app


@pytest.fixture
def kit(shared_app, tmp_path):
    app = shared_app
    names = [t.name for t in Base.metadata.sorted_tables]
    with app.db.begin() as s:
        c = s.connection()  # DELETE is far quicker than TRUNCATE on nearly empty tables
        c.exec_driver_sql("SET LOCAL session_replication_role = replica")
        for n in names:
            c.exec_driver_sql(f"DELETE FROM {n}")
        c.exec_driver_sql("ALTER SEQUENCE mock_sap_orders_number_seq RESTART")
    from poauto.adapters.mailbox import FolderMailbox
    from poauto.adapters.sap import MockSap
    app.mailbox, app.sap = FolderMailbox(str(tmp_path / "mail")), MockSap(app.db)
    return Kit(app)
