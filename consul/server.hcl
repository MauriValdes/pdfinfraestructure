datacenter = "pdf-infrastructure"
node_name  = "consul-server-1"
server     = true
bootstrap_expect = 1
data_dir   = "/consul/data"

# Container bind addresses; host publication and network isolation are defined
# by deployment configuration.
bind_addr   = "0.0.0.0"
client_addr = "0.0.0.0"
ui          = false

ports {
  https = 8501
  http  = -1
}

tls {
  defaults {
    ca_file   = "/consul/tls/ca.pem"
    cert_file = "/consul/tls/consul.pem"
    key_file  = "/consul/tls/consul-key.pem"

    # Client certificates are not mandatory; server certificates are verified.
    verify_incoming = false
    verify_outgoing = true
  }
}

acl {
  enabled                 = true
  default_policy          = "deny"
  enable_token_persistence = true
}
