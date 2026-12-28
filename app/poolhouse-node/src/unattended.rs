//! Whether an unattended agent asks: the runner of an agent job or of a board's local agent, or what one of them started, read from the command
//! lines of the process asking and of every process above it, never from its environment. The runners are the ones
//! `poolhouse.isolation.ancestry.UNATTENDED` names. A process whose parent had already ended has no runner above it: the gap of every check of a
//! process tree.

/// The modules an unattended agent is run as (`python -m <module>`).
const RUNNERS: [&str; 3] = ["poolhouse.agent_job_run", "poolhouse.workspace.localcoding", "poolhouse.workspace.localloop"];
/// The most processes walked up from the one asking.
const MOST: usize = 64;

fn runs(words: &[String]) -> bool {
    words.windows(2).any(|pair| pair[0] == "-m" && RUNNERS.contains(&pair[1].as_str()))
}

/// ``pid`` and the live processes above it, at every depth.
#[cfg(windows)]
fn chain(pid: u32) -> Vec<u32> {
    crate::sys::process_chain(pid, MOST).into_iter().map(|(pid, _)| pid).collect()
}

#[cfg(not(windows))]
fn chain(pid: u32) -> Vec<u32> {
    let mut out = Vec::new();
    let mut at = pid;
    while at > 1 && out.len() < MOST && !out.contains(&at) {
        let Some(process) = crate::lease::live::inspect(at) else { break };
        out.push(at);
        at = process.parent;
    }
    out
}

/// Whether ``pid`` or a process above it is the runner of an unattended agent. A command line that cannot be read is no runner's.
pub fn below_runner(pid: u32) -> bool {
    chain(pid).into_iter().any(|each| runs(&crate::sys::process_words(each)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_runner_named_as_the_module_of_a_command_line_is_one() {
        let words = |line: &str| line.split(' ').map(String::from).collect::<Vec<_>>();
        assert!(runs(&words("python -m poolhouse.agent_job_run --job 1")));
        assert!(runs(&words("python3.12 -I -m poolhouse.workspace.localloop")));
        assert!(!runs(&words("python -m poolhouse.workspace.cli send poolhouse.agent_job_run")));
        assert!(!runs(&words("grep -r poolhouse.workspace.localcoding")));
        assert!(!runs(&[]));
    }

    #[test]
    fn the_words_of_this_process_are_the_ones_it_was_started_with() {
        let words = crate::sys::process_words(std::process::id());
        assert_eq!(words.len(), std::env::args().count(), "{words:?}");
        assert_eq!(words[1..], std::env::args().collect::<Vec<_>>()[1..]);
    }
}
