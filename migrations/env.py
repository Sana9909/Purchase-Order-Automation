from alembic import context

from poauto.shared.config import Settings
from poauto.shared.db import make_db
from poauto.shared.models import Base

engine = context.config.attributes.get("engine") or make_db(Settings()).kw["bind"]
with engine.connect() as c:
    c.exec_driver_sql("SET statement_timeout = 0")
    c.commit()
    # lock_timeout stays: a migration must fail rather than block live traffic.
    context.configure(connection=c, target_metadata=Base.metadata)
    with context.begin_transaction():
        c.exec_driver_sql("SELECT pg_advisory_xact_lock(727274)")
        context.run_migrations()
    c.commit()
