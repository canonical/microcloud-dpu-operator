# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

# Plan-only tests: mock_provider means no Juju controller is needed.
mock_provider "juju" {}

variables {
  model_uuid = "00000000-0000-0000-0000-000000000000"
}

run "defaults" {
  command = plan

  assert {
    condition     = juju_application.microcloud_dpu.name == "microcloud-dpu"
    error_message = "app_name should default to microcloud-dpu"
  }

  assert {
    condition     = juju_application.microcloud_dpu.units == 1
    error_message = "units should default to 1"
  }

  assert {
    condition     = one(juju_application.microcloud_dpu.charm).name == "microcloud-dpu"
    error_message = "the charm name is fixed by this module"
  }

  assert {
    condition     = one(juju_application.microcloud_dpu.charm).channel == "latest/edge"
    error_message = "channel should default to latest/edge, where the charm is published"
  }

  assert {
    condition     = one(juju_application.microcloud_dpu.charm).base == "ubuntu@26.04"
    error_message = "base should default to ubuntu@26.04"
  }

  assert {
    # CC008 defaults these to empty; the provider should still see them unset.
    condition = (
      juju_application.microcloud_dpu.endpoint_bindings == null &&
      juju_application.microcloud_dpu.resources == null
    )
    error_message = "empty bindings and resources should reach the provider as null"
  }
}

run "an_explicit_null_collection_means_empty" {
  command = plan

  variables {
    config            = null
    endpoint_bindings = null
    machines          = null
    resources         = null
  }

  assert {
    condition = (
      juju_application.microcloud_dpu.units == 1 &&
      juju_application.microcloud_dpu.endpoint_bindings == null &&
      juju_application.microcloud_dpu.resources == null
    )
    error_message = "a null collection should behave as its empty default"
  }
}

run "config_passes_through_unchanged" {
  command = plan

  variables {
    config = {
      "agent-port"   = "9443"
      "host-pattern" = "^(?P<host>.+)-bf[0-9]+$"
      "snap-channel" = "latest/stable"
    }
  }

  assert {
    condition = (
      juju_application.microcloud_dpu.config["agent-port"] == "9443" &&
      juju_application.microcloud_dpu.config["host-pattern"] == "^(?P<host>.+)-bf[0-9]+$" &&
      juju_application.microcloud_dpu.config["snap-channel"] == "latest/stable"
    )
    error_message = "config values must reach the application unchanged"
  }
}

run "rejects_an_agent_port_that_is_not_a_number" {
  command = plan

  variables {
    config = { "agent-port" = "https" }
  }

  expect_failures = [var.config]
}

run "rejects_a_host_pattern_without_a_host_group" {
  command = plan

  variables {
    config = { "host-pattern" = "^(.+)-dpu-[0-9]+$" }
  }

  expect_failures = [var.config]
}

run "machines_replace_units" {
  command = plan

  variables {
    machines = ["4", "5"]
  }

  # "units" is Optional+Computed in the provider, so at plan time it reads as
  # unknown rather than null and cannot be asserted on here. main.tf sends
  # null, which is what keeps the provider from seeing both.
  assert {
    condition     = juju_application.microcloud_dpu.machines == toset(["4", "5"])
    error_message = "machines should be passed through for placement"
  }
}

run "rejects_units_that_contradict_machines" {
  command = plan

  variables {
    machines = ["4", "5"]
    units    = 3
  }

  expect_failures = [var.units]
}

run "accepts_units_that_match_machines" {
  command = plan

  variables {
    machines = ["4", "5"]
    units    = 2
  }

  assert {
    condition     = juju_application.microcloud_dpu.machines == toset(["4", "5"])
    error_message = "a units value matching machines should be accepted"
  }
}

run "empty_machines_still_gets_units" {
  command = plan

  variables {
    machines = []
    units    = 2
  }

  # An empty set is not "placement given": it must fall back to units rather
  # than deploy nothing.
  assert {
    condition     = juju_application.microcloud_dpu.units == 2
    error_message = "an empty machines set should fall back to units"
  }
}

run "rejects_a_machine_that_is_not_an_id" {
  command = plan

  variables {
    machines = ["node1-dpu-0"]
  }

  expect_failures = [var.machines]
}

run "bindings_reach_the_application" {
  command = plan

  variables {
    endpoint_bindings = [
      { space = "management" },
      { endpoint = "host", space = "management" },
      { endpoint = "microcloud-internal", space = "microcloud-internal" },
      { endpoint = "ovn-underlay", space = "ovn-underlay" },
    ]
  }

  assert {
    condition     = length(juju_application.microcloud_dpu.endpoint_bindings) == 4
    error_message = "every endpoint binding should be passed through"
  }
}

run "rejects_an_unknown_endpoint" {
  command = plan

  variables {
    # The host charm's end of the relation, not this charm's.
    endpoint_bindings = [{ endpoint = "dpus", space = "microcloud-internal" }]
  }

  expect_failures = [var.endpoint_bindings]
}

run "resources_reach_the_application" {
  command = plan

  variables {
    resources = { "lxd-dpu-agent" = "3" }
  }

  assert {
    condition     = juju_application.microcloud_dpu.resources == tomap({ "lxd-dpu-agent" = "3" })
    error_message = "resources should be passed through when set"
  }
}

run "rejects_an_unknown_resource" {
  command = plan

  variables {
    resources = { "lxd-agent" = "3" }
  }

  expect_failures = [var.resources]
}

run "rejects_a_resource_that_is_not_a_revision" {
  command = plan

  variables {
    resources = { "lxd-dpu-agent" = "./lxd-dpu-agent.snap" }
  }

  expect_failures = [var.resources]
}

run "rejects_a_channel_without_a_risk" {
  command = plan

  variables {
    channel = "latest"
  }

  expect_failures = [var.channel]
}

run "accepts_any_ubuntu_base" {
  command = plan

  variables {
    # Not built today; Charmhub, not this module, decides at apply.
    base = "ubuntu@28.04"
  }

  assert {
    condition     = one(juju_application.microcloud_dpu.charm).base == "ubuntu@28.04"
    error_message = "any well-formed ubuntu base should be accepted"
  }
}

run "rejects_a_malformed_base" {
  command = plan

  variables {
    base = "noble"
  }

  expect_failures = [var.base]
}

run "endpoints_use_the_cc008_shape" {
  command = plan

  variables {
    app_name = "dpu"
  }

  assert {
    condition = output.requires.host == {
      kind     = "endpoint"
      name     = "dpu"
      endpoint = "host"
    }
    error_message = "requires.host should be a CC008 endpoint object naming the application"
  }

  assert {
    condition     = length(output.provides) == 0
    error_message = "the charm provides no endpoints"
  }
}
