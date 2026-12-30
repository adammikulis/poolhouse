//! The admission signer and the open pool's member: the device-signed admits, their rates, and what ends them.

mod kit;

use kit::gov::*;
use poolhouse_node::cert::Identity;
use poolhouse_node::gov::act::Act;
use poolhouse_node::gov::pool::{GovPool, Ingest};
use poolhouse_node::membership::Policy;
use poolhouse_node::poolops::wall_ms;
use serde_json::json;

const A: u8 = 1;
const B: u8 = 2;
const MINUTE: i64 = 60_000;

/// A device-signed admit of ``guest`` signed by the device made from ``signer``, with ``via``.
fn device_admit(g: &mut GovPool, signer: u8, guest: &Identity, via: &str) -> Ingest {
    let person = if via == "segment" { "ee".repeat(16) } else { g.id.clone() };
    let mut act = g.new_act("admit", admit_body(guest, "guest", "join-code", via, &person), wall_ms()).unwrap();
    device_sign(&mut act, signer);
    take(g, act)
}

fn admission_signer_pool() -> (tempfile::TempDir, GovPool, Identity) {
    let (d, mut g) = pool(&[phone_admin(A, "ann"), kit::gov::weak(B, "ann")], Policy::Secure);
    let admission_signer = ident(20);
    put_admit(&mut g, &admission_signer, &[A]);
    put(&mut g, "delegate", json!({"fingerprint": admission_signer.fingerprint()}), &[A]);
    advance(&mut g, HELD);
    (d, g, admission_signer)
}

fn count(g: &GovPool, guests: &[Identity]) -> usize {
    guests.iter().filter(|d| is_member(g, d)).count()
}

#[test]
fn a_admission_signer_admits_three_an_hour_and_ten_a_day_by_the_order_this_device_first_saw_them() {
    let (_d, mut g, admission_signer) = admission_signer_pool();
    assert!(g.state().roster.admission_signers.contains_key(&admission_signer.fingerprint()));
    let guests: Vec<Identity> = (30..46).map(ident).collect();
    for guest in &guests[..4] {
        device_admit(&mut g, 20, guest, "");
    }
    assert_eq!(count(&g, &guests[..4]), 3, "the fourth in the hour is refused");
    for round in 1..4 {
        advance(&mut g, 61 * MINUTE);
        for guest in &guests[3 * round + 1..3 * round + 4] {
            device_admit(&mut g, 20, guest, "");
        }
    }
    assert_eq!(count(&g, &guests[..13]), 10, "ten in a day, and the eleventh is refused");
    advance(&mut g, 25 * HOUR);
    device_admit(&mut g, 20, &guests[14], "");
    assert!(is_member(&g, &guests[14]), "a day on, the admission_signer admits again");
}

#[test]
fn a_device_that_is_no_admission_signer_signs_no_admit_and_a_admission_signer_signs_no_other_act() {
    let (_d, mut g, _) = admission_signer_pool();
    let plain = ident(21);
    put_admit(&mut g, &plain, &[A]);
    let guest = ident(31);
    device_admit(&mut g, 21, &guest, "");
    assert!(!is_member(&g, &guest), "a member that is not a admission_signer admits nobody in a secure pool");
    let mut removal = g.new_act("remove", json!({"fingerprint": plain.fingerprint()}), wall_ms()).unwrap();
    device_sign(&mut removal, 20);
    assert!(matches!(take(&mut g, removal), Ingest::Refused(_)), "a admission_signer signs `admit` and nothing else");
    assert!(is_member(&g, &plain));
}

#[test]
fn a_admission_signer_lasts_thirty_days_of_awake_time_and_what_it_admitted_stays() {
    let (_d, mut g, _) = admission_signer_pool();
    let (early, late) = (ident(32), ident(33));
    device_admit(&mut g, 20, &early, "");
    advance(&mut g, 29 * 24 * HOUR);
    assert!(g.state().roster.admission_signers.len() == 1, "29 days in, it is still a admission_signer");
    advance(&mut g, 2 * 24 * HOUR);
    assert!(g.state().roster.admission_signers.is_empty(), "31 days in, it is not");
    device_admit(&mut g, 20, &late, "");
    assert!(is_member(&g, &early), "it admitted this one while it was a admission_signer");
    assert!(!is_member(&g, &late));
}

#[test]
fn a_weak_key_ends_a_admission_signer_at_once_and_what_it_admitted_before_stays() {
    let (_d, mut g, admission_signer) = admission_signer_pool();
    let (before, after) = (ident(34), ident(35));
    device_admit(&mut g, 20, &before, "");
    advance(&mut g, 10);
    put(&mut g, "delegate_end", json!({"fingerprint": admission_signer.fingerprint()}), &[B]);
    advance(&mut g, 10);
    device_admit(&mut g, 20, &after, "");
    assert!(is_member(&g, &before) && !is_member(&g, &after));
    assert!(g.state().roster.admission_signers.is_empty());
}

#[test]
fn an_admit_a_member_signs_by_segment_is_listed_as_open_whatever_it_claims() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Open);
    let member = ident(20);
    put_admit(&mut g, &member, &[A]);
    let guest = ident(30);
    device_admit(&mut g, 20, &guest, "segment");
    assert_eq!(g.devices()[&guest.fingerprint()].by, "open", "no person vouched for it, so it is not listed as having joined with a code");
    assert_eq!(g.devices()[&member.fingerprint()].by, "join-code");
}

#[test]
fn a_certificate_a_person_vouched_for_stays_vouched_when_a_member_nobody_vouched_for_admits_it_again() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Open);
    let (founder, member, vouched, stranger) = (ident(FIRST), ident(20), ident(21), ident(30));
    put_admit(&mut g, &member, &[A]);
    put_admit(&mut g, &vouched, &[A]);
    device_admit(&mut g, 20, &stranger, "segment");
    assert_eq!(g.devices()[&stranger.fingerprint()].by, "open");
    std::thread::sleep(std::time::Duration::from_millis(5));
    advance(&mut g, 10);
    // the stranger signs a later admit of the pool's first device and of one a person let in
    for target in [&founder, &vouched] {
        assert_eq!(device_admit(&mut g, 30, target, "segment"), Ingest::Accepted);
    }
    let by = |d: &Identity| g.devices()[&d.fingerprint()].by.clone();
    assert_eq!(by(&founder), "found", "the later admit switched sharing off for the first device");
    assert_eq!(by(&vouched), "join-code", "the later admit switched sharing off for a member a person let in");
    assert_eq!(by(&stranger), "open", "a certificate with no vouched admit stays unvouched");
}

#[test]
fn a_device_that_left_and_came_back_through_open_is_not_vouched_for_by_the_admit_of_its_first_stay() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Open);
    let (member, rejoiner) = (ident(20), ident(21));
    put_admit(&mut g, &member, &[A]);
    put_admit(&mut g, &rejoiner, &[A]);
    assert_eq!(g.devices()[&rejoiner.fingerprint()].by, "join-code");
    std::thread::sleep(std::time::Duration::from_millis(5));
    let mut leave = g.new_act("leave", json!({"fingerprint": rejoiner.fingerprint()}), wall_ms()).unwrap();
    device_sign(&mut leave, 21);
    take(&mut g, leave);
    std::thread::sleep(std::time::Duration::from_millis(5));
    device_admit(&mut g, 20, &rejoiner, "segment");
    let back = &g.devices()[&rejoiner.fingerprint()];
    assert_eq!((back.status, back.by.as_str()), (poolhouse_node::membership::Status::Active, "open"), "it is a member again, nobody signed for this stay");
}

#[test]
fn a_leave_stands_against_the_admit_of_the_same_millisecond_whichever_id_sorts_first() {
    // the ids are hashes: take a member whose leave sorts before its admit, which must not decide whether it left
    let (_d, mut g, seed, admitted, leave) = (40..90u8)
        .find_map(|seed| {
            let (d, g) = pool(&[phone_admin(A, "ann")], Policy::Open);
            let member = ident(seed);
            let admitted = admit(&g, &member, &[A]);
            let mut leave = g.new_act("leave", json!({"fingerprint": member.fingerprint()}), admitted.at_ms).unwrap();
            device_sign(&mut leave, seed);
            (leave.id() < admitted.id()).then_some((d, g, seed, admitted, leave))
        })
        .expect("a member whose leave sorts before its admit");
    assert_eq!(take(&mut g, admitted), Ingest::Accepted);
    assert_eq!(take(&mut g, leave), Ingest::Accepted);
    assert_eq!(g.devices()[&ident(seed).fingerprint()].status, poolhouse_node::membership::Status::Left, "the member is listed as still in the pool");
    advance(&mut g, 10);
    let guest = ident(30);
    device_admit(&mut g, seed, &guest, "segment");
    assert!(!is_member(&g, &guest), "a device that has left admits nobody");
}

#[test]
fn an_open_pools_member_admits_five_an_hour_and_only_with_via_segment() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Open);
    let member = ident(20);
    put_admit(&mut g, &member, &[A]);
    let guests: Vec<Identity> = (30..38).map(ident).collect();
    device_admit(&mut g, 20, &guests[0], "");
    assert!(!is_member(&g, &guests[0]), "an open admit without `via: segment` is refused");
    for guest in &guests[1..7] {
        device_admit(&mut g, 20, guest, "segment");
    }
    assert_eq!(count(&g, &guests[1..7]), 5, "the sixth in an hour is refused by every member");
    advance(&mut g, 61 * MINUTE);
    device_admit(&mut g, 20, &guests[7], "segment");
    assert!(is_member(&g, &guests[7]));
}

#[test]
fn a_secure_pool_takes_no_open_admit() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Secure);
    let member = ident(20);
    put_admit(&mut g, &member, &[A]);
    let guest = ident(30);
    device_admit(&mut g, 20, &guest, "segment");
    assert!(!is_member(&g, &guest));
}

#[test]
fn a_device_that_left_is_not_a_member_and_an_admit_brings_it_back_and_a_removed_one_never_returns() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Secure);
    let (stays, goes, gone) = (ident(20), ident(21), ident(22));
    for d in [&stays, &goes, &gone] {
        put_admit(&mut g, d, &[A]);
    }
    let mut leave = g.new_act("leave", json!({"fingerprint": goes.fingerprint()}), wall_ms()).unwrap();
    device_sign(&mut leave, 21);
    take(&mut g, leave);
    assert!(!is_member(&g, &goes) && is_member(&g, &stays));
    assert_eq!(g.devices()[&goes.fingerprint()].status, poolhouse_node::membership::Status::Left);
    std::thread::sleep(std::time::Duration::from_millis(5));
    put_admit(&mut g, &goes, &[A]);
    assert!(is_member(&g, &goes), "a later admit undoes a leave");
    put(&mut g, "remove", json!({"fingerprint": gone.fingerprint()}), &[A]);
    assert!(is_removed(&g, &gone));
    std::thread::sleep(std::time::Duration::from_millis(5));
    put_admit(&mut g, &gone, &[A]);
    assert!(is_removed(&g, &gone), "a removed certificate never comes back");
}

#[test]
fn a_removed_member_signs_no_open_admit() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Open);
    let member = ident(20);
    put_admit(&mut g, &member, &[A]);
    advance(&mut g, 10);
    put(&mut g, "remove", json!({"fingerprint": member.fingerprint()}), &[A]);
    let guest = ident(30);
    device_admit(&mut g, 20, &guest, "segment");
    assert!(is_removed(&g, &member) && !is_member(&g, &guest), "a device put out of the pool admits nobody");
}

#[test]
fn a_device_that_left_signs_no_admit_after_it_left() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Open);
    let member = ident(20);
    put_admit(&mut g, &member, &[A]);
    let (before, after) = (ident(30), ident(31));
    device_admit(&mut g, 20, &before, "segment");
    std::thread::sleep(std::time::Duration::from_millis(5));
    let mut leave = g.new_act("leave", json!({"fingerprint": member.fingerprint()}), wall_ms()).unwrap();
    device_sign(&mut leave, 20);
    take(&mut g, leave);
    std::thread::sleep(std::time::Duration::from_millis(5));
    device_admit(&mut g, 20, &after, "segment");
    assert!(is_member(&g, &before), "it admitted this one while it was a member");
    assert!(!is_member(&g, &after), "a device that has left admits nobody");
}

#[test]
fn a_admission_signer_made_by_a_key_that_is_removed_without_its_act_in_the_cut_admits_nobody() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann"), phone_admin(B, "ben"), phone_admin(3, "cy")], Policy::Secure);
    let admission_signer = ident(20);
    put_admit(&mut g, &admission_signer, &[A]);
    put(&mut g, "delegate", json!({"fingerprint": admission_signer.fingerprint()}), &[B, 3]);
    advance(&mut g, HELD);
    let guest = ident(30);
    device_admit(&mut g, 20, &guest, "");
    assert!(is_member(&g, &guest), "while the admission_signer act stands");
    put(&mut g, "admin_remove", json!({"key": public(3), "cut": []}), &[A, B]);
    advance(&mut g, HELD);
    assert!(!admins(&g).contains(&public(3)));
    assert!(!is_member(&g, &guest), "the admission_signer act lost the signature of the key that was removed, and one person is not enough to make a admission_signer");
    assert!(g.state().roster.admission_signers.is_empty());
}

/// The seed of a device whose fingerprint sorts below ``fingerprint``.
fn seed_below(fingerprint: &str) -> u8 {
    (100u8..200).find(|s| ident(*s).fingerprint().as_str() < fingerprint).expect("a lower fingerprint")
}

fn device_leave(g: &mut GovPool, who: &Identity, signers: &[u8]) -> Ingest {
    let mut leave = g.new_act("leave", json!({"fingerprint": who.fingerprint()}), wall_ms()).unwrap();
    signers.iter().for_each(|s| device_sign(&mut leave, *s));
    take(g, leave)
}

#[test]
fn a_member_that_relays_a_admission_signers_admit_cannot_undo_it_by_adding_its_own_signature() {
    let (_d, mut g, admission_signer) = admission_signer_pool();
    let plain_seed = seed_below(&admission_signer.fingerprint());
    put_admit(&mut g, &ident(plain_seed), &[A]);
    let guest = ident(31);
    let mut act = g.new_act("admit", admit_body(&guest, "guest", "join-code", "", &g.id), wall_ms()).unwrap();
    device_sign(&mut act, 20);
    assert_eq!(take(&mut g, act.clone()), Ingest::Accepted);
    let mut relayed = act.clone();
    device_sign(&mut relayed, plain_seed);
    assert!(matches!(take(&mut g, relayed), Ingest::Refused(_)), "a device that may not admit adds no signature to an admit");
    assert!(is_member(&g, &guest), "the admission_signer's admit stands");
    assert_eq!(g.acts()[&act.id()].signatures.len(), 1);
}

#[test]
fn an_admit_carrying_the_signature_of_a_device_that_may_not_admit_is_refused() {
    let (_d, mut g, admission_signer) = admission_signer_pool();
    let plain_seed = seed_below(&admission_signer.fingerprint());
    put_admit(&mut g, &ident(plain_seed), &[A]);
    let guest = ident(31);
    let mut act = g.new_act("admit", admit_body(&guest, "guest", "join-code", "", &g.id), wall_ms()).unwrap();
    device_sign(&mut act, 20);
    device_sign(&mut act, plain_seed);
    assert!(matches!(take(&mut g, act), Ingest::Refused(_)));
    assert!(!is_member(&g, &guest));
}

#[test]
fn a_member_cannot_add_its_signature_to_the_leave_of_another_device() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Secure);
    let (goes, other) = (ident(21), ident(22));
    put_admit(&mut g, &goes, &[A]);
    put_admit(&mut g, &other, &[A]);
    let mut leave = g.new_act("leave", json!({"fingerprint": goes.fingerprint()}), wall_ms()).unwrap();
    device_sign(&mut leave, 21);
    assert_eq!(take(&mut g, leave.clone()), Ingest::Accepted);
    let mut relayed = leave.clone();
    device_sign(&mut relayed, 22);
    assert!(matches!(take(&mut g, relayed), Ingest::Refused(_)));
    assert_eq!(g.devices()[&goes.fingerprint()].status, poolhouse_node::membership::Status::Left, "the leave stands");
}

/// The pool opened again from its directory with the device made from ``seed`` having signed the act ``id`` as well, as a copy of
/// the directory edited by hand would be: what the fold does with an act that was not taken through `ingest`.
fn reopened_with_signature(g: &mut GovPool, id: &str, seed: u8) -> GovPool {
    g.save().unwrap();
    let path = g.dir().join("acts.json");
    let mut doc: serde_json::Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    for held in doc["acts"].as_array_mut().unwrap() {
        let mut act: Act = serde_json::from_value(held.clone()).unwrap();
        if act.id() == id {
            device_sign(&mut act, seed);
            *held = serde_json::to_value(&act).unwrap();
        }
    }
    std::fs::write(&path, serde_json::to_vec(&doc).unwrap()).unwrap();
    GovPool::load(g.dir()).unwrap()
}

#[test]
fn an_admit_held_with_a_second_device_signature_still_counts_for_the_admission_signer_that_signed_it() {
    let (_d, mut g, admission_signer) = admission_signer_pool();
    let plain_seed = seed_below(&admission_signer.fingerprint());
    put_admit(&mut g, &ident(plain_seed), &[A]);
    let guest = ident(31);
    let mut act = g.new_act("admit", admit_body(&guest, "guest", "join-code", "", &g.id), wall_ms()).unwrap();
    device_sign(&mut act, 20);
    assert_eq!(take(&mut g, act.clone()), Ingest::Accepted);
    let reopened = reopened_with_signature(&mut g, &act.id(), plain_seed);
    assert_eq!(reopened.acts()[&act.id()].signatures.len(), 2);
    assert!(is_member(&reopened, &guest), "the signer that may admit is the one counted");
}

#[test]
fn a_leave_held_with_a_second_device_signature_is_still_the_leave_of_the_device_it_names() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Secure);
    let (goes, other) = (ident(21), ident(22));
    put_admit(&mut g, &goes, &[A]);
    put_admit(&mut g, &other, &[A]);
    let mut leave = g.new_act("leave", json!({"fingerprint": goes.fingerprint()}), wall_ms()).unwrap();
    device_sign(&mut leave, 21);
    assert_eq!(take(&mut g, leave.clone()), Ingest::Accepted);
    let reopened = reopened_with_signature(&mut g, &leave.id(), 22);
    assert_eq!(reopened.devices()[&goes.fingerprint()].status, poolhouse_node::membership::Status::Left);
}

#[test]
fn a_admission_signer_end_ends_the_admission_signer_whatever_time_its_signer_put_on_either_act() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann"), kit::gov::weak(B, "ann")], Policy::Secure);
    let admission_signer = ident(20);
    put_admit(&mut g, &admission_signer, &[A]);
    let (epoch, prev) = g.context();
    let mut ahead = Act::new(&g.id, epoch, "delegate", json!({"fingerprint": admission_signer.fingerprint()}), wall_ms() + 4 * MINUTE as u64, &prev).unwrap();
    sign(&mut ahead, A);
    take(&mut g, ahead);
    advance(&mut g, HELD);
    assert!(g.state().roster.admission_signers.contains_key(&admission_signer.fingerprint()));
    advance(&mut g, 10);
    put(&mut g, "delegate_end", json!({"fingerprint": admission_signer.fingerprint()}), &[B]);
    assert!(g.state().roster.admission_signers.is_empty(), "the end came after the admission_signer act on this device");
}

#[test]
fn a_device_that_left_admits_nobody_whatever_time_it_puts_on_the_admit() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Open);
    let member = ident(20);
    put_admit(&mut g, &member, &[A]);
    assert_eq!(device_leave(&mut g, &member, &[20]), Ingest::Accepted);
    advance(&mut g, 10);
    let guest = ident(30);
    let mut act = g.new_act("admit", admit_body(&guest, "guest", "open", "segment", &"ee".repeat(16)), wall_ms() - MINUTE as u64).unwrap();
    device_sign(&mut act, 20);
    take(&mut g, act);
    assert!(!is_member(&g, &guest), "it was seen after the leave, so it was signed by a device that was not a member");
}

#[test]
fn a_leave_is_signed_by_the_device_it_names_alone() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Secure);
    let (goes, other) = (ident(21), ident(22));
    put_admit(&mut g, &goes, &[A]);
    put_admit(&mut g, &other, &[A]);
    assert!(matches!(device_leave(&mut g, &goes, &[22]), Ingest::Refused(_)), "another device signs no leave of this one");
    assert!(matches!(device_leave(&mut g, &goes, &[21, 22]), Ingest::Refused(_)), "nor does one add its signature");
    assert!(is_member(&g, &goes));
    assert_eq!(device_leave(&mut g, &goes, &[21]), Ingest::Accepted);
}

#[test]
fn a_member_of_an_open_pool_admits_no_device_as_the_owners() {
    let (_d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Open);
    put_admit(&mut g, &ident(20), &[A]);
    let taken = ident(30);
    let mut act = g.new_act("admit", admit_body(&taken, "mine", "open", "segment", &g.id), wall_ms()).unwrap();
    device_sign(&mut act, 20);
    take(&mut g, act);
    assert!(!is_member(&g, &taken), "an admit by segment that names the owner lets nobody in");
}

#[test]
fn an_admit_whose_certificate_is_not_spelled_as_it_is_saved_is_refused_and_the_pool_still_loads() {
    let (d, mut g) = pool(&[phone_admin(A, "ann")], Policy::Open);
    put_admit(&mut g, &ident(20), &[A]);
    let guest = ident(30);
    let mut body = admit_body(&guest, "guest", "open", "segment", &"ee".repeat(16));
    body["cert"] = body["cert"].as_str().unwrap().to_uppercase().into();
    let mut act = g.new_act("admit", body, wall_ms()).unwrap();
    device_sign(&mut act, 20);
    let taken = take(&mut g, act);
    g.save().unwrap();
    let dir = g.dir().to_path_buf();
    drop(g);
    GovPool::load(&dir).expect("the pool a member wrote to is still readable");
    assert!(matches!(taken, Ingest::Refused(_)), "{taken:?}");
}
