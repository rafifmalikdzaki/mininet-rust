# IPLab feature map

Use `all` in the [verification skill](../SKILL.md) to run every mapped journey against the same source revision. Individual lesson commands also repeat the catalog checks.

| User journey | Drive action | Evidence |
|---|---|---|
| [Preview and convert a Canvas lab](catalog.md) | `catalog` | CLI output, one row per upstream ID, failure diagnostics |
| [Run the dual-stack static lesson](static.md) | `static-lab` | Gateways, static routes, hop addresses and recovery |
| [Explore OSPF across areas](ospf.md) | `ospf-lab` | Neighbor state, databases, summaries, outage and restored route |
| [Change BGP path selection](bgp.md) | `bgp-path-lab` | Advertisements, selected paths, actual forwarding and traces |
| [Inspect a three-AS OSPF and BGP network](bgp.md#three-as-lesson) | `bgp-lab` | Loopback adjacencies, policy change, captured UPDATEs and customer traffic |
