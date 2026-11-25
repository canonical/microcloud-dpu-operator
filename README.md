# microcloud-dpu-operator

A machine charm, `microcloud-dpu`, that runs on a BlueField-3 DPU in DPU mode.
It installs the `lxd-dpu-agent` snap and pairs the agent with the LXD cluster
member on the DPU's host over the `lxd_dpu` relation with the `microcloud`
charm.

The design is in `charm/microcloud-dpu-operator.md` in
[canonical/microcloud-specs](https://github.com/canonical/microcloud-specs).
