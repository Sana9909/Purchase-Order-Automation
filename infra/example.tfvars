# Copy to staging.tfvars and production.tfvars. No secrets belong here.
subscription_id     = "00000000-0000-0000-0000-000000000000"
env                 = "staging"
location            = "westeurope"
image_tag           = "first"
mailbox             = "orders-test@example.com"
trusted_authserv_id = "example.com"
deployer_object_id  = "00000000-0000-0000-0000-000000000000"
alert_emails        = { oncall = "oncall@example.com" }
model               = { name = "CHOOSE", version = "CHOOSE", sku = "Standard", capacity = 50, input_cost = 0, output_cost = 0 }
sap                 = { mode = "mock" }
zone_redundant      = false
