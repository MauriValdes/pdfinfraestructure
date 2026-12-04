agent "consul-server-1" {
  policy = "read"
}

node "consul-server-1" {
  policy = "read"
}

service "extract-service" {
  policy = "write"
}
