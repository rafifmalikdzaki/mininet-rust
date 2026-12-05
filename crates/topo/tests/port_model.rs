//! Bounded conformance check for the port scan specified in MnrProofs.Ports.

use mn_topo::{Attrs, Topo};

const SLOTS: [i64; 8] = [-1, 0, 1, 2, 3, 4, 5, i64::MAX];
const REQUESTS: [Option<i64>; 5] = [None, Some(i64::MIN), Some(0), Some(1), Some(i64::MAX)];

fn occupied(mask: u8) -> Vec<i64> {
    SLOTS
        .into_iter()
        .enumerate()
        .filter_map(|(index, port)| (mask & (1 << index) != 0).then_some(port))
        .collect()
}

fn first_free(ports: &[i64], switch: bool, reserved: Option<i64>) -> i64 {
    let start = ports.len() as i64 + i64::from(switch);
    (start..)
        .find(|candidate| Some(*candidate) != reserved && !ports.contains(candidate))
        .unwrap()
}

fn add_node(topo: &mut Topo, node: &str, switch: bool, ports: &[i64]) {
    if switch {
        topo.add_switch(node, Attrs::new());
    } else {
        topo.add_host(node, Attrs::new());
    }
    for &port in ports {
        let peer = format!("{node}-peer-{port}");
        topo.ports.insert(node, port, &peer, 0);
        topo.ports.insert(&peer, 0, node, port);
    }
}

#[test]
fn automatic_endpoints_use_first_free_ports_and_preserve_bindings() {
    for mask in u8::MIN..=u8::MAX {
        let a_ports = occupied(mask);
        let b_ports = occupied(!mask.rotate_left(3));
        for a_switch in [false, true] {
            for b_switch in [false, true] {
                let mut initial = Topo::new();
                add_node(&mut initial, "a", a_switch, &a_ports);
                add_node(&mut initial, "b", b_switch, &b_ports);
                for (dst, dst_switch, dst_ports) in
                    [("a", a_switch, &a_ports), ("b", b_switch, &b_ports)]
                {
                    for src_port in REQUESTS {
                        for dst_port in REQUESTS {
                            if src_port.is_some_and(|port| a_ports.contains(&port))
                                || dst_port.is_some_and(|port| dst_ports.contains(&port))
                                || (dst == "a" && src_port.is_some() && src_port == dst_port)
                            {
                                continue;
                            }
                            let src_reserved = if dst == "a" { dst_port } else { None };
                            let a = src_port
                                .unwrap_or_else(|| first_free(&a_ports, a_switch, src_reserved));
                            let dst_reserved = (dst == "a").then_some(a);
                            let b = dst_port
                                .unwrap_or_else(|| first_free(dst_ports, dst_switch, dst_reserved));
                            let mut expected = initial.ports.clone();
                            expected.insert("a", a, dst, b);
                            expected.insert(dst, b, "a", a);
                            let mut actual = initial.clone();
                            assert_eq!(
                                actual.add_port("a", dst, src_port, dst_port),
                                (a, b),
                                "occupied={a_ports:?}/{dst_ports:?}, switches={a_switch}/{dst_switch}, a:{src_port:?} -> {dst}:{dst_port:?}"
                            );
                            assert_eq!(actual.ports, expected);
                        }
                    }
                }
            }
        }
    }
}
