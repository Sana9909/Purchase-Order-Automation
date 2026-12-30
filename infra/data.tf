# app: used by the services. migrate: changes the database schema, used only by the deployment job.
resource "azurerm_user_assigned_identity" "id" {
  for_each            = toset(["app", "migrate"])
  name                = "id-${local.name}-${each.key}"
  location            = var.location
  resource_group_name = azurerm_resource_group.rg.name
}

resource "azurerm_postgresql_flexible_server" "db" {
  name                          = "psql-${local.name}-${random_string.suffix.result}"
  location                      = var.location
  resource_group_name           = azurerm_resource_group.rg.name
  version                       = "16"
  sku_name                      = var.db_sku
  storage_mb                    = 131072
  auto_grow_enabled             = true
  backup_retention_days         = var.db_backup_days
  geo_redundant_backup_enabled  = var.env == "production"
  public_network_access_enabled = false
  authentication {
    active_directory_auth_enabled = true
    password_auth_enabled         = false
    tenant_id                     = data.azurerm_client_config.me.tenant_id
  }
  dynamic "high_availability" {
    for_each = var.env == "production" ? [1] : []
    content { mode = "ZoneRedundant" }
  }
  maintenance_window {
    day_of_week = 0
    start_hour  = 2
  }
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [zone, high_availability[0].standby_availability_zone]
  }
}

resource "azurerm_postgresql_flexible_server_database" "db" {
  name      = "poauto"
  server_id = azurerm_postgresql_flexible_server.db.id
  lifecycle { prevent_destroy = true }
}

resource "azurerm_postgresql_flexible_server_active_directory_administrator" "migrate" {
  server_name         = azurerm_postgresql_flexible_server.db.name
  resource_group_name = azurerm_resource_group.rg.name
  tenant_id           = data.azurerm_client_config.me.tenant_id
  object_id           = azurerm_user_assigned_identity.id["migrate"].principal_id
  principal_name      = azurerm_user_assigned_identity.id["migrate"].name
  principal_type      = "ServicePrincipal"
}

resource "azurerm_storage_account" "files" {
  name                            = "st${local.flat}${random_string.suffix.result}"
  location                        = var.location
  resource_group_name             = azurerm_resource_group.rg.name
  account_tier                    = "Standard"
  account_replication_type        = var.env == "production" ? "GZRS" : "LRS"
  min_tls_version                 = "TLS1_2"
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  public_network_access_enabled   = false
  blob_properties {
    delete_retention_policy { days = 14 } # add these days to the retention period promised to the client
    container_delete_retention_policy { days = 14 }
  }
  lifecycle { prevent_destroy = true }
}

resource "azurerm_storage_container" "emails" {
  name               = "emails"
  storage_account_id = azurerm_storage_account.files.id
}

resource "azurerm_servicebus_namespace" "bus" {
  name                = "sb-${local.name}-${random_string.suffix.result}"
  location            = var.location
  resource_group_name = azurerm_resource_group.rg.name
  sku                 = "Standard"
  local_auth_enabled  = false
  minimum_tls_version = "1.2"
}

locals {
  services = ["mail", "classification", "attachment", "po-processing", "sap-adapter", "inquiry", "workflow", "reporting"]
}

resource "azurerm_servicebus_queue" "q" {
  for_each                                = toset(local.services)
  name                                    = each.key
  namespace_id                            = azurerm_servicebus_namespace.bus.id
  requires_session                        = true # keeps the order of events within one email
  requires_duplicate_detection            = true
  duplicate_detection_history_time_window = "PT10M"
  lock_duration                           = "PT5M"
  max_delivery_count                      = 50 # the services dead-letter after 6 tries and record it; this is the last resort
  default_message_ttl                     = "P14D"
  dead_lettering_on_message_expiration    = true
}

resource "azurerm_key_vault" "kv" {
  name                          = "kv-${local.name}-${random_string.suffix.result}"
  location                      = var.location
  resource_group_name           = azurerm_resource_group.rg.name
  tenant_id                     = data.azurerm_client_config.me.tenant_id
  sku_name                      = "standard"
  rbac_authorization_enabled    = true
  purge_protection_enabled      = true
  soft_delete_retention_days    = 90
  public_network_access_enabled = false
}

resource "azurerm_cognitive_account" "docintel" {
  name                          = "di-${local.name}-${random_string.suffix.result}"
  location                      = var.location
  resource_group_name           = azurerm_resource_group.rg.name
  kind                          = "FormRecognizer"
  sku_name                      = "S0"
  custom_subdomain_name         = "di-${local.name}-${random_string.suffix.result}"
  local_auth_enabled            = false
  public_network_access_enabled = false
}

resource "azurerm_cognitive_account" "foundry" {
  name                          = "ai-${local.name}-${random_string.suffix.result}"
  location                      = var.location
  resource_group_name           = azurerm_resource_group.rg.name
  kind                          = "AIServices"
  sku_name                      = "S0"
  custom_subdomain_name         = "ai-${local.name}-${random_string.suffix.result}"
  local_auth_enabled            = false
  public_network_access_enabled = false
}

resource "azurerm_cognitive_deployment" "model" {
  name                   = "extract"
  cognitive_account_id   = azurerm_cognitive_account.foundry.id
  version_upgrade_option = "NoAutoUpgrade" # a new model version goes through the accuracy test first
  model {
    format  = "OpenAI"
    name    = var.model.name
    version = var.model.version
  }
  sku {
    name     = var.model.sku
    capacity = var.model.capacity
  }
}

resource "azurerm_container_registry" "acr" {
  name                = "cr${local.flat}${random_string.suffix.result}"
  location            = var.location
  resource_group_name = azurerm_resource_group.rg.name
  sku                 = "Standard"
  admin_enabled       = false
}

locals {
  app_id = azurerm_user_assigned_identity.id["app"].principal_id
  grants = {
    blob     = [azurerm_storage_container.emails.id, "Storage Blob Data Contributor", local.app_id]
    send     = [azurerm_servicebus_namespace.bus.id, "Azure Service Bus Data Sender", local.app_id]
    receive  = [azurerm_servicebus_namespace.bus.id, "Azure Service Bus Data Receiver", local.app_id]
    secrets  = [azurerm_key_vault.kv.id, "Key Vault Secrets User", local.app_id]
    docintel = [azurerm_cognitive_account.docintel.id, "Cognitive Services User", local.app_id]
    model    = [azurerm_cognitive_account.foundry.id, "Cognitive Services OpenAI User", local.app_id]
    pull     = [azurerm_container_registry.acr.id, "AcrPull", local.app_id]
    pull_job = [azurerm_container_registry.acr.id, "AcrPull", azurerm_user_assigned_identity.id["migrate"].principal_id]
    push     = [azurerm_container_registry.acr.id, "AcrPush", var.deployer_object_id]
    deploy   = [azurerm_resource_group.rg.id, "Website Contributor", var.deployer_object_id]
    jobs     = [azurerm_resource_group.rg.id, "Azure Container Instances Contributor Role", var.deployer_object_id]
    job_net  = [azurerm_subnet.jobs.id, "Network Contributor", var.deployer_object_id]
    job_as   = [azurerm_user_assigned_identity.id["migrate"].id, "Managed Identity Operator", var.deployer_object_id]
  }
}

resource "azurerm_role_assignment" "grant" {
  for_each             = local.grants
  scope                = each.value[0]
  role_definition_name = each.value[1]
  principal_id         = each.value[2]
}
