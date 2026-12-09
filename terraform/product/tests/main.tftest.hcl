# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

# mock_provider means no Juju controller is needed. Runs that assert on
# values only known after apply use "command = apply", which against a mock
# creates nothing.
mock_provider "juju" {}

variables {
  model_uuid = "00000000-0000-0000-0000-000000000000"

  dpus = {
    "node1-dpu-0" = { host = "node1", placement = "system-id=aaa111" }
    "node1-dpu-1" = { host = "node1", placement = "system-id=bbb222" }
  }
}

# A mock makes up machine IDs and hostnames, which the charm module's ID
# validation and the hostname postcondition would refuse. Stand in for what
# Juju and the cloud report once the cards have started.
override_resource {
  target = juju_machine.dpu["node1-dpu-0"]
  values = {
    machine_id = "4"
    hostname   = "node1-dpu-0"
  }
}

override_resource {
  target = juju_machine.dpu["node1-dpu-1"]
  values = {
    machine_id = "5"
    hostname   = "node1-dpu-1.maas"
  }
}

run "two_dpus_of_one_host_get_a_machine_each" {
  command = apply

  assert {
    condition     = length(juju_machine.dpu) == 2
    error_message = "every DPU should get a machine of its own"
  }

  assert {
    condition = (
      juju_machine.dpu["node1-dpu-0"].placement == "system-id=aaa111" &&
      juju_machine.dpu["node1-dpu-1"].placement == "system-id=bbb222"
    )
    error_message = "each machine should be acquired with its DPU's placement"
  }

  assert {
    condition = alltrue([
      for machine in juju_machine.dpu :
      machine.wait_for_hostname && machine.base == "ubuntu@26.04" &&
      machine.model_uuid == "00000000-0000-0000-0000-000000000000"
    ])
    error_message = "machines should be in the given model, on the charm's base, and waited for"
  }

  assert {
    condition     = juju_machine.dpu["node1-dpu-0"].annotations["microcloud-dpu-host"] == "node1"
    error_message = "the host should be recorded on the machine"
  }

  assert {
    condition     = juju_machine.dpu["node1-dpu-0"].timeouts.create == "60m"
    error_message = "a card's OS deployment should get an hour by default"
  }

  assert {
    condition     = module.microcloud_dpu.application.machines == toset(["4", "5"])
    error_message = "the application should be placed on exactly the DPU machines"
  }

  assert {
    condition     = one(module.microcloud_dpu.application.charm).channel == "latest/edge"
    error_message = "the charm channel should default to latest/edge"
  }

  assert {
    condition     = !contains(keys(module.microcloud_dpu.application.config), "host-pattern")
    error_message = "the charm's default host-pattern should not be pinned as config"
  }

  assert {
    # An FQDN is fine: the charm uses the short name.
    condition = output.machines["node1-dpu-1"] == {
      machine_id = "5"
      hostname   = "node1-dpu-1.maas"
      host       = "node1"
    }
    error_message = "machines should report each DPU's machine ID, hostname and host"
  }

  assert {
    condition = output.requires.host == {
      kind     = "endpoint"
      name     = "microcloud-dpu"
      endpoint = "host"
    }
    error_message = "requires.host should be re-exported for the stack to integrate"
  }

  assert {
    condition     = output.metadata.version == "0.1.0"
    error_message = "metadata should report the module version"
  }
}

run "plan_tolerates_hostnames_not_yet_known" {
  command = plan

  # No overrides apply to a plan's unknown values: the postcondition must
  # wait for apply rather than fail on a hostname Juju has not reported.
  assert {
    condition     = length(juju_machine.dpu) == 2
    error_message = "the plan should acquire both machines"
  }
}

run "rejects_a_hostname_other_than_the_key" {
  command = apply

  variables {
    dpus = {
      "node1-dpu-0" = { host = "node1", placement = "system-id=aaa111" }
      "node2-dpu-0" = { host = "node2", placement = "system-id=ccc333" }
    }
  }

  override_resource {
    target = juju_machine.dpu["node2-dpu-0"]
    values = {
      machine_id = "6"
      # MAAS's default for a machine nobody renamed.
      hostname = "bold-falcon"
    }
  }

  expect_failures = [juju_machine.dpu["node2-dpu-0"]]
}

run "rejects_no_dpus" {
  command = plan

  variables {
    dpus = {}
  }

  expect_failures = [var.dpus]
}

run "rejects_a_key_that_does_not_match_the_pattern" {
  command = plan

  variables {
    dpus = {
      "node1-bf3" = { host = "node1", placement = "system-id=aaa111" }
    }
  }

  expect_failures = [var.dpus]
}

run "rejects_a_key_naming_another_host" {
  command = plan

  variables {
    dpus = {
      "node2-dpu-0" = { host = "node1", placement = "system-id=aaa111" }
    }
  }

  expect_failures = [var.dpus]
}

run "rejects_a_dpu_without_placement_or_constraints" {
  command = plan

  variables {
    dpus = {
      "node1-dpu-0" = { host = "node1" }
    }
  }

  expect_failures = [var.dpus]
}

run "rejects_empty_placement_and_constraints" {
  command = plan

  variables {
    dpus = {
      "node1-dpu-0" = { host = "node1", placement = "", constraints = "" }
    }
  }

  expect_failures = [var.dpus]
}

run "constraints_alone_select_a_card" {
  command = plan

  variables {
    dpus = {
      "node1-dpu-0" = { host = "node1", constraints = "tags=node1-dpu-0" }
    }
  }

  assert {
    condition     = juju_machine.dpu["node1-dpu-0"].placement == null
    error_message = "a DPU selected by constraints needs no placement"
  }
}

run "a_custom_host_pattern_is_forwarded_to_the_charm" {
  command = plan

  variables {
    host_pattern = "^(?P<host>[a-z0-9]+)-bf[0-9]+$"
    dpus = {
      "node1-bf0" = { host = "node1", placement = "system-id=aaa111" }
    }
  }

  assert {
    condition     = module.microcloud_dpu.application.config["host-pattern"] == "^(?P<host>[a-z0-9]+)-bf[0-9]+$"
    error_message = "a non-default host_pattern should be set as the charm's host-pattern"
  }
}

run "an_unanchored_pattern_must_still_match_the_whole_name" {
  command = plan

  variables {
    # The charm uses re.fullmatch(), so "node1-dpu-0-old" does not match
    # this pattern there, and must not here either.
    host_pattern = "(?P<host>[a-z0-9]+)-dpu-[0-9]+"
    dpus = {
      "node1-dpu-0-old" = { host = "node1", placement = "system-id=aaa111" }
    }
  }

  expect_failures = [var.dpus]
}

run "rejects_a_host_pattern_without_a_host_group" {
  command = plan

  variables {
    host_pattern = "^(.+)-dpu-[0-9]+$"
  }

  expect_failures = [var.host_pattern]
}

run "rejects_config_disagreeing_with_host_pattern" {
  command = plan

  variables {
    microcloud_dpu = {
      config = { "host-pattern" = "^(?P<host>.+)-bf[0-9]+$" }
    }
  }

  expect_failures = [var.microcloud_dpu]
}

run "charm_inputs_pass_through" {
  command = plan

  variables {
    machine_create_timeout = "2h"
    microcloud_dpu = {
      app_name  = "dpu"
      channel   = "latest/edge/hotfix"
      config    = { "agent-port" = "9443" }
      resources = { "lxd-dpu-agent" = "2" }
      endpoint_bindings = [
        { endpoint = "microcloud-internal", space = "microcloud-internal" },
      ]
    }
  }

  assert {
    condition = (
      module.microcloud_dpu.application.name == "dpu" &&
      one(module.microcloud_dpu.application.charm).channel == "latest/edge/hotfix" &&
      module.microcloud_dpu.application.config["agent-port"] == "9443" &&
      module.microcloud_dpu.application.resources["lxd-dpu-agent"] == "2" &&
      length(module.microcloud_dpu.application.endpoint_bindings) == 1
    )
    error_message = "microcloud_dpu fields should reach the application"
  }

  assert {
    condition     = juju_machine.dpu["node1-dpu-0"].timeouts.create == "2h"
    error_message = "machine_create_timeout should reach every machine"
  }
}

run "rejects_a_malformed_timeout" {
  command = plan

  variables {
    machine_create_timeout = "an hour"
  }

  expect_failures = [var.machine_create_timeout]
}
