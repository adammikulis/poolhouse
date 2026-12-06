mod kit;

use kit::*;
use poolhouse_node::node::Node;
use poolhouse_node::row::Kind;
use serde_json::{json, Value};
use std::time::{Duration, Instant};
use tempfile::tempdir;

fn sha(n: u8) -> String {
    format!("{n:02x}{}", "abcdef0123456789abcdef0123456789abcdef"[..38].to_string())
}

fn review(n: &mut Node, token: &str, branch: &str, at: &str, verdict: &str) -> Value {
    req(n, "land_review", "demo", token, json!({"branch": branch, "sha": at, "verdict": verdict}))
}

fn accepts(n: &mut Node, token: &str, at: &str) -> Value {
    ok(req(n, "land_accepts", "demo", token, json!({"sha": at})))
}

fn accepts_for(n: &mut Node, token: &str, branch: &str, at: &str, worktree: &str) -> Value {
    ok(req(n, "land_accepts", "demo", token, json!({"branch": branch, "sha": at, "worktree": worktree})))
}

fn reviewers(found: &Value) -> Vec<String> {
    found["reviews"].as_array().unwrap().iter().map(|r| r["by"].as_str().unwrap().to_string()).collect()
}

fn claim(n: &mut Node, token: &str, kind: &str, key: &str) {
    ok(req(n, "claim", "demo", token, json!({"kind": kind, "key": key})));
}

#[test]
fn a_review_names_a_branch_a_full_commit_and_a_verdict_and_is_stamped_with_its_sender() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((_, _), (bob, bt), (_, lt)) = (session(&mut n, "demo", "a"), session(&mut n, "demo", "b"), session(&mut n, "demo", "pusher"));
    let tip = sha(1);
    for (branch, at_sha, verdict) in [("feat", "abc".to_string(), "accept"), ("feat", tip.clone(), "maybe"), ("main", tip.clone(), "accept"), ("../x", tip.clone(), "accept")] {
        assert_eq!(code(&review(&mut n, &bt, branch, &at_sha, verdict)), "invalid", "{branch} {at_sha} {verdict}");
    }
    ok(review(&mut n, &bt, "feat", &tip, "accept"));
    let found = accepts(&mut n, &lt, &tip);
    assert_eq!((reviewers(&found), found["reviews"][0]["verdict"].clone(), found["reviews"][0]["standing"]["name"].clone()), (vec![bob.clone()], json!("accept"), json!(bob)));
    assert_eq!(found["reviews"][0]["standing"]["model"], "claude-sonnet-5-5");
    assert!(reviewers(&accepts(&mut n, &lt, &sha(2))).is_empty(), "a review stands for its own commit only");
    ok(review(&mut n, &bt, "feat", &tip, "reject"));
    assert_eq!(accepts(&mut n, &lt, &tip)["reviews"][0]["verdict"], "reject", "a later review of one reviewer replaces its earlier one");
}

#[test]
fn a_review_stands_for_its_commit_under_whatever_branch_name_the_reviewer_wrote() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((alice, at), (bob, bt), (_, lt)) = (session(&mut n, "demo", "a"), session(&mut n, "demo", "b"), session(&mut n, "demo", "pusher"));
    let tip = sha(3);
    ok(review(&mut n, &at, "feat", &tip, "accept"));
    ok(review(&mut n, &bt, "elsewhere", &tip, "reject"));
    let found = accepts(&mut n, &lt, &tip);
    let mut by = reviewers(&found);
    by.sort();
    let mut expected = vec![alice, bob];
    expected.sort();
    assert_eq!(by, expected, "{found}");
    let branches: Vec<&str> = found["reviews"].as_array().unwrap().iter().map(|r| r["branch"].as_str().unwrap()).collect();
    assert!(branches.contains(&"feat") && branches.contains(&"elsewhere"), "{branches:?}");
}

#[test]
fn a_row_appended_under_a_reviewers_name_is_read_and_the_caller_never_counts_itself() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((maker, _), (_, bt)) = (session(&mut n, "demo", "maker"), session(&mut n, "demo", "b"));
    let tip = sha(4);
    let body = json!({"ev": "review", "branch": "feat", "sha": tip, "verdict": "accept", "standing": {"name": maker, "model": "claude-sonnet-5-5", "model_state": ""}});
    n.host("demo").unwrap().board.append(Kind::Landing, &maker, body, "").unwrap();
    assert_eq!(reviewers(&accepts(&mut n, &bt, &tip)), vec![maker]);
    ok(review(&mut n, &bt, "feat", &tip, "accept"));
    assert_eq!(reviewers(&accepts(&mut n, &bt, &tip)).len(), 1, "the caller does not count itself");
}

#[test]
fn a_session_of_another_board_or_a_retired_one_asks_nothing() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let (_, lead) = session(&mut n, "demo", "lead");
    let (_, elsewhere) = session(&mut n, "other", "x");
    let kid = ok(req(&mut n, "register", "demo", &lead, json!({"model": "claude-sonnet-5-5", "harness": "claude-code", "session": "kid"})));
    let (name, token) = (kid["name"].as_str().unwrap().to_string(), kid["token"].as_str().unwrap().to_string());
    assert_eq!(code(&req(&mut n, "land_accepts", "demo", &elsewhere, json!({"sha": sha(5)}))), "denied");
    ok(req(&mut n, "retire", "demo", &lead, json!({"target": name})));
    assert_eq!(code(&review(&mut n, &token, "z", &sha(5), "accept")), "denied");
}

#[test]
fn entries_of_the_removed_landing_queue_are_refused_and_count_for_nothing() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((worker, _), (judge, _), (_, lt)) = (session(&mut n, "demo", "worker"), session(&mut n, "demo", "judge"), session(&mut n, "demo", "pusher"));
    let tip = sha(6);
    let standing = json!({"name": judge, "parent": "", "ancestors": [], "model": "claude-sonnet-5-5", "model_state": ""});
    let old = [
        (&worker, json!({"ev": "request", "branch": "feat", "sha": tip, "target": "dev", "selectors": ["tests/test_x.py"], "replaces": "x"})),
        (&judge, json!({"ev": "review", "req": "demo:d1:1", "sha": tip, "verdict": "accept", "standing": standing})),
        (&worker, json!({"ev": "state", "req": "demo:d1:1", "status": "landed", "detail": "d"})),
        (&worker, json!({"ev": "beat", "what": "x"})),
        (&worker, json!({"ev": "pause", "reason": "r"})),
    ];
    let old_count = old.len();
    for (actor, body) in old {
        n.host("demo").unwrap().board.append(Kind::Landing, actor, body, "").unwrap();
    }
    assert!(reviewers(&accepts(&mut n, &lt, &tip)).is_empty(), "a review of the queue names a request, not a branch, and counts for nothing");
    assert_eq!(n.host("demo").unwrap().board.rejected().len(), old_count, "every old entry is refused: {:?}", n.host("demo").unwrap().board.rejected());
}

/// An entry of the removed landing queue, one of the six kinds, with the commit it was written for.
fn removed_queue_entry(i: usize, tip: &str) -> Value {
    match i % 6 {
        0 => json!({"ev": "request", "branch": "feat", "sha": tip, "target": "dev", "selectors": ["tests/test_x.py"], "replaces": "x"}),
        1 => json!({"ev": "cancel", "req": "demo:d1:1"}),
        2 => json!({"ev": "pause", "reason": "r"}),
        3 => json!({"ev": "resume"}),
        4 => json!({"ev": "state", "req": "demo:d1:1", "status": "landed", "detail": "d"}),
        _ => json!({"ev": "beat", "what": "x"}),
    }
}

#[test]
fn a_flood_of_refused_rows_is_recorded_in_one_save_and_a_repeated_read_saves_nothing() {
    // The rows of a log are read again at every call, and the refused ones with them. Recording one at a time and dropping the oldest
    // past the cap forgot the oldest as it learnt the newest, so every fold of more rows than the cap fsynced once per row, for good.
    const FLOOD: usize = 1000;
    const KEPT: usize = 200; // MAX_REJECTED, docs/limits.md
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((worker, _), (_, lt)) = (session(&mut n, "demo", "worker"), session(&mut n, "demo", "pusher"));
    let drafts: Vec<(Kind, String, Value)> = (0..FLOOD).map(|i| (Kind::Landing, worker.clone(), removed_queue_entry(i, &sha(9)))).collect();
    assert_eq!(n.host("demo").unwrap().board.append_many(drafts).unwrap(), FLOOD);

    let started = Instant::now();
    let entries = n.view("demo").unwrap();
    assert!(started.elapsed() < Duration::from_secs(2), "the first fold of {FLOOD} refused rows took {:?}", started.elapsed());
    assert!(entries.iter().all(|e| e.kind != Kind::Landing), "a refused row counts for nothing");
    assert!(reviewers(&accepts(&mut n, &lt, &sha(9))).is_empty());
    let kept = n.host("demo").unwrap().board.rejected().to_vec();
    assert_eq!(kept.len(), KEPT, "the record stays bounded");

    // From here every save fails: the file the board replaces at a save is a folder with something in it.
    let state = n.dir.join("boards").join("demo").join("log").join("state.json");
    std::fs::remove_file(&state).unwrap();
    std::fs::create_dir(&state).unwrap();
    std::fs::write(state.join("held"), b"x").unwrap();
    for round in 0..3 {
        let again = n.view("demo").unwrap_or_else(|e| panic!("fold {round} saved again though no row was new: {e}"));
        assert_eq!(again.len(), entries.len());
        assert_eq!(n.host("demo").unwrap().board.rejected(), kept.as_slice(), "fold {round} changed what it had recorded");
    }

    // A row refused after the flood is recorded once, in place of the oldest.
    std::fs::remove_dir_all(&state).unwrap();
    let body = removed_queue_entry(0, &sha(9));
    let last = n.host("demo").unwrap().board.append(Kind::Landing, &worker, body, "").unwrap();
    n.view("demo").unwrap();
    let now = n.host("demo").unwrap().board.rejected().to_vec();
    assert_eq!((now.len(), now.last().map(|(id, _)| id.clone())), (KEPT, Some(last.id())));
    assert_eq!(&now[..KEPT - 1], &kept[1..], "the oldest is the one that left");
    assert!(state.is_file(), "the save of the new row went through");
}

fn child(n: &mut Node, parent_token: &str, id: &str) -> (String, String) {
    let r = ok(req(n, "register", "demo", parent_token, json!({"model": "claude-haiku-5-5", "harness": "claude-code", "session": id})));
    (r["name"].as_str().unwrap().into(), r["token"].as_str().unwrap().into())
}

#[test]
fn a_session_the_creator_started_or_one_of_its_subagents_started_reviews_the_branch_and_counts() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((lead, lt), (judge, jt), (_, lander)) = (session(&mut n, "demo", "lead"), session(&mut n, "demo", "judge"), session(&mut n, "demo", "lander"));
    let ((kid, kt), tip) = (child(&mut n, &lt, "kid"), sha(7));
    let (grandkid, gt) = child(&mut n, &kt, "grandkid");
    claim(&mut n, &lt, "branch", "feat");
    for token in [&kt, &gt, &jt] {
        ok(review(&mut n, token, "feat", &tip, "accept"));
    }
    let found = accepts_for(&mut n, &lander, "feat", &tip, "");
    let mut expected = vec![judge.clone(), kid.clone(), grandkid.clone()];
    expected.sort();
    let mut by = reviewers(&found);
    by.sort();
    assert_eq!(by, expected, "a subagent of the author, and one of its own, is a different session: {found}");
    assert_eq!(found["creators"], json!([lead]));
    ok(req(&mut n, "retire", "demo", &lt, json!({"target": kid})));
    let mut after = reviewers(&accepts_for(&mut n, &lander, "feat", &tip, ""));
    after.sort();
    assert_eq!(after, expected, "a reviewer that has ended still counted for what it read");
}

#[test]
fn the_session_that_started_the_creator_and_a_sibling_of_it_review_the_branch_and_count() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((lead, lt), (_, lander)) = (session(&mut n, "demo", "lead"), session(&mut n, "demo", "lander"));
    let ((worker, wt), (sibling, st), tip) = (child(&mut n, &lt, "worker"), child(&mut n, &lt, "reviewer"), sha(8));
    claim(&mut n, &wt, "branch", "feat");
    ok(review(&mut n, &lt, "feat", &tip, "accept"));
    ok(review(&mut n, &st, "feat", &tip, "accept"));
    let found = accepts_for(&mut n, &lander, "feat", &tip, "");
    let mut by = reviewers(&found);
    by.sort();
    let mut expected = vec![lead, sibling];
    expected.sort();
    assert_eq!((by, found["creators"].clone()), (expected, json!([worker])), "the session above the creator and a sibling of it are different sessions: {found}");
}

#[test]
fn another_session_of_the_same_model_reviews_and_counts() {
    // The model names no author: the standing stamped on a review is a label, and a different session is all it takes.
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((_, wt), (peer, pt), (_, lander)) = (session(&mut n, "demo", "worker"), session(&mut n, "demo", "peer"), session(&mut n, "demo", "lander"));
    let tip = sha(10);
    claim(&mut n, &wt, "branch", "feat");
    ok(review(&mut n, &pt, "feat", &tip, "accept"));
    let found = accepts_for(&mut n, &lander, "feat", &tip, "");
    assert_eq!((reviewers(&found), found["reviews"][0]["standing"]["model"].clone()), (vec![peer], json!("claude-sonnet-5-5")));
}

#[test]
fn the_author_never_reviews_its_own_branch_however_it_registers_again() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((author, at), (_, lander)) = (session(&mut n, "demo", "author"), session(&mut n, "demo", "lander"));
    let tip = sha(11);
    claim(&mut n, &at, "branch", "feat");
    assert_eq!(code(&review(&mut n, &at, "feat", &tip, "accept")), "denied", "the author's own session");
    let (again, resumed) = session(&mut n, "demo", "author");
    assert_eq!((again, resumed != at), (author.clone(), true), "registering again names the same session and gives it a new token");
    assert_eq!(code(&review(&mut n, &resumed, "feat", &tip, "accept")), "denied", "a resumed session of the same name");
    ok(req(&mut n, "retire", "demo", &resumed, json!({})));
    let (back, revived) = session(&mut n, "demo", "author");
    assert_eq!(back, author, "a session that ended comes back under its own name");
    assert_eq!(code(&review(&mut n, &revived, "feat", &tip, "accept")), "denied", "a retired and registered again session");
    let found = accepts_for(&mut n, &lander, "feat", &tip, "");
    assert!(reviewers(&found).is_empty(), "none of those was written: {found}");
    assert_eq!(found["creators"], json!([author]));
}

#[test]
fn a_reject_by_a_session_the_author_started_stands_beside_an_accept_until_that_reviewer_accepts() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((_, lt), (judge, jt), (_, lander)) = (session(&mut n, "demo", "lead"), session(&mut n, "demo", "judge"), session(&mut n, "demo", "lander"));
    let ((kid, kt), tip) = (child(&mut n, &lt, "kid"), sha(12));
    claim(&mut n, &lt, "branch", "feat");
    ok(review(&mut n, &jt, "feat", &tip, "accept"));
    ok(review(&mut n, &kt, "feat", &tip, "reject"));
    let verdicts = |found: &Value| -> Vec<(String, String)> {
        found["reviews"].as_array().unwrap().iter().map(|r| (r["by"].as_str().unwrap().to_string(), r["verdict"].as_str().unwrap().to_string())).collect()
    };
    let found = accepts_for(&mut n, &lander, "feat", &tip, "");
    assert!(verdicts(&found).contains(&(kid.clone(), "reject".into())) && verdicts(&found).contains(&(judge.clone(), "accept".into())), "{found}");
    ok(review(&mut n, &jt, "feat", &tip, "accept"));
    assert!(verdicts(&accepts_for(&mut n, &lander, "feat", &tip, "")).contains(&(kid.clone(), "reject".into())), "another reviewer's accept does not lift it");
    ok(review(&mut n, &kt, "feat", &tip, "accept"));
    assert!(verdicts(&accepts_for(&mut n, &lander, "feat", &tip, "")).iter().all(|(_, v)| v == "accept"), "its own accept of that commit does");
    assert!(reviewers(&accepts_for(&mut n, &lander, "feat", &sha(13), "")).is_empty(), "a new commit needs a new review");
}

#[test]
fn a_session_with_an_inferred_parent_reviews_and_counts_like_any_other() {
    // Provisional marks that the parent was read from metadata, which says nothing of whether this is a different session.
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let ((inferred, token), (_, reader)) = (session(&mut n, "demo", "inferred"), session(&mut n, "demo", "reader"));
    n.host("demo").unwrap().names.set_provisional(&inferred, true).unwrap();
    let tip = sha(14);
    ok(review(&mut n, &token, "feat", &tip, "accept"));
    assert_eq!(reviewers(&accepts(&mut n, &reader, &tip)), vec![inferred]);
}

/// Run `git` in ``dir`` as a test author; the output is what it printed.
fn vcs(dir: &std::path::Path, args: &[&str]) -> String {
    let out = std::process::Command::new("git").arg("-C").arg(dir).args(["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]).args(args).output().unwrap();
    assert!(out.status.success(), "git {args:?}: {}", String::from_utf8_lossy(&out.stderr));
    String::from_utf8_lossy(&out.stdout).trim().to_string()
}

/// A repository with one commit on `main` and a branch at it for each of ``names``; returns the commit.
fn repo_with(dir: &std::path::Path, names: &[&str]) -> String {
    vcs(dir, &["init", "-q", "-b", "main"]);
    std::fs::write(dir.join("a"), "a").unwrap();
    vcs(dir, &["add", "a"]);
    vcs(dir, &["commit", "-q", "-m", "first"]);
    for name in names {
        vcs(dir, &["branch", name]);
    }
    vcs(dir, &["rev-parse", "HEAD"])
}

#[test]
fn the_authors_of_a_commit_are_found_by_the_commit_and_not_by_the_branch_name_a_review_gives() {
    let (dir, work) = (tempdir().unwrap(), tempdir().unwrap());
    let tip = repo_with(work.path(), &["feat", "feat-b"]);
    let mut n = node(dir.path());
    n.projects.add("demo", "git", work.path().to_str().unwrap()).unwrap();
    let ((author, at), (judge, jt), (_, lander)) = (session(&mut n, "demo", "author"), session(&mut n, "demo", "judge"), session(&mut n, "demo", "lander"));
    let (helper, ht) = child(&mut n, &at, "helper");
    claim(&mut n, &at, "branch", "feat");
    claim(&mut n, &ht, "branch", "feat-b");
    for (who, token) in [(&author, &at), (&helper, &ht)] {
        assert_eq!(code(&review(&mut n, token, "made-up", &tip, "accept")), "denied", "{who} holds a claim on a branch that carries the commit, whatever branch it names");
    }
    ok(review(&mut n, &jt, "made-up", &tip, "accept"));
    let found = accepts(&mut n, &lander, &tip);
    let mut authors = vec![author, helper];
    authors.sort();
    assert_eq!((reviewers(&found), found["creators"].clone()), (vec![judge], json!(authors)), "no review of an author was written: {found}");
}

#[test]
fn a_review_that_was_written_stands_whatever_its_reviewer_claims_afterwards() {
    let (dir, work) = (tempdir().unwrap(), tempdir().unwrap());
    let tip = repo_with(work.path(), &["feat"]);
    let mut n = node(dir.path());
    n.projects.add("demo", "git", work.path().to_str().unwrap()).unwrap();
    let ((judge, jt), (critic, ct), (_, lander)) = (session(&mut n, "demo", "judge"), session(&mut n, "demo", "critic"), session(&mut n, "demo", "lander"));
    ok(review(&mut n, &jt, "feat", &tip, "accept"));
    ok(review(&mut n, &ct, "feat", &tip, "reject"));
    // both then start a branch from the commit, as any session that cuts a branch from development after a merge does
    vcs(work.path(), &["branch", "later-judge"]);
    vcs(work.path(), &["branch", "later-critic"]);
    claim(&mut n, &jt, "branch", "later-judge");
    claim(&mut n, &ct, "branch", "later-critic");
    let found = accepts(&mut n, &lander, &tip);
    let verdicts: Vec<(String, String)> = found["reviews"].as_array().unwrap().iter().map(|r| (r["by"].as_str().unwrap().into(), r["verdict"].as_str().unwrap().into())).collect();
    assert_eq!(verdicts, {
        let mut both = vec![(judge.clone(), "accept".to_string()), (critic.clone(), "reject".to_string())];
        both.sort();
        both
    }, "the accept still counts and the reject still stands: {found}");
    assert_eq!(code(&review(&mut n, &jt, "feat", &tip, "accept")), "denied", "a new review by a session that holds a claim carrying the commit is refused");
    assert_eq!(code(&review(&mut n, &ct, "feat", &tip, "accept")), "denied", "so the reject cannot be lifted that way");
    assert_eq!(accepts(&mut n, &lander, &tip), found, "and what was written is unchanged");
}

#[test]
fn accepts_say_the_authors_could_not_be_told_when_the_project_is_here_and_no_local_branch_carries_the_commit() {
    let (dir, work) = (tempdir().unwrap(), tempdir().unwrap());
    let tip = repo_with(work.path(), &["feat"]);
    let mut n = node(dir.path());
    let ((_, token), (_, other)) = (session(&mut n, "demo", "someone"), session(&mut n, "other", "elsewhere"));
    assert_eq!(accepts(&mut n, &token, &tip)["attributed"], true, "a board with no git project here is judged by the branch named, as before");
    n.projects.add("demo", "git", work.path().to_str().unwrap()).unwrap();
    assert_eq!(accepts(&mut n, &token, &tip)["attributed"], true, "a local branch carries the commit");
    assert_eq!(accepts(&mut n, &token, &sha(40))["attributed"], false, "no local branch carries a commit the repository does not hold");
    vcs(work.path(), &["checkout", "-q", "--detach"]);
    vcs(work.path(), &["branch", "-D", "feat", "main"]);
    assert_eq!(accepts(&mut n, &token, &tip)["attributed"], false, "the branches were deleted");
    std::fs::remove_dir_all(work.path().join(".git")).unwrap();
    assert_eq!(accepts(&mut n, &token, &tip)["attributed"], false, "git cannot answer");
    assert_eq!(ok(req(&mut n, "land_accepts", "other", &other, json!({"sha": tip})))["attributed"], true, "another board has no project here");
}

#[test]
fn a_claim_on_a_branch_that_does_not_carry_the_commit_makes_nobody_its_author() {
    let (dir, work) = (tempdir().unwrap(), tempdir().unwrap());
    let first = repo_with(work.path(), &["older"]);
    std::fs::write(work.path().join("b"), "b").unwrap();
    vcs(work.path(), &["add", "b"]);
    vcs(work.path(), &["commit", "-q", "-m", "second"]);
    let newer = vcs(work.path(), &["rev-parse", "HEAD"]);
    assert_ne!(first, newer);
    let mut n = node(dir.path());
    n.projects.add("demo", "git", work.path().to_str().unwrap()).unwrap();
    let ((other, ot), (_, lander)) = (session(&mut n, "demo", "other"), session(&mut n, "demo", "lander"));
    claim(&mut n, &ot, "branch", "older");
    ok(review(&mut n, &ot, "made-up", &newer, "accept"));
    assert_eq!(reviewers(&accepts(&mut n, &lander, &newer)), vec![other], "its claim is on a branch that stops before the commit");
}
