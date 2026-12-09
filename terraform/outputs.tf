# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

output "application" {
  description = "The deployed juju_application object."
  value       = juju_application.microcloud_dpu
}

output "provides" {
  description = "Endpoints this charm provides, keyed by alias, in the CC008 endpoint shape. The charm provides none."
  value       = {}
}

output "requires" {
  description = "Endpoints this charm requires, keyed by alias, in the CC008 endpoint shape."
  value = {
    # Integrate with the MicroCloud application's "dpus" endpoint.
    host = {
      kind     = "endpoint"
      name     = juju_application.microcloud_dpu.name
      endpoint = "host"
    }
  }
}
