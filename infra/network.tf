data "azurerm_client_config" "me" {}

locals {
  name = "${var.prefix}-${var.env == "production" ? "prod" : "stg"}"
  flat = replace(local.name, "-", "")
  zones = {
    postgres   = "privatelink.postgres.database.azure.com"
    vault      = "privatelink.vaultcore.azure.net"
    blob       = "privatelink.blob.core.windows.net"
    cognitive  = "privatelink.cognitiveservices.azure.com"
    openai     = "privatelink.openai.azure.com"
    aiservices = "privatelink.services.ai.azure.com"
  }
  endpoints = {
    postgres = { id = azurerm_postgresql_flexible_server.db.id, sub = "postgresqlServer", zones = ["postgres"] }
    vault    = { id = azurerm_key_vault.kv.id, sub = "vault", zones = ["vault"] }
    blob     = { id = azurerm_storage_account.files.id, sub = "blob", zones = ["blob"] }
    docintel = { id = azurerm_cognitive_account.docintel.id, sub = "account", zones = ["cognitive"] }
    foundry  = { id = azurerm_cognitive_account.foundry.id, sub = "account", zones = ["cognitive", "openai", "aiservices"] }
  }
}

resource "random_string" "suffix" {
  length  = 5
  upper   = false
  special = false
}

resource "azurerm_resource_group" "rg" {
  name     = "rg-${local.name}"
  location = var.location
}

resource "azurerm_virtual_network" "net" {
  name                = "vnet-${local.name}"
  location            = var.location
  resource_group_name = azurerm_resource_group.rg.name
  address_space       = ["10.40.0.0/22"]
}

resource "azurerm_subnet" "apps" {
  name                            = "apps"
  resource_group_name             = azurerm_resource_group.rg.name
  virtual_network_name            = azurerm_virtual_network.net.name
  address_prefixes                = ["10.40.0.0/26"]
  default_outbound_access_enabled = false
  delegation {
    name = "apps"
    service_delegation {
      name    = "Microsoft.Web/serverFarms"
      actions = ["Microsoft.Network/virtualNetworks/subnets/action"]
    }
  }
}

resource "azurerm_subnet" "jobs" {
  name                            = "jobs"
  resource_group_name             = azurerm_resource_group.rg.name
  virtual_network_name            = azurerm_virtual_network.net.name
  address_prefixes                = ["10.40.0.64/27"]
  default_outbound_access_enabled = false
  delegation {
    name = "jobs"
    service_delegation {
      name    = "Microsoft.ContainerInstance/containerGroups"
      actions = ["Microsoft.Network/virtualNetworks/subnets/action"]
    }
  }
}

resource "azurerm_subnet" "private" {
  name                            = "private"
  resource_group_name             = azurerm_resource_group.rg.name
  virtual_network_name            = azurerm_virtual_network.net.name
  address_prefixes                = ["10.40.0.128/26"]
  default_outbound_access_enabled = false
}

# One fixed address for outgoing calls, which the SAP team can allow.
resource "azurerm_public_ip" "out" {
  name                = "pip-${local.name}-out"
  location            = var.location
  resource_group_name = azurerm_resource_group.rg.name
  allocation_method   = "Static"
  sku                 = "Standard"
}

resource "azurerm_nat_gateway" "out" {
  name                = "nat-${local.name}"
  location            = var.location
  resource_group_name = azurerm_resource_group.rg.name
  sku_name            = "Standard"
}

resource "azurerm_nat_gateway_public_ip_association" "out" {
  nat_gateway_id       = azurerm_nat_gateway.out.id
  public_ip_address_id = azurerm_public_ip.out.id
}

resource "azurerm_subnet_nat_gateway_association" "out" {
  for_each       = { apps = azurerm_subnet.apps.id, jobs = azurerm_subnet.jobs.id }
  subnet_id      = each.value
  nat_gateway_id = azurerm_nat_gateway.out.id
}

resource "azurerm_private_dns_zone" "zone" {
  for_each            = local.zones
  name                = each.value
  resource_group_name = azurerm_resource_group.rg.name
}

resource "azurerm_private_dns_zone_virtual_network_link" "zone" {
  for_each              = local.zones
  name                  = each.key
  resource_group_name   = azurerm_resource_group.rg.name
  private_dns_zone_name = azurerm_private_dns_zone.zone[each.key].name
  virtual_network_id    = azurerm_virtual_network.net.id
}

resource "azurerm_private_endpoint" "pe" {
  for_each            = local.endpoints
  name                = "pe-${local.name}-${each.key}"
  location            = var.location
  resource_group_name = azurerm_resource_group.rg.name
  subnet_id           = azurerm_subnet.private.id
  private_service_connection {
    name                           = each.key
    private_connection_resource_id = each.value.id
    subresource_names              = [each.value.sub]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [for z in each.value.zones : azurerm_private_dns_zone.zone[z].id]
  }
}
