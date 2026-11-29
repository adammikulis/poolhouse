//! Custody and result framing for a node-launched review worker.

use std::io::{Read, Write};
use std::process::{Child, ChildStdout, Command, Stdio};

use serde_json::Value;

use crate::error::{Error, Result};

const MAX_RESULT: u64 = 1_048_576;

pub(crate) struct ReviewRun {
    child: Child,
    output: ChildStdout,
    base: String,
    commit: String,
    reaped: bool,
}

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
        if let Err(error) = child.stdin.take().expect("stdin was piped").write_all(&data) {
            let _ = child.kill();
            let _ = child.wait();
            return Err(error.into());
        }
        Ok(Self { child, output, base: base.into(), commit: commit.into(), reaped: false })
    }

    pub(crate) fn result(&mut self) -> Result<Value> {
        let mut raw = Vec::new();
        (&mut self.output).take(MAX_RESULT + 1).read_to_end(&mut raw)?;
        if raw.len() as u64 > MAX_RESULT {
            let _ = self.child.kill();
            let _ = self.child.wait();
            self.reaped = true;
            return Err(Error::Invalid("review worker result is too large".into()));
        }
        let status = self.child.wait()?;
        self.reaped = true;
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

impl Drop for ReviewRun {
    fn drop(&mut self) {
        if !self.reaped {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}

fn full_sha(value: &str) -> bool {
    value.len() == 40 && value.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn entries_ok(entries: Option<&Vec<Value>>, detail: &str) -> bool {
    entries.is_some_and(|rows| rows.iter().all(|row| ["what", detail].iter().all(|key| {
        row.get(*key).and_then(Value::as_str).is_some_and(|text| !text.trim().is_empty())
    })))
}
