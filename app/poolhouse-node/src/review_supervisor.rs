//! Custody and result framing for a node-launched review worker.
use std::path::Path;
use serde_json::Value;
use crate::error::{Error, Result};
use crate::owned_process::Launch;
use crate::review_helper::ReviewHelper;
pub(crate) use crate::review_helper::ReviewCancel;
const MAX_RESULT: u64 = 1_048_576;

pub(crate) struct ReviewRun { helper: ReviewHelper, base: String, commit: String }
impl ReviewRun {
    pub(crate) fn prepare(spec: Launch, request: &Value, base: &str, commit: &str, private_root: &Path) -> Result<Self> {
        if !full_sha(base) || !full_sha(commit) || request["base"] != base || request["commit"] != commit {
            return Err(Error::Invalid("review run needs matching full base and head commits".into()));
        }
        let data = serde_json::to_vec(request)?;
        if data.len() as u64 > MAX_RESULT { return Err(Error::Invalid("review worker request is too large".into())); }
        let binary = std::env::current_exe()?;
        #[cfg(unix)]
        let helper = { let _ = private_root; ReviewHelper::spawn(binary, spec, &data)? };
        #[cfg(windows)]
        let helper = ReviewHelper::spawn(binary, spec, &data, private_root)?;
        Ok(Self { helper, base: base.into(), commit: commit.into() })
    }
    pub(crate) fn cancel_handle(&self) -> ReviewCancel { self.helper.cancel_handle() }
    pub(crate) fn start(&mut self) -> Result<()> { self.helper.start()?; Ok(()) }
    pub(crate) fn result(&mut self) -> Result<Value> {
        let result = self.helper.result()?;
        if !result.success { return Err(Error::Denied("review worker did not complete successfully".into())); }
        validate_result(&result.stdout, &self.base, &self.commit)
    }
}
pub(crate) fn validate_result(raw: &[u8], base: &str, commit: &str) -> Result<Value> {
    if raw.len() as u64 > MAX_RESULT { return Err(Error::Invalid("review worker result is too large".into())); }
    let value: Value = serde_json::from_slice(raw)?;
    let verdict = value["verdict"].as_str();
    let findings = value["findings"].as_array();
    let checks = value["checks"].as_array();
    if value.as_object().is_none_or(|object| object.len() != 5
        || object.keys().any(|key| !["base", "commit", "verdict", "findings", "checks"].contains(&key.as_str())))
        || value["base"] != base || value["commit"] != commit
        || !matches!(verdict, Some("accept" | "reject")) || findings.is_none() || checks.is_none()
        || !entries_ok(findings, "evidence") || !entries_ok(checks, "result")
        || (verdict == Some("accept") && (findings.is_some_and(|f| !f.is_empty()) || checks.is_none_or(Vec::is_empty)))
        || (verdict == Some("reject") && findings.is_none_or(Vec::is_empty)) {
        return Err(Error::Invalid("review worker result does not match its run".into()));
    }
    Ok(value)
}

pub(crate) fn full_sha(value: &str) -> bool {
    value.len() == 40 && value.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn entries_ok(entries: Option<&Vec<Value>>, detail: &str) -> bool {
    entries.is_some_and(|rows| rows.iter().all(|row| ["what", detail].iter().all(|key| {
        row.get(*key).and_then(Value::as_str).is_some_and(|text| !text.trim().is_empty())
    })))
}
