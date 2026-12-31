"""Builds the adapters named in the settings."""
from dataclasses import dataclass
from typing import Any

from ..adapters import llm, mailbox, reader, sap, scanner, storage
from ..shared.bus import PostgresBus, ServiceBusBus
from ..shared.config import Settings
from ..shared.db import make_db


@dataclass
class App:
    cfg: Settings
    db: Any
    bus: Any
    storage: Any
    mailbox: Any
    reader: Any
    scanner: Any
    llm: Any
    sap: Any


def build(cfg: Settings) -> App:
    db = make_db(cfg)
    cred = None
    if {cfg.storage, cfg.bus, cfg.mailbox, cfg.llm, cfg.reader} & {"azure", "servicebus", "graph", "foundry", "docintel"}:
        from azure.identity import DefaultAzureCredential
        cred = DefaultAzureCredential()
    layout = (reader.LocalLayout() if cfg.reader == "local" else reader.ImageReader(llm.GenAiLabLlm(cfg, db).read_image) if cfg.reader == "genailab"
              else reader.DocumentIntelligence(cfg.docintel_endpoint, cred))
    return App(
        cfg=cfg, db=db,
        bus=PostgresBus(db, cfg.max_deliveries, cfg.lock_seconds, cfg.outage_hours) if cfg.bus == "postgres"
        else ServiceBusBus(db, cfg.servicebus_namespace, cred, cfg.max_deliveries, cfg.outage_hours),
        storage=storage.LocalStorage(cfg.storage_path) if cfg.storage == "local"
        else storage.BlobStorage(cfg.blob_account_url, cfg.blob_container, cred),
        mailbox=mailbox.FolderMailbox(cfg.mailbox_path) if cfg.mailbox == "folder"
        else mailbox.GraphMailbox(cfg.graph_mailbox, cred, cfg.public_url, cfg.graph_client_state),
        reader=reader.Reader(layout, cfg.soffice_path, cfg.max_pages),
        scanner=scanner.SignatureScanner() if cfg.scanner == "signature" else scanner.ClamAv(cfg.clamav_host, cfg.clamav_port),
        llm=llm.RulesLlm() if cfg.llm == "rules" else llm.GenAiLabLlm(cfg, db) if cfg.llm == "genailab" else llm.FoundryLlm(cfg, cred, db),
        sap=sap.MockSap(db) if cfg.sap == "mock" else sap.S4Hana(cfg),
    )
