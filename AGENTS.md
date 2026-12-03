# Repository Guidelines

## Project Structure

Mininet Rust (`mnr`) is a Rust 2021 Cargo workspace. Core libraries live in `crates/`, including topology (`topo`), network orchestration (`net`), and kernel networking (`netlink`, `link`). CLI, TUI, MCP server, and `mnexec` entry points live in `apps/`. PyO3 bindings live in `bindings/python/`. Research presets and their monitor live in `example/scenarios/` and `example/tui/`. Integration tests live in each package’s `tests/` directory, shared fixtures in `fixtures/`, and documentation and TUI snapshots in `docs/`. Use `legacy/` as the Python reference for parity checks.

## Build, Test, and Development Commands

Run these from the repository root with stable Rust and `just` installed.

- `just build` builds the workspace in debug mode. `just build-release` builds optimized binaries.
- `just check` checks formatting and runs Clippy with warnings treated as errors.
- `just test` runs the unprivileged workspace and research monitor suites.
- `cargo run -p mnr -- --topo single,3 --dump` prints a topology plan without root.
- `just root-tests-docker` installs `mnexec` in a privileged Docker container and runs the ignored suites serially. Use a disposable Linux environment for live network tests.

## Coding Style

Use four-space indentation, `snake_case` for Rust modules and functions, and `UpperCamelCase` for types. Run `just fmt` before submitting changes. Return typed errors from fallible library code. Keep topology planning free of kernel side effects and route link, address, and qdisc changes through the existing netlink APIs.

## Testing Guidelines

Put unit tests beside the code and integration tests in the package’s `tests/` directory. Name tests for the behavior they verify, such as `topo_single3_matches_fixture`. Use differential tests for Python parity (`python3` on `PATH`) and golden fixtures for CLI and TUI output. Gate live tests with `#[ignore]` and `MN_RUST_ROOT_TESTS=1`. See [testing docs](docs/testing.rst) for prerequisites and commands.

## Commits and Pull Requests

Use short, imperative subjects with the prefixes found in recent history, such as `fix: fail early when the host OVS module is missing`. Preserve human attribution and omit AI attribution from commits. In pull requests, summarize the behavior change, link related issues, and report validation commands and results. Include a screenshot or terminal capture for visible TUI changes.
