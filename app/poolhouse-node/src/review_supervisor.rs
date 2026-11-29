//! Custody and result framing for a node-launched review worker.

use std::io::{Read, Write};
use std::process::{Child, ChildStdout, Command, ExitStatus, Stdio};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;

use serde_json::Value;

use crate::error::{Error, Result};

const MAX_RESULT: u64 = 1_048_576;

pub(crate) struct ReviewRun {
    child: Arc<OwnedChild>,
    output: ChildStdout,
    input: Option<JoinHandle<std::io::Result<()>>>,
    base: String,
    commit: String,
}

struct OwnedChild(Mutex<Process>);
struct Process { child: Child, status: Option<ExitStatus> }

#[derive(Clone)]
pub(crate) struct ReviewCancel(Arc<OwnedChild>);

impl ReviewRun {
    pub(crate) fn launch(command: &mut Command, request: &Value, base: &str, commit: &str) -> Result<Self> {
        if !full_sha(base) || !full_sha(commit) || request["base"] != base || request["commit"] != commit {
            return Err(Error::Invalid("review run needs matching full base and head commits".into()));
        }
        let data = serde_json::to_vec(request)?;
        if data.len() as u64 > MAX_RESULT {
            return Err(Error::Invalid("review worker request is too large".into()));
        }
        let mut child = command.stdin(Stdio::piped()).stdout(Stdio::piped()).spawn()?;
        let output = child.stdout.take().expect("stdout was piped");
        let mut stdin = child.stdin.take().expect("stdin was piped");
        let child = Arc::new(OwnedChild(Mutex::new(Process { child, status: None })));
        let input = std::thread::spawn(move || stdin.write_all(&data));
        Ok(Self { child, output, input: Some(input), base: base.into(), commit: commit.into() })
    }

    pub(crate) fn cancel_handle(&self) -> ReviewCancel { ReviewCancel(self.child.clone()) }

    pub(crate) fn result(&mut self) -> Result<Value> {
        let input = self.input.take().ok_or_else(|| Error::Invalid("review result was already read".into()))?;
        let mut raw = Vec::new();
        (&mut self.output).take(MAX_RESULT + 1).read_to_end(&mut raw)?;
        if raw.len() as u64 > MAX_RESULT {
            self.cancel_handle().cancel()?;
            return Err(Error::Invalid("review worker result is too large".into()));
        }
        let status = self.child.wait()?;
        input.join()
            .map_err(|_| Error::Damaged("review request writer failed".into()))??;
        if !status.success() {
            return Err(Error::Denied("review worker did not complete successfully".into()));
        }
        let value: Value = serde_json::from_slice(&raw)?;
        let verdict = value["verdict"].as_str();
        let findings = value["findings"].as_array();
        let checks = value["checks"].as_array();
        if value.as_object().is_none_or(|object| object.len() != 5
            || object.keys().any(|key| !["base", "commit", "verdict", "findings", "checks"].contains(&key.as_str())))
            || value["base"] != self.base || value["commit"] != self.commit
            || !matches!(verdict, Some("accept" | "reject")) || findings.is_none() || checks.is_none()
            || !entries_ok(findings, "evidence") || !entries_ok(checks, "result")
            || (verdict == Some("accept") && (findings.is_some_and(|f| !f.is_empty()) || checks.is_none_or(Vec::is_empty)))
            || (verdict == Some("reject") && findings.is_none_or(Vec::is_empty)) {
            return Err(Error::Invalid("review worker result does not match its run".into()));
        }
        Ok(value)
    }
}

impl OwnedChild {
    fn wait(&self) -> Result<ExitStatus> {
        loop {
            let mut process = self.0.lock().map_err(|_| Error::Damaged("review process custody was poisoned".into()))?;
            if let Some(status) = process.status { return Ok(status); }
            if let Some(status) = process.child.try_wait()? {
                process.status = Some(status);
                return Ok(status);
            }
            drop(process);
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
    }
}

impl ReviewCancel {
    pub(crate) fn running(&self) -> Result<bool> {
        let mut process = self.0.0.lock().map_err(|_| Error::Damaged("review process custody was poisoned".into()))?;
        if process.status.is_some() { return Ok(false); }
        if let Some(status) = process.child.try_wait()? { process.status = Some(status); return Ok(false); }
        Ok(true)
    }

    pub(crate) fn cancel(&self) -> Result<()> {
        let mut process = self.0.0.lock().map_err(|_| Error::Damaged("review process custody was poisoned".into()))?;
        if process.status.is_none() {
            if let Some(status) = process.child.try_wait()? { process.status = Some(status); }
            else {
                if let Err(error) = process.child.kill() {
                    if let Some(status) = process.child.try_wait()? { process.status = Some(status); return Ok(()); }
                    return Err(error.into());
                }
                process.status = Some(process.child.wait()?);
            }
        }
        Ok(())
    }
}

impl Drop for ReviewRun {
    fn drop(&mut self) {
        let _ = self.cancel_handle().cancel();
    }
}

impl Drop for OwnedChild {
    fn drop(&mut self) {
        let process = self.0.get_mut().unwrap_or_else(|poison| poison.into_inner());
        if process.status.is_none() {
            let _ = process.child.kill();
            let _ = process.child.wait();
        }
    }
}

pub(crate) fn full_sha(value: &str) -> bool {
    value.len() == 40 && value.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn entries_ok(entries: Option<&Vec<Value>>, detail: &str) -> bool {
    entries.is_some_and(|rows| rows.iter().all(|row| ["what", detail].iter().all(|key| {
        row.get(*key).and_then(Value::as_str).is_some_and(|text| !text.trim().is_empty())
    })))
}
