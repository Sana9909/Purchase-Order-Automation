terraform {
  required_version = ">= 1.9"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.40" }
    azuread = { source = "hashicorp/azuread", version = "~> 3.5" }
    random  = { source = "hashicorp/random", version = "~> 3.7" }
  }
  backend "azurerm" {} # settings come from -backend-config, one state per environment
}

provider "azurerm" {
  subscription_id     = var.subscription_id
  storage_use_azuread = true
  features {
    key_vault { purge_soft_delete_on_destroy = false }
  }
}
