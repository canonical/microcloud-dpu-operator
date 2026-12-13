# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

variable "dpus" {
  description = <<-EOT
    The DPU cards to acquire, one Juju machine each, keyed by the hostname
    the card's OS will have, e.g. "node1-dpu-0". host is the hostname of the
    hypervisor the card sits in, which is its LXD cluster member name.

    The name is the only thing that carries parentage: the charm applies
    host_pattern to the machine's hostname to find its host, and LXD pairs
    it with the host unit whose member name matches. Juju unit and machine
    numbers say nothing about it. So every key must match host_pattern, its
    "host" group must equal host, and the machine the cloud hands over must
    really have that hostname, which is checked once it has started.

    Each entry sets placement, constraints or both, so that no card comes
    from an unconstrained pool. On MAAS, pin the card itself, e.g.
    placement = "system-id=abc123", or select it by tag with
    constraints = "tags=node1-dpu-0".
  EOT
  type = map(object({
    host        = string
    placement   = optional(string)
    constraints = optional(string)
  }))
  nullable = false

  validation {
    condition     = length(var.dpus) > 0
    error_message = "dpus must have at least one entry."
  }

  validation {
    # Anchored like the charm's re.fullmatch(), so a custom pattern without
    # ^...$ still has to match the whole name here too.
    condition = alltrue([
      for name in keys(var.dpus) : can(regex("^(?:${var.host_pattern})$", name))
    ])
    error_message = "Every dpus key must match host_pattern, e.g. \"node1-dpu-0\" for the default pattern; the charm cannot find the host of a DPU whose name does not."
  }

  validation {
    # A key that does not match at all is the validation above's to report,
    # so it passes here; try() keeps regex() from crashing on it regardless.
    condition = alltrue([
      for name, dpu in var.dpus :
      can(regex("^(?:${var.host_pattern})$", name))
      ? try(regex("^(?:${var.host_pattern})$", name).host, null) == dpu.host
      : true
    ])
    error_message = "Every dpus key's \"host\" group under host_pattern must equal its host, e.g. \"node1-dpu-0\" = { host = \"node1\" }; otherwise the card is paired with another host, or none."
  }

  validation {
    # Conditionals rather than coalesce(): coalesce() errors when every
    # argument is null or empty, which is exactly the case to report.
    condition = alltrue([
      for dpu in values(var.dpus) :
      (dpu.placement == null ? "" : dpu.placement) != "" ||
      (dpu.constraints == null ? "" : dpu.constraints) != ""
    ])
    error_message = "Every dpus entry must set placement or constraints, e.g. placement = \"system-id=abc123\" on MAAS, so that the card is not taken from an unconstrained pool."
  }
}

variable "host_pattern" {
  description = <<-EOT
    Regular expression matched against each DPU's whole hostname; its
    (?P<host>...) group is the hostname of the DPU's host. Defaults to the
    charm's own default. A different value is also set as the charm's
    host-pattern config, so the names checked here are the names the charm
    uses. Terraform checks it with RE2 and the charm with Python's re, so
    keep to the syntax both accept: no lookarounds or backreferences.
  EOT
  type        = string
  default     = "^(?P<host>.+)-dpu-[0-9]+$"
  nullable    = false

  validation {
    # regexall() rather than regex(): it returns [] instead of failing when
    # nothing matches, so only an invalid pattern is an error.
    condition     = can(regexall(var.host_pattern, "")) && strcontains(var.host_pattern, "(?P<host>")
    error_message = "host_pattern must be a valid regular expression with a (?P<host>...) group."
  }
}

variable "machine_create_timeout" {
  description = <<-EOT
    How long to wait for each DPU machine to start and report its hostname.
    The cloud deploys the card's OS on first request, which on bare metal
    can take tens of minutes; the provider's own default is 30m.
  EOT
  type        = string
  default     = "60m"
  nullable    = false

  validation {
    condition     = can(regex("^([0-9]+(\\.[0-9]+)?(h|m|s))+$", var.machine_create_timeout))
    error_message = "machine_create_timeout must be a duration such as \"60m\" or \"1h30m\"."
  }
}

variable "microcloud_dpu" {
  description = <<-EOT
    The MicroCloud DPU application, with the charm module's inputs. It is
    always placed on the machines acquired for dpus, so it has no machines,
    units or constraints of its own. config wins over host_pattern for
    host-pattern, and the two must then agree. base is also the OS of the
    DPU machines, so changing it replaces every one of them. See the charm
    module's README for each field.
  EOT
  type = object({
    app_name = optional(string, "microcloud-dpu")
    base     = optional(string, "ubuntu@26.04")
    channel  = optional(string, "latest/edge")
    config   = optional(map(string), {})
    endpoint_bindings = optional(set(object({
      endpoint = optional(string)
      space    = string
    })), [])
    resources = optional(map(string), {})
    revision  = optional(number)
  })
  default  = {}
  nullable = false

  validation {
    # The dpus keys are checked against host_pattern; a different pattern in
    # config would have the charm derive other hosts than those checked.
    condition     = lookup(var.microcloud_dpu.config, "host-pattern", var.host_pattern) == var.host_pattern
    error_message = "microcloud_dpu.config host-pattern must equal host_pattern; set host_pattern instead."
  }
}

variable "model_uuid" {
  description = <<-EOT
    UUID of the Juju model to deploy into: the one the MicroCloud hosts are
    in, so that the DPUs can be integrated with them. This module does not
    create it.
  EOT
  type        = string
  nullable    = false
}
