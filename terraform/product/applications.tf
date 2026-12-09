# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

module "microcloud_dpu" {
  # Same repository, so a relative source: it is always the charm module from
  # the commit this module was fetched at.
  source = "../"

  app_name          = var.microcloud_dpu.app_name
  base              = var.microcloud_dpu.base
  channel           = var.microcloud_dpu.channel
  config            = local.microcloud_dpu_config
  endpoint_bindings = var.microcloud_dpu.endpoint_bindings
  model_uuid        = var.model_uuid
  resources         = var.microcloud_dpu.resources
  revision          = var.microcloud_dpu.revision

  # Exactly the machines acquired above, one unit each. Referring to their
  # IDs also orders the deployment after their postconditions, so no unit
  # lands on a card with the wrong name.
  machines = [for machine in juju_machine.dpu : machine.machine_id]
}
