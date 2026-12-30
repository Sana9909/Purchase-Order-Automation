# Plans both environments with Azure mocked: no account is needed and nothing is created.
mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = { tenant_id = "00000000-0000-0000-0000-000000000002" }
  }
}
mock_provider "azuread" {}

variables {
  subscription_id     = "00000000-0000-0000-0000-000000000000"
  location            = "westeurope"
  image_tag           = "test"
  mailbox             = "orders@example.com"
  trusted_authserv_id = "example.com"
  deployer_object_id  = "00000000-0000-0000-0000-000000000001"
  alert_emails        = { oncall = "oncall@example.com" }
  model               = { name = "m", version = "1", sku = "Standard", capacity = 1, input_cost = 1, output_cost = 1 }
}

run "staging" {
  command = plan
  variables {
    env            = "staging"
    sap            = { mode = "mock" }
    zone_redundant = false
  }
  assert {
    condition     = length(azurerm_linux_web_app.app) == 9 && length(azurerm_servicebus_queue.q) == 8
    error_message = "There must be eight services plus the API, and a queue per service."
  }
}

run "production" {
  command = plan
  variables {
    env            = "production"
    retention_days = 365
    sap            = { mode = "s4hana", base_url = "https://sap.example.com", sales_org = "1000", channel = "10", division = "00" }
  }
  assert {
    condition     = alltrue([for s in azurerm_linux_web_app_slot.staging : s.app_settings["PO_CONSUMERS_ENABLED"] == "false"])
    error_message = "A staging slot must not touch live mail or messages."
  }
  assert {
    condition     = alltrue([for a in azurerm_linux_web_app.app : a.app_settings["PO_CONSUMERS_ENABLED"] == "true" && contains(a.sticky_settings[0].app_setting_names, "PO_CONSUMERS_ENABLED")])
    error_message = "The consumer switch must stay with its slot during a swap."
  }
  assert {
    condition     = alltrue([for s in ["sap-adapter", "mail", "reporting"] : azurerm_linux_web_app.app[s].site_config[0].worker_count == 1])
    error_message = "These services must run once only."
  }
  assert {
    condition = !anytrue([azurerm_postgresql_flexible_server.db.public_network_access_enabled, azurerm_key_vault.kv.public_network_access_enabled,
      azurerm_storage_account.files.public_network_access_enabled, azurerm_cognitive_account.foundry.public_network_access_enabled,
    azurerm_cognitive_account.docintel.public_network_access_enabled])
    error_message = "Data, secrets and AI must not be reachable from the internet."
  }
  assert {
    condition     = length(azurerm_postgresql_flexible_server.db.high_availability) == 1 && azurerm_postgresql_flexible_server.db.geo_redundant_backup_enabled
    error_message = "The production database needs a standby and remote backups."
  }
}

run "production_refuses_the_stand_in_sap" {
  command = plan
  variables {
    env = "production"
    sap = { mode = "mock" }
  }
  expect_failures = [var.sap]
}
