resource "azurerm_log_analytics_workspace" "logs" {
  name                = "log-${local.name}"
  location            = var.location
  resource_group_name = azurerm_resource_group.rg.name
  sku                 = "PerGB2018"
  retention_in_days   = 90
}

resource "azurerm_application_insights" "ai" {
  name                = "appi-${local.name}"
  location            = var.location
  resource_group_name = azurerm_resource_group.rg.name
  workspace_id        = azurerm_log_analytics_workspace.logs.id
  application_type    = "other"
}

resource "azurerm_monitor_action_group" "oncall" {
  name                = "ag-${local.name}-oncall"
  resource_group_name = azurerm_resource_group.rg.name
  short_name          = "po-oncall"
  dynamic "email_receiver" {
    for_each = var.alert_emails
    content {
      name          = email_receiver.key
      email_address = email_receiver.value
    }
  }
}

# The services write "ALERT <code>". docs/runbooks.md has one section per code.
locals {
  critical = "(\"dead_letter\", \"dead_letters_open\", \"wrong_order\", \"mailbox_subscription\", \"sap_unavailable\", \"sap_error_rate\", \"oldest_waiting\", \"dependency_unavailable\", \"job_failed\")"
  rules = {
    critical = { severity = 1, every = "PT5M", window = "PT5M", filter = "code in ${local.critical}" }
    warning  = { severity = 3, every = "PT1H", window = "PT1H", filter = "code !in ${local.critical}" }
  }
}

resource "azurerm_monitor_scheduled_query_rules_alert_v2" "app" {
  for_each                         = local.rules
  name                             = "alert-${local.name}-${each.key}"
  location                         = var.location
  resource_group_name              = azurerm_resource_group.rg.name
  scopes                           = [azurerm_log_analytics_workspace.logs.id]
  severity                         = each.value.severity
  evaluation_frequency             = each.value.every
  window_duration                  = each.value.window
  auto_mitigation_enabled          = true
  skip_query_validation            = true # the log table is empty until the apps first start
  workspace_alerts_storage_enabled = false
  criteria {
    query                   = "AppTraces | where Message startswith \"ALERT \" | extend code = tostring(split(Message, \" \")[1]) | where ${each.value.filter}"
    time_aggregation_method = "Count"
    operator                = "GreaterThan"
    threshold               = 0
    dimension {
      name     = "code"
      operator = "Include"
      values   = ["*"]
    }
  }
  action { action_groups = [azurerm_monitor_action_group.oncall.id] }
}

# Catches a service that is too broken to report its own trouble.
resource "azurerm_monitor_scheduled_query_rules_alert_v2" "silent" {
  name                    = "alert-${local.name}-silent"
  location                = var.location
  resource_group_name     = azurerm_resource_group.rg.name
  scopes                  = [azurerm_log_analytics_workspace.logs.id]
  severity                = 1
  evaluation_frequency    = "PT5M"
  window_duration         = "PT15M"
  auto_mitigation_enabled = true
  skip_query_validation   = true # the log table is empty until the apps first start
  criteria {
    query                   = "AppTraces | where Message == \"heartbeat\""
    time_aggregation_method = "Count"
    operator                = "LessThan"
    threshold               = 1
  }
  action { action_groups = [azurerm_monitor_action_group.oncall.id] }
}

resource "azurerm_monitor_metric_alert" "bus" {
  for_each            = { DeadletteredMessages = 0, ActiveMessages = 500 }
  name                = "alert-${local.name}-${each.key}"
  resource_group_name = azurerm_resource_group.rg.name
  scopes              = [azurerm_servicebus_namespace.bus.id]
  severity            = 1
  frequency           = "PT5M"
  window_size         = "PT5M"
  criteria {
    metric_namespace = "Microsoft.ServiceBus/namespaces"
    metric_name      = each.key
    aggregation      = "Maximum"
    operator         = "GreaterThan"
    threshold        = each.value
  }
  action { action_group_id = azurerm_monitor_action_group.oncall.id }
}

resource "azurerm_monitor_metric_alert" "health" {
  for_each            = azurerm_linux_web_app.app
  name                = "alert-${local.name}-${each.key}-health"
  resource_group_name = azurerm_resource_group.rg.name
  scopes              = [each.value.id]
  severity            = 1
  frequency           = "PT1M"
  window_size         = "PT5M"
  criteria {
    metric_namespace = "Microsoft.Web/sites"
    metric_name      = "HealthCheckStatus"
    aggregation      = "Average"
    operator         = "LessThan"
    threshold        = 100
  }
  action { action_group_id = azurerm_monitor_action_group.oncall.id }
}

# Measures the uptime target from outside.
resource "azurerm_application_insights_standard_web_test" "up" {
  name                    = "up-${local.name}"
  location                = var.location
  resource_group_name     = azurerm_resource_group.rg.name
  application_insights_id = azurerm_application_insights.ai.id
  geo_locations           = ["emea-nl-ams-azr", "emea-gb-db3-azr", "us-va-ash-azr"]
  frequency               = 300
  retry_enabled           = true
  request { url = "https://${local.api_host}/readyz" }
  validation_rules { expected_status_code = 200 }
}

resource "azurerm_monitor_metric_alert" "up" {
  name                = "alert-${local.name}-up"
  resource_group_name = azurerm_resource_group.rg.name
  scopes              = [azurerm_application_insights_standard_web_test.up.id, azurerm_application_insights.ai.id]
  severity            = 1
  application_insights_web_test_location_availability_criteria {
    web_test_id           = azurerm_application_insights_standard_web_test.up.id
    component_id          = azurerm_application_insights.ai.id
    failed_location_count = 2
  }
  action { action_group_id = azurerm_monitor_action_group.oncall.id }
}

resource "azurerm_monitor_diagnostic_setting" "vault" {
  name                       = "audit"
  target_resource_id         = azurerm_key_vault.kv.id
  log_analytics_workspace_id = azurerm_log_analytics_workspace.logs.id
  enabled_log { category = "AuditEvent" }
}
