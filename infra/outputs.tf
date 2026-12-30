output "url" { value = "https://${local.api_host}" }
output "resource_group" { value = azurerm_resource_group.rg.name }
output "registry" { value = azurerm_container_registry.acr.name }
output "outbound_ip" { value = azurerm_public_ip.out.ip_address }
output "key_vault" { value = azurerm_key_vault.kv.name }
output "app_identity_client_id" { value = azurerm_user_assigned_identity.id["app"].client_id }
output "app_suffix" { value = random_string.suffix.result }
output "graph_client_state" {
  value     = random_password.graph_state.result
  sensitive = true
}
# Used by the migration job in .github/workflows/deploy.yml
output "job" {
  value = {
    subnet   = azurerm_subnet.jobs.id
    identity = azurerm_user_assigned_identity.id["migrate"].id
    client   = azurerm_user_assigned_identity.id["migrate"].client_id
    app_role = azurerm_user_assigned_identity.id["app"].name
    db_url   = replace(local.db_url, azurerm_user_assigned_identity.id["app"].name, azurerm_user_assigned_identity.id["migrate"].name)
  }
}
