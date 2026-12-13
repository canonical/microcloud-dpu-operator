# MicroCloud DPU charm Terraform module

Deploys the MicroCloud DPU charm as a single Juju application. This is a
*charm module*: it takes an existing model and creates one `juju_application`.
It does not create the model or the DPU machines, and it does not integrate the
application with MicroCloud — compose it from a product module for that.
[`product/`](product/README.md) is one: it acquires each DPU card as its own
Juju machine, checks its hostname, and deploys the charm onto exactly those
machines.

`charmcraft.yaml` in the repository root is the source of truth for the charm's
config options, endpoints, resources and platforms. This module deliberately
does not restate them: `base` is only checked to look like `ubuntu@NN.NN`, and
Charmhub refuses one the charm has no build for.

Terraform and provider versions are in the generated table at the bottom of
this file. Running the tests needs Terraform >= 1.7 for `mock_provider`, and
the charm `assumes` Juju >= 3.6. It is published on Charmhub channel
`latest/edge`.

## How a DPU finds its host

The charm names its DPU after the machine's short hostname, and applies the
`host-pattern` config option (default `^(?P<host>.+)-dpu-[0-9]+$`) to that
name; the `host` group is the LXD cluster member name of the host the card sits
in. LXD pairs the DPU with the MicroCloud unit whose member name is that host.
`node1-dpu-0` and `node1-dpu-1` therefore both belong to `node1`.

Nothing else carries this: which unit lands on which machine, and the order or
number of units, say nothing about parentage. Placing units on the right
machines is not enough — those machines must have the right hostnames. The
product module checks that for you.

## Usage

### On machines that already exist

```hcl
module "microcloud_dpu" {
  source = "git::https://github.com/canonical/microcloud-dpu-operator//terraform?ref=<tag>"

  model_uuid = juju_model.prod.uuid

  # Juju machine IDs of DPUs called e.g. node1-dpu-0 and node2-dpu-0.
  machines = ["4", "5"]

  endpoint_bindings = [
    { endpoint = "microcloud-internal", space = "microcloud-internal" },
  ]
}

resource "juju_integration" "dpus" {
  model_uuid = juju_model.prod.uuid

  application {
    name     = module.microcloud.provides.dpus.name
    endpoint = module.microcloud.provides.dpus.endpoint
  }

  application {
    name     = module.microcloud_dpu.requires.host.name
    endpoint = module.microcloud_dpu.requires.host.endpoint
  }
}
```

`module.microcloud` is the
[MicroCloud charm module](https://github.com/canonical/charm-microcloud/tree/main/terraform);
its `dpus` endpoint is the other end of this charm's `host`.

### A test build of the agent

The `lxd-dpu-agent` resource takes a Charmhub revision. An empty file, the
placeholder Charmhub publishes, means the snap comes from `snap-channel`.

```hcl
module "microcloud_dpu" {
  source = "git::https://github.com/canonical/microcloud-dpu-operator//terraform?ref=<tag>"

  model_uuid = juju_model.prod.uuid
  machines   = ["4", "5"]
  resources  = { "lxd-dpu-agent" = "3" }
}
```

## Things that are easy to get wrong

**The DPU's hostname decides its host.** See above. A DPU whose hostname does
not match `host-pattern`, or whose `host` group names no MicroCloud member,
is not paired with anything.

**Bind `microcloud-internal` to a space the hosts' cluster addresses reach.**
The charm serves the agent on that binding's address only, and LXD on the host
connects to it from its cluster address. Without a binding it falls back to the
application's default space.

**The `host` endpoint takes one host.** It has `limit: 1`: integrate it with
one MicroCloud application, the one whose units are the DPUs' hosts.

**`machines` sets the unit count.** With `machines`, the unit count is the
number of machines. `units` must then be left at its default of 1 or match
it; any other value fails validation rather than being dropped.

**Changing `base` replaces the application.** The Juju provider destroys and
re-creates a machine charm's application whose charm `base` changes, rather
than refreshing it, so every unit is removed and deployed again.

**Every config value is a string**, `"8443"` for `agent-port`.

## What is not validated

Config keys are not checked against the charm's options. Only `agent-port`
(a number) and `host-pattern` (it has a `(?P<host>...)` group) are checked,
because the charm blocks on either being wrong. Mistyped keys surface as a
Juju error at apply time.

## Development

Run the same commands CI does, from this directory, and again from `product/`
with the config paths one level further up:

```shell
sudo snap install --classic terraform
sudo snap install tflint

terraform fmt -check -recursive -diff
terraform init -backend=false      # fetches the provider schema; no controller needed
terraform validate
tflint --init --config ../.tflint.hcl && tflint --config ../.tflint.hcl
terraform test                     # mock_provider; no controller needed
```

After changing a variable or output, regenerate the documentation table, which
CI checks:

```shell
terraform-docs --config ../.terraform-docs.yml .
```

The modules are not packed into the charm: the `uv` plugin copies only `src/`
into it.

<!-- BEGIN_TF_DOCS -->
## Requirements

| Name | Version |
|------|---------|
| <a name="requirement_terraform"></a> [terraform](#requirement\_terraform) | >= 1.9 |
| <a name="requirement_juju"></a> [juju](#requirement\_juju) | >= 2.0.0, < 3.0.0 |

## Modules

No modules.

## Resources

| Name | Type |
|------|------|
| [juju_application.microcloud_dpu](https://registry.terraform.io/providers/juju/juju/latest/docs/resources/application) | resource |

## Inputs

| Name | Description | Type | Default | Required |
|------|-------------|------|---------|:--------:|
| <a name="input_app_name"></a> [app\_name](#input\_app\_name) | Name of the application in the Juju model. | `string` | `"microcloud-dpu"` | no |
| <a name="input_base"></a> [base](#input\_base) | Operating system base to deploy on, e.g. ubuntu@26.04. Only the format is<br/>checked here: the platforms in the charm's charmcraft.yaml, as published<br/>on Charmhub, are the source of truth for which bases exist. | `string` | `"ubuntu@26.04"` | no |
| <a name="input_channel"></a> [channel](#input\_channel) | Charm channel to deploy, as <track>/<risk>[/<branch>]. | `string` | `"latest/edge"` | no |
| <a name="input_config"></a> [config](#input\_config) | Charm config options, passed through unchanged. Every value is a string:<br/>"8443" for agent-port. See the charm's charmcraft.yaml for the available<br/>options; this module deliberately does not restate them. | `map(string)` | `{}` | no |
| <a name="input_constraints"></a> [constraints](#input\_constraints) | Juju constraints for the application, e.g. "arch=arm64". | `string` | `null` | no |
| <a name="input_endpoint_bindings"></a> [endpoint\_bindings](#input\_endpoint\_bindings) | Bindings of endpoints to Juju spaces. An entry with no endpoint sets the<br/>application's default space. The agent serves on the address of the<br/>"microcloud-internal" binding, which the host's LXD must reach from its<br/>cluster address. | <pre>set(object({<br/>    endpoint = optional(string)<br/>    space    = string<br/>  }))</pre> | `[]` | no |
| <a name="input_machines"></a> [machines](#input\_machines) | Machines to place units on, e.g. ["4", "5"]. The unit count becomes the<br/>size of this set; "units" must be left at 1 or match it. Which unit lands<br/>on which machine says nothing about which host a DPU belongs to: the<br/>charm derives that from the machine's hostname. | `set(string)` | `[]` | no |
| <a name="input_model_uuid"></a> [model\_uuid](#input\_model\_uuid) | UUID of the Juju model to deploy into. | `string` | n/a | yes |
| <a name="input_resources"></a> [resources](#input\_resources) | Charm resource revisions keyed by resource name, e.g.<br/>{ "lxd-dpu-agent" = "1" }. Left empty, Juju uses the revisions published<br/>with the charm's channel. lxd-dpu-agent is a file resource, which the<br/>provider only takes as a Charmhub revision number. | `map(string)` | `{}` | no |
| <a name="input_revision"></a> [revision](#input\_revision) | Charm revision to deploy. Defaults to the channel's latest. | `number` | `null` | no |
| <a name="input_units"></a> [units](#input\_units) | Number of units to deploy. With "machines" set, the unit count is the<br/>number of machines, so this must be left at 1 or match it. | `number` | `1` | no |

## Outputs

| Name | Description |
|------|-------------|
| <a name="output_application"></a> [application](#output\_application) | The deployed juju\_application object. |
| <a name="output_provides"></a> [provides](#output\_provides) | Endpoints this charm provides, keyed by alias, in the CC008 endpoint shape. The charm provides none. |
| <a name="output_requires"></a> [requires](#output\_requires) | Endpoints this charm requires, keyed by alias, in the CC008 endpoint shape. |
<!-- END_TF_DOCS -->
