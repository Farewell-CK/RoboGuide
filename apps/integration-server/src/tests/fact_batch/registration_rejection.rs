//! A rejected declaration is isolated to its original session even under the real fact writer.

use super::*;

/// Completes an independent registration and returns its negotiated peer.
async fn admit_peer(f: &mut Fixture, node: wire::NodeRegistration) -> Peer {
    let (sender, mut incoming) = f.pending(node).await;
    let delivery = f.next().await;
    f.run(vec![delivery]).unwrap();
    let Some(ServerPayload::Registered(registered)) =
        incoming.message().await.unwrap().unwrap().message
    else {
        panic!("valid registration must commit");
    };
    Peer {
        sender,
        incoming,
        session: registered.session_id,
        lease: registered.lease_id,
    }
}

/// Exercises first-time and replacement declarations against an already healthy resource owner.
#[tokio::test]
async fn conflicting_register_and_update_only_reject_the_advertising_session() {
    for update in [false, true] {
        let mut f = Fixture::with_peers(1, registration).await;
        let healthy = f.heartbeat(0, 1, 2).await;
        f.run(vec![healthy]).unwrap();
        f.ack(0, 1).await;
        let mut conflicting = registration(1);
        conflicting.resources[0].id = registration(0).resources[0].id.clone();
        let (_sender, mut rejected) = if update {
            let peer = admit_peer(&mut f, registration(1)).await;
            peer.sender
                .send(wire::NodeMessage {
                    message: Some(NodePayload::RegistrationUpdate(wire::RegistrationUpdate {
                        session_id: peer.session,
                        sequence: 1,
                        registration: Some(conflicting),
                    })),
                })
                .unwrap();
            (peer.sender, peer.incoming)
        } else {
            f.pending(conflicting).await
        };
        let before = f.events.load_checkpoint().unwrap();
        let seq = f.events.latest_sequence().unwrap();
        let delivery = f.next().await;
        assert!(fact_is_barrier(delivery.event()));
        f.run(vec![delivery]).unwrap();
        let rejected = tokio::time::timeout(Duration::from_secs(2), rejected.message())
            .await
            .unwrap()
            .unwrap_err();
        assert_eq!(rejected.code(), tonic::Code::FailedPrecondition);
        assert!(
            rejected
                .message()
                .contains("already advertised by node worker-0"),
            "{rejected}"
        );
        f.events.require_writes_enabled().unwrap();
        assert_eq!(f.events.load_checkpoint().unwrap(), before);
        assert_eq!(f.events.latest_sequence().unwrap(), seq);
        assert!(!f.router.has_session("worker-1").unwrap());
        assert!(
            f.router
                .session_is_current("worker-0", &f.peers[0].session)
                .unwrap()
        );
        if update {
            let lost = f.next().await;
            assert!(
                matches!(lost.event(), GrpcNodeEvent::Unavailable {node_id, ..} if node_id == "worker-1")
            );
            f.run(vec![lost]).unwrap();
        }

        f.submit(None);
        let healthy = f.heartbeat(0, 2, 3).await;
        f.run(vec![healthy]).unwrap();
        let mut execute = None;
        let mut acked = false;
        while execute.is_none() || !acked {
            match tokio::time::timeout(Duration::from_secs(2), f.peers[0].incoming.message())
                .await
                .unwrap()
                .unwrap()
                .unwrap()
                .message
                .unwrap()
            {
                ServerPayload::Ack(ack) => {
                    assert_eq!(ack.sequence, 2);
                    acked = true;
                }
                ServerPayload::Execute(work) => execute = Some(work.execution_id),
                other => panic!("unexpected healthy peer frame: {other:?}"),
            }
        }
        let id = execute.unwrap();
        for (seq, phase) in [
            (1, wire::ExecutionPhase::Started),
            (2, wire::ExecutionPhase::Completed),
        ] {
            let fact = f.execution(0, &id, seq, phase, seq + 3).await;
            f.run(vec![fact]).unwrap();
            f.ack(0, seq).await;
        }
        assert_eq!(
            f.controller.lock().unwrap().bridge.execution_status(&id),
            Some(orchestration::RemoteExecutionStatus::Completed)
        );
        let corrected = admit_peer(&mut f, registration(1)).await;
        assert!(
            f.router
                .session_is_current("worker-1", &corrected.session)
                .unwrap()
        );
    }
}
