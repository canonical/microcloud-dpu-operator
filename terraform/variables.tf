# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

variable "app_name" {
  description = "Name of the application in the Juju model."
  type        = string
  default     = "microcloud-dpu"

  validation {
    condition     = can(regex("^[a-z]([a-z0-9-]*[a-z0-9])?$", var.app_name))
    error_message = "app_name must be lowercase alphanumeric with dashes, e.g. \"microcloud-dpu\"."
  }
}

variable "base" {
  description = <<-EOT
    Operating system base to deploy on, e.g. ubuntu@26.04. Only the format is
    checked here: the platforms in the charm's charmcraft.yaml, as published
    on Charmhub, are the source of truth for which bases exist.
  EOT
  type        = string
  default     = "ubuntu@26.04"

  validation {
    # Format only, not an allow-list: bases are being added to the charm, and
    # Charmhub refuses one it has no build for at apply time anyway.
    condition     = var.base == null || can(regex("^ubuntu@[0-9]{2}\\.[0-9]{2}$", coalesce(var.base, "unset")))
    error_message = "base must be ubuntu@NN.NN, e.g. \"ubuntu@26.04\"."
  }
}

variable "channel" {
  description = "Charm channel to deploy, as <track>/<risk>[/<branch>]."
  type        = string
  default     = "latest/edge"

  validation {
    condition     = can(regex("^[a-zA-Z0-9.-]+/(stable|candidate|beta|edge)(/[a-zA-Z0-9.-]+)?$", var.channel))
    error_message = "channel must be <track>/<risk>[/<branch>], e.g. \"latest/edge\" or \"latest/edge/hotfix\"."
  }
}

variable "config" {
  description = <<-EOT
    Charm config options, passed through unchanged. Every value is a string:
    "8443" for agent-port. See the charm's charmcraft.yaml for the available
    options; this module deliberately does not restate them.
  EOT
  type        = map(string)
  default     = {}
  nullable    = false

  validation {
    # lookup() rather than an index guarded by contains(): "||" is not lazy
    # in older Terraform, so the index is evaluated even when the key is
    # absent and an empty config fails validation.
    condition     = can(regex("^[0-9]+$", lookup(var.config, "agent-port", "8443")))
    error_message = "agent-port must be a TCP port number as a string, e.g. \"8443\"."
  }

  validation {
    # The charm blocks on a pattern without this group, as it then cannot
    # tell which host the DPU belongs to. Catch it at plan instead.
    condition     = strcontains(lookup(var.config, "host-pattern", "(?P<host>"), "(?P<host>")
    error_message = "host-pattern must have a (?P<host>...) group naming the DPU's host."
  }
}

variable "constraints" {
  description = "Juju constraints for the application, e.g. \"arch=arm64\"."
  type        = string
  default     = null
}

variable "endpoint_bindings" {
  description = <<-EOT
    Bindings of endpoints to Juju spaces. An entry with no endpoint sets the
    application's default space. The agent serves on the address of the
    "microcloud-internal" binding, which the host's LXD must reach from its
    cluster address.
  EOT
  type = set(object({
    endpoint = optional(string)
    space    = string
  }))
  default  = []
  nullable = false

  validation {
    # A conditional rather than "binding.endpoint == null || contains(...)":
    # "||" is not lazy in older Terraform, so contains() is called with a
    # null and errors. An absent endpoint means the default space, same as "".
    condition = alltrue([
      for binding in var.endpoint_bindings :
      contains(["", "host", "microcloud-internal", "ovn", "ovn-underlay"], binding.endpoint == null ? "" : binding.endpoint)
    ])
    error_message = "endpoint must be \"\" or one of the charm's endpoints: host, microcloud-internal, ovn, ovn-underlay."
  }
}

variable "machines" {
  description = <<-EOT
    Machines to place units on, e.g. ["4", "5"]. The unit count becomes the
    size of this set; "units" must be left at 1 or match it. Which unit lands
    on which machine says nothing about which host a DPU belongs to: the
    charm derives that from the machine's hostname.
  EOT
  type        = set(string)
  default     = []
  nullable    = false

  validation {
    condition = alltrue([
      for machine in var.machines :
      can(regex("^[0-9]+(/(lxd|kvm)/[0-9]+)?$", machine))
    ])
    error_message = "machines must be Juju machine IDs, e.g. \"0\" or \"0/lxd/1\"."
  }
}

variable "model_uuid" {
  description = "UUID of the Juju model to deploy into."
  type        = string
  nullable    = false
}

variable "resources" {
  description = <<-EOT
    Charm resource revisions keyed by resource name, e.g.
    { "lxd-dpu-agent" = "1" }. Left empty, Juju uses the revisions published
    with the charm's channel. lxd-dpu-agent is a file resource, which the
    provider only takes as a Charmhub revision number.
  EOT
  type        = map(string)
  default     = {}
  nullable    = false

  validation {
    condition     = alltrue([for name in keys(var.resources) : name == "lxd-dpu-agent"])
    error_message = "resources keys must be \"lxd-dpu-agent\", the only resource the charm declares."
  }

  validation {
    condition     = alltrue([for revision in values(var.resources) : can(regex("^[0-9]+$", revision))])
    error_message = "resources values must be Charmhub revision numbers, e.g. \"1\"; file resources cannot be given by URL."
  }
}

variable "revision" {
  description = "Charm revision to deploy. Defaults to the channel's latest."
  type        = number
  default     = null

  validation {
    condition     = var.revision == null || coalesce(var.revision, 1) > 0
    error_message = "revision must be a positive number."
  }
}

variable "units" {
  description = <<-EOT
    Number of units to deploy. With "machines" set, the unit count is the
    number of machines, so this must be left at 1 or match it.
  EOT
  type        = number
  default     = 1
  nullable    = false

  validation {
    condition     = var.units >= 1
    error_message = "units must be at least 1."
  }

  # CC008 fixes the default at 1, so a deliberate 1 cannot be told apart from
  # an untouched default; any other value must agree with machines. An empty
  # machines set counts as unset, matching main.tf.
  validation {
    condition = (
      length(var.machines) == 0 ||
      var.units == 1 ||
      var.units == length(var.machines)
    )
    error_message = "units contradicts machines: with machines set, the unit count is length(machines). Leave units at 1 or match it."
  }
}
