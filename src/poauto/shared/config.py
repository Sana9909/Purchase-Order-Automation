"""Settings come from environment variables prefixed PO_. Secrets reach them as Key Vault references."""
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PO_", env_file=".env", env_file_encoding="utf-8-sig", extra="ignore")

    env: Literal["local", "test", "staging", "production"] = "local"
    database_url: str = "postgresql+psycopg://postgres@127.0.0.1:5432/postgres"
    database_entra_auth: bool = False
    database_app_role: str = ""  # set for the migration job only: the role that the services use
    # Must be false in a staging slot, so that it cannot consume live messages, poll or reply.
    consumers_enabled: bool = True

    bus: Literal["postgres", "servicebus"] = "postgres"
    servicebus_namespace: str = ""
    max_deliveries: int = 6
    lock_seconds: int = 300
    outage_hours: float = 6  # how long a message waits for a dependency that is down
    concurrency: int = 4  # emails handled at once by each service; the SAP adapter always handles one

    storage: Literal["local", "azure"] = "local"
    storage_path: str = ".data/files"
    blob_account_url: str = ""
    blob_container: str = "emails"

    mailbox: Literal["folder", "graph"] = "folder"
    mailbox_path: str = ".data/mailbox"
    graph_mailbox: str = ""
    graph_client_state: str = ""
    public_url: str = ""
    trusted_authserv_id: str = ""
    poll_seconds: int = 60

    llm: Literal["rules", "genailab", "foundry"] = "rules"
    # TCS GenAI Lab. On one computer the key alone switches it on.
    genailab_api_key: SecretStr = SecretStr("")
    genailab_base_url: str = "https://genailab.tcs.in/v1"
    genailab_model: str = "azure/genailab-maas-gpt-4.1-mini"
    foundry_endpoint: str = ""
    foundry_deployment: str = ""
    foundry_input_cost_per_million: float = 0
    foundry_output_cost_per_million: float = 0

    reader: Literal["local", "genailab", "docintel"] = "local"
    docintel_endpoint: str = ""
    soffice_path: str = "soffice"

    scanner: Literal["signature", "clamav"] = "signature"
    clamav_host: str = "clamav"
    clamav_port: int = 3310

    sap: Literal["mock", "s4hana"] = "mock"
    sap_base_url: str = ""
    sap_user: str = ""
    sap_password: str = ""
    sap_order_type: str = "OR"
    sap_sales_org: str = ""
    sap_channel: str = ""
    sap_division: str = ""
    sap_timeout_seconds: float = 60
    sap_min_interval_seconds: float = 0.2
    sap_recheck_seconds: int = 20
    sap_recheck_window_seconds: int = 300
    sap_zero_decimal_fix: bool = False

    auth: Literal["dev", "entra"] = "dev"
    entra_tenant_id: str = ""
    entra_audience: str = ""
    dev_auth_secret: str = "local-development-only-secret-not-for-deployment"

    max_file_bytes: int = 25_000_000
    max_pages: int = 200
    max_archive_depth: int = 1
    max_archive_files: int = 50
    max_replies_per_thread: int = 3
    max_replies_per_sender_day: int = 20
    retention_days: int | None = None
    applicationinsights_connection_string: str = ""

    @model_validator(mode="after")
    def choose_ai(self):
        has_key = bool(self.genailab_api_key.get_secret_value().strip())
        if self.env == "local" and "llm" not in self.model_fields_set and has_key:
            self.llm = "genailab"
            if "reader" not in self.model_fields_set:
                self.reader = "genailab"
        if "genailab" in (self.llm, self.reader) and not has_key:
            raise ValueError("PO_GENAILAB_API_KEY is required to use GenAI Lab")
        return self

    @model_validator(mode="after")
    def refuse_unsafe_deployment(self):
        """A deployed environment must never start on a local stand-in."""
        if self.env not in ("staging", "production"):
            return self
        problems = [
            f"PO_{name.upper()}={getattr(self, name)} is for local use only"
            for name, bad in [("bus", "postgres"), ("storage", "local"), ("mailbox", "folder"), ("llm", "rules"),
                              ("reader", "local"), ("scanner", "signature"), ("auth", "dev")]
            if getattr(self, name) == bad
        ]
        problems += [f"PO_{n.upper()}=genailab is for local use only" for n in ("llm", "reader") if getattr(self, n) == "genailab"]
        if self.env == "production" and self.sap == "mock":
            problems.append("PO_SAP=mock is not allowed in production")
        needed = ["servicebus_namespace", "blob_account_url", "graph_mailbox", "graph_client_state", "public_url",
                  "foundry_endpoint", "foundry_deployment", "docintel_endpoint", "entra_tenant_id", "entra_audience"]
        if self.sap == "s4hana":
            needed += ["sap_base_url", "sap_user", "sap_password", "sap_sales_org", "sap_channel", "sap_division"]
        problems += [f"PO_{n.upper()} is required" for n in needed if not getattr(self, n)]
        if problems:
            raise ValueError("; ".join(problems))
        return self
