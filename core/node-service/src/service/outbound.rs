//! Per-stream wire admission and correlation of ordered Controller commit acknowledgements.

use super::*;
use crate::JournalStatus;
use integration::grpc::v0_4::{ExecutionPhase, ExecutionSnapshot};

/// Bounds unacknowledged metadata if the peer stops committing facts.
const MAX_IN_FLIGHT: usize = 64;

/// Compact identity for an actual frame with a nonzero Ack sequence.
struct Sent {
    /// Management or execution sequence, meaningful only at this position in the stream.
    sequence: u64,
    /// Original terminal execution identity and phase, if this frame reported one.
    terminal: Option<(String, JournalStatus)>,
    /// This frame holds the single historical replay slot until its commit Ack.
    historical: bool,
}

/// State shared only by the writer and the Ack reader of this particular gRPC stream.
#[derive(Default)]
struct DeliveryState {
    /// Actual transmitted nonzero frames in FIFO order, including nonterminal and management frames.
    sent: VecDeque<Sent>,
    /// Historical snapshot descriptors still eligible for wire admission.
    history: VecDeque<ExecutionSnapshot>,
    /// A historical snapshot is already ahead of the next heartbeat in the transport.
    replay_in_flight: bool,
}

/// Bounds historical traffic before tonic can buffer it ahead of a later renewal.
#[derive(Default)]
pub(super) struct SessionDelivery {
    /// The wire enqueue and publication of its correlation identity share this lock.
    state: std::sync::Mutex<DeliveryState>,
    /// Wakes the only wire pump on a new replay set or returned credit.
    ready: Notify,
}

impl SessionDelivery {
    /// Refreshes the pending recovery scan after registration or broadcast lag.
    pub(super) fn replace_history(&self, history: Vec<ExecutionSnapshot>) {
        self.state.lock().expect("session delivery lock").history = history.into();
        self.ready.notify_one();
    }

    /// Returns one historical frame only when the preceding one has been committed.
    pub(super) fn next_snapshot(&self) -> Option<ExecutionSnapshot> {
        let mut state = self.state.lock().expect("session delivery lock");
        if state.replay_in_flight {
            None
        } else {
            state.history.pop_front()
        }
    }

    /// Returns whether another frame may be admitted without losing an Ack correlation.
    fn has_capacity(&self) -> bool {
        self.state.lock().expect("session delivery lock").sent.len() < MAX_IN_FLIGHT
    }

    /// Publishes the frame and its FIFO metadata together after wire capacity has been reserved.
    fn send(&self, permit: mpsc::Permit<'_, NodeMessage>, msg: NodeMessage, historical: bool) {
        let sequence = msg.acknowledgement_sequence();
        let mut state = self.state.lock().expect("session delivery lock");
        if sequence != 0 {
            let fact = match &msg.message {
                Some(NodePayload::ExecutionEvent(v)) => Some((&v.execution_id, v.phase)),
                Some(NodePayload::ExecutionSnapshot(v)) => Some((&v.execution_id, v.phase)),
                _ => None,
            };
            let terminal = fact.and_then(|(id, phase)| {
                let status = match ExecutionPhase::try_from(phase).ok()? {
                    ExecutionPhase::Completed => JournalStatus::Completed,
                    ExecutionPhase::Failed => JournalStatus::Failed,
                    ExecutionPhase::Cancelled => JournalStatus::Cancelled,
                    _ => return None,
                };
                Some((id.clone(), status))
            });
            state.sent.push_back(Sent {
                sequence,
                terminal,
                historical,
            });
            if historical {
                state.replay_in_flight = true;
            }
        }
        permit.send(msg);
    }

    /// Binds an Ack to its actual FIFO frame before updating an exact terminal row.
    pub(super) fn acknowledge(
        &self,
        sequence: u64,
        engine: &LocalIntegrationEngine,
    ) -> Result<(), NodeServiceError> {
        let sent = {
            let mut state = self.state.lock().expect("session delivery lock");
            let expected = state.sent.front().map(|sent| sent.sequence);
            if expected != Some(sequence) {
                return Err(NodeServiceError::Protocol(format!(
                    "unexpected stream Ack {sequence}, expected {expected:?}"
                )));
            }
            state.sent.pop_front().expect("front matched")
        };
        if let Some((id, status)) = sent.terminal {
            engine.acknowledge_terminal(&id, sequence, status)?;
        }
        if sent.historical {
            self.state
                .lock()
                .expect("session delivery lock")
                .replay_in_flight = false;
        }
        self.ready.notify_one();
        Ok(())
    }
}

/// Sends live reliable facts, renewal, credit-limited history, then periodic State.
pub(super) fn spawn_outbound_pump(
    mut priority_rx: mpsc::UnboundedReceiver<NodeMessage>,
    wire_tx: mpsc::Sender<NodeMessage>,
    heartbeats: Arc<CoalescedHeartbeatOutbox>,
    state_outbox: Arc<CoalescedStateOutbox>,
    management_sequence: Arc<tokio::sync::Mutex<u64>>,
    session_id: Arc<std::sync::Mutex<Option<String>>>,
    delivery: Arc<SessionDelivery>,
) -> tokio::task::JoinHandle<()> {
    tokio::spawn(async move {
        let mut pending_state_batches: VecDeque<Vec<StateObservation>> = VecDeque::new();
        loop {
            if !delivery.has_capacity() {
                tokio::select! {
                    () = delivery.ready.notified() => continue,
                    () = wire_tx.closed() => return,
                }
            }
            let Ok(permit) = wire_tx.reserve().await else {
                return;
            };
            if let Ok(msg) = priority_rx.try_recv() {
                delivery.send(permit, msg, false);
                continue;
            }
            {
                let mut seq = management_sequence.lock().await;
                // Reliable producers number and enqueue while holding this same lock.
                if let Ok(msg) = priority_rx.try_recv() {
                    delivery.send(permit, msg, false);
                    continue;
                }
                if let Some(mut beat) = heartbeats
                    .pending
                    .lock()
                    .expect("heartbeat outbox lock")
                    .take()
                {
                    *seq = seq.saturating_add(1);
                    beat.sequence = *seq;
                    delivery.send(
                        permit,
                        NodeMessage {
                            message: Some(NodePayload::Heartbeat(beat)),
                        },
                        false,
                    );
                    continue;
                }
                if let Some(snapshot) = delivery.next_snapshot() {
                    delivery.send(
                        permit,
                        NodeMessage {
                            message: Some(NodePayload::ExecutionSnapshot(snapshot)),
                        },
                        true,
                    );
                    continue;
                }
                if pending_state_batches.is_empty() {
                    pending_state_batches
                        .extend(state_observation_batches(state_outbox.take_all()));
                }
                if let Some(observations) = pending_state_batches.pop_front()
                    && let Some(sid) = session_id.lock().expect("session id lock").clone()
                {
                    *seq = seq.saturating_add(1);
                    delivery.send(
                        permit,
                        NodeMessage {
                            message: Some(NodePayload::StateObservationBatch(
                                StateObservationBatch {
                                    session_id: sid,
                                    sequence: *seq,
                                    observations,
                                },
                            )),
                        },
                        false,
                    );
                    continue;
                }
            }
            // All three publishers use notify_one, which retains a permit across this check/wait gap.
            tokio::select! {
                biased;
                msg = priority_rx.recv() => {
                    let Some(msg) = msg else { return };
                    delivery.send(permit, msg, false);
                }
                () = heartbeats.notify.notified() => {},
                () = delivery.ready.notified() => {},
                () = state_outbox.notify.notified() => {},
            }
        }
    })
}
