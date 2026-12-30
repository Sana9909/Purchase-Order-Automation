from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from .config import Settings
from .models import AppSetting, AuditLog


def make_db(cfg: Settings) -> sessionmaker:
    engine = create_engine(cfg.database_url, pool_pre_ping=True, hide_parameters=True, pool_size=5, max_overflow=10,
                           connect_args={"options": "-c timezone=GMT -c lock_timeout=30000 -c statement_timeout=60000"})
    if cfg.database_entra_auth:
        from azure.identity import DefaultAzureCredential
        cred = DefaultAzureCredential()

        @event.listens_for(engine, "do_connect")
        def token(dialect, rec, cargs, cparams):
            cparams["password"] = cred.get_token("https://ossrdbms-aad.database.windows.net/.default").token
    return sessionmaker(engine, expire_on_commit=False)


DEFAULTS = {
    # shadow: read and compare only, for every customer. live: each customer's rollout applies.
    "mode": "shadow",
    "auto_create_enabled": False,
    "replies_enabled": False,
    "mandatory_po": ["po_number", "ship_to", "currency", "total"],
    "mandatory_po_line": ["sku", "quantity", "unit", "price", "delivery_date"],
    "mandatory_enquiry": [],
    "mandatory_enquiry_line": ["sku", "quantity"],
    # Placeholders until `poauto evaluate` calibrates them on the accuracy test set.
    "confidence_thresholds": {"default": 0.85},
    "price_tolerance_percent": 0.5,
    "range_factor": 3,
    # The gate stays closed until the business sets all three.
    "gate": {"min_pos": None, "min_accuracy": None, "spot_check_percent": None},
    "alerts": {"oldest_waiting_minutes": 60, "sap_error_percent": 20, "daily_ai_cost": 50},
}


def get_setting(s, key: str):
    row = s.get(AppSetting, key)
    return row.value["v"] if row else DEFAULTS[key]


def set_setting(s, key: str, value, actor: str):
    if key not in DEFAULTS:
        raise KeyError(key)
    row = s.get(AppSetting, key)
    before = row.value["v"] if row else DEFAULTS[key]
    if row:
        row.value = {"v": value}
    else:
        s.add(AppSetting(key=key, value={"v": value}))
    s.add(AuditLog(actor=actor, action="setting", entity=f"setting:{key}", detail={"from": before, "to": value}))
