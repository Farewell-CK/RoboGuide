# Node-local compute cost provider

From this directory run `python3 -m roboguide_compute_cost --gpu-backend none` (Python 3.11+
with no third-party runtime dependencies). The service binds to loopback port 18135.
GET `/v1/health` reports the service is responsive without launching a probe.
GET `/v1/scheduling-cost` returns `roboguide.scheduling-metrics/v0.1`. Host load is the
one-minute load divided by online logical CPUs. Queue, route and traffic remain null.

| Backend | Source of available memory |
| --- | --- |
| `none` (default) | No GPU measurement or subprocess. |
| `nvidia-smi` | [NVIDIA query](https://docs.nvidia.com/deploy/nvidia-smi/): one memory.free value in MiB. |
| `jetson-meminfo` | Linux MemAvailable in /proc/meminfo (kB = 1024 bytes). This is **available unified system memory**, not dedicated framebuffer memory or a reservation. |
| `mthreads-gmi` | [Moore Threads GMI v2.4](https://docs.mthreads.com/gmc/gmi/version-2.4.0/gmi-doc-online/user_manual/): one memory.free column from the documented --query-gpu CSV; the header or cell must state its unit (B, MB or MiB). |
| `auto` | Jetson model in the device tree first, otherwise exactly one installed discrete GPU CLI; an ordinary CPU host does not export its RAM as GPU memory. |

For multiple discrete cards select the one the worker actually uses with `--gpu-index N`.
Unselected multiple rows, tool failure, timeout (one second), missing fields and ambiguous
units produce null. No cards are summed. Use consistent metrics and normalization for
candidate Nodes; Jetson headroom and dedicated VRAM are not inherently interchangeable.

Defaults: `--load-bucket-millionths 50000 --gpu-bucket-mib 512 --cache-ttl-ms 2000`.
Flooring makes a valid sub-bucket measurement zero; an unavailable measurement remains null.
One locked sample, including failure, is reused until its monotonic expiry. Keep the cache TTL
at or below the Node's poll interval and well below the admitted evidence lifetime. Bucketing
reduces payload jitter; it does not remove the original evidence for a protected decision
channel (ADR-0258) or guarantee fewer WAL writes.

1. Start on one Node, inspect the health and metrics routes, then validate its complete config
   with the [fragment](node.cost-addon.toml) and the enrolled Node ID substituted. Check for
   duplicate export IDs. This fragment only adds a source; it declares no allocation or operation.
2. Inspect actual current-session State at the Controller before enabling a policy.
   [Example registry](state-policy.example.json) illustrates a **new**, standalone registry.
   In an existing deployment retain its ID, gates, costs and revision history; add a policy
   using the normal expected-revision update. Replace all identity, tenant and unit bounds.
3. For pure CPU Nodes remove the GPU term. Every configured term needs a valid measurement.
   Load can exceed one per CPU, hence the explicit 1,024,000,000 upper bound. Missing,
   stale and out-of-range sources receive no numeric score. To withdraw a source, disable its
   policy via a new revision before removing the export. The default Memory provider is separate.
