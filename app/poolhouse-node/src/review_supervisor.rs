//! Custody and result framing for a node-launched review worker.

use std::io::{Read, Write};
use std::process::ExitStatus;
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;

use serde_json::Value;

use crate::error::{Error, Result};
use crate::owned_process::{Launch, OwnedProcess};

const MAX_RESULT: u64 = 1_048_576;

pub(crate) struct ReviewRun {
    child: Arc<OwnedChild>,
    output: Option<JoinHandle<std::io::Result<Vec<u8>>>>,
    input: Option<JoinHandle<std::io::Result<()>>>,
    error: Option<JoinHandle<std::io::Result<u64>>>,
    base: String,
    commit: String,
}

struct OwnedChild(Mutex<Process>);
struct Process { child: OwnedProcess, status: Option<ExitStatus> }

#[derive(Clone)]
pub(crate) struct ReviewCancel(Arc<OwnedChild>);

impl ReviewRun {
    pub(crate) fn launch(spec: Launch, request: &Value, base: &str, commit: &str) -> Result<Self> {
        if !full_sha(base) || !full_sha(commit) || request["base"] != base || request["commit"] != commit {
            return Err(Error::Invalid("review run needs matching full base and head commits".into()));
        }
        let data = serde_json::to_vec(request)?;
        if data.len() as u64 > MAX_RESULT {
            return Err(Error::Invalid("review worker request is too large".into()));
        }
        let mut child = OwnedProcess::spawn(spec)?;
        let output = child.take_stdout().ok_or_else(|| Error::Damaged("review stdout is unavailable".into()))?;
        let mut stdin = child.take_stdin().ok_or_else(|| Error::Damaged("review stdin is unavailable".into()))?;
        let mut stderr = child.take_stderr().ok_or_else(|| Error::Damaged("review stderr is unavailable".into()))?;
        let child = Arc::new(OwnedChild(Mutex::new(Process { child, status: None })));
        let input = std::thread::spawn(move || stdin.write_all(&data));
        let cancel = ReviewCancel(child.clone());
        let output = std::thread::spawn(move || {
            let mut raw = Vec::new();
            output.take(MAX_RESULT + 1).read_to_end(&mut raw)?;
            if raw.len() as u64 > MAX_RESULT { let _ = cancel.cancel(); }
            Ok(raw)
        });
        let error = std::thread::spawn(move || std::io::copy(&mut stderr, &mut std::io::sink()));
        Ok(Self { child, output: Some(output), input: Some(input), error: Some(error), base: base.into(), commit: commit.into() })
    }

    pub(crate) fn cancel_handle(&self) -> ReviewCancel { ReviewCancel(self.child.clone()) }

    pub(crate) fn result(&mut self) -> Result<Value> {
        let input = self.input.take().ok_or_else(|| Error::Invalid("review result was already read".into()))?;
        let status = self.child.wait()?;
        let sent = input.join().map_err(|_| Error::Damaged("review request writer failed".into()));
        let output = self.output.take().expect("result read once").join()
            .map_err(|_| Error::Damaged("review result reader failed".into()));
        let error = self.error.take().expect("result read once").join()
            .map_err(|_| Error::Damaged("review error reader failed".into()));
        sent??;
        let raw = output??;
        error??;
        if raw.len() as u64 > MAX_RESULT {
            return Err(Error::Invalid("review worker result is too large".into()));
        }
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
            if process.child.try_wait()?.is_some() {
                let status = process.child.wait()?;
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
        let process = self.0.0.lock().map_err(|_| Error::Damaged("review process custody was poisoned".into()))?;
        Ok(process.status.is_none())
    }

    pub(crate) fn cancel(&self) -> Result<()> {
        let mut process = self.0.0.lock().map_err(|_| Error::Damaged("review process custody was poisoned".into()))?;
        if process.status.is_none() { process.status = Some(process.child.cancel()?); }
        Ok(())
    }
}

impl Drop for ReviewRun {
    fn drop(&mut self) {
        let _ = self.cancel_handle().cancel();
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
