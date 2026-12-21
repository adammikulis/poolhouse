//! `poolhouse-node run --state DIR` serves the node; `status` talks to a running one (`poolhouse_node::cli`).

fn main() -> std::process::ExitCode {
    poolhouse_node::cli::run_command(std::env::args().skip(1).collect())
}
