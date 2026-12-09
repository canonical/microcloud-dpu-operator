# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

locals {
  endpoint_bindings = length(var.endpoint_bindings) > 0 ? var.endpoint_bindings : null

  # Emptiness, not null: a caller computing "machines" from another resource
  # can hand us [], and the provider treats even an empty set as placement,
  # refusing "units" alongside it. Normalize it away so [] behaves as unset.
  placed = length(var.machines) > 0

  # Null rather than {} when unset, so the provider leaves the charm's own
  # resource revisions from the channel alone instead of diffing against an
  # empty map.
  resources = length(var.resources) > 0 ? var.resources : null
}
