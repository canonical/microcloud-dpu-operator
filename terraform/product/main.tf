# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

# One machine per card, rather than letting the application ask for units:
# each card has to be picked by its own placement or constraints, and its
# name decides which host it is paired with.
resource "juju_machine" "dpu" {
  for_each = var.dpus

  model_uuid  = var.model_uuid
  name        = each.key
  base        = var.microcloud_dpu.base
  placement   = each.value.placement
  constraints = each.value.constraints

  # Recorded in Juju for whoever reads the model later; the charm does not
  # use it, it derives the host from the hostname alone.
  annotations = { "microcloud-dpu-host" = each.value.host }

  # Waits for the machine to start, which is when the cloud has deployed the
  # card's OS and the hostname the postcondition checks is known.
  wait_for_hostname = true

  timeouts {
    create = var.machine_create_timeout
  }

  lifecycle {
    postcondition {
      # The charm strips the domain, as MAAS may hand out an FQDN. Unknown
      # until the machine has started, so this is checked at apply, before
      # the charm is deployed onto it.
      condition     = split(".", self.hostname)[0] == each.key
      error_message = "The machine acquired for ${each.key} is called ${self.hostname}. The charm derives a DPU's host from its hostname, so this card would be paired with the wrong host, or none. Fix the card's hostname in the cloud, or its placement or constraints, and apply again."
    }
  }
}
