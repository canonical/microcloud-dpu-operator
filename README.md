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
`microcloud-internal` binding address. When the deployment puts the address
on the DPU's `lo`, Juju must expose that address through the binding.

For each DPU, the MicroCloud unit of its host issues an LXD join token and
shares it in a Juju secret granted to that DPU unit only. The DPU joins, starts
the agent and reports `paired with <host>`. The host removes the secret once LXD
trusts the DPU.

To install an agent snap that isn't in the store, attach it as a resource:

```sh
juju attach-resource microcloud-dpu lxd-dpu-agent=./lxd-dpu-agent.snap
```

An empty file removes the override, and the charm goes back to `snap-channel`.

## Check the pairing

`juju status` shows each DPU's pairing on its own unit:

| Status | Meaning |
|---|---|
| `blocked: cannot install lxd-dpu-agent; see juju debug-log` | Installing or refreshing the agent snap failed. |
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
both addresses when provisioning each DPU. On PS10 these are the VLAN 101 and
200 service addresses respectively.

MicroOVN must support a YAML preseed on stdin for `microovn init`, including
`services` and `custom_encapsulation_ip`. Use a build with that support, such
as the applicable `latest/edge` revision. Leave `microovn-channel` empty to
use a snap already installed by the site. With a channel set, the charm can
install MicroOVN and refresh it to the requested channel. Refreshes proceed one
DPU at a time, with central members last. While clustering is enabled, the
charm holds automatic MicroOVN refreshes even if the channel is empty.

On a site that already installs the snap, deploy with:

```sh
juju deploy microcloud-dpu -n 2 --to 4,5 \
    --bind "microcloud-internal=internal ovn-underlay=underlay" \
    --config ovn-cluster=true
juju integrate microcloud-dpu:host microcloud:dpus
```

Relate the charms before MicroCloud forms. The host can run MicroOVN's BIRD
service for routing. The DPUs run the OVN databases and chassis. The MicroCloud
leader configures LXD from the relation. LXD builds that still read Southbound
from local Open vSwitch need the host's `external_ids:ovn-remote` set by the
deployment.

Every joined DPU runs `chassis` and `switch`. The leader targets one
`central` member with fewer than three members and three otherwise. It spreads
`central` across distinct known hosts where possible. With two hosts and
three central members, only the loss of the host with one central member
retains quorum. DPUs without a matching host run only `chassis` and `switch`.
Setting `ovn-cluster=false` leaves an existing cluster running.
Join credentials are encrypted to the intended unit inside the Juju
secret. This also protects deployments whose Juju controller gives peer
units implicit read access to peer secrets.

### MicroOVN status

| Status | Meaning |
|---|---|
| `maintenance: refreshing MicroOVN` | This DPU is applying its channel change. |
| `waiting: waiting for MicroOVN join token` | This DPU is waiting for its turn to join. |
| `maintenance: waiting for MicroOVN to start` | MicroOVN returned a transient init error and the charm will retry. |
| `blocked: cannot bootstrap MicroOVN: <error>; see juju debug-log` | The initial cluster bootstrap failed. |
| `blocked: cannot join MicroOVN: <error>; see juju debug-log` | The join failed or the member did not start its required services. |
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
