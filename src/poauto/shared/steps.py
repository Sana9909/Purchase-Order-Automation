"""Safe-to-repeat steps: a repeat with the same input does nothing the second time."""
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from .models import StepRun, now


def run_step(db: sessionmaker[Session], entity: str, step: str, version: str, compute: Callable[[], Any],
             apply: Callable[[Session, Any], None]) -> bool:
    """compute() may be slow and runs outside any transaction. apply() commits its writes, its events and
    the step's completion together. Returns False when the step was already done."""
    key = {"entity": entity, "step": step, "input_version": version}
    where = [StepRun.entity == entity, StepRun.step == step, StepRun.input_version == version]
    with db.begin() as s:
        s.execute(insert(StepRun).values(**key, attempt=0, status="running").on_conflict_do_nothing())
        row = s.scalars(select(StepRun).where(*where).with_for_update()).one()
        if row.status == "done":
            return False
        row.attempt += 1
        row.status, row.error, row.started_at = "running", None, now()
    try:
        result = compute()
        with db.begin() as s:
            row = s.scalars(select(StepRun).where(*where).with_for_update()).one()
            if row.status == "done":
                return False
            apply(s, result)
            row.status, row.ended_at = "done", now()
        return True
    except Exception as e:
        with db.begin() as s:
            row = s.scalars(select(StepRun).where(*where).with_for_update()).one()
            if row.status != "done":
                row.status, row.ended_at, row.error = "error", now(), type(e).__name__
        raise
