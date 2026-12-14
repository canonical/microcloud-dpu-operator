# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

locals {
  # The charm's own default, from charmcraft.yaml. Only a different pattern
  # is set as config, so a deployment on the default keeps following the
  # charm's default rather than pinning a copy of it.
  charm_host_pattern = "^(?P<host>.+)-dpu-[0-9]+$"

  # An explicit microcloud_dpu.config wins; variables.tf makes sure it does
  # not disagree with host_pattern.
  microcloud_dpu_config = merge(
    var.host_pattern == local.charm_host_pattern ? {} : { "host-pattern" = var.host_pattern },
    var.microcloud_dpu.config,
  )

  # Bump alongside the tf-X.Y.Z tag that releases this module.
  version = "0.1.0"
}
