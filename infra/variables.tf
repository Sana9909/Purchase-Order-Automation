variable "subscription_id" { type = string }
variable "env" {
  type = string
  validation {
    condition     = contains(["staging", "production"], var.env)
    error_message = "env must be staging or production."
  }
}
variable "location" { type = string }
variable "prefix" {
  type        = string
  default     = "poauto"
  description = "Lower-case letters and digits, at most 8."
  validation {
    condition     = can(regex("^[a-z][a-z0-9]{1,7}$", var.prefix))
    error_message = "Use 2 to 8 lower-case letters and digits."
  }
}
variable "image_tag" {
  type        = string
  description = "Image used when an app is first created. The pipeline changes it afterwards."
}
variable "plan_sku" {
  type    = string
  default = "P2v3"
}
variable "zone_redundant" {
  type    = bool
  default = true
}
variable "db_sku" {
  type    = string
  default = "GP_Standard_D2ds_v5"
}
variable "db_backup_days" {
  type    = number
  default = 35
}
variable "model" {
  type        = object({ name = string, version = string, sku = string, capacity = number, input_cost = number, output_cost = number })
  description = "Azure AI Foundry deployment, and its price per million tokens."
}
variable "alert_emails" {
  type        = map(string)
  description = "On-call name to address."
}
variable "deployer_object_id" {
  type        = string
  description = "Object ID of the pipeline's service principal."
}
variable "mailbox" { type = string }
variable "trusted_authserv_id" {
  type        = string
  description = "The name that the company's own mail server writes in Authentication-Results. Any other result is ignored."
}
variable "retention_days" {
  type        = number
  default     = null
  description = "Email content is deleted after this many days. Nothing is deleted until the client sets it."
}
variable "sap" {
  type = object({ mode = string, base_url = optional(string, ""), order_type = optional(string, "OR"), sales_org = optional(string, ""),
  channel = optional(string, ""), division = optional(string, ""), min_interval_seconds = optional(number, 0.2) })
  validation {
    condition     = var.sap.mode == "s4hana" || (var.env == "staging" && var.sap.mode == "mock")
    error_message = "Production must use s4hana."
  }
}
