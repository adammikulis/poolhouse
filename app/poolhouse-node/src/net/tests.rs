use super::*;

struct Running { net: Arc<Net>, _directory: tempfile::TempDir }
impl Drop for Running { fn drop(&mut self) { self.net.shutdown(); } }
fn running() -> Running {
    let directory=tempfile::tempdir().unwrap();
    let node=Arc::new(Mutex::new(Node::open(directory.path()).unwrap()));
    let net=Net::start(node,NetConfig { listen:"127.0.0.1:0".parse().unwrap(),
        beacon:None,sync_every:None,project:None,loopback_is_segment:false,spare_ports:Vec::new() }).unwrap();
    Running { net, _directory:directory }
}
#[test]
fn tracked_node_counts_actual_mutation_guard_and_releases_on_drop() {
    let dir=tempfile::tempdir().unwrap(); let node=Mutex::new(Node::open(dir.path()).unwrap());
    let registry=node.lock().unwrap().activity.clone();
    let mut held=tracked_node(&node,Source::Sync).unwrap();
    assert_eq!(registry.active_writer_count_for_test(),1);
    held.facts.listen=Some("127.0.0.1:1".into());
    assert!(node.try_lock().is_err()); drop(held);
    assert_eq!(registry.active_writer_count_for_test(),0); assert!(node.try_lock().is_ok());
}
#[test]
fn real_loopback_peer_reads_and_error_cleanup_survive_work_drain_without_stop() {
    let owned=running(); let net=&owned.net;
    let caller_dir=tempfile::tempdir().unwrap(); let caller=Node::open(caller_dir.path()).unwrap();
    let addr=SocketAddr::from(([127,0,0,1],net.port));
    let mut peer=PeerClient::connect(&caller.cert,addr,Some(&net.me.fingerprint())).unwrap();
    assert_eq!(peer.call(&json!({"op":"hello"})).unwrap()["fingerprint"],net.me.fingerprint());
    net.activity.drain_for_test();
    assert!(!net.stop.load(Ordering::SeqCst));
    assert!(net.sync_once(true).is_err(),"a new outgoing sync round must not start");
    let status=net.call(&json!({"v":1,"id":1,"method":"pool_status","params":{}}),&Peer::none());
    assert_eq!(status["ok"],true,"{status}");
    assert!(peer.call(&json!({"op":"hello"})).is_ok(),"incoming read continues");
    assert!(peer.call(&json!({"op":"unknown"})).is_err());
    let deadline=std::time::Instant::now()+Duration::from_secs(2);
    while net.activity.active_writer_count_for_test()!=0 && std::time::Instant::now()<deadline { std::thread::yield_now(); }
    assert_eq!(net.activity.active_writer_count_for_test(),0,"idle peer is not active work");
    assert!(!net.stop.load(Ordering::SeqCst));
}
#[test]
fn a_refused_connection_that_lingers_is_not_counted_as_work() {
    use std::io::{Read, Write};
    let owned=running(); let net=&owned.net;
    let mut stranger=TcpStream::connect(("127.0.0.1",net.port)).unwrap();
    stranger.write_all(b"GET / HTTP/1.1\r\n\r\n").unwrap();
    // The end of the stream says the refusal is sent and the connection is being drained.
    stranger.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
    stranger.read_to_end(&mut Vec::new()).unwrap();
    let deadline=std::time::Instant::now()+Duration::from_secs(1);
    while net.activity.active_writer_count_for_test()!=0 && std::time::Instant::now()<deadline { std::thread::yield_now(); }
    assert_eq!(net.activity.active_writer_count_for_test(),0,"a refused connection being drained is not active work");
    drop(stranger);
}
#[test]
fn the_peer_listener_holds_128_connections_and_keeps_the_last_32_for_known_addresses() {
    let owned=running(); let places=&owned.net.places;
    let at=|last: u8| std::net::IpAddr::from([192,0,2,last]);
    let known=places.enter(at(200)).unwrap(); known.vouch("a member");
    let strangers: Vec<_>=(0..200u8).filter_map(|n| places.enter(at(n%4))).collect();
    assert_eq!(1+strangers.len(),96,"addresses no member connected from share all but the last 32 places");
    let more: Vec<_>=(0..200).filter_map(|_| places.enter(at(200))).collect();
    assert_eq!(1+strangers.len()+more.len(),128,"and a known address takes the rest");
}
#[test]
fn existing_sync_continues_after_drain_without_readmitting_a_new_operation() {
    let owned=running(); let net=&owned.net;
    let effect=net.activity.admit_effect(Source::Sync,EffectFlow::Sync).unwrap();
    net.activity.drain_for_test();
    assert_eq!(net.sync_round(true,&effect).unwrap(),0);
    assert!(net.sync_once(true).is_err());
    assert_eq!(net.activity.active_writer_count_for_test(),1);
    drop(effect); assert_eq!(net.activity.active_writer_count_for_test(),0);
}

#[test]
fn a_member_whose_sync_is_not_admitted_is_taken_up_by_a_later_round() {
    use crate::gov::signer::{RigSigner, Signer};
    let owned=running(); let net=owned.net.clone();
    let other_dir=tempfile::tempdir().unwrap(); let other=Node::open(other_dir.path()).unwrap();
    {
        let mut node=net.node.lock().unwrap();
        let signer=Arc::new(RigSigner::new().with_key(1,"ann"));
        for key in signer.keys() {
            node.persons.add_claimed_key(crate::grants::person::ED25519,&key.public,&key.label,wall_ms(),crate::gov::keys::Claim::keystore_prompt()).unwrap();
        }
        node.set_signer(signer);
        node.pool_create("home",crate::membership::Policy::Secure,"").unwrap();
        node.enrol_device(&other.cert.der,"other","join-code",false, true).unwrap();
        node.facts.set_addr(&other.cert.fingerprint(),"127.0.0.1:1").unwrap();
    }
    // the round is admitted, then waits for the node; new work is paused before it takes up the member
    let held=net.node.lock().unwrap();
    let round={ let net=net.clone(); std::thread::spawn(move || net.sync_due()) };
    let deadline=std::time::Instant::now()+Duration::from_secs(5);
    while net.activity.active_writer_count_for_test()==0 && std::time::Instant::now()<deadline { std::thread::yield_now(); }
    net.activity.drain_for_test();
    drop(held);
    assert!(round.join().unwrap().is_err(),"the member's own sync is not admitted");
    assert!(net.syncing.lock().unwrap().is_empty(),"a member left marked as syncing is never synced again");
}

#[test]
fn join_add_continuation_keeps_domain_checks_and_rejects_wrong_flow_before_effects() {
    let owned=running(); let net=&owned.net;
    let add=net.activity.admit_effect(Source::Network,EffectFlow::AddDevice).unwrap();
    let join=net.activity.admit_effect(Source::Network,EffectFlow::Join).unwrap();
    let baseline=net.open_window("valid-code",60,false,false,false,&add).unwrap_err().code().to_string();
    net.activity.drain_for_test();
    // Scheduling continuation preserves the normal missing-governance refusal; it grants no authority.
    assert_eq!(net.open_window("valid-code",60,false,false,false,&add).unwrap_err().code(),baseline);
    assert!(net.window.lock().unwrap().is_none());
    assert_eq!(net.open_window("valid-code",60,true,false,false,&join).unwrap_err().code(),"update_pending");
    assert!(net.window.lock().unwrap().is_none());
    assert!(net.admitted(Source::Network,EffectFlow::AddDevice,|op| net.open_window("valid-code",60,false,false,false,op)).is_err());
    let addr=SocketAddr::from(([127,0,0,1],1));
    assert_eq!(net.join(addr,"","invalid",&join).unwrap_err().code(),"invalid");
    assert_eq!(net.join(addr,"","invalid",&add).unwrap_err().code(),"update_pending");
    assert!(net.join_pool(addr,"","invalid").is_err());
    assert_eq!(net.activity.active_writer_count_for_test(),2);
}
#[test]
fn join_add_root_admission_precedes_consumptive_authorization() {
    let owned=running(); let net=&owned.net; net.activity.drain_for_test();
    for method in ["add_device","join_pool"] {
        let reply=net.call(&json!({"v":1,"id":1,"method":method,"token":"invalid-token","params":{}}),&Peer::none());
        assert_eq!(reply["error"]["code"],"update_pending","{reply}");
    }
    assert!(net.window.lock().unwrap().is_none());
}

#[test]
fn attach_continuation_validates_scope_and_reaches_only_existing_member_policy() {
    let owned=running(); let net=&owned.net;
    let wrong=net.activity.admit_effect(Source::Network,EffectFlow::Join).unwrap();
    let foreign_registry=Registry::new();
    let foreign=foreign_registry.admit_effect(Source::Network,EffectFlow::Attach).unwrap();
    let admitted=net.activity.admit_effect(Source::Network,EffectFlow::Attach).unwrap();
    let addr=SocketAddr::from(([127,0,0,1],1)); let unknown="0".repeat(64);
    net.activity.drain_for_test();
    assert_eq!(net.attach_run(&unknown,addr,wrong).unwrap_err().code(),"update_pending");
    assert_eq!(net.attach_run(&unknown,addr,foreign).unwrap_err().code(),"update_pending");
    assert!(net.attaching.lock().unwrap().is_empty());
    // A valid existing operation reaches the unchanged nonmember refusal without dialing.
    assert!(net.attach_run(&unknown,addr,admitted).is_ok());
    assert_eq!(net.activity.active_writer_count_for_test(),0);
    assert!(net.attach(&unknown,addr).is_none());
    assert!(net.attaching.lock().unwrap().is_empty());
    assert!(!net.stop.load(Ordering::SeqCst));
}
#[test]
fn owned_attach_worker_cleans_slot_and_parent_after_policy_declines_setup() {
    let owned=running(); let net=&owned.net;
    let addr=SocketAddr::from(([127,0,0,1],1)); let unknown="0".repeat(64);
    let worker=net.attach(&unknown,addr).unwrap();
    worker.join().unwrap();
    assert!(net.attaching.lock().unwrap().is_empty());
    assert_eq!(net.activity.active_writer_count_for_test(),0);
}

#[test]
fn attach_cleanup_unwind_keeps_parent_custody_until_slot_is_removed() {
    fn fail_setup(net: &Net, fp: &str, admitted: AdmittedEffect) {
        let _setup=net.activity.continue_effect(&admitted,Source::Network,EffectFlow::Attach).unwrap();
        let _cleanup=AttachCleanup { net, fingerprint:fp };
        panic!("owned setup fault");
    }
    let owned=running(); let net=owned.net.clone(); let fp="0".repeat(64);
    let parent=net.activity.admit_effect(Source::Network,EffectFlow::Attach).unwrap();
    net.attaching.lock().unwrap().insert(fp.clone(),None);
    let worker=net.clone();
    assert!(std::thread::spawn(move || fail_setup(&worker,&fp,parent)).join().is_err());
    assert!(net.attaching.lock().unwrap().is_empty());
    assert_eq!(net.activity.active_writer_count_for_test(),0);
}

#[test]
fn outgoing_shard_continuation_revalidates_actual_wire_op_and_keeps_normal_peer_checks() {
    let owned=running(); let net=&owned.net; let unknown="0".repeat(64);
    let put=net.activity.admit_effect(Source::Network,EffectFlow::ShardPut).unwrap();
    let generic=net.activity.admit_effect(Source::Network,EffectFlow::PeerCall).unwrap();
    let normal=net.call_member(&unknown,None,&json!({"op":"shard_put"})).unwrap_err().code().to_string();
    net.activity.drain_for_test();
    assert_eq!(net.send_to_member(Some(&put),&unknown,None,&json!({"op":"shard_start"})).unwrap_err().code(),"update_pending");
    assert_eq!(net.send_to_member(Some(&generic),&unknown,None,&json!({"op":"shard_put"})).unwrap_err().code(),"update_pending");
    assert_eq!(net.send_to_member(Some(&put),&unknown,None,&json!({"op":"shard_put"})).unwrap_err().code(),normal);
    assert_eq!(net.call_member(&unknown,None,&json!({"op":"shard_put"})).unwrap_err().code(),"update_pending");
    for op in ["shard_caps","shard_status","shard_cancel"] {
        assert_eq!(net.call_member(&unknown,None,&json!({"op":op})).unwrap_err().code(),normal);
    }
    for op in ["vector","pull","unknown"] {
        assert_eq!(net.call_member(&unknown,None,&json!({"op":op})).unwrap_err().code(),"update_pending");
        assert!(net.send_to_member(None,&unknown,None,&json!({"op":op})).is_err());
    }
    assert_eq!(net.send_to_member(Some(&generic),&unknown,None,&json!({"op":"shard_caps"})).unwrap_err().code(),"invalid");
    assert_eq!(net.activity.active_writer_count_for_test(),2);
}
#[test]
fn outgoing_shard_work_admits_before_authorization_while_cancel_keeps_authentication() {
    let owned=running(); let net=&owned.net; net.activity.drain_for_test();
    for op in ["shard_put","shard_start","shard_cancel","shard_status","shard_caps"] {
        let reply=net.call(&json!({"v":1,"id":1,"method":"shard_call","token":"invalid-token",
            "params":{"device":"unknown","op":op,"args":{}}}),&Peer::none());
        assert_eq!(reply["ok"],false);
        if matches!(op,"shard_put" | "shard_start") { assert_eq!(reply["error"]["code"],"update_pending"); }
        else { assert_ne!(reply["error"]["code"],"update_pending","maintenance still requires normal authorization: {reply}"); }
    }
    assert_eq!(net.activity.active_writer_count_for_test(),0);
}

/// A way to start threads that cannot start the one named ``refused``.
fn refusing(refused: &'static str) -> impl Fn(&str, Box<dyn FnOnce() + Send + 'static>) -> std::io::Result<()> {
    move |name, work| if name == refused { Err(std::io::Error::other("no thread can be started")) } else { spawn_thread(name, work) }
}

fn config(listen: SocketAddr) -> NetConfig {
    NetConfig { listen, beacon: None, sync_every: Some(Duration::from_secs(60)), project: None, loopback_is_segment: false, spare_ports: Vec::new() }
}

/// Start a network that cannot start the thread ``refused`` and check that nothing of it is left: no listener, none recorded.
fn a_failed_start_leaves_nothing(refused: &'static str) {
    let directory = tempfile::tempdir().unwrap();
    let node = Arc::new(Mutex::new(Node::open(directory.path()).unwrap()));
    let listen = SocketAddr::from(([127, 0, 0, 1], TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port()));
    let Err(error) = Net::start_with(node.clone(), config(listen), &refusing(refused)) else { panic!("the {refused} thread could not start, so the network did not") };
    assert!(error.to_string().contains("no thread can be started"), "{error}");
    assert_eq!(node.lock().unwrap().facts.listen, None, "a network that did not start is not listening");
    let until = std::time::Instant::now() + Duration::from_secs(5);
    while TcpListener::bind(listen).is_err() {
        assert!(std::time::Instant::now() < until, "{listen} is still held by a network that did not start");
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn a_network_whose_sync_thread_cannot_start_leaves_no_listener() {
    a_failed_start_leaves_nothing("peer-sync");
}

#[test]
fn a_network_whose_listener_thread_cannot_start_leaves_no_listener() {
    a_failed_start_leaves_nothing("peer-listener");
}
