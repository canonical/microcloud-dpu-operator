# microcloud-dpu-operator

A machine charm, `microcloud-dpu`, that runs on a BlueField-3 DPU in DPU mode.
It installs the `lxd-dpu-agent` snap and pairs the agent with the LXD cluster
member on the DPU's host over the `lxd_dpu` relation with the `microcloud`
charm.

The design is in `charm/microcloud-dpu-operator.md` in
[canonical/microcloud-specs](https://github.com/canonical/microcloud-specs).

## Requirements

* A MicroCloud deployed with the `microcloud` charm, whose LXD has the
  `cluster_constituents` API extension. Upstream LXD doesn't have it yet; set
  the `microcloud` charm's `snap-channel-lxd` to a build that does.
* An `lxd-dpu-agent` snap with `lxd-dpu-agent init --preseed`. The charm sets
  the agent's listen address with it.
* Each DPU commissioned as its own machine, with an address on its
  `microcloud-internal` binding that routes to and from its host's cluster
  address.
* DPU hostnames that name their host. The default `host-pattern`,
  `^(?P<host>.+)-dpu-[0-9]+$`, maps `node-1-dpu-0` to the LXD member `node-1`.

## Pair DPUs with their hosts

Deploy the charm on the DPU machines, bind `microcloud-internal` to the space
of the `microcloud` charm's `cluster` binding, and relate it to MicroCloud.
When the `microcloud` charm sets `microcloud-internal-network`, a host's cluster
address is instead the /128 on its `lo` in that network. Bind
`microcloud-internal` to a space routed to that network:

```sh
juju deploy microcloud-dpu -n 2 --to 4,5 --bind microcloud-internal=internal
juju integrate microcloud-dpu:host microcloud:dpus
```

Put one unit on each DPU of each host in the cloud, and place them by machine
as above. A unit on the DPU of a host outside the cloud waits for that host.

LXD gives each DPU its host's cluster address in the join token, and the agent
accepts connections from that address only. The agent serves on the DPU's
`microcloud-internal` binding address. The charm can't yet serve on an address
that the deployment puts on the DPU's own `lo`.

For each DPU, the MicroCloud unit of its host issues an LXD join token and
shares it in a Juju secret granted to that DPU unit only. The DPU joins, starts
the agent and reports `paired with <host>`. The host removes the secret once LXD
trusts the DPU.

To install an agent snap that isn't in the store, attach it as a resource:

```sh
juju attach-resource microcloud-dpu lxd-dpu-agent=./lxd-dpu-agent.snap
```

An empty file removes the override, and the charm goes back to `snap-channel`.

## The agent snap's interfaces and confinement

The agent needs five of its snap interfaces connected: `network-control` and
`system-observe`, and `ovn-chassis`, `ovn-certificates` and `ovn-env` to the
slots of the same names of the `microovn` snap on the DPU. On every hook the
charm connects those that snapd has not connected, the last three once
`microovn` is installed, and restarts a running agent that gained a connection.
A restart that fails is tried again on every later hook until it succeeds or the
agent stops. When one connection fails, the agent restarts for those made before
it once that one is made too, by the charm or by hand.
A snap attached as a resource carries no store assertions, so snapd connects
none of them for it.

For a snap from the store, the charm's connecting stands in for the store. snapd
makes a connection itself, at install, once the snap's store declaration grants
it; it also makes the three `microovn` ones when the snap has the same publisher
as `microovn`. The charm then finds nothing to do. Until then a paired unit adds
`interfaces connected manually` to its status. `snap connections lxd-dpu-agent`
marks those connections `manual`, and they stay so marked on a unit installed
before the store changed.

snapd installs a snap revision whose confinement is `devmode` only when told
`--devmode`, and a snap installed that way runs outside snapd's confinement. The
charm passes the flag when `snap-allow-devmode` is set:

```sh
juju config microcloud-dpu snap-allow-devmode=true
```

With it, every install and refresh the charm makes, from `snap-channel` or from
the resource, is in devmode, whatever confinement the revision declares. Without
it, a unit given a devmode revision blocks with `cannot install lxd-dpu-agent`,
and snapd's refusal is in the debug log.

The option applies when the charm next installs a revision. It does not change
how an installed revision runs, and moving to a channel that holds the same
revision does not either. Once it is unset, the next revision the charm installs
runs confined again. A paired unit whose agent snap is in devmode adds `agent
snap in devmode` to its status. A snap in devmode needs the three `microovn`
connections all the same. The store takes devmode revisions in the edge and beta
channels only.

## Check the pairing

`juju status` shows each DPU's pairing on its own unit:

| Status | Meaning |
|---|---|
| `blocked: cannot install lxd-dpu-agent; see juju debug-log` | Installing or refreshing the agent snap failed. A revision whose confinement is devmode fails this way unless `snap-allow-devmode` is set. |
| `waiting: no address on the microcloud-internal binding` | Juju hasn't given the unit an address on its `microcloud-internal` binding yet. |
| `blocked: invalid agent address: <error>` | The `microcloud-internal` address is a wildcard, or `agent-port` isn't a valid port. |
| `blocked: cannot configure lxd-dpu-agent; see juju debug-log` | Setting the agent's listen address failed. |
| `blocked: needs host relation` | Relate `microcloud-dpu:host` to `microcloud:dpus`. |
| `blocked: cannot unpair; see juju debug-log` | Undoing the pairing or the port filter failed, after the relation was removed or the agent address changed. |
| `blocked: invalid host-pattern: <error>` or `blocked: host-pattern has no (?P<host>...) group` | Fix `host-pattern`. |
| `blocked: cannot derive host from <hostname>` | The hostname doesn't match `host-pattern`. |
| `waiting: no microcloud unit for host <host>` | No MicroCloud unit has the LXD member name `<host>`: the host isn't deployed yet, or isn't in this cloud. |
| `waiting: host <host> has no cluster address` | The host hasn't published one yet: it has no address on its `cluster` binding or, with `microcloud-internal-network`, hasn't selected its /128 on `lo`. |
| `blocked: cannot filter the agent port; see juju debug-log` | Writing the `lxd-dpu-agent` nftables table failed. |
| `waiting: waiting for join token` | The host hasn't issued a token yet. |
| `waiting: cannot join <host>: <error>` | The host didn't answer, or the token expired. The next `update-status` retries. |
| `blocked: cannot join <host>: <error>` | The host refused the join. The error says why. |
| `blocked: cannot start the agent: <error>; see juju debug-log` | The agent joined but its service didn't start. |
| `active: paired with <host>` | The agent joined and serves. |
| `active: paired with <host>; agent snap in devmode` | As above, and the agent snap runs in devmode, outside snapd's confinement: it was installed while `snap-allow-devmode` was set. |
| `active: paired with <host>; interfaces connected manually` | As above, and the charm connected interfaces of a snap from the store that snapd did not connect itself. |
| `blocked: paired with <host>; cannot connect the agent's interfaces; see juju debug-log` | The agent joined, but connecting one of its snap interfaces, or restarting the agent after connecting one, failed. Every hook tries again. |

A paired unit can carry more than one of these notes.

The MicroCloud unit adds DPU problems to its own status without blocking, for
example `Cluster ready; DPU node-1-dpu-0 unreachable`. LXD has the full state:

```sh
lxc query '/1.0/cluster/constituents?recursion=1'
```

The agent port accepts the host's cluster address only. The charm keeps that rule
in its own nftables table, `lxd-dpu-agent`.

## Pair a DPU again

If a constituent is removed in LXD, for example with
`lxc cluster constituent remove`, the host reports
`DPU <name> not in LXD; run refresh-pairing on <unit>` and doesn't pair it
again by itself. Run the action it names:

```sh
juju run microcloud-dpu/0 refresh-pairing
```

The DPU forgets its host, and the host issues a new token. The same happens
by itself when the DPU's `microcloud-internal` address or `agent-port` changes
after a join.

## Remove DPUs

`juju remove-unit` on a DPU unit removes its constituent from LXD. Removing
the relation removes every constituent. In both cases the DPU stops and
disables the agent and deletes its association, so a later relation pairs
again. The agent keeps its key pair.

## The `lxd_dpu` interface

Each side writes only its own unit databag. There is no application data.

DPU unit (`host` endpoint):

| Key | Example | Meaning |
|---|---|---|
| `name` | `node-1-dpu-0` | Constituent name: the DPU's short hostname. |
| `host` | `node-1` | Owning LXD member, from `host-pattern`. |
| `address` | `[fd2b:5d1a:7c93::15]:8443` | Agent listen address: the `microcloud-internal` address and `agent-port`. |
| `joined` | `true` | Set once the join succeeds. Absent otherwise. |

MicroCloud unit (`dpus` endpoint):

| Key | Example | Meaning |
|---|---|---|
| `member` | `node-1` | The unit's LXD member name. |
| `cluster-address` | `fd2b:5d1a:7c93:101::10` | The host's cluster address: its `cluster` binding address or, with `microcloud-internal-network`, its /128 on `lo` in that network. LXD gives it to the agent to join, and it is the only source the agent accepts. |
| `tokens` | `{"microcloud-dpu/3": "secret:…"}` | Secret ID per DPU unit waiting to join. |

Each secret is owned by the MicroCloud unit, labeled `lxd-dpu-token-<name>`,
and has one field, `token`. It expires with the token.

## Terraform

[`terraform/`](terraform/README.md) is a charm module that deploys the charm as
one Juju application. [`terraform/product/`](terraform/product/README.md)
acquires each DPU card as its own Juju machine, checks that its hostname names
its host, and deploys the charm onto those machines, for a MicroCloud stack to
integrate with its `microcloud` application.

## Development

```sh
tox -e lint    # ruff
tox -e unit    # unit tests
tox -e fmt     # format
```

### Integration tests

`tox -e integration` deploys one MicroCloud unit and two DPUs on machines
renamed `<host>-dpu-0` and `<host>-dpu-1`. It checks that both pair, that only
the host reaches the agent port, that `refresh-pairing` recovers a constituent
removed in LXD, and that removing a DPU or the relation removes constituents.

It needs a Juju controller on LXD and both charms packed:

```sh
charmcraft pack
tox -e integration -- \
    --charm ./microcloud-dpu_ubuntu@26.04-amd64.charm \
    --microcloud-charm ../microcloud-operator/microcloud_ubuntu@26.04-amd64.charm \
    --agent-snap ./lxd-dpu-agent.snap
```

| Option | Default | Meaning |
|---|---|---|
| `--charm` | | The `microcloud-dpu` charm. |
| `--microcloud-charm` | | A `microcloud` charm with the `dpus` endpoint. |
| `--agent-snap` | | An `lxd-dpu-agent` snap to attach. Without it, the charm installs `snap-channel`. |
| `--lxd-channel` | `latest/edge/eken` | MicroCloud's LXD channel. It needs `cluster_constituents`. |
| `--lxd-binaries` | | A directory with `lxd` and `lxc` built from LXD source, and any shared library they need that the snap lacks, such as the `libdqlite.so.0` from LXD's `make deps`. Once MicroCloud forms its cluster, they replace the binaries of its LXD snap (`snap try`). Use it to test an LXD change that no channel has yet. |
| `--base` | `ubuntu@26.04` | Base of every machine. |

`concierge.yaml` provisions Juju and LXD for them: `sudo concierge prepare -c concierge.yaml`.

In CI they run on amd64 for each base, against microcloud-operator packed from
its `dev` branch, LXD from `latest/edge/eken` and the agent from the charm's
`snap-channel`. The job is off until those carry the `dpus` endpoint, the
`cluster_constituents` API and the agent. Turn it on with these repository
variables:

| Variable | Default | Meaning |
|---|---|---|
| `DPU_INTEGRATION_TESTS` | | `true` runs the job. |
| `MICROCLOUD_OPERATOR_REF` | `dev` | The microcloud-operator ref to pack. |
| `DPU_INTEGRATION_LXD_CHANNEL` | `latest/edge/eken` | Passed as `--lxd-channel`. |
