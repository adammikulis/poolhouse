#[cfg(unix)]
mod unix {
    use poolhouse_node::owned_process::{Launch, OwnedProcess};
    use std::io::{BufRead, BufReader, Read, Write};
    use std::process::Command;
    use std::thread;
    use std::time::{Duration, Instant};

    #[test]
    fn cancel_stops_owned_children_and_leaves_a_bystander() {
        let mut unrelated = Command::new("sleep").arg("120").spawn().unwrap();
        let cmd = Launch::new("sh").args(["-c", "sleep 120 & echo $!; wait"]);
        let mut owned = OwnedProcess::spawn(cmd).unwrap();
        let mut line = String::new();
        BufReader::new(owned.take_stdout().unwrap()).read_line(&mut line).unwrap();
        let child: i32 = line.trim().parse().unwrap();
        owned.cancel().unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while unsafe { libc::kill(child, 0) } == 0 && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(10));
        }
        assert_ne!(unsafe { libc::kill(child, 0) }, 0);
        assert!(unrelated.try_wait().unwrap().is_none());
        unrelated.kill().unwrap();
        unrelated.wait().unwrap();
    }

    #[test]
    fn completion_is_observed_without_reaping_and_keeps_exit_status() {
        let command = Launch::new("sh").args(["-c", "exit 7"]);
        let mut owned = OwnedProcess::spawn(command).unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while owned.try_wait().unwrap().is_none() {
            assert!(Instant::now() < deadline);
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(owned.try_wait().unwrap().unwrap().code(), Some(7));
        assert_eq!(owned.wait().unwrap().code(), Some(7));
    }

    #[test]
    fn run_exposes_separate_standard_streams() {
        let command = Launch::new("sh").args(["-c", "read line; echo \"$line\"; echo error >&2"]);
        let mut owned = OwnedProcess::spawn(command).unwrap();
        writeln!(owned.take_stdin().unwrap(), "hello").unwrap();
        let mut stdout = String::new();
        let mut stderr = String::new();
        owned.take_stdout().unwrap().read_to_string(&mut stdout).unwrap();
        owned.take_stderr().unwrap().read_to_string(&mut stderr).unwrap();
        assert_eq!(owned.wait().unwrap().code(), Some(0));
        assert_eq!(stdout, "hello\n");
        assert_eq!(stderr, "error\n");
    }
}

#[cfg(windows)]
mod windows {
    use poolhouse_node::owned_process::{Launch, OwnedProcess};
    use std::io::{BufRead, BufReader, Write};
    use std::process::Command;

    #[test]
    fn owned_process_preserves_pipes_and_leaves_a_bystander_alive() {
        let mut unrelated = Command::new("powershell.exe").args(["-NoProfile", "-Command", "Start-Sleep -Seconds 120"]).spawn().unwrap();
        let command = Launch::new("powershell.exe").args(["-NoProfile", "-Command", "$v = [Console]::ReadLine(); [Console]::WriteLine($v); Start-Sleep -Seconds 120"]);
        let mut owned = OwnedProcess::spawn(command).unwrap();
        writeln!(owned.take_stdin().unwrap(), "hello").unwrap();
        let mut line = String::new();
        BufReader::new(owned.take_stdout().unwrap()).read_line(&mut line).unwrap();
        assert!(line.contains("hello"));
        owned.cancel().unwrap();
        assert!(unrelated.try_wait().unwrap().is_none());
        unrelated.kill().unwrap();
        unrelated.wait().unwrap();
    }
}
