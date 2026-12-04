node "consul-server-1" {
  policy = "read"
}

service "extract-service" {
  policy = "read"
}
