FROM docker.io/library/rust:1-bookworm AS builder
WORKDIR /src
RUN apt-get update && apt-get install -y --no-install-recommends python3-dev pkg-config libssl-dev && rm -rf /var/lib/apt/lists/*
COPY Cargo.toml Cargo.lock rust-toolchain.toml ./
COPY crates crates
COPY apps apps
COPY bindings bindings
COPY example example
RUN RUSTUP_TOOLCHAIN="$RUST_VERSION" cargo build --locked --release -p experiment-runner -p mnexec -p mnr

FROM docker.io/library/debian:bookworm
ARG SOURCE_REVISION
ARG SOURCE_DIRTY
ENV EXPERIMENT_SOURCE_REVISION=${SOURCE_REVISION} EXPERIMENT_SOURCE_DIRTY=${SOURCE_DIRTY}
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    frr exabgp iproute2 iptables iputils-ping traceroute iperf3 tcpdump procps coreutils util-linux \
    kea-dhcp4-server kea-dhcp6-server isc-dhcp-relay isc-dhcp-client dhcpcd-base dnsmasq-base \
    openvswitch-switch ca-certificates bind9 bind9-dnsutils knot python3 && rm -rf /var/lib/apt/lists/*
COPY --from=builder /src/target/release/experiment-runner /usr/local/bin/
COPY --from=builder /src/target/release/mnexec /usr/local/bin/
COPY --from=builder /src/target/release/mnr /usr/local/bin/
COPY example/scenarios /scenarios
COPY example/entrypoint.sh /usr/local/bin/mininet-research-entrypoint.sh
COPY example/show_dns_stats /usr/local/bin/
RUN chmod +x /usr/local/bin/mininet-research-entrypoint.sh /usr/local/bin/show_dns_stats
WORKDIR /runs
ENTRYPOINT ["/usr/local/bin/mininet-research-entrypoint.sh"]
