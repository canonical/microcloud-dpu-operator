# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

output "application" {
  description = "The deployed juju_application object."
  value       = module.microcloud_dpu.application
}

output "machines" {
  description = "The machine acquired for each DPU, keyed by its name in dpus: its Juju machine ID, the hostname it reported, and the host it belongs to."
  value = {
    for name, machine in juju_machine.dpu : name => {
      machine_id = machine.machine_id
      hostname   = machine.hostname
      host       = var.dpus[name].host
    }
  }
}

output "metadata" {
  description = "Version of this module."
  value = {
    version = local.version
  }
}

output "requires" {
  description = "Endpoints the charm requires, keyed by alias, in the CC008 endpoint shape. Integrate host with the MicroCloud application's dpus endpoint."
  value       = module.microcloud_dpu.requires
}
