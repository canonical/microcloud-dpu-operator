# MicroCloud DPU product Terraform module

Deploys the MicroCloud DPU charm onto a given set of DPU cards: it acquires
each card as its own Juju machine, waits until the cloud has deployed its OS
and the machine has started, checks that it has the hostname it was asked for,
and deploys the charm onto exactly those machines. This is a *product module*
in the sense of Canonical's CC008 Terraform standard; the application comes
from the [charm module](../README.md) one directory up, which it calls by
relative path so the two always come from the same commit.

What it adds over the charm module:

- **A machine per card.** Each entry in `dpus` is acquired with its own
  `placement` or `constraints`, so on MAAS the card is picked and deployed on
  Juju's first request for it.
- **The name check.** A DPU's host is derived from its hostname alone, so the
  module checks every key against `host_pattern` before planning, and every
  started machine's hostname against its key before deploying onto it.
- **`host_pattern`**, set as the charm's `host-pattern` when it is not the
  charm's default, so the names checked are the names the charm uses.

What it leaves to the composing MicroCloud stack:

- **The model.** It deploys into an existing model, the one the MicroCloud
  hosts are in, given its UUID. The MicroCloud host product module creates or
  reuses it.
- **The integration with MicroCloud.** The `requires.host` output is this
  application's end; relate it to the MicroCloud application's `dpus`
  endpoint, as below.

## Usage

Pin `ref` to a release tag, never a branch.

### Beside the MicroCloud product module, on MAAS

Two hosts, `node1` and `node2`. `node1` has two DPUs, `node2` one. Each card is
pinned by its MAAS system ID, and must be called `<host>-dpu-<n>` in MAAS.

```hcl
module "microcloud" {
  source = "git::https://github.com/canonical/charm-microcloud//terraform/product?ref=<tag>"

  model = {
    name  = "microcloud"
    cloud = { name = "maas" }
  }

  microcloud = {
    constraints = "arch=amd64"
    endpoint_bindings = [
      { space = "management" },
      { endpoint = "dpus", space = "microcloud-internal" },
    ]
  }
}

module "microcloud_dpu" {
  source = "git::https://github.com/canonical/microcloud-dpu-operator//terraform/product?ref=<tag>"

  model_uuid = module.microcloud.models.microcloud.model_uuid

  dpus = {
    "node1-dpu-0" = { host = "node1", placement = "system-id=abc123" }
    "node1-dpu-1" = { host = "node1", placement = "system-id=def456" }
    "node2-dpu-0" = { host = "node2", placement = "system-id=ghi789" }
  }

  microcloud_dpu = {
    endpoint_bindings = [
      { space = "management" },
      { endpoint = "microcloud-internal", space = "microcloud-internal" },
    ]
  }
}

resource "juju_integration" "dpus" {
  model_uuid = module.microcloud.models.microcloud.model_uuid

  application {
    name     = module.microcloud.models.microcloud.components.microcloud.name
    endpoint = "dpus"
  }

  application {
    name     = module.microcloud_dpu.requires.host.name
    endpoint = module.microcloud_dpu.requires.host.endpoint
  }
}
```

The host product module does not export a `provides` output, so the MicroCloud
application's name comes from its `models` output. With the
[MicroCloud charm module](https://github.com/canonical/charm-microcloud/tree/main/terraform)
instead, use `module.microcloud.provides.dpus`.

Selecting cards by MAAS tag works too, with one tag per card:
`{ host = "node1", constraints = "tags=node1-dpu-0" }`.

### Names that follow another scheme

```hcl
module "microcloud_dpu" {
  source = "git::https://github.com/canonical/microcloud-dpu-operator//terraform/product?ref=<tag>"

  model_uuid   = var.model_uuid
  host_pattern = "^(?P<host>[a-z0-9]+)-bf[0-9]+$"

  dpus = {
    "rack1node3-bf0" = { host = "rack1node3", placement = "system-id=abc123" }
  }
}
```

The module sets the same pattern as the charm's `host-pattern`.

## Things that are easy to get wrong

**The key is the card's hostname, and the hostname is its parentage.** The
charm applies `host-pattern` to the machine's short hostname, and LXD pairs the
DPU with the MicroCloud unit whose LXD member name is the `host` group. Juju
unit and machine numbers carry no parent information. So each key must match
`host_pattern` whole (the charm uses a full match), its `host` group must equal
`host`, and `host` must be the hypervisor's hostname, which is its LXD member
name.

**The cloud must hand over a card with that hostname.** On MAAS, set each
card's hostname before applying. The hostname is only known once the machine
has started, so a mismatch fails the apply, not the plan: Terraform stops with
"Resource postcondition failed" naming the hostname it got, and deploys no unit
onto that machine. The machine itself is already acquired by then. Fix the
hostname in MAAS, or the placement, then release it (`terraform apply
-replace='module.microcloud_dpu.juju_machine.dpu["node1-dpu-0"]'`) to try again.

**Every card needs `placement` or `constraints`.** An entry with neither is
rejected, so that no card comes from the cloud's unconstrained pool, which on
MAAS might well be a server.

**Bind `microcloud-internal` to a space the hosts' cluster addresses reach.**
The charm currently serves the agent on that binding's address only, and LXD on
the host connects to it from its cluster address. Without a binding it is the
application's default space.

**Deploying a card's OS takes a while.** `machine_create_timeout` (default
`60m`) is how long each machine may take to start; raise it for slow hardware.
Changing it later does not replace a machine.

**`base` applies to the machines too, and changing it redeploys every card.**
`microcloud_dpu.base` is both the charm's base and the OS the cloud deploys on
the cards. Bases other than the charm's platforms in `charmcraft.yaml` are
refused by Charmhub at apply. The Juju provider replaces a `juju_machine`
whose `base` changes, and a machine charm's `juju_application` whose charm
`base` changes, so a new value plans to destroy and re-create the application
and every DPU machine: on MAAS, every card is released and its OS deployed
again. There is no separate base for the machines, because a unit must run on
the base of its machine, so the two cannot differ. Read the plan before
applying a change to `base`.

**Changing a card's `placement` or `constraints` replaces its machine.** The
other cards are left alone.

**Removing an entry from `dpus` removes its machine.** Juju also removes a
machine whose last unit is removed.

**`host_pattern` must work in both RE2 and Python.** Terraform checks the keys
with RE2, the charm with Python's `re`: keep to the syntax both accept, with a
`(?P<host>...)` group and no lookarounds or backreferences. A `host-pattern`
in `microcloud_dpu.config` must equal `host_pattern`.

Everything else about the application is documented in the
[charm module's README](../README.md#things-that-are-easy-to-get-wrong).

## Development

Run the same commands as for the charm module, from this directory:

```shell
terraform init -backend=false
terraform validate
tflint --init --config ../../.tflint.hcl && tflint --config ../../.tflint.hcl
terraform test
terraform-docs --config ../../.terraform-docs.yml .
```

Bump `version` in `locals.tf` alongside the `tf-X.Y.Z` tag that releases this
module; the `metadata` output reports it.

<!-- BEGIN_TF_DOCS -->
## Requirements

| Name | Version |
|------|---------|
| <a name="requirement_terraform"></a> [terraform](#requirement\_terraform) | >= 1.9 |
| <a name="requirement_juju"></a> [juju](#requirement\_juju) | >= 2.0.0, < 3.0.0 |

## Modules

| Name | Source | Version |
|------|--------|---------|
| <a name="module_microcloud_dpu"></a> [microcloud\_dpu](#module\_microcloud\_dpu) | ../ | n/a |

## Resources

| Name | Type |
|------|------|
| [juju_machine.dpu](https://registry.terraform.io/providers/juju/juju/latest/docs/resources/machine) | resource |

## Inputs

| Name | Description | Type | Default | Required |
|------|-------------|------|---------|:--------:|
| <a name="input_dpus"></a> [dpus](#input\_dpus) | The DPU cards to acquire, one Juju machine each, keyed by the hostname<br/>the card's OS will have, e.g. "node1-dpu-0". host is the hostname of the<br/>hypervisor the card sits in, which is its LXD cluster member name.<br/><br/>The name is the only thing that carries parentage: the charm applies<br/>host\_pattern to the machine's hostname to find its host, and LXD pairs<br/>it with the host unit whose member name matches. Juju unit and machine<br/>numbers say nothing about it. So every key must match host\_pattern, its<br/>"host" group must equal host, and the machine the cloud hands over must<br/>really have that hostname, which is checked once it has started.<br/><br/>Each entry sets placement, constraints or both, so that no card comes<br/>from an unconstrained pool. On MAAS, pin the card itself, e.g.<br/>placement = "system-id=abc123", or select it by tag with<br/>constraints = "tags=node1-dpu-0". | <pre>map(object({<br/>    host        = string<br/>    placement   = optional(string)<br/>    constraints = optional(string)<br/>  }))</pre> | n/a | yes |
| <a name="input_host_pattern"></a> [host\_pattern](#input\_host\_pattern) | Regular expression matched against each DPU's whole hostname; its<br/>(?P<host>...) group is the hostname of the DPU's host. Defaults to the<br/>charm's own default. A different value is also set as the charm's<br/>host-pattern config, so the names checked here are the names the charm<br/>uses. Terraform checks it with RE2 and the charm with Python's re, so<br/>keep to the syntax both accept: no lookarounds or backreferences. | `string` | `"^(?P<host>.+)-dpu-[0-9]+$"` | no |
| <a name="input_machine_create_timeout"></a> [machine\_create\_timeout](#input\_machine\_create\_timeout) | How long to wait for each DPU machine to start and report its hostname.<br/>The cloud deploys the card's OS on first request, which on bare metal<br/>can take tens of minutes; the provider's own default is 30m. | `string` | `"60m"` | no |
| <a name="input_microcloud_dpu"></a> [microcloud\_dpu](#input\_microcloud\_dpu) | The MicroCloud DPU application, with the charm module's inputs. It is<br/>always placed on the machines acquired for dpus, so it has no machines,<br/>units or constraints of its own. config wins over host\_pattern for<br/>host-pattern, and the two must then agree. base is also the OS of the<br/>DPU machines, so changing it replaces every one of them. See the charm<br/>module's README for each field. | <pre>object({<br/>    app_name = optional(string, "microcloud-dpu")<br/>    base     = optional(string, "ubuntu@26.04")<br/>    channel  = optional(string, "latest/edge")<br/>    config   = optional(map(string), {})<br/>    endpoint_bindings = optional(set(object({<br/>      endpoint = optional(string)<br/>      space    = string<br/>    })), [])<br/>    resources = optional(map(string), {})<br/>    revision  = optional(number)<br/>  })</pre> | `{}` | no |
| <a name="input_model_uuid"></a> [model\_uuid](#input\_model\_uuid) | UUID of the Juju model to deploy into: the one the MicroCloud hosts are<br/>in, so that the DPUs can be integrated with them. This module does not<br/>create it. | `string` | n/a | yes |

## Outputs

| Name | Description |
|------|-------------|
| <a name="output_application"></a> [application](#output\_application) | The deployed juju\_application object. |
| <a name="output_machines"></a> [machines](#output\_machines) | The machine acquired for each DPU, keyed by its name in dpus: its Juju machine ID, the hostname it reported, and the host it belongs to. |
| <a name="output_metadata"></a> [metadata](#output\_metadata) | Version of this module. |
| <a name="output_requires"></a> [requires](#output\_requires) | Endpoints the charm requires, keyed by alias, in the CC008 endpoint shape. Integrate host with the MicroCloud application's dpus endpoint. |
<!-- END_TF_DOCS -->
