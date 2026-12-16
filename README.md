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
* Each DPU commissioned as its own machine, with an address in
  `dpu-agent-network` (typically OAM) or on its `microcloud-internal` binding
  that routes to and from its host's DPU agent address.
* DPU hostnames that name their host. The default `host-pattern`,
  `^(?P<host>.+)-dpu-[0-9]+$`, maps `node-1-dpu-0` to the LXD member `node-1`.

## Pair DPUs with their hosts

To pair over a dedicated network such as OAM, set `dpu-agent-network` to that
subnet's IPv4 or IPv6 CIDR on both `microcloud` and `microcloud-dpu` and relate
them:

```sh
juju deploy microcloud-dpu -n 2 --to 4,5 --config dpu-agent-network=10.22.2.0/24
juju integrate microcloud-dpu:host microcloud:dpus
```

When `dpu-agent-network` is unset, bind `microcloud-internal` to the space of
the `microcloud` charm's `cluster` binding (or a space routed to
`microcloud-internal-network`):

```sh
juju deploy microcloud-dpu -n 2 --to 4,5 --bind microcloud-internal=internal
juju integrate microcloud-dpu:host microcloud:dpus
```

Put one unit on each DPU of each host in the cloud, and place them by machine
as above. A unit on the DPU of a host outside the cloud waits for that host.

LXD gives each DPU its host's DPU agent address (`core.dpu_agent_address`, or
`cluster.https_address` when unset) in the join token, and the agent accepts
connections from that address only. The agent serves on the DPU's single global
IP in `dpu-agent-network` when configured, or on the `microcloud-internal`
binding address otherwise. When the deployment puts the address on the DPU's
`lo` without `dpu-agent-network`, Juju must expose that address through the
binding.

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
| `waiting: no address on the microcloud-internal binding` | `dpu-agent-network` is unset and Juju hasn't given the unit an address on its `microcloud-internal` binding yet. |
| `blocked: invalid dpu-agent-network: <error>` | `dpu-agent-network` isn't a valid IPv4 or IPv6 CIDR. |
| `blocked: Expected one global address in <cidr> on a DPU interface, found <n>` | The DPU has zero or multiple global addresses in `dpu-agent-network`. |
| `blocked: invalid agent address: <error>` | The selected agent address is a wildcard, or `agent-port` isn't a valid port. |
| `blocked: cannot configure lxd-dpu-agent; see juju debug-log` | Setting the agent's listen address failed. |
| `blocked: needs host relation` | Relate `microcloud-dpu:host` to `microcloud:dpus`. |
| `blocked: cannot unpair; see juju debug-log` | Undoing the pairing or the port filter failed, after the relation was removed or the agent address changed. |
| `blocked: invalid host-pattern: <error>` or `blocked: host-pattern has no (?P<host>...) group` | Fix `host-pattern`. |
| `blocked: cannot derive host from <hostname>` | The hostname doesn't match `host-pattern`. |
| `waiting: no microcloud unit for host <host>` | No MicroCloud unit has the LXD member name `<host>`: the host isn't deployed yet, or isn't in this cloud. |
| `waiting: host <host> has no DPU agent address` | The host hasn't published a DPU agent or cluster address yet. |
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

The agent port accepts the host's DPU agent address only. The charm keeps that
rule in its own nftables table, `lxd-dpu-agent`.

## Pair a DPU again

If a constituent is removed in LXD, for example with
`lxc cluster constituent remove`, the host reports
`DPU <name> not in LXD; run refresh-pairing on <unit>` and doesn't pair it
again by itself. Run the action it names:

```sh
juju run microcloud-dpu/0 refresh-pairing
```

The DPU forgets its host, and the host issues a new token. The same happens
by itself when the DPU's selected agent address or `agent-port` changes
after a join.

## Remove DPUs

`juju remove-unit` on a DPU unit removes its constituent from LXD. Removing
the relation removes every constituent. In both cases the DPU stops and
disables the agent and deletes its association, so a later relation pairs
again. The agent keeps its key pair.

When the DPUs run MicroOVN, remove DPUs one host at a time and remove their
machines as well. Wait for the central set to recover before removing another
host. Removing multiple central members can lose database quorum. Removing
only a Juju unit leaves its reachable MicroOVN member and switch running, so
the host keeps its uplink. The charm removes the member and its Raft servers
once the machine is gone.

## Run MicroOVN on the DPUs

Set `ovn-cluster=true` to form one MicroOVN cluster across the DPU application.
Bind `microcloud-internal` to the space for the cluster addresses and
`ovn-underlay` to the space for the Geneve tunnel endpoint addresses. Provide
both addresses when provisioning each DPU.

MicroOVN must support a YAML preseed on stdin for `microovn init`, including
`services` and `custom_encapsulation_ip`. Use a build with that support, such
as the applicable `latest/edge` revision. Leave `microovn-channel` empty to
use a snap already installed by the site. With a channel set, the charm can
install MicroOVN and refresh it to the requested channel. Refreshes proceed one
DPU at a time, with central members last; each unit holds its turn until its
MicroOVN services (and OVN Raft databases on central members) are serving again.
If a unit's refresh fails or stalls, the leader reports it and the operator can
advance past that unit with `juju run <leader> skip-microovn-refresh` after
verifying it is safe. While clustering is enabled, the charm holds automatic
MicroOVN refreshes even if the channel is empty.

On a site that already installs the snap, deploy with:

```sh
juju deploy microcloud-dpu -n 2 --to 4,5 \
    --bind "microcloud-internal=internal ovn-underlay=underlay" \
    --config ovn-cluster=true
juju integrate microcloud-dpu:host microcloud:dpus
```

Relate the charms before MicroCloud forms. The host can run MicroOVN's BIRD
service for routing. The DPUs run the OVN databases and chassis. The MicroCloud
leader configures LXD from the relation; an LXD build that supports explicit
Southbound configuration is a prerequisite.

Every joined DPU runs `chassis` and `switch`. The leader targets one
`central` member with fewer than three members and three otherwise. It spreads
`central` across known Juju availability zones and distinct hosts where
possible. With two hosts and three central members, quorum survives the loss
of the host with one central member. DPUs without a matching host run only
`chassis` and `switch`.
Setting `ovn-cluster=false` leaves an existing cluster running.

With clustering enabled, a DPU joins its LXD host after it has joined MicroOVN
and its local `br-int` integration bridge exists.

Join credentials are encrypted to the intended unit inside a Juju secret.
The charm grants access to that unit explicitly. MicroOVN clustering needs
a controller with unit-scoped secret grants on peer relations.

### MicroOVN status

| Status | Meaning |
|---|---|
| `maintenance: refreshing MicroOVN` | This DPU is applying its channel change. |
| `maintenance: waiting for refreshed MicroOVN to be ready` | The snap refreshed; waiting for MicroOVN services (and OVN Raft on central members) to serve before handing off the turn. |
| `MicroOVN refresh stuck on <unit>; run skip-microovn-refresh` | The unit holding the refresh turn failed or timed out; verify safety and run `skip-microovn-refresh` on the leader to advance. |
| `waiting: waiting for MicroOVN join token` | This DPU is waiting for its turn to join. |
| `waiting: waiting for MicroOVN membership and br-int before pairing` | The DPU agent is waiting for the local MicroOVN member and its integration bridge before it pairs with the host. |
| `maintenance: waiting for MicroOVN to start` | MicroOVN returned a transient init error and the charm will retry. |
| `blocked: cannot bootstrap MicroOVN: <error>; see juju debug-log` | The initial cluster bootstrap failed. |
| `blocked: cannot join MicroOVN: <error>; see juju debug-log` | The join failed or the member did not start its required services. |
| `blocked: MicroOVN is already initialized` | MicroOVN was pre-initialized outside this charm; reset it before joining. |
| `blocked: MicroOVN belongs to a different cluster` | Local MicroOVN's CA does not match this application's cluster identity. |
| `blocked: OVN database access impaired (<dbs> no quorum)` | OVN Northbound or Southbound Raft has no elected leader; OVN writes are failing. |
| `waiting: cannot manage MicroOVN membership; OVN databases healthy` | MicroOVN's control plane (dqlite) is unavailable so membership changes are paused, while OVN NB/SB databases still have quorum. |
| `waiting: cannot manage MicroOVN membership` | MicroOVN's control plane is unavailable on a non-central member. |
| `blocked: microovn not installed; set microovn-channel` | Install MicroOVN or set the channel. |
| `blocked: no ovn-underlay address` | The DPU has no Geneve endpoint address on the binding. |
| `MicroOVN chassis only, no host` | The DPU cannot run central because its hostname does not identify a host. |
| `MicroOVN <services>` | The DPU is a member with the listed services. |
| `MicroOVN clustering off, cluster left running` | Clustering is disabled in config and the services are still running. |
| `MicroOVN central on <n> hosts` | The leader sees fewer than three distinct central hosts. |
| `MicroOVN member <name> has no unit` | A removed unit's MicroOVN member remains reachable. |

## The `lxd_dpu` interface

Pairing uses unit databags. With DPU-hosted MicroOVN, the DPU leader also
publishes OVN access in the DPU application databag.

DPU application (`host` endpoint):

| Key | Meaning |
|---|---|
| `ovn-northbound` | Comma-separated SSL endpoints for the OVN Northbound database on port 6641. |
| `ovn-southbound` | Comma-separated SSL endpoints for the OVN Southbound database on port 6642. |
| `ovn-client` | An app-owned Juju secret ID, granted to the relation, with fields `ca-cert`, `client-cert` and `client-key`. |

IPv6 endpoint addresses use brackets. The client certificate belongs to a
MicroOVN member and has full database access. MicroOVN cannot currently issue
or revoke a separate certificate for LXD.

DPU unit (`host` endpoint):

| Key | Example | Meaning |
|---|---|---|
| `name` | `node-1-dpu-0` | Constituent name: the DPU's short hostname. |
| `host` | `node-1` | Owning LXD member, from `host-pattern`. |
| `address` | `[fd2b:5d1a:7c93::15]:8443` | Agent listen address: the selected `dpu-agent-network` or `microcloud-internal` address and `agent-port`. |
| `joined` | `true` | Set once the join succeeds. Absent otherwise. |

MicroCloud unit (`dpus` endpoint):

| Key | Example | Meaning |
|---|---|---|
| `member` | `node-1` | The unit's LXD member name. |
| `dpu-agent-address` / `cluster-address` | `10.22.2.10` | The host IP that LXD gives the agent to join and the only source the agent accepts (`dpu-agent-address` is preferred if present, falling back to `cluster-address`). |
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
When passing `--lxd-binaries`, make sure the Juju client can SSH to its units.
The tests use `juju scp` to copy the binaries to the MicroCloud unit.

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
