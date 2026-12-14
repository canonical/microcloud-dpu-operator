# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

terraform {
  # 1.9 lets a variable's validation refer to another variable, which the
  # dpus and microcloud_dpu inputs rely on. The charm module needs it too.
  required_version = ">= 1.9"

  required_providers {
    juju = {
      source = "juju/juju"
      # v2.0.0 is the first that supports Juju 4 controllers. juju_machine's
      # wait_for_hostname and create timeout, which this module relies on,
      # are older still.
      version = ">= 2.0.0, < 3.0.0"
    }
  }
}
