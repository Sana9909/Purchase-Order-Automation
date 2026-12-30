# Sign-in for staff. Roles are given to people or groups under Enterprise applications.
resource "random_uuid" "scope" {}
resource "random_uuid" "role" { for_each = toset(["viewer", "reviewer", "approver", "admin"]) }

resource "azuread_application" "web" {
  display_name     = "Purchase order automation (${var.env})"
  sign_in_audience = "AzureADMyOrg"
  api {
    requested_access_token_version = 2
    oauth2_permission_scope {
      id                         = random_uuid.scope.result
      value                      = "access"
      type                       = "User"
      admin_consent_display_name = "Use purchase order automation"
      admin_consent_description  = "Use purchase order automation as the signed-in user"
      enabled                    = true
    }
  }
  dynamic "app_role" {
    for_each = random_uuid.role
    content {
      id                   = app_role.value.result
      value                = app_role.key
      display_name         = title(app_role.key)
      description          = "Purchase order automation ${app_role.key}"
      allowed_member_types = ["User"]
      enabled              = true
    }
  }
  single_page_application { redirect_uris = ["https://${local.api_host}/"] }
  lifecycle { ignore_changes = [identifier_uris] }
}

resource "azuread_application_identifier_uri" "web" {
  application_id = azuread_application.web.id
  identifier_uri = "api://${azuread_application.web.client_id}"
}

resource "azuread_service_principal" "web" {
  client_id                    = azuread_application.web.client_id
  app_role_assignment_required = true
}

resource "random_password" "graph_state" {
  length  = 48
  special = false
}

locals {
  api_host = "app-${local.name}-api-${random_string.suffix.result}.azurewebsites.net"
  secret   = { for k in ["graph-client-state", "sap-user", "sap-password"] : k => "@Microsoft.KeyVault(VaultName=${azurerm_key_vault.kv.name};SecretName=${k})" }
  db_url   = "postgresql+psycopg://${azurerm_user_assigned_identity.id["app"].name}@${azurerm_postgresql_flexible_server.db.fqdn}:5432/poauto?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt"

  settings = merge({
    PO_ENV                                   = var.env
    PO_DATABASE_URL                          = local.db_url
    PO_DATABASE_ENTRA_AUTH                   = "true"
    PO_BUS                                   = "servicebus"
    PO_SERVICEBUS_NAMESPACE                  = "${azurerm_servicebus_namespace.bus.name}.servicebus.windows.net"
    PO_STORAGE                               = "azure"
    PO_BLOB_ACCOUNT_URL                      = trimsuffix(azurerm_storage_account.files.primary_blob_endpoint, "/")
    PO_MAILBOX                               = "graph"
    PO_GRAPH_MAILBOX                         = var.mailbox
    PO_GRAPH_CLIENT_STATE                    = local.secret["graph-client-state"]
    PO_PUBLIC_URL                            = "https://${local.api_host}"
    PO_TRUSTED_AUTHSERV_ID                   = var.trusted_authserv_id
    PO_LLM                                   = "foundry"
    PO_FOUNDRY_ENDPOINT                      = "https://${azurerm_cognitive_account.foundry.custom_subdomain_name}.openai.azure.com"
    PO_FOUNDRY_DEPLOYMENT                    = azurerm_cognitive_deployment.model.name
    PO_FOUNDRY_INPUT_COST_PER_MILLION        = var.model.input_cost
    PO_FOUNDRY_OUTPUT_COST_PER_MILLION       = var.model.output_cost
    PO_READER                                = "docintel"
    PO_DOCINTEL_ENDPOINT                     = azurerm_cognitive_account.docintel.endpoint
    PO_SCANNER                               = "clamav"
    PO_CLAMAV_HOST                           = "127.0.0.1"
    PO_SAP                                   = var.sap.mode
    PO_SAP_MIN_INTERVAL_SECONDS              = var.sap.min_interval_seconds
    PO_AUTH                                  = "entra"
    PO_ENTRA_TENANT_ID                       = data.azurerm_client_config.me.tenant_id
    PO_ENTRA_AUDIENCE                        = azuread_application.web.client_id
    PO_APPLICATIONINSIGHTS_CONNECTION_STRING = azurerm_application_insights.ai.connection_string
    AZURE_CLIENT_ID                          = azurerm_user_assigned_identity.id["app"].client_id
    WEBSITES_PORT                            = "8080"
    PORT                                     = "8080"
    WEBSITES_CONTAINER_START_TIME_LIMIT      = "600"
    WEBSITES_ENABLE_APP_SERVICE_STORAGE      = "false"
    }, var.sap.mode != "s4hana" ? {} : {
    PO_SAP_BASE_URL   = var.sap.base_url
    PO_SAP_USER       = local.secret["sap-user"]
    PO_SAP_PASSWORD   = local.secret["sap-password"]
    PO_SAP_ORDER_TYPE = var.sap.order_type
    PO_SAP_SALES_ORG  = var.sap.sales_org
    PO_SAP_CHANNEL    = var.sap.channel
    PO_SAP_DIVISION   = var.sap.division
  }, var.retention_days == null ? {} : { PO_RETENTION_DAYS = var.retention_days })

  # These run once only: SAP must see one caller at the agreed pace, and timed jobs must not run twice.
  single = ["sap-adapter", "mail", "reporting"]
  apps   = merge({ api = "api --port 8080" }, { for s in local.services : s => "worker ${replace(s, "-", "_")}" })
}

resource "azurerm_service_plan" "plan" {
  name                     = "asp-${local.name}"
  location                 = var.location
  resource_group_name      = azurerm_resource_group.rg.name
  os_type                  = "Linux"
  sku_name                 = var.plan_sku
  worker_count             = var.zone_redundant ? 3 : 2
  zone_balancing_enabled   = var.zone_redundant
  per_site_scaling_enabled = true
}

resource "azurerm_linux_web_app" "app" {
  for_each                                       = local.apps
  name                                           = each.key == "api" ? trimsuffix(local.api_host, ".azurewebsites.net") : "app-${local.name}-${each.key}-${random_string.suffix.result}"
  location                                       = var.location
  resource_group_name                            = azurerm_resource_group.rg.name
  service_plan_id                                = azurerm_service_plan.plan.id
  https_only                                     = true
  public_network_access_enabled                  = each.key == "api" # the workers have no visitors
  virtual_network_subnet_id                      = azurerm_subnet.apps.id
  key_vault_reference_identity_id                = azurerm_user_assigned_identity.id["app"].id
  ftp_publish_basic_authentication_enabled       = false
  webdeploy_publish_basic_authentication_enabled = false
  app_settings                                   = merge(local.settings, { PO_CONSUMERS_ENABLED = "true" })
  sticky_settings { app_setting_names = ["PO_CONSUMERS_ENABLED"] }
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.id["app"].id]
  }
  site_config {
    always_on                                     = true
    app_command_line                              = each.value
    worker_count                                  = contains(local.single, each.key) ? 1 : 2
    health_check_path                             = each.key == "api" ? "/readyz" : "/"
    health_check_eviction_time_in_min             = 5
    vnet_route_all_enabled                        = true
    http2_enabled                                 = true
    minimum_tls_version                           = "1.2"
    ftps_state                                    = "Disabled"
    container_registry_use_managed_identity       = true
    container_registry_managed_identity_client_id = azurerm_user_assigned_identity.id["app"].client_id
    application_stack {
      docker_image_name   = "poauto:${var.image_tag}"
      docker_registry_url = "https://${azurerm_container_registry.acr.login_server}"
    }
  }
  lifecycle { ignore_changes = [site_config[0].application_stack[0].docker_image_name] } # the pipeline sets it
  depends_on = [azurerm_role_assignment.grant, azurerm_private_endpoint.pe]
}

# A new version starts here first. It reads no mail, takes no messages and sends no replies until the swap.
resource "azurerm_linux_web_app_slot" "staging" {
  for_each                                       = local.apps
  name                                           = "staging"
  app_service_id                                 = azurerm_linux_web_app.app[each.key].id
  https_only                                     = true
  virtual_network_subnet_id                      = azurerm_subnet.apps.id
  key_vault_reference_identity_id                = azurerm_user_assigned_identity.id["app"].id
  ftp_publish_basic_authentication_enabled       = false
  webdeploy_publish_basic_authentication_enabled = false
  app_settings                                   = merge(local.settings, { PO_CONSUMERS_ENABLED = "false" })
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.id["app"].id]
  }
  site_config {
    always_on                                     = true
    app_command_line                              = each.value
    worker_count                                  = 1
    health_check_path                             = each.key == "api" ? "/readyz" : "/"
    health_check_eviction_time_in_min             = 5
    vnet_route_all_enabled                        = true
    minimum_tls_version                           = "1.2"
    ftps_state                                    = "Disabled"
    container_registry_use_managed_identity       = true
    container_registry_managed_identity_client_id = azurerm_user_assigned_identity.id["app"].client_id
    application_stack {
      docker_image_name   = "poauto:${var.image_tag}"
      docker_registry_url = "https://${azurerm_container_registry.acr.login_server}"
    }
  }
  lifecycle { ignore_changes = [site_config[0].application_stack[0].docker_image_name] }
}
