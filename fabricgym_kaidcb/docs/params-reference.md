# KAI DCB Params Reference

Generated from `keysight-dse-models` version `2.19.9` — this is the
contract version this reference describes. **Do not hand-edit**: regenerate
with `uv run python scripts/gen_params_reference.py`, from the source of
truth in `scripts/gen_params_reference.py`. A checked-in test regenerates
this file and compares, so drift between this document and the installed
vendor wheel fails a test instead of rotting quietly.

A kaidcb params module returns two passthrough regions — `trial`, rooted at
`dse.Trial`, and `infrastructure`, rooted at `Infrastructure` — which reach
the vendor surface verbatim. The everyday knobs are CLI flags and
`fabricgym_kaidcb.helpers` fragments over those same regions, so no
convenience closes off a vendor path. There is no hand-mirrored typed
shadow of the vendor schema: every field below is read from this wheel's
own descriptors, so a vendor addition is documented the moment this
reference is regenerated against the new wheel — not whenever someone
remembers to transcribe it.

The tables below still list `nic`, `layer1` and `capture` separately. They
are not regions: each is a per-rank subtree reached through
`trial.binding.custom_binding`, written with `helpers.for_all_ranks`. They
are rendered on their own because the `trial` walk names the slot path and
then points here rather than inlining the same sixty fields at depth five.

**No path is refused because fabricgym computed it.** A value you write
reaches the wire as written, and `validate_trial` then judges the assembled
result *by value*, so a mistake is caught whoever made it and a correct
override is allowed.

Two kinds of path are still not ordinary parameters, and both are called out
where they appear. Four are **structural** — identity and provenance with no
user-expressible alternative, written after your values merge and listed in
"structural writes". Two are **rejected by value**: the `mix_of_collectives`
and `workload_replay` arms of `app_config` select a trial model this
definition cannot read, so writing any field below either one fails
validation by name.

## The params carrier

Two fields, both plain dicts merged onto their target message, documented
as their own sections below. There is nothing else on the carrier: no
friendly scalar shadows a vendor field, so no convenience closes off a
vendor path.

| Region | Rooted at | Default |
| --- | --- | --- |
| `trial` | `dse.Trial` | `{}` |
| `infrastructure` | `Infrastructure` | `{}` |

The everyday knobs are CLI flags — `--collective`, `--sizes`, `--dscp`,
`--pfc-priorities`, `--vlan-id`, `--ethernet-mtu`, `--speed-mode` and the
rest — which emit `helpers` fragments into the `trial` region rather than
carrying types of their own. Writing the same proto path directly is a
precedence question, not an error: the flags and the passthrough merge in a
defined order (module, then flag), and the last write wins. `--collective`
and `--speed-mode` accept either a fabricgym short alias or any canonical
vendor enum name reachable in this wheel, so a vendor addition (e.g.
`ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE`) is usable immediately with no code
change here.

## Helpers

Convenience over the passthrough, as *fragments* — never a second schema.
Each returns a plain dict rooted at the vendor message it configures, so a
fragment is merged, composed with `helpers.deep_merge`, or written by hand
at the same path, interchangeably. Nothing a helper writes is unreachable
without it.

The per-rank helpers return `NicSettings`- and `Layer1`-rooted fragments;
`helpers.for_all_ranks` is the only one that knows the binding path,
lifting those to the `trial` root for every rank at once. It also lifts a
`capture` fragment, which no helper produces — packet capture has no
everyday knob to expand, so it is written by hand at its own path.

| Helper | What it returns |
| --- | --- |
| `helpers.collective(name: str)` | Trial-rooted collective algorithm. |
| `helpers.deep_merge(*fragments: Mapping[str, Any])` | Merge fragments left to right; later values win. Inputs never mutated. |
| `helpers.dscp(value: int)` | NicSettings-rooted DSCP marking, applied to data, ack and nack. |
| `helpers.for_all_ranks(n_ranks: int, *, nic: Mapping[str, Any] \| None = None, layer1: Mapping[str, Any] \| None = None, capture: Mapping[str, Any] \| None = None)` | Trial-rooted fan-out of per-rank fragments to every rank. |
| `helpers.iterations(count: int, delay: int \| None = None)` | Trial-rooted iteration count and optional inter-iteration delay, in milliseconds. |
| `helpers.mtu(value: int)` | NicSettings-rooted Ethernet MTU. |
| `helpers.pfc(priorities: Sequence[int])` | NicSettings-rooted PFC, with ``enabled`` derived from the list. |
| `helpers.sizes(start: str \| int \| None = None, end: str \| int \| None = None, step: int \| None = None, values: Sequence[str \| int] \| None = None)` | Trial-rooted data-size sweep: geometric, or an explicit list. |
| `helpers.speed_mode(name: str)` | Layer1-rooted port speed, from a short alias or a canonical name. |
| `helpers.vlan(vlan_id: int \| None, priority: int = 0)` | NicSettings-rooted VLAN tagging. |

The two alias-taking helpers accept a fabricgym short alias or any
canonical vendor enum name in this wheel — both lists are read from the
installed descriptors, so a vendor addition is usable with no code change:

* `helpers.collective` accepts: `ALGO_ALL_GATHER_RING`, `ALGO_ALL_GATHER_RING_PP`, `ALGO_ALL_REDUCE_BIDIRECTIONAL_RING`, `ALGO_ALL_REDUCE_BIDIRECTIONAL_RING_PP`, `ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE`, `ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE_PP`, `ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING`, `ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING_PP`, `ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING`, `ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING_PP`, `ALGO_ALL_TO_ALL_PARALLEL`, `ALGO_ALL_TO_ALL_PARALLEL_PP`, `ALGO_ALL_TO_ALL_PXN`, `ALGO_ALL_TO_ALL_PXN_PP`, `ALGO_BROADCAST_PARALLEL`, `ALGO_BROADCAST_PARALLEL_PP`, `ALGO_GATHER_PARALLEL`, `ALGO_GATHER_PARALLEL_PP`, `ALGO_REDUCE_SCATTER_RING`, `ALGO_REDUCE_SCATTER_RING_PP`, `all_gather_ring`, `all_reduce_bi_ring`, `all_reduce_hd`, `all_reduce_uni_ring`, `all_to_all`, `broadcast`, `gather`, `reduce_scatter_ring`
* `helpers.speed_mode` accepts: `100g_nrz_no_fec`, `100g_nrz_rs_fec`, `100g_pam4_106g_kp4_fec`, `100g_pam4_106g_rs_fec`, `100g_pam4_53g_kp4_fec`, `100g_pam4_kp4_fec`, `100g_pam4_rs_fec`, `200g_pam4_106g_kp4_fec`, `200g_pam4_53g_kp4_fec`, `400g_pam4_106g_kp4_fec`, `400g_pam4_212g_kp4_fec`, `400g_pam4_53g_kp4_fec`, `800g_pam4_106g_kp4_fec`, `800g_pam4_212g_kp4_fec`, `MODE_100GE_NRZ_NO_FEC`, `MODE_100GE_NRZ_RS_FEC`, `MODE_100GE_PAM4_106G_KP4_FEC`, `MODE_100GE_PAM4_106G_RS_FEC`, `MODE_100GE_PAM4_53G_KP4_FEC`, `MODE_200GE_PAM4_106G_KP4_FEC`, `MODE_200GE_PAM4_53G_KP4_FEC`, `MODE_400GE_PAM4_106G_KP4_FEC`, `MODE_400GE_PAM4_212G_KP4_FEC`, `MODE_400GE_PAM4_53G_KP4_FEC`, `MODE_800GE_PAM4_106G_KP4_FEC`, `MODE_800GE_PAM4_212G_KP4_FEC`

## Passthrough regions, and the per-rank subtrees inside `trial`

`trial` and `infrastructure` are the two regions. `nic`, `layer1` and
`capture` are not: each is a per-rank subtree reached through
`trial.binding.custom_binding` and written with
`helpers.for_all_ranks`, tabled here so the `trial` walk can name the
slot path and point at it rather than inline it.

### `trial` — `dse.Trial`

The whole `dse.Trial` root: the transport, the KCCB benchmark shape, workspace naming, impairments, simulation settings, and — through `binding.custom_binding` — every per-rank setting. Every path below is writable. Two of them are worth knowing before you write them: `app_config` is a oneof and the kaidcb definition parses its `kccb` arm only, so selecting `mix_of_collectives` or `workload_replay` picks a trial model whose results this definition cannot read (`validate_trial` says so by name rather than letting the run produce an unreadable shape); and `platform` and `tags` are re-asserted after your values merge — see "structural writes" below.

| Path | Type | Vendor default | Vendor bounds | Description |
| --- | --- | --- | --- | --- |
| workspace | message `WorkspaceSpec` | — | — | The workspace that the trial will be stored under. If the workspace does not exist, it will be created. |
| workspace.name | string | `Default` | — | Workspace name |
| workspace.tags | repeated string | `[]` | — | List of tags to allow filtering trial results |
| tags | repeated string | `[]` | — | A list of tags associated with this trial. |
| platform | `PLATFORM_KEYS_NCCL_TEST`, `PLATFORM_KEYS_SW_AGENT`, `PLATFORM_KEYS_HW`, `PLATFORM_EXTERNAL`, `SCP_SIMULATION` | `common.PlatformType.PLATFORM_KEYS_HW` | — | The type of platform to run the workload over |
| nccl_config | message `NcclConfig` | — | — | configuration settings specific to nccl |
| nccl_config.custom_env_vars | map<string, string> | `{}` | — | Allows for environment name/value pairs that are not explicitly modelled. Any explicitly modelled parameter will take precedence over a NCCL environment variable. |
| tcp | message `TcpTransport` | — | — | TCP Transport Part of the `transport` oneof — only one of its members may be set at a time. |
| rocev2 | message `Rocev2Transport` | — | — | RoCEv2 Transport Part of the `transport` oneof — only one of its members may be set at a time. |
| rocev2.rdma_message_size | uint32 | `131072` | `1`–`4294967295` | (Maximum) RMDA message size in Bytes |
| rocev2.qps_per_rankpair | int32 | `1` | `1`–`128` | Number of Queue Pairs per rank pair |
| rocev2.qp_negotiation | `METHOD_KEYS_PROPRIETARY`, `METHOD_TCP`, `METHOD_TCP_STORE`, `METHOD_RDMA_CM`, `METHOD_AUTOMATIC` | `RoCEv2QPNegotiationMethod.METHOD_AUTOMATIC` | — | Queue pair negotiation method |
| rocev2.verb | `VERB_WRITE`, `VERB_SEND` | `RDMAVerb.VERB_WRITE` | — | RDMA verb to use when transferring data in a collective communication operation. |
| rocev2.tcp_store_host | string | `localhost` | — | TCPStore hostname or IP address |
| rocev2.tcp_store_port | uint32 | `12345` | `1024`–`65535` | TCPStore port number |
| rocev2.retx_retry_interval_ms | int32 | `268` | `0`–`5369` | ACK Timeout Timer (in ms) |
| rocev2.retx_retry_count | int32 | `7` | `1`–`254` | Retransmission Retry Count on ACK Loss |
| rocev2.max_retry_on_rnr_nak | int32 | `0` | `0`–`1021` | Triggers retransmission when RNR NACK is received |
| rocev2.ack_request_interval | int32 | `32` | `0`–`128` | Request ACK after every N packets |
| rocev2.reuse_qps | bool | `False` | — | Enable/disable reuse of Queue Pairs (QPs) for RDMA messages between a rank pair |
| rocev2.support_rx_reordering | bool | `False` | — | Enable/disable the Rx Reordering |
| falcon | message `FalconTransport` | — | — | Falcon Transport Part of the `transport` oneof — only one of its members may be set at a time. |
| falcon.rdma_message_size | int32 | `131072` | `1`–`268435456` | (Maximum) RMDA message size in Bytes |
| falcon.qps_per_rankpair | int32 | `1` | `1`–`4096` | Number of Queue Pairs per rank pair |
| falcon.qp_negotiation | `METHOD_KEYS_PROPRIETARY`, `METHOD_TCP`, `METHOD_TCP_STORE`, `METHOD_RDMA_CM`, `METHOD_AUTOMATIC` | `RoCEv2QPNegotiationMethod.METHOD_AUTOMATIC` | — | Queue pair negotiation method |
| falcon.verb | `VERB_WRITE`, `VERB_SEND` | `RDMAVerb.VERB_WRITE` | — | RDMA verb to use when transferring data in a collective communication operation. |
| falcon.tcp_store_host | string | `localhost` | — | TCPStore hostname or IP address |
| falcon.tcp_store_port | uint32 | `12345` | `1024`–`65535` | TCPStore port number |
| kccb | message `Config` | — | — | KCCB configuration Part of the `app_config` oneof — only one of its members may be set at a time. |
| kccb.benchmark | message `Benchmark` | — | — | The benchmark configuration defining the collective communication test. |
| kccb.benchmark.collective_algorithm | message `Algorithm` | — | — | communication collective algorithm |
| kccb.benchmark.collective_algorithm.system | `ALGO_ALL_TO_ALL_PARALLEL`, `ALGO_ALL_TO_ALL_PXN`, `ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING`, `ALGO_ALL_REDUCE_BIDIRECTIONAL_RING`, `ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING`, `ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE`, `ALGO_ALL_GATHER_RING`, `ALGO_REDUCE_SCATTER_RING`, `ALGO_BROADCAST_PARALLEL`, `ALGO_GATHER_PARALLEL`, `ALGO_ALL_TO_ALL_PARALLEL_PP`, `ALGO_ALL_TO_ALL_PXN_PP`, `ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING_PP`, `ALGO_ALL_REDUCE_BIDIRECTIONAL_RING_PP`, `ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING_PP`, `ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE_PP`, `ALGO_ALL_GATHER_RING_PP`, `ALGO_REDUCE_SCATTER_RING_PP`, `ALGO_BROADCAST_PARALLEL_PP`, `ALGO_GATHER_PARALLEL_PP` | `AlgorithmType.ALGO_ALL_TO_ALL_PARALLEL` | — | A system supplied collective algorithm Part of the `algo_type` oneof — only one of its members may be set at a time. |
| kccb.benchmark.collective_algorithm.custom | string | `""` | — | A path of format package.module.classname to a class that inherits from the keys_ai_ml_chakra.Expander. See the EXPANDERS.md in the keys_ai_ml_chakra package for details on how to create your own custom expander class. Part of the `algo_type` oneof — only one of its members may be set at a time. |
| kccb.benchmark.collective_algorithm.flow_control_config | message `FlowControl` | — | — | Configuration for flow control mechanism used by this algorithm. |
| kccb.benchmark.collective_algorithm.flow_control_config.enable_flow_control | bool | `False` | — | Enable flow control mechanism where receiver grants credits to sender to control the data flow. |
| kccb.benchmark.collective_algorithm.flow_control_config.max_inflight_credits | uint32 | `4` | `1`–`8` | Maximum number of credits allowed in flight. |
| kccb.benchmark.collective_algorithm.flow_control_config.compute_delay | uint32 | `0` | `0`–`5000` | Delay between data reception and credit transmission (microseconds) |
| kccb.benchmark.collective_algorithm.flow_control_config.credit_distribution | `ALL_STREAMS`, `SINGLE_STREAM` | `FlowControlDistributionType.ALL_STREAMS` | — | Determines how credits are distributed across streams. One credit can either unblock one stream at a time or all streams simultaneously |
| kccb.benchmark.collective_algorithm.flow_control_config.manual | message `ManualComputeDelay` | — | — | Compute delay in MANUAL mode Part of the `compute_delay_config` oneof — only one of its members may be set at a time. |
| kccb.benchmark.collective_algorithm.flow_control_config.manual.compute_delay | uint32 | `0` | `0`–`5000` | Delay between data reception and credit transmission (microseconds) |
| kccb.benchmark.collective_algorithm.flow_control_config.automatic | message `AutomaticComputeDelay` | — | — | Compute delay in AUTOMATIC mode Part of the `compute_delay_config` oneof — only one of its members may be set at a time. |
| kccb.benchmark.collective_algorithm.flow_control_config.automatic.gpu_type | `GPU_A100`, `GPU_H100` | `GpuType.GPU_A100` | — | GPU type used to derive default compute delay |
| kccb.benchmark.datasize | message `Datasize` | — | — | A data size iterator with start, step, and end values Part of the `datasizes` oneof — only one of its members may be set at a time. |
| kccb.benchmark.datasize.start | uint64 | `134217728` | `1` or more | Data size to start the benchmark collective operation in bytes |
| kccb.benchmark.datasize.step | uint32 | `2` | `2` or more | Increment between data size iterations |
| kccb.benchmark.datasize.end | uint64 | `4294967296` | `1` or more | Maximum data size after which the benchmark completes in bytes |
| kccb.benchmark.datasize_list | message `DatasizeList` | — | — | A list of data size definitions Part of the `datasizes` oneof — only one of its members may be set at a time. |
| kccb.benchmark.datasize_list.size_bytes | repeated uint64 | `[1073741824]` | `1` or more | List of data sizes in bytes |
| kccb.benchmark.iterations | int32 | `1` | `1`–`4294967295` | Number of benchmark runs per data size |
| kccb.benchmark.channels | message `ChannelsTopology` | — | — | The channels topology configuration specifying how ranks are distributed and connected. |
| kccb.benchmark.channels.channels | repeated message `Channel` | `[]` | — | List of communication channels in the system |
| kccb.benchmark.channels.channels[].algorithm_type | `ALGO_ALL_TO_ALL_PARALLEL`, `ALGO_ALL_TO_ALL_PXN`, `ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING`, `ALGO_ALL_REDUCE_BIDIRECTIONAL_RING`, `ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING`, `ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE`, `ALGO_ALL_GATHER_RING`, `ALGO_REDUCE_SCATTER_RING`, `ALGO_BROADCAST_PARALLEL`, `ALGO_GATHER_PARALLEL`, `ALGO_ALL_TO_ALL_PARALLEL_PP`, `ALGO_ALL_TO_ALL_PXN_PP`, `ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING_PP`, `ALGO_ALL_REDUCE_BIDIRECTIONAL_RING_PP`, `ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING_PP`, `ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE_PP`, `ALGO_ALL_GATHER_RING_PP`, `ALGO_REDUCE_SCATTER_RING_PP`, `ALGO_BROADCAST_PARALLEL_PP`, `ALGO_GATHER_PARALLEL_PP` | `ALGO_UNSPECIFIED` | — | The communication algorithm to use (e.g., ring, tree, etc.) |
| kccb.benchmark.channels.channels[].rank_distribution | message `RankDistribution` | — | — | Specifies how ranks are mapped to this channel |
| kccb.benchmark.channels.channels[].rank_distribution.ascending | message `Ascending` | — | — | Ranks are assigned in increasing order: 0, 1, 2, ... Part of the `distribution` oneof — only one of its members may be set at a time. |
| kccb.benchmark.channels.channels[].rank_distribution.descending | message `Descending` | — | — | Ranks are assigned in decreasing order: N, N-1, ... Part of the `distribution` oneof — only one of its members may be set at a time. |
| kccb.benchmark.channels.channels[].rank_distribution.interleaved | message `Interleaved` | — | — | Ranks are assigned in an alternating pattern: 0, N/2, 1, N/2+1, ... Part of the `distribution` oneof — only one of its members may be set at a time. |
| kccb.benchmark.channels.channels[].rank_distribution.custom | message `Custom` | — | — | Ranks are assigned according to a custom list Part of the `distribution` oneof — only one of its members may be set at a time. |
| kccb.benchmark.channels.channels[].rank_distribution.custom.custom_order | repeated int32 | `[]` | — | Explicit list of rank IDs used in the desired order |
| kccb.benchmark.iteration_append_delay | int32 | `100` | `0`–`10000` | Additional delay between iterations (in ms) |
| workload_replay | message `Config` | — | — | Workload replay configuration Part of the `app_config` oneof — only one of its members may be set at a time. *(not enumerated here — **writing any field below this rejects the trial.** Setting a leaf here selects the `workload_replay` arm of the `app_config` oneof, and the kaidcb definition parses `kccb` only — a future sibling definition (kaidcb_replay) is where this arm belongs)* |
| mix_of_collectives | message `Config` | — | — | Mix of collectives configuration Part of the `app_config` oneof — only one of its members may be set at a time. *(not enumerated here — **writing any field below this rejects the trial.** Setting a leaf here selects the `mix_of_collectives` arm of the `app_config` oneof, and the kaidcb definition parses `kccb` only — a future sibling definition (kaidcb_mix) is where this arm belongs)* |
| binding | message `Binding` | — | — | Rank to logical infra to physical setup binding |
| binding.custom_binding | message `CustomBinding` | — | — | Custom binding configuration that maps ranks to NPUs, configures NIC settings, assigns physical test resources, and optionally defines process groups. Part of the `type` oneof — only one of its members may be set at a time. |
| binding.custom_binding.rank_bindings | repeated message `RankBinding` | `[]` | — | List of bindings that map each rank to a specific logical NPU and its available NICs in the infrastructure. |
| binding.custom_binding.rank_bindings[].infra_ref | message `InfraRef` | — | — | ref to NPU used by this rank |
| binding.custom_binding.rank_bindings[].infra_ref.device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| binding.custom_binding.rank_bindings[].infra_ref.device_index | int32 | `0` | — | 0-based device index |
| binding.custom_binding.rank_bindings[].infra_ref.component_name | string | `""` | — | name of the logical infrastructure component |
| binding.custom_binding.rank_bindings[].infra_ref.component_index | int32 | `0` | — | 0-based component index |
| binding.custom_binding.rank_bindings[].rank_id | int32 | `0` | — | Rank ID |
| binding.custom_binding.rank_bindings[].nic_refs | repeated message `InfraRef` | `[]` | — | list of NICs available to NPU (in the same host) |
| binding.custom_binding.rank_bindings[].nic_refs[].device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| binding.custom_binding.rank_bindings[].nic_refs[].device_index | int32 | `0` | — | 0-based device index |
| binding.custom_binding.rank_bindings[].nic_refs[].component_name | string | `""` | — | name of the logical infrastructure component |
| binding.custom_binding.rank_bindings[].nic_refs[].component_index | int32 | `0` | — | 0-based component index |
| binding.custom_binding.nic_bindings | repeated message `NicBinding` | `[]` | — | List of NIC configuration bindings that specify settings and associated physical bindings for each logical NIC. |
| binding.custom_binding.nic_bindings[].infra_ref | message `InfraRef` | — | — | ref to a NIC defined in the chakra infrastructure |
| binding.custom_binding.nic_bindings[].infra_ref.device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| binding.custom_binding.nic_bindings[].infra_ref.device_index | int32 | `0` | — | 0-based device index |
| binding.custom_binding.nic_bindings[].infra_ref.component_name | string | `""` | — | name of the logical infrastructure component |
| binding.custom_binding.nic_bindings[].infra_ref.component_index | int32 | `0` | — | 0-based component index |
| binding.custom_binding.nic_bindings[].nic_settings | message `NicSettings` | — | — | auto-populated, can be overriden by user *(not enumerated here — every field is documented in the `nic` section below; write it with `helpers.for_all_ranks(n_ranks, nic=...)`)* |
| binding.custom_binding.nic_bindings[].associated_physical_bindings | repeated message `InfraRef` | `[]` | — | flows from this nic may be generated by test ports from any of these associated physical bindings |
| binding.custom_binding.nic_bindings[].associated_physical_bindings[].device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| binding.custom_binding.nic_bindings[].associated_physical_bindings[].device_index | int32 | `0` | — | 0-based device index |
| binding.custom_binding.nic_bindings[].associated_physical_bindings[].component_name | string | `""` | — | name of the logical infrastructure component |
| binding.custom_binding.nic_bindings[].associated_physical_bindings[].component_index | int32 | `0` | — | 0-based component index |
| binding.custom_binding.physical_bindings | repeated message `PhysicalBinding` | `[]` | — | List of bindings that associate logical infrastructure elements with physical test resources such as chassis or servers. |
| binding.custom_binding.physical_bindings[].infra_ref | message `InfraRef` | — | — | reference to the logical infrastructure element that the physical resource represents |
| binding.custom_binding.physical_bindings[].infra_ref.device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| binding.custom_binding.physical_bindings[].infra_ref.device_index | int32 | `0` | — | 0-based device index |
| binding.custom_binding.physical_bindings[].infra_ref.component_name | string | `""` | — | name of the logical infrastructure component |
| binding.custom_binding.physical_bindings[].infra_ref.component_index | int32 | `0` | — | 0-based component index |
| binding.custom_binding.physical_bindings[].platform | `PLATFORM_KEYS_NCCL_TEST`, `PLATFORM_KEYS_SW_AGENT`, `PLATFORM_KEYS_HW`, `PLATFORM_EXTERNAL`, `SCP_SIMULATION` | `PLATFORM_UNSPECIFIED` | — | Platform |
| binding.custom_binding.physical_bindings[].chassis_location | message `ChassisInfo` | — | — | with Keysight Hardware platforms Part of the `physical_ref` oneof — only one of its members may be set at a time. |
| binding.custom_binding.physical_bindings[].chassis_location.address | string | `""` | — | Chassis IP Address or FQDN |
| binding.custom_binding.physical_bindings[].chassis_location.port | string | `1` | `1` or more | Chassis port. Formats <front-panel-port> or <front-panel-port>.<fanout>. Examples: '1' or '1.4' |
| binding.custom_binding.physical_bindings[].server_location | message `ServerInfo` | — | — | with NCCL + Keysight Software platforms Part of the `physical_ref` oneof — only one of its members may be set at a time. |
| binding.custom_binding.physical_bindings[].server_location.address | string | `""` | — | Server IP address or FQDN |
| binding.custom_binding.physical_bindings[].server_location.nic_interface | string | `""` | — | NIC interface name |
| binding.custom_binding.physical_bindings[].layer1 | message `Layer1` | — | — | Layer 1 physical settings such as link speed, duplex mode, and physical layer parameters. *(not enumerated here — every field is documented in the `layer1` section below; write it with `helpers.for_all_ranks(n_ranks, layer1=...)`)* |
| binding.custom_binding.physical_bindings[].capture | message `PacketCapture` | — | — | packet capture settings *(not enumerated here — every field is documented in the `capture` section below; write it with `helpers.for_all_ranks(n_ranks, capture=...)`)* |
| binding.custom_binding.process_groups | repeated message `ProcessGroup` | `[]` | — | Process groups defining how NPUs are grouped for collective operations. |
| binding.custom_binding.process_groups[].name | string | `""` | — | A unique name for this process group, used to link workloads in the mix of collectives config. |
| binding.custom_binding.process_groups[].npus | repeated message `InfraRef` | `[]` | — | References to the logical NPUs that are part of this process group. |
| binding.custom_binding.process_groups[].npus[].device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| binding.custom_binding.process_groups[].npus[].device_index | int32 | `0` | — | 0-based device index |
| binding.custom_binding.process_groups[].npus[].component_name | string | `""` | — | name of the logical infrastructure component |
| binding.custom_binding.process_groups[].npus[].component_index | int32 | `0` | — | 0-based component index |
| binding.infrastructure_profile | message `InfraProfile` | — | — | the Binding keeps a copy of the infrastructure profile so that Trials can be re-run with the original versions of (potentially modified) profiles.InfraProfile *(not enumerated here — the server's echo of the `infrastructure` region, documented as a root of its own below)* |
| binding.infrastructure | message `Infrastructure` | — | — | low-level chakra infrastructure matching infrastructure_profile *(not enumerated here — the low-level `keysight_chakra.infra` graph the server derives from the `infrastructure` region — a different message from the `dse_infra.Infrastructure` root documented below, not another view of it)* |
| binding.infra_annotations | repeated message `Annotation` | `[]` | — | Annotations for low-level chakra infrastructure. *(not enumerated here — annotations on the server's derived infrastructure graph)* |
| binding.platform_regions | repeated message `PlatformRegion` | `[]` | — | Assigns platforms to different regions of the infrastructure. Should be populated by the server and be a copy of the platform_regions sent in CreateBindingRequest. |
| binding.platform_regions[].region | message `InfraRegion` | — | — | The infrastructure region to which a platform will be assigned. Defines the boundary components that comprise the region. |
| binding.platform_regions[].region.boundary_refs | repeated message `InfraRef` | `[]` | — | These components mark the boundary of a region within the infrastructure. |
| binding.platform_regions[].region.boundary_refs[].device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| binding.platform_regions[].region.boundary_refs[].device_index | int32 | `0` | — | 0-based device index |
| binding.platform_regions[].region.boundary_refs[].component_name | string | `""` | — | name of the logical infrastructure component |
| binding.platform_regions[].region.boundary_refs[].component_index | int32 | `0` | — | 0-based component index |
| binding.platform_regions[].platform | `PLATFORM_KEYS_NCCL_TEST`, `PLATFORM_KEYS_SW_AGENT`, `PLATFORM_KEYS_HW`, `PLATFORM_EXTERNAL`, `SCP_SIMULATION` | `PLATFORM_UNSPECIFIED` | — | The platform type to assign to this infrastructure region for testing. |
| trial_meta | message `TrialMeta` | — | — | hold version info |
| trial_meta.model_version | string | `""` | — | The unique identifier for the trial |
| trial_meta.is_readonly | bool | `false` | — | The is_readonly is set if the config cannot be used to run a trial. E.g. part of the config not exposed by the UI is removed before saving. The configuration can be inspected in the UI, but a trial will fail to run. |
| impairments | message `Impairments` | — | — | List of impairment metrics |
| impairments.packet_drop | message `PacketDrop` | — | — | Configuration for packet drop impairment |
| impairments.packet_drop.enabled | bool | `False` | — | Whether packet drop is enabled or not |
| impairments.packet_drop.match_conditions | repeated message `MatchConditions` | `[]` | — | List of match condition sets (OR logic) |
| impairments.packet_drop.match_conditions[].location | `LOCATION_SRC`, `LOCATION_DST` | `Location.LOCATION_SRC` | — | Impair either on Src or Dst side |
| impairments.packet_drop.match_conditions[].collective | message `CollectiveMatchConditions` | — | — | Collective communication flow to match |
| impairments.packet_drop.match_conditions[].collective.src_nic | message `InfraRef` | — | — | Match a source NIC |
| impairments.packet_drop.match_conditions[].collective.src_nic.device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| impairments.packet_drop.match_conditions[].collective.src_nic.device_index | int32 | `0` | — | 0-based device index |
| impairments.packet_drop.match_conditions[].collective.src_nic.component_name | string | `""` | — | name of the logical infrastructure component |
| impairments.packet_drop.match_conditions[].collective.src_nic.component_index | int32 | `0` | — | 0-based component index |
| impairments.packet_drop.match_conditions[].collective.dst_nic | message `InfraRef` | — | — | Match a destination NIC |
| impairments.packet_drop.match_conditions[].collective.dst_nic.device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| impairments.packet_drop.match_conditions[].collective.dst_nic.device_index | int32 | `0` | — | 0-based device index |
| impairments.packet_drop.match_conditions[].collective.dst_nic.component_name | string | `""` | — | name of the logical infrastructure component |
| impairments.packet_drop.match_conditions[].collective.dst_nic.component_index | int32 | `0` | — | 0-based component index |
| impairments.packet_drop.match_conditions[].collective.flow_index | uint32 | `0` | `0`–`16777215` | Match a particular flow from a source to a destination |
| impairments.packet_drop.match_conditions[].packet | repeated message `PacketConditions` | `[]` | — | Packet-level conditions to match |
| impairments.packet_drop.match_conditions[].packet[].rdma | message `RdmaMatchConditions` | — | — | Match conditions specific to RDMA packets Part of the `packet_conditions` oneof — only one of its members may be set at a time. |
| impairments.packet_drop.match_conditions[].packet[].rdma.opcode_list | repeated message `RdmaOpcodeMatch` | `[]` | — | Match any of a list of RDMA opcode values |
| impairments.packet_drop.match_conditions[].packet[].rdma.opcode_list[].value | `RDMA_OPCODE_FIRST`, `RDMA_OPCODE_MIDDLE`, `RDMA_OPCODE_LAST`, `RDMA_OPCODE_SOURCE_ANY`, `RDMA_OPCODE_ACK`, `RDMA_OPCODE_NACK`, `RDMA_OPCODE_DESTINATION_ANY` | `RdmaOpcode.RDMA_OPCODE_SOURCE_ANY` | up to `255` | Specify the RDMA opcode value |
| impairments.packet_drop.skip_count | uint32 | `0` | `0`–`16777215` | Wait for this many matches before applying the impairment |
| impairments.packet_drop.drop_count | uint32 | `1` | `1`–`16777215` | Number of packets to be dropped. For Rx, must be 1. |
| impairments.packet_reorder | message `PacketReorder` | — | — | Configuration for packet reorder impairment |
| impairments.packet_reorder.enabled | bool | `False` | — | Whether packet reorder is enabled or not |
| impairments.packet_reorder.match_conditions | repeated message `MatchConditions` | `[]` | — | List of match condition sets (OR logic) |
| impairments.packet_reorder.match_conditions[].location | `LOCATION_SRC`, `LOCATION_DST` | `Location.LOCATION_SRC` | — | Impair either on Src or Dst side |
| impairments.packet_reorder.match_conditions[].collective | message `CollectiveMatchConditions` | — | — | Collective communication flow to match |
| impairments.packet_reorder.match_conditions[].collective.src_nic | message `InfraRef` | — | — | Match a source NIC |
| impairments.packet_reorder.match_conditions[].collective.src_nic.device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| impairments.packet_reorder.match_conditions[].collective.src_nic.device_index | int32 | `0` | — | 0-based device index |
| impairments.packet_reorder.match_conditions[].collective.src_nic.component_name | string | `""` | — | name of the logical infrastructure component |
| impairments.packet_reorder.match_conditions[].collective.src_nic.component_index | int32 | `0` | — | 0-based component index |
| impairments.packet_reorder.match_conditions[].collective.dst_nic | message `InfraRef` | — | — | Match a destination NIC |
| impairments.packet_reorder.match_conditions[].collective.dst_nic.device_instance_name | string | `""` | — | name of the logical infrastructure device (e.g. the value dse_infra.GenericHost.name was set to) |
| impairments.packet_reorder.match_conditions[].collective.dst_nic.device_index | int32 | `0` | — | 0-based device index |
| impairments.packet_reorder.match_conditions[].collective.dst_nic.component_name | string | `""` | — | name of the logical infrastructure component |
| impairments.packet_reorder.match_conditions[].collective.dst_nic.component_index | int32 | `0` | — | 0-based component index |
| impairments.packet_reorder.match_conditions[].collective.flow_index | uint32 | `0` | `0`–`16777215` | Match a particular flow from a source to a destination |
| impairments.packet_reorder.match_conditions[].packet | repeated message `PacketConditions` | `[]` | — | Packet-level conditions to match |
| impairments.packet_reorder.match_conditions[].packet[].rdma | message `RdmaMatchConditions` | — | — | Match conditions specific to RDMA packets Part of the `packet_conditions` oneof — only one of its members may be set at a time. |
| impairments.packet_reorder.match_conditions[].packet[].rdma.opcode_list | repeated message `RdmaOpcodeMatch` | `[]` | — | Match any of a list of RDMA opcode values |
| impairments.packet_reorder.match_conditions[].packet[].rdma.opcode_list[].value | `RDMA_OPCODE_FIRST`, `RDMA_OPCODE_MIDDLE`, `RDMA_OPCODE_LAST`, `RDMA_OPCODE_SOURCE_ANY`, `RDMA_OPCODE_ACK`, `RDMA_OPCODE_NACK`, `RDMA_OPCODE_DESTINATION_ANY` | `RdmaOpcode.RDMA_OPCODE_SOURCE_ANY` | up to `255` | Specify the RDMA opcode value |
| impairments.packet_reorder.skip_count | uint32 | `0` | `0`–`16777215` | Wait for this many matches before applying the impairment |
| impairments.packet_reorder.reorder_count | uint32 | `1` | `1`–`511` | Number of packets to be sent out-of-order. Out-Of-Order Count plus Hold Count must be less than 512. The reordering stops when the sender receives a NAK and starts retransmitting. |
| impairments.packet_reorder.hold_count | uint32 | `1` | `1`–`511` | Wait for this many packets to be sent before sending the out-of-order packets. |
| sim_advanced_config | message `SimAdvancedConfig` | — | — | Simulation platform configuration (ASTRA-sim Service or NS3-sim Cloud). Server credentials and AstraSim Server IP are sent via DseService.SetGlobalSettings and are never stored in the trial. |
| sim_advanced_config.ns3sim_advanced_config | message `Ns3SimAdvancedConfig` | — | — | ns3sim cloud platform (credentials sent via DseService.SetGlobalSettings). Part of the `platform_config` oneof — only one of its members may be set at a time. |
| sim_advanced_config.astra_advanced_config | message `AstraAdvancedConfig` | — | — | ASTRA-sim platform (server IP sent via DseService.SetGlobalSettings). Part of the `platform_config` oneof — only one of its members may be set at a time. |
| sim_advanced_config.astra_advanced_config.sim_astra_backend | `ANALYTICAL_CONGESTION_AWARE`, `NS3`, `ANALYTICAL_CONGESTION_UNAWARE` | `SIM_ASTRA_BACKEND_UNSPECIFIED` | — | Network simulator backend used by ASTRA-sim |

### `nic` — `common.NicSettings`

Per-rank NIC settings: addressing, congestion control (ECN / PFC / DCQCN), VLAN tagging, QoS, packet capture, and transport-specific settings. Reached at `trial.binding.custom_binding.nic_bindings[i].nic_settings`, or written for every rank at once with `helpers.for_all_ranks(n_ranks, nic=...)`. `mac_address`, `ipv4_addressing`, `ethernet_mtu`, the PFC off-state and `roce_transport_settings` are *seeded* from the deployed topology and from fabricgym's defaults before your values merge, so writing one overrides the seed. `validate_trial` then checks the assembled result by value — a gateway that disagrees with the fabric SVI is an error whoever wrote it.

| Path | Type | Vendor default | Vendor bounds | Description |
| --- | --- | --- | --- | --- |
| ethernet_mtu | int32 | `8192` | `68`–`14000` | Ethernet Maximum transmission unit |
| ipv4_addressing | message `Ipv4Addressing` | — | — | IPv4 Addressing specifics Part of the `ip_addressing` oneof — only one of its members may be set at a time. |
| ipv4_addressing.ip_address | string | `192.0.2.2` | — | IP address |
| ipv4_addressing.ip_prefix | uint32 | `24` | `1`–`32` | IP prefix |
| ipv4_addressing.ip_gateway_address | string | `192.0.2.1` | — | Gateway IP address |
| ipv6_addressing | message `Ipv6Addressing` | — | — | IPv6 Addressing specifics Part of the `ip_addressing` oneof — only one of its members may be set at a time. |
| ipv6_addressing.ip_address | string | `2001:db8::2` | — | IP address |
| ipv6_addressing.ip_prefix | uint32 | `32` | `1`–`128` | IP prefix |
| ipv6_addressing.ip_gateway_address | string | `2001:db8::1` | — | Gateway IP address |
| qos | message `Qos` | — | — | Quality of service |
| qos.priority_trust_mode | `TRUST_DSCP` | `TRUST_UNSPECIFIED` | — | Priority Trust Mode |
| qos.map_dscp_to_prio | map<int32, int32> | `{}` | `0` or more | DSCP to priority mapping |
| qos.map_prio_to_traffic_class | map<int32, int32> | `{}` | `0` or more | Priority to traffic class mapping |
| congestion_control | message `CongestionControl` | — | — | Congestion control |
| congestion_control.ecn | message `ExplicitCongestionNotifications` | — | — | Explicit Congestion Notification |
| congestion_control.ecn.cnp_dscp | int32 | `48` | `0`–`63` | DSCP of CNP packets |
| congestion_control.ecn.data_ecn_bits | `ECN_DISABLED`, `ECN_ECT1`, `ECN_ECT0` | `common.EcnBits.ECN_ECT1` | — | ECN bits for data packets |
| congestion_control.ecn.control_ecn_bits | `ECN_DISABLED`, `ECN_ECT1`, `ECN_ECT0` | `common.EcnBits.ECN_ECT1` | — | ECN bits for control packets |
| congestion_control.ecn.cnp_ecn_bits | `ECN_DISABLED`, `ECN_ECT1`, `ECN_ECT0` | `common.EcnBits.ECN_ECT1` | — | ECN bits for CNP packets |
| congestion_control.pfc | message `PriorityFlowControl` | — | — | Priority Flow Control |
| congestion_control.pfc.enabled | bool | `True` | — | Enable/disable Priority Flow Control |
| congestion_control.pfc.priorities | repeated int32 | `[3]` | `0`–`7` | List of priorities |
| congestion_control.dcqcn_rate_control | message `DCQCNRateControl` | — | — | Data Center Quantized Congestion Notification |
| congestion_control.dcqcn_rate_control.enabled | bool | `False` | — | Enable/disable DCQCN |
| congestion_control.dcqcn_rate_control.alpha_factor | int32 | `1019` | `0`–`1023` | Factor to update Alpha every update period (fixed point fraction of 2^10) |
| congestion_control.dcqcn_rate_control.alpha_interval | int32 | `21` | `1`–`131071` | Alpha update period (microseconds) |
| congestion_control.dcqcn_rate_control.initial_alpha | int32 | `1023` | `1`–`1023` | Initial Alpha value |
| congestion_control.dcqcn_rate_control.rate_after_first_cnp | int32 | `10000` | `1`–`1600000` | Current and target rate limit set after first CNP (Mbps) |
| congestion_control.dcqcn_rate_control.rate_decrement_factor | float | `50` | `0`–`100` | Maximal ratio of rate decrease in a single event (percentage) |
| congestion_control.dcqcn_rate_control.min_rate_limit | int32 | `1` | `1`–`1600000` | Minimal rate limit of the QP (Mbps) |
| congestion_control.dcqcn_rate_control.rate_decrement_coefficient | int32 | `11` | `10`–`11` | The coefficient between Alpha and the rate reduction factor |
| congestion_control.dcqcn_rate_control.rate_decrement_interval | int32 | `21` | `1`–`2147483647` | The minimum time period between rate reductions (microseconds) |
| congestion_control.dcqcn_rate_control.clamp_target_rate | bool | `False` | — | If enabled, whenever a CNP is processed, the target rate will be updated to the current rate |
| congestion_control.dcqcn_rate_control.rate_increment_interval | int32 | `300` | `1`–`131071` | The time period between rate increase events (microseconds) |
| congestion_control.dcqcn_rate_control.rate_increment_byte_counter | int32 | `32767` | `1`–`32767` | The sent bytes counter between rate increase events (64B) |
| congestion_control.dcqcn_rate_control.rate_increment_threshold | int32 | `1` | `1`–`31` | The threshold of rate increase events for moving to next rate increase phase |
| congestion_control.dcqcn_rate_control.additive_rate_increment | int32 | `5` | `1`–`1600000` | The rate increase value in the Additive Increase phase (Mbps) |
| congestion_control.dcqcn_rate_control.hyper_rate_increment | int32 | `50` | `1`–`1600000` | The rate increase value in the Hyper Increase phase (Mbps) |
| congestion_control.dcqcn_rate_control.time_between_cnps | int32 | `4` | `1`–`255` | Minimal time between two consecutive CNPs sent (microseconds) |
| packet_capture | message `PacketCapture` | — | — | Packet capture |
| packet_capture.enabled | bool | `False` | — | Enable/disable packet capture |
| packet_capture.capture_max_file_size | uint32 | `10485760` | `0`–`268435456` | Size of the capture file size in bytes. |
| packet_capture.buffer_full_action | `BUFFER_ACTION_STOP` | `BufferFullAction.BUFFER_ACTION_OVERRIDE` | — | What to do when the capture buffer is full |
| packet_capture.packet_slice_size | uint32 | `80` | `0`–`262144` | Size of each packet slice in bytes. If set to 0, the entire packet is captured |
| mac_address | string | `00:00:00:00:00:00` | — | MAC address |
| vlan | message `Vlan` | — | — | VLAN Tags |
| vlan.enabled | bool | `False` | — | Enable/Disable VLAN |
| vlan.vlan_tags | repeated message `VlanTag` | `0` | `0`–`1` | List of VLAN tags |
| vlan.vlan_tags[].priority | int32 | `0` | `0`–`7` | VLAN Priority |
| vlan.vlan_tags[].vlan_id | int32 | `1` | `1`–`4094` | VLAN ID |
| roce_transport_settings | message `Rocev2TransportSettings` | — | — | ROCEv2 Transport specific settings Part of the `transport` oneof — only one of its members may be set at a time. |
| roce_transport_settings.ack_dscp | int32 | `26` | `0`–`63` | Configures the ACK DSCP value for RoCEv2 protocol |
| roce_transport_settings.nack_dscp | int32 | `26` | `0`–`63` | Configures the NACK DSCP value for RoCEv2 protocol |
| roce_transport_settings.data_dscp | int32 | `26` | `0`–`63` | Configures DSCP value for RoCEv2 data packets |

### `layer1` — `common.Layer1`

Port-level PHY settings, per rank, at `trial.binding.custom_binding.physical_bindings[i].layer1`. `speed_mode` is seeded from the deployed topology and overridable — write the path, or use `--speed-mode` / `helpers.for_all_ranks(n_ranks, layer1=helpers.speed_mode(...))`. A wrong speed drops the link, which is loud, so seeding it rather than enforcing it is safe.

| Path | Type | Vendor default | Vendor bounds | Description |
| --- | --- | --- | --- | --- |
| speed_mode | `MODE_100GE_NRZ_RS_FEC`, `MODE_100GE_NRZ_NO_FEC`, `MODE_100GE_PAM4_53G_KP4_FEC`, `MODE_100GE_PAM4_106G_RS_FEC`, `MODE_100GE_PAM4_106G_KP4_FEC`, `MODE_200GE_PAM4_53G_KP4_FEC`, `MODE_200GE_PAM4_106G_KP4_FEC`, `MODE_400GE_PAM4_53G_KP4_FEC`, `MODE_400GE_PAM4_106G_KP4_FEC`, `MODE_400GE_PAM4_212G_KP4_FEC`, `MODE_800GE_PAM4_106G_KP4_FEC`, `MODE_800GE_PAM4_212G_KP4_FEC` | `SpeedMode.MODE_400GE_PAM4_106G_KP4_FEC` | — | Speed, modulation and FEC mode |
| auto_negotiate | bool | `False` | — | Enable/disable auto negotiation |
| link_training | bool | `False` | — | Enable/disable link training |
| ieee_defaults | bool | `False` | — | Enable/disable IEEE Defaults. This setting takes precedence over auto-negotiation and link training |

### `capture` — `common.PacketCapture`

Packet capture configuration, per rank, at `trial.binding.custom_binding.physical_bindings[i].capture` — or `helpers.for_all_ranks(n_ranks, capture=...)`. fabricgym holds no default here and never writes the field, so a capture config the server's binding shell arrived with survives assembly untouched.

| Path | Type | Vendor default | Vendor bounds | Description |
| --- | --- | --- | --- | --- |
| enabled | bool | `False` | — | Enable/disable packet capture |
| capture_max_file_size | uint32 | `10485760` | `0`–`268435456` | Size of the capture file size in bytes. |
| buffer_full_action | `BUFFER_ACTION_STOP` | `BufferFullAction.BUFFER_ACTION_OVERRIDE` | — | What to do when the capture buffer is full |
| packet_slice_size | uint32 | `80` | `0`–`262144` | Size of each packet slice in bytes. If set to 0, the entire packet is captured |

### `infrastructure` — `dse_infra.Infrastructure`

The host and fabric shape described to DSE, and an input to `CreateBinding` rather than a field of `Trial` — which is why it is a region of its own. `fabric` is derived from the deployed topology as a *seed*, so writing it is how a deliberate blackbox comparison against that derived Clos is expressed. `host.count` is derived from the endpoint list and `host.<arm>.npu_count`, and is re-asserted after your values merge — see "structural writes" below. Set the npu_count instead; it is the input the count is computed from.

| Path | Type | Vendor default | Vendor bounds | Description |
| --- | --- | --- | --- | --- |
| host | message `Host` | — | — | The type of host used in the infrastructure. |
| host.count | uint32 | `4` | `1`–`8192` | Number of hosts |
| host.zionex | message `ZionexHost` | — | — | Zionex host type. Part of the `host_type` oneof — only one of its members may be set at a time. |
| host.zionex.name | string | `""` | — | The name identifier for this Zionex host instance. |
| host.generic | message `GenericHost` | — | — | Generic host type. Part of the `host_type` oneof — only one of its members may be set at a time. |
| host.generic.name | string | `""` | — | The name of the generic host. |
| host.generic.npu_count | uint32 | `1` | `1`–`8` | Number of NPUs |
| host.generic.custom_bandwidth_gbps | uint32 | `1600` | `0` or more | A value of 0 signifies no NPU-to-NPU interconnect within the host. If non-zero, each NPU within the host will be interconnected via a generic link attached to a single generic switch. Part of the `npu_interconnect_bandwidth` oneof — only one of its members may be set at a time. |
| host.generic.nvlink_version_bandwidth | `NVLINK_VERSION_BANDWIDTH_UNSPECIFIED` | `NVLinkVersionBandwidth.NVLINK_VERSION_BANDWIDTH_UNSPECIFIED` | — | The bandwidth of NVLink by version. Part of the `npu_interconnect_bandwidth` oneof — only one of its members may be set at a time. |
| host.rackplane | message `RackPlaneHost` | — | — | EXPERIMENTAL Part of the `host_type` oneof — only one of its members may be set at a time. |
| host.rackplane.npu_count | uint32 | `1` | `1`–`8` | Number of NPUs (per host) |
| host.rackplane.scale_up_nic_count | uint32 | `4` | `1`–`64` | Number of NICs connected to the scale-up network (per host) |
| host.rackplane.scale_out_nic_count | uint32 | `0` | `0`–`64` | Number of NICs connected to the scale-out network (per host) |
| host.rackplane.name | string | `""` | — | The name identifier for this RackPlane host instance. |
| host.trayrack | message `TrayRackHost` | — | — | EXPERIMENTAL Part of the `host_type` oneof — only one of its members may be set at a time. |
| host.trayrack.npu_count | uint32 | `1` | `1`–`8` | Number of NPUs (per host) |
| host.trayrack.scale_up_nic_count | uint32 | `1` | `1`–`64` | Number of host-level NICs connected to the scale-up network (per host) |
| host.trayrack.tray_nic_share | uint32 | `0` | `0`–`64` | Number of tray-level scale-out NICs allocated to each host |
| host.trayrack.nic_assignment_mode | `TRAY_RACK_NIC_ASSIGNMENT_MODE_SHARED`, `TRAY_RACK_NIC_ASSIGNMENT_MODE_DEDICATED` | `TrayRackNicAssignmentMode.TRAY_RACK_NIC_ASSIGNMENT_MODE_DEDICATED` | — | Whether every NPU shares all host-level scale-up NICs or owns a dedicated slice |
| host.trayrack.name | string | `""` | — | The name identifier for this TrayRack host instance. |
| host.use_npu_interconnect | bool | `false` | — | Emulate data transfer over NPU-to-NPU links within each host. If set to true, data transfers between interconnected ranks within a host will be emulated. |
| fabric | message `Fabric` | — | — | Specifies thes fabric topology used in the infrastructure. |
| fabric.blackbox | message `BlackboxFabric` | — | — | Non-detailed generic fabric (a blackbox) Part of the `type` oneof — only one of its members may be set at a time. |
| fabric.blackbox.name | string | `""` | — | Fabric name |
| fabric.clos | message `ClosFabric` | — | — | Multi stage Clos fabric Part of the `type` oneof — only one of its members may be set at a time. |
| fabric.clos.host_count | uint32 | `1` | `1` or more | Number of hosts connected to the fabric |
| fabric.clos.host_nic_speed | message `InfraBandwidth` | — | — | Speed of NICs on hosts. |
| fabric.clos.host_nic_speed.custom_gbps | uint32 | `50` | `0`–`1600` | A value of 0 signifies no connection between two devices in infrastructure. Part of the `infra_bandwidth` oneof — only one of its members may be set at a time. |
| fabric.clos.host_nic_speed.fabric_speed | `SPEED_100G`, `SPEED_200G`, `SPEED_400G`, `SPEED_800G` | `common.SpeedType.SPEED_100G` | — | The speed of the infrastructure fabric. Part of the `infra_bandwidth` oneof — only one of its members may be set at a time. |
| fabric.clos.host_max_ports_up_to_peer | message `MaxPortsUpToPeer` | `-1` | — | The maximum number of links that can connect a host to a single Tier-0 switch. |
| fabric.clos.host_max_ports_up_to_peer.port_count | uint32 | `1` | `1` or more | Use a specified port count. If 'use_max' is True, this value will be ignored. |
| fabric.clos.host_max_ports_up_to_peer.use_max | bool | `True` | — | Let the topology-builder calculate and use the maximum possible port count. If set to True, any specified port count will be ignored. |
| fabric.clos.host_wiring_schema | `FAIR_DISTRIBUTION`, `LEFT_TO_RIGHT`, `RAIL_OPTIMIZED` | `HostWiringSchema.LEFT_TO_RIGHT` | — | Method for wiring hosts to Tier-0 switches. |
| fabric.clos.spine_wiring_schema | `FULLY_CONNECTED`, `SPINE_SETS` | `SpineWiringSchema.FULLY_CONNECTED` | — | Method for wiring Tier-(n-1) switches to spine (highest tier) switches. |
| fabric.clos.tier_configs | repeated message `TierConfig` | `[]` | — | The configurations for each tier in the fabric. The first element in the list corresponds to the leaf tier, the second to the tier above it, and so on. |
| fabric.clos.tier_configs[].switch_radix | uint32 | `4` | `2`–`512` | Radix of all switches on this tier. |
| fabric.clos.tier_configs[].oversubscription_ratio | message `OversubscriptionRatio` | — | — | The oversubscription ratio for this tier, expressed as downlink_factor:uplink_factor. This determines the ratio of downward-facing to upward-facing port bandwidth. |
| fabric.clos.tier_configs[].oversubscription_ratio.downlink_factor | uint32 | `1` | `1` or more | The value of <downlink_factor> in an oversubscription ratio (<downlink_factor>, <uplink_factor>). |
| fabric.clos.tier_configs[].oversubscription_ratio.uplink_factor | uint32 | `1` | `1` or more | The value of <uplink_factor> in an oversubscription ratio (<downlink_factor>, <uplink_factor>). |
| fabric.clos.tier_configs[].port_speed | message `InfraBandwidth` | — | — | Port speed (Gbps) of all switches on this tier. |
| fabric.clos.tier_configs[].port_speed.custom_gbps | uint32 | `50` | `0`–`1600` | A value of 0 signifies no connection between two devices in infrastructure. Part of the `infra_bandwidth` oneof — only one of its members may be set at a time. |
| fabric.clos.tier_configs[].port_speed.fabric_speed | `SPEED_100G`, `SPEED_200G`, `SPEED_400G`, `SPEED_800G` | `common.SpeedType.SPEED_100G` | — | The speed of the infrastructure fabric. Part of the `infra_bandwidth` oneof — only one of its members may be set at a time. |
| fabric.clos.tier_configs[].max_ports_up_to_peer | message `MaxPortsUpToPeer` | — | — | The maximum number of links that can connect a switch on this tier to a single switch on the next tier. |
| fabric.clos.tier_configs[].max_ports_up_to_peer.port_count | uint32 | `1` | `1` or more | Use a specified port count. If 'use_max' is True, this value will be ignored. |
| fabric.clos.tier_configs[].max_ports_up_to_peer.use_max | bool | `True` | — | Let the topology-builder calculate and use the maximum possible port count. If set to True, any specified port count will be ignored. |
| fabric.clos.tier_configs[].max_ports_down_from_device | message `MaxPortsDownFromDevice` | — | — | The maximum number of ports on each switch that can be used to connect to a lower device. |
| fabric.clos.tier_configs[].max_ports_down_from_device.port_count | uint32 | `1` | `1` or more | Use a specified port count. If 'use_half' is True, this value will be ignored. |
| fabric.clos.tier_configs[].max_ports_down_from_device.use_half | bool | `True` | — | Use 1/2 of the switch radix. If set to True, any specified port count will be ignored. |
| fabric.rackplane | message `RackPlaneFabric` | — | — | Rackplane fabric Part of the `type` oneof — only one of its members may be set at a time. |
| fabric.rackplane.rack_count | uint32 | `1` | `1`–`1024` | Number of racks in the fabric |
| fabric.rackplane.hosts_per_rack | uint32 | `1` | `1`–`1024` | Number of hosts per rack |
| fabric.rackplane.scale_out_switch_speed | `SPEED_100G`, `SPEED_200G`, `SPEED_400G`, `SPEED_800G` | `common.SpeedType.SPEED_800G` | — | Ethernet speed on inter-rack links via scale-out switches |
| fabric.rackplane.scale_up_switch_speed | `SPEED_100G`, `SPEED_200G`, `SPEED_400G`, `SPEED_800G` | `common.SpeedType.SPEED_800G` | — | Ethernet speed inside a rack on the scale-up network |
| fabric.trayrack | message `TrayRackFabric` | — | — | Tray-rack fabric Part of the `type` oneof — only one of its members may be set at a time. |
| fabric.trayrack.tray_count | uint32 | `1` | `1`–`1024` | Number of trays in the rack |
| fabric.trayrack.hosts_per_tray | uint32 | `1` | `1`–`1024` | Number of hosts per tray |
| fabric.trayrack.tray_scale_out_nic_count | uint32 | `0` | `0`–`1024` | Total number of tray-level scale-out NICs available on each tray |
| fabric.trayrack.host_nics_per_switch | uint32 | `1` | `1`–`64` | Number of consecutive host-level NICs assigned to each scale-up switch plane |
| fabric.trayrack.scale_up_switch_speed | `SPEED_100G`, `SPEED_200G`, `SPEED_400G`, `SPEED_800G` | `common.SpeedType.SPEED_800G` | — | Ethernet speed used for tray-rack intra-rack links |

## Structural writes

Everything in the tables above is writable, and a value you write reaches
the wire as written. These four paths are the exception, and they are the
whole exception: fabricgym writes them *after* your values merge, so a
passthrough write to one is silently overwritten rather than rejected.

They are here because there is no user-expressible alternative — each is
identity or provenance rather than configuration. Nothing else is
re-asserted: the topology-derived speed, addressing, congestion control and
`infrastructure.fabric` are all *seeds*, merged before your values, so
writing one of those paths overrides it. That is how a deliberate blackbox
comparison, a per-rank address plan, or a non-default port speed is
expressed.

Whether a value is *correct* is a separate question from who wrote it:
`validate_trial` checks the assembled trial by value, so a gateway that
disagrees with the fabric SVI is an error whether you wrote it or fabricgym
computed it.

| Path | Why it is not a parameter |
| --- | --- |
| `trial.platform` | The platform is fixed to the chassis hardware platform. It is not a parameter of the trial; `build_trial` writes it after your values merge. |
| `trial.tags` | Your own labels survive — write `tags` and they are kept. fabricgym rebuilds the list around them to re-add the `fabricgym` marker, the provenance strings read off the assembled trial, and the `uuid:` entry that by-id job control finds the trial by. |
| `trial.binding.custom_binding.physical_bindings[].chassis_location` | The chassis address and port say which physical port of which chassis a rank runs on. They come from the deployed topology, and a trial silently aimed at the wrong port is a lab-hardware error rather than a wrong parameter — nothing downstream checks it. Re-asserted after the merge. |
| `infrastructure.host.count` | Derived from the endpoint list divided by `infrastructure.host.<arm>.npu_count`. Set the npu_count — that is the input; the count is the result. |

## Our defaults

Every value below is fabricgym's opinion, applied before a params file's own passthrough values are merged on top — not a vendor proto default. Any field *not* listed here takes the vendor's own proto default instead (shown in the passthrough tables above).

`infrastructure.fabric` is deliberately absent rather than merely unmentioned: it is derived from the deployed topology, so it belongs in the seed layer rather than the opinions layer. It is still overridable — the derived value merges before your passthrough, exactly like the values listed here.

The DCQCN values under `nic.congestion_control.dcqcn_rate_control` are the recorded reference operating point (0 ReTx at approximately 95 Gbps on the reference RoCEv2 lab run) — changing any of them is a default operating-point change, not a docs fix.

The third column is the vendor's own declared default, and the rows marked **we diverge** are the ones where fabricgym deliberately disagrees with it. Those are the rows to read first: a trial that behaves unlike the vendor's documented out-of-the-box shape does so *because of a row marked here*, and writing the path yourself puts you back on the vendor's value.

One divergence is a range rather than a value and so is not in the tables: the vendor accepts an `ethernet_mtu` from `68` to `14000`, and `validate_trial` rejects anything outside `1084`–`9216`. The lower bound is the smallest IB MTU worth measuring plus the RoCEv2 WRITE headers that ride under it, so it rejects a typo like the vendor's own floor of `68` while leaving every IBTA tier a sweep might vary reachable — including 1024, which a rounder-looking floor of 1500 would have excluded. Above the upper bound no NIC in this lab carries. Note that the band says nothing about whether the *fabric* carries what you set: an MTU inside the range but larger than the fabric's own is the classic silent failure, and values off the common set warn for that reason.

### `trial`

| Path | Our value | Vendor default |
| --- | --- | --- |
| `trial.workspace.name` | `collective` | `Default` — **we diverge** |
| `trial.rocev2.rdma_message_size` | `131072` | `131072` |
| `trial.rocev2.qps_per_rankpair` | `1` | `1` |
| `trial.rocev2.qp_negotiation` | `METHOD_AUTOMATIC` | `RoCEv2QPNegotiationMethod.METHOD_AUTOMATIC` |
| `trial.rocev2.verb` | `VERB_WRITE` | `RDMAVerb.VERB_WRITE` |
| `trial.rocev2.retx_retry_interval_ms` | `1` | `268` — **we diverge** |
| `trial.rocev2.ack_request_interval` | `32` | `32` |
| `trial.rocev2.support_rx_reordering` | `False` | `False` |
| `trial.tags` | `['single']` | — |
| `trial.kccb.benchmark.collective_algorithm.system` | `ALGO_ALL_TO_ALL_PARALLEL` | `AlgorithmType.ALGO_ALL_TO_ALL_PARALLEL` |
| `trial.kccb.benchmark.datasize.start` | `2147483648` | `134217728` — **we diverge** |
| `trial.kccb.benchmark.datasize.step` | `2` | `2` |
| `trial.kccb.benchmark.datasize.end` | `2147483648` | `4294967296` — **we diverge** |
| `trial.kccb.benchmark.iterations` | `1` | `1` |
| `trial.kccb.benchmark.iteration_append_delay` | `10` | `100` — **we diverge** |

### `nic`

| Path | Our value | Vendor default |
| --- | --- | --- |
| `nic.ethernet_mtu` | `9000` | `8192` — **we diverge** |
| `nic.roce_transport_settings.data_dscp` | `3` | `26` — **we diverge** |
| `nic.roce_transport_settings.ack_dscp` | `3` | `26` — **we diverge** |
| `nic.roce_transport_settings.nack_dscp` | `3` | `26` — **we diverge** |
| `nic.congestion_control.pfc.enabled` | `True` | `True` |
| `nic.congestion_control.pfc.priorities` | `[3]` | `[3]` |
| `nic.congestion_control.dcqcn_rate_control.enabled` | `False` | `False` |
| `nic.congestion_control.dcqcn_rate_control.alpha_factor` | `1019` | `1019` |
| `nic.congestion_control.dcqcn_rate_control.alpha_interval` | `21` | `21` |
| `nic.congestion_control.dcqcn_rate_control.initial_alpha` | `1023` | `1023` |
| `nic.congestion_control.dcqcn_rate_control.rate_after_first_cnp` | `10000` | `10000` |
| `nic.congestion_control.dcqcn_rate_control.rate_decrement_factor` | `50.0` | `50` |
| `nic.congestion_control.dcqcn_rate_control.min_rate_limit` | `1` | `1` |
| `nic.congestion_control.dcqcn_rate_control.rate_decrement_coefficient` | `11` | `11` |
| `nic.congestion_control.dcqcn_rate_control.rate_decrement_interval` | `21` | `21` |
| `nic.congestion_control.dcqcn_rate_control.clamp_target_rate` | `False` | `False` |
| `nic.congestion_control.dcqcn_rate_control.rate_increment_interval` | `300` | `300` |
| `nic.congestion_control.dcqcn_rate_control.rate_increment_byte_counter` | `32767` | `32767` |
| `nic.congestion_control.dcqcn_rate_control.rate_increment_threshold` | `1` | `1` |
| `nic.congestion_control.dcqcn_rate_control.additive_rate_increment` | `5` | `5` |
| `nic.congestion_control.dcqcn_rate_control.hyper_rate_increment` | `50` | `50` |
| `nic.congestion_control.dcqcn_rate_control.time_between_cnps` | `4` | `4` |
| `nic.vlan.enabled` | `False` | `False` |

### `layer1`

| Path | Our value | Vendor default |
| --- | --- | --- |
| `layer1.auto_negotiate` | `False` | `False` |
| `layer1.ieee_defaults` | `False` | `False` |
| `layer1.link_training` | `False` | `False` |

### `infrastructure`

| Path | Our value | Vendor default |
| --- | --- | --- |
| `infrastructure.host.generic.name` | `generic` | — |
| `infrastructure.host.generic.npu_count` | `1` | `1` |
| `infrastructure.host.generic.custom_bandwidth_gbps` | `900` | `1600` — **we diverge** |
| `infrastructure.host.use_npu_interconnect` | `False` | — |
