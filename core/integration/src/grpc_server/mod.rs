//! Formal gRPC Node Protocol server and concurrent session command routing.

use crate::grpc::v0_4::node_message::Message as NodePayload;
use crate::grpc::v0_4::robo_guide_node_protocol_server::RoboGuideNodeProtocol;
use crate::grpc::v0_4::server_message::Message as ServerPayload;
use crate::grpc::v0_4::{
    Ack, CONTINUITY_NODE_CONTRACT_VERSION, Cancel, Execute, LEGACY_NODE_CONTRACT_VERSION,
    MEMORY_USE_NODE_CONTRACT_VERSION, MemoryImport, NODE_CONTRACT_VERSION, NodeMessage,
    PREPARATION_NODE_CONTRACT_VERSION, PREVIOUS_NODE_CONTRACT_VERSION, PROTOCOL_VERSION,
    PROVIDER_MAP_NODE_CONTRACT_VERSION, Registered, SAFETY_NODE_CONTRACT_VERSION, ServerMessage,
    Welcome,
};
use ports::{
    Clock, DiagnosticHandle, DiagnosticStage, NodeFactMetadata, NodeLeasePolicy, NodeProtocolPolicy,
};
use sha2::{Digest as _, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::pin::Pin;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use tokio::sync::{mpsc, oneshot};
use tokio_stream::{Stream, StreamExt, wrappers::UnboundedReceiverStream};
use tonic::{Request, Response, Status};

/// Startup-selected Node transport identity mode.
#[derive(Debug, Clone, Default)]
pub enum NodeIdentityPolicy {
    /// Development-compatible mode for explicitly trusted loopback deployments.
    #[default]
    TrustedLoopback,
    /// Require a TLS client certificate whose SHA-256 DER digest is bound to the Node identity.
    RequirePeerCertificate(BTreeMap<String, String>),
    /// Deployment-owned revisioned certificate lifecycle with bounded rotation overlap.
    CertificateLifecycle(crate::NodeIdentityRegistry),
}

impl NodeIdentityPolicy {
    /// Builds a certificate-bound identity policy after validating its exact map.
    pub fn require_peer_certificates(identities: BTreeMap<String, String>) -> Result<Self, String> {
        if identities.is_empty() {
            return Err(
                "Node certificate identity map must contain at least one Node binding".into(),
            );
        }
        let mut bindings = BTreeMap::new();
        for (node, digest) in identities {
            if node.trim().is_empty() {
                return Err("Node certificate identity map contains an empty Node ID".into());
            }
            let hex = digest.strip_prefix("sha256:").unwrap_or(&digest);
            if hex.len() != 64 || !hex.bytes().all(|byte| byte.is_ascii_hexdigit()) {
                return Err(format!(
                    "Node {node:?} certificate digest must contain 64 hex digits with an optional 'sha256:' prefix"
                ));
            }
            bindings.insert(node, hex.to_ascii_lowercase());
        }
        Ok(Self::RequirePeerCertificate(bindings))
    }

    /// Builds a validated revisioned lifecycle identity policy.
    pub fn require_lifecycle(registry: crate::NodeIdentityRegistry) -> Result<Self, String> {
        registry.validate().map_err(|error| error.to_string())?;
        Ok(Self::CertificateLifecycle(registry))
    }

    /// Parses either the legacy digest map or the versioned lifecycle registry.
    pub fn from_json(value: &str) -> Result<Self, String> {
        let raw: serde_json::Value =
            serde_json::from_str(value).map_err(|error| error.to_string())?;
        if raw.get("schema").is_some() {
            return Self::require_lifecycle(
                serde_json::from_value(raw).map_err(|error| error.to_string())?,
            );
        }
        Self::require_peer_certificates(
            serde_json::from_value(raw).map_err(|error| error.to_string())?,
        )
    }

    /// Checks a committed projection, including exact original static adoption on cold restore.
    pub fn validate_registry_projection(
        &self,
        registry: &crate::NodeIdentityRegistry,
    ) -> Result<(), String> {
        registry.validate().map_err(|error| error.to_string())?;
        match self {
            Self::TrustedLoopback => {
                Err("static certificate identity profile is required for adoption".into())
            }
            Self::RequirePeerCertificate(bindings) => {
                if registry
                    .adoption
                    .as_deref()
                    .is_some_and(|receipt| &receipt.command.expected_bindings == bindings)
                {
                    Ok(())
                } else {
                    Err("Node identity adoption does not match the original static certificate profile".into())
                }
            }
            Self::CertificateLifecycle(previous) => {
                if previous.registry_id != registry.registry_id
                    || previous.schema != registry.schema
                    || previous.adoption != registry.adoption
                    || previous.records.iter().any(|(node, admitted)| {
                        registry.records.get(node).is_none_or(|next| {
                            next.revision < admitted.revision
                                || (next.revision == admitted.revision && next != admitted)
                        })
                    })
                {
                    Err("Node identity projection rollback/conflict".into())
                } else {
                    Ok(())
                }
            }
        }
    }

    /// Verifies the peer certificate digest for one negotiated Node identity.
    fn validate_peer(&self, node_id: &str, certificate_digest: Option<&str>) -> Result<(), Status> {
        self.validate_peer_at(node_id, certificate_digest, identity_wall_time())
    }

    /// Evaluates validity using the injected Controller receive clock when production provides it.
    fn validate_peer_at(
        &self,
        node_id: &str,
        certificate_digest: Option<&str>,
        now: u64,
    ) -> Result<(), Status> {
        match self {
            Self::TrustedLoopback => Ok(()),
            Self::RequirePeerCertificate(identities) => {
                let expected = identities.get(node_id).ok_or_else(|| {
                    Status::unauthenticated(
                        "Node identity is not admitted by the certificate profile",
                    )
                })?;
                if certificate_digest != Some(expected.as_str()) {
                    return Err(Status::unauthenticated(
                        "Node TLS certificate does not match the admitted identity",
                    ));
                }
                Ok(())
            }
            Self::CertificateLifecycle(registry) => {
                let digest = certificate_digest
                    .ok_or_else(|| Status::unauthenticated("Node certificate is required"))?;
                if registry.accepts(node_id, digest, now) {
                    Ok(())
                } else {
                    Err(Status::unauthenticated(
                        "Node certificate is revoked, expired, or not admitted",
                    ))
                }
            }
        }
    }
}

/// Supplies only the compatibility constructor's local clock; production injects its receive clock.
fn identity_wall_time() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|value| u64::try_from(value.as_millis()).unwrap_or(u64::MAX))
        .unwrap_or(0)
}

/// Returns the SHA-256 digest of the peer's leaf certificate when TLS transport metadata exists.
fn peer_certificate_digest(request: &Request<tonic::Streaming<NodeMessage>>) -> Option<String> {
    let info = request
        .extensions()
        .get::<tonic::transport::server::TlsConnectInfo<tonic::transport::server::TcpConnectInfo>>(
        )?;
    let certificates = info.peer_certs()?;
    let certificate = certificates.first()?.as_ref();
    Some(format!("{:x}", Sha256::digest(certificate)))
}

/// Current Integration Server implementation version.
const SERVER_VERSION: &str = "roboguide.server/v0.4";
/// Per-session bounded reader-to-application ingress capacity.
const VALIDATED_INGRESS_CAPACITY: usize = 256;
/// Maximum serialized Memory manifest carried by one selective-import command.
pub const MAX_MEMORY_IMPORT_MANIFEST_BYTES: usize = 512 * 1024;
/// Registration metadata that explicitly opts a Node into accepted-plan Session transport.
pub const EXECUTION_SESSION_METADATA_KEY: &str = "roboguide.execution-session";
/// The only Session schema currently understood by the Controller/Node pair.
pub const EXECUTION_SESSION_METADATA_VALUE: &str = "roboguide.execution-session/v0.1";
/// Registration metadata that explicitly opts a Node into Controller-authorized Memory import.
pub const MEMORY_IMPORT_METADATA_KEY: &str = "roboguide.memory-import";
/// The only selective-import command schema currently understood by the Controller/Node pair.
pub const MEMORY_IMPORT_METADATA_VALUE: &str = "roboguide.memory-import/v0.1";

/// Computes the original import content identity independently of replaceable transport epochs.
pub fn memory_import_content_digest(import: &MemoryImport) -> String {
    let mut content = import.clone();
    content.controller_epoch.clear();
    prepared_memory_import_digest(&content)
}

/// Binds one readonly query to its exact original identity, generation, budget and leader epoch.
pub fn memory_import_query_digest(query: &crate::grpc::v0_4::MemoryImportQuery) -> String {
    let value = serde_json::json!({
        "schema": "roboguide.memory-import-query/v0.1", "query_id": query.query_id,
        "import_id": query.import_id, "command_id": query.command_id,
        "consumer_provider_id": query.consumer_provider_id,
        "original_content_digest": query.original_content_digest, "generation": query.generation,
        "valid_for_ms": query.valid_for_ms, "controller_epoch": query.controller_epoch,
    });
    format!(
        "sha256:{:x}",
        Sha256::digest(serde_json::to_vec(&value).expect("query identity is serializable"))
    )
}

/// Computes the digest binding one selective-import command to its immutable authorization tuple.
#[allow(clippy::too_many_arguments)]
pub fn memory_import_authorization_digest(
    import_id: &str,
    command_id: &str,
    consumer_provider_id: &str,
    manifest_json: &str,
    mission_id: &str,
    group_id: &str,
    task_id: &str,
    role_id: &str,
    execution_id: &str,
    controller_epoch: &str,
) -> String {
    let value = serde_json::json!({
        "schema": MEMORY_IMPORT_METADATA_VALUE,
        "import_id": import_id,
        "command_id": command_id,
        "consumer_provider_id": consumer_provider_id,
        "manifest_json": manifest_json,
        "mission_id": mission_id,
        "group_id": group_id,
        "task_id": task_id,
        "role_id": role_id,
        "execution_id": execution_id,
        "controller_epoch": controller_epoch,
    });
    format!(
        "sha256:{:x}",
        Sha256::digest(serde_json::to_vec(&value).expect("digest tuple is serializable"))
    )
}

/// Events received from all formal gRPC Node sessions.
#[derive(Debug, serde::Serialize)]
pub enum GrpcNodeEvent {
    /// A node completed registration in a new session.
    Registered {
        /// Actual X.509 leaf expiry captured alongside TLS attribution.
        certificate_expires_at_ms: Option<u64>,
        /// Actual TLS leaf attribution captured by the transport, never supplied in Register.
        certificate_digest: Option<String>,
        /// New authoritative session identity.
        session_id: String,
        /// Server-issued lease identity.
        lease_id: String,
        /// Accepted node registration.
        registration: crate::grpc::v0_4::NodeRegistration,
    },
    /// A heartbeat or registration update was received.
    NodeMessage {
        /// Stable node identity owning the message.
        node_id: String,
        /// Session identity validated before emission.
        session_id: String,
        /// Validated node message.
        message: NodeMessage,
    },
    /// The current route disconnected or its lease expired.
    Unavailable {
        /// Node whose current route is unavailable.
        node_id: String,
        /// Fenced session identity.
        session_id: String,
    },
}

/// One validated transport fact plus an optional application-acceptance response channel.
///
/// Integration does not interpret the decision. The Controller composition completes the
/// response only after its existing authorities and durable checkpoint accept the fact.
#[derive(Debug)]
pub struct GrpcNodeEventDelivery {
    /// Validated Node Protocol fact for Controller composition.
    event: GrpcNodeEvent,
    /// Response required before transport emits `Registered` or `Ack`.
    response: Option<oneshot::Sender<Result<(), ApplicationAcceptanceFailure>>>,
    /// Original receive metadata, absent on direct compatibility/test calls.
    metadata: Option<NodeFactMetadata>,
    /// Cancellation-safe application queue observation.
    queue_ticket: Option<ports::DiagnosticQueueTicket>,
}

/// Application-level failure category preserved until it becomes a gRPC session status.
#[derive(Debug)]
enum ApplicationAcceptanceFailure {
    /// Existing application authority conclusively rejected the supplied fact.
    Rejected(String),
    /// Application acceptance could not be completed because its service became unavailable.
    Unavailable(String),
}

impl GrpcNodeEventDelivery {
    /// Borrows the validated wire fact for application-owned queue/barrier decisions only.
    pub fn event(&self) -> &GrpcNodeEvent {
        &self.event
    }

    /// Splits the validated fact from the application-owned completion handle.
    pub fn into_parts(self) -> (GrpcNodeEvent, GrpcNodeEventCompletion) {
        let (event, _, completion) = self.into_observed_parts();
        (event, completion)
    }

    /// Splits a delivery while retaining original receive metadata; dequeue accounting is automatic.
    pub fn into_observed_parts(
        self,
    ) -> (
        GrpcNodeEvent,
        Option<NodeFactMetadata>,
        GrpcNodeEventCompletion,
    ) {
        drop(self.queue_ticket);
        (
            self.event,
            self.metadata,
            GrpcNodeEventCompletion {
                response: self.response,
            },
        )
    }

    /// Builds a fact whose remote peer is waiting for application acceptance.
    fn requiring_acceptance(
        event: GrpcNodeEvent,
        response: oneshot::Sender<Result<(), ApplicationAcceptanceFailure>>,
    ) -> Self {
        Self {
            event,
            response: Some(response),
            metadata: None,
            queue_ticket: None,
        }
    }

    /// Builds a transport observation that has no remote acknowledgement.
    fn observation(event: GrpcNodeEvent) -> Self {
        Self {
            event,
            response: None,
            metadata: None,
            queue_ticket: None,
        }
    }
}

/// Application-owned completion handle for one delivered Node Protocol fact.
#[derive(Debug)]
pub struct GrpcNodeEventCompletion {
    /// Pending transport response, absent for local unavailability observations.
    response: Option<oneshot::Sender<Result<(), ApplicationAcceptanceFailure>>>,
}

impl GrpcNodeEventCompletion {
    /// Confirms transport acceptance after application processing and persistence finish.
    pub fn accept(self) {
        self.complete(Ok(()));
    }

    /// Reports a conclusive application-authority rejection to the remote Node.
    pub fn reject(self, reason: impl Into<String>) {
        self.complete(Err(ApplicationAcceptanceFailure::Rejected(reason.into())));
    }

    /// Reports that application acceptance could not be completed reliably.
    pub fn unavailable(self, reason: impl Into<String>) {
        self.complete(Err(ApplicationAcceptanceFailure::Unavailable(
            reason.into(),
        )));
    }

    /// Sends one typed application decision when the remote session is still waiting.
    fn complete(mut self, result: Result<(), ApplicationAcceptanceFailure>) {
        if let Some(response) = self.response.take() {
            let _ = response.send(result);
        }
    }
}

/// Cloneable command router for currently connected Node sessions.
#[derive(Clone, Default)]
pub struct GrpcNodeRouter {
    /// Shared Controller receive clock; compatibility constructors use the local system clock.
    identity_clock: Arc<Mutex<Option<Arc<dyn Clock + Send + Sync>>>>,
    /// Shared committed identity projection, rechecked for every message and actual command send.
    identity_policy: Arc<Mutex<NodeIdentityPolicy>>,
    /// Original TLS leaf identity attributed to each route's boot-unique session.
    identity_peers: Arc<Mutex<BTreeMap<String, String>>>,
    /// Shared optional epoch/quorum gate checked at each actual Execute/Cancel send.
    command_fence: Arc<Mutex<Option<Arc<dyn ports::CommandDeliveryFence>>>>,
    /// Node identities mapped to their current session and outbound stream.
    sessions: Arc<Mutex<BTreeMap<String, RoutedSession>>>,
}

/// Current command route for one connected node.
struct RoutedSession {
    /// Original actual leaf expiry; heartbeat renewal cannot extend a certificate.
    certificate_expires_at_ms: Option<u64>,
    /// Current-process continuous receive evidence, absent until the first valid heartbeat.
    liveness_evidence: Option<domain::NodeSessionLivenessEvidence>,
    /// Shared process-clock anchor established when Registered activates the route.
    activated_at: Option<domain::TimestampMs>,
    /// Current session identity inserted into commands.
    session_id: String,
    /// Outbound stream producer.
    sender: mpsc::UnboundedSender<Result<ServerMessage, Status>>,
    /// Lease identity required on heartbeats.
    lease_id: String,
    /// Latest accepted heartbeat receive instant.
    last_heartbeat: std::time::Instant,
    /// Maximum heartbeat silence before routing is fenced.
    lease_duration: std::time::Duration,
    /// Explicit semantic contract negotiated for this route.
    node_contract_version: String,
    /// Last accepted management sequence for heartbeat/registration updates.
    management_sequence: u64,
    /// State export identities accepted in the latest complete registration snapshot.
    state_export_ids: BTreeSet<String>,
    /// Whether Controller composition accepted registration and `Registered` was emitted.
    active: bool,
    /// Whether this Node explicitly advertises the additive execution-session field.
    supports_execution_session: bool,
    /// Whether this Node explicitly advertises Controller-authorized Memory import.
    supports_memory_import: bool,
}

impl GrpcNodeRouter {
    /// Sends an already committed readonly query only to an explicitly negotiated v0.7 route.
    pub fn send_memory_import_query(
        &self,
        node_id: &str,
        mut query: crate::grpc::v0_4::MemoryImportQuery,
    ) -> Result<(), Status> {
        self.check_command_delivery()?;
        if query.query_id != format!("memory-query-{}-{}", query.import_id, query.generation)
            || query.command_id != format!("memory-import-{}", query.import_id)
            || query.consumer_provider_id.trim().is_empty()
            || query.original_content_digest.len() != 71
            || !(1..=16).contains(&query.generation)
            || !(1..=30_000).contains(&query.valid_for_ms)
        {
            return Err(Status::invalid_argument(
                "invalid original-import query identity or budget",
            ));
        }
        let sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        let route = sessions
            .get(node_id)
            .ok_or_else(|| Status::unavailable("node is not connected"))?;
        self.validate_identity(node_id, &route.session_id)?;
        self.validate_certificate_expiry(route)?;
        if !crate::grpc::v0_4::supports_memory_continuity(&route.node_contract_version)
            || !route.active
            || !route.supports_memory_import
        {
            return Err(Status::failed_precondition(
                "readonly Memory query requires an active negotiated v0.7 import route",
            ));
        }
        if route.last_heartbeat.elapsed() >= route.lease_duration {
            return Err(Status::unavailable("node lease expired"));
        }
        query.session_id = route.session_id.clone();
        query.controller_epoch = self.controller_epoch()?;
        query.authorization_digest = memory_import_query_digest(&query);
        route
            .sender
            .send(Ok(ServerMessage {
                message: Some(ServerPayload::MemoryImportQuery(query)),
            }))
            .map_err(|_| Status::unavailable("node session closed"))
    }
    /// Publishes a committed lifecycle registry without changing execution or resource ownership.
    pub fn publish_identity_registry(
        &self,
        registry: crate::NodeIdentityRegistry,
    ) -> Result<(), Status> {
        registry
            .validate()
            .map_err(|error| Status::failed_precondition(error.to_string()))?;
        let mut policy = self
            .identity_policy
            .lock()
            .map_err(|_| Status::internal("identity projection unavailable"))?;
        policy
            .validate_registry_projection(&registry)
            .map_err(Status::failed_precondition)?;
        *policy = NodeIdentityPolicy::CertificateLifecycle(registry);
        Ok(())
    }

    /// Validates a private registry before persistence without changing current transport policy.
    pub fn validate_identity_registry_projection(
        &self,
        registry: &crate::NodeIdentityRegistry,
    ) -> Result<(), Status> {
        self.identity_policy
            .lock()
            .map_err(|_| Status::internal("identity projection unavailable"))?
            .validate_registry_projection(registry)
            .map_err(Status::failed_precondition)
    }

    /// Rechecks the exact TLS leaf against the current committed deployment identity projection.
    fn validate_identity(&self, node_id: &str, session_id: &str) -> Result<(), Status> {
        let policy = self
            .identity_policy
            .lock()
            .map_err(|_| Status::internal("identity projection unavailable"))?;
        let peers = self
            .identity_peers
            .lock()
            .map_err(|_| Status::internal("identity attribution unavailable"))?;
        self.validate_peer_policy(&policy, node_id, peers.get(session_id).map(String::as_str))
    }

    /// Checks certificate expiry on an existing route without renewing it from a heartbeat.
    fn validate_certificate_expiry(&self, route: &RoutedSession) -> Result<(), Status> {
        let clock = self
            .identity_clock
            .lock()
            .map_err(|_| Status::internal("identity clock unavailable"))?;
        let now = clock
            .as_ref()
            .map_or_else(identity_wall_time, |clock| clock.now().as_millis());
        if route
            .certificate_expires_at_ms
            .is_some_and(|until| now >= until)
        {
            return Err(Status::unauthenticated("Node TLS certificate has expired"));
        }
        Ok(())
    }

    /// Binds all lifecycle validity checks to the same process receive clock as application admission.
    fn validate_peer_policy(
        &self,
        policy: &NodeIdentityPolicy,
        node_id: &str,
        digest: Option<&str>,
    ) -> Result<(), Status> {
        let clock = self
            .identity_clock
            .lock()
            .map_err(|_| Status::internal("identity clock unavailable"))?;
        if let Some(clock) = clock.as_ref() {
            policy.validate_peer_at(node_id, digest, clock.now().as_millis())
        } else {
            policy.validate_peer(node_id, digest)
        }
    }
    /// Installs one startup-owned delivery fence for every clone of this process's router.
    pub fn set_command_delivery_fence(
        &self,
        fence: Arc<dyn ports::CommandDeliveryFence>,
    ) -> Result<(), Status> {
        *self
            .command_fence
            .lock()
            .map_err(|_| Status::internal("delivery fence unavailable"))? = Some(fence);
        Ok(())
    }

    /// Requires the original issuing epoch to retain quorum at the physical transport boundary.
    fn check_command_delivery(&self) -> Result<(), Status> {
        let fence = self
            .command_fence
            .lock()
            .map_err(|_| Status::internal("delivery fence unavailable"))?
            .clone();
        if let Some(fence) = fence {
            fence.check_delivery().map_err(Status::unavailable)?;
        }
        Ok(())
    }

    /// Returns the optional serialized Controller epoch attached to physical commands.
    fn controller_epoch(&self) -> Result<String, Status> {
        let fence = self
            .command_fence
            .lock()
            .map_err(|_| Status::internal("delivery fence unavailable"))?
            .clone();
        Ok(fence
            .and_then(|fence| fence.controller_epoch())
            .unwrap_or_default())
    }
    /// Anchors current-process continuity only after application-accepted registration.
    fn anchor_liveness(
        &self,
        node_id: &str,
        session_id: &str,
        at: domain::TimestampMs,
    ) -> Result<(), Status> {
        let mut sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        if let Some(route) = sessions
            .get_mut(node_id)
            .filter(|route| route.session_id == session_id && route.active)
        {
            route.activated_at = Some(at);
            route.liveness_evidence = None;
        }
        Ok(())
    }

    /// Records fixed-size continuity after identity/lease/sequence and health-shape validation.
    fn observe_received_heartbeat(
        &self,
        node_id: &str,
        session_id: &str,
        message: &NodeMessage,
        at: domain::TimestampMs,
    ) -> Result<(), Status> {
        let Some(NodePayload::Heartbeat(heartbeat)) = &message.message else {
            return Ok(());
        };
        let health = match heartbeat
            .status
            .as_ref()
            .map(|status| status.health.as_str())
        {
            Some("online") => domain::NodeHealth::Online,
            Some("degraded") => domain::NodeHealth::Degraded,
            Some("offline") => domain::NodeHealth::Offline,
            _ => return Err(Status::invalid_argument("heartbeat health unavailable")),
        };
        // The existing wire has no separate source clock. Preserve its normal receive-time
        // conversion, and never manufacture a later observation while reading this witness.
        let reported = domain::NodeStatus::new(health, at);
        let mut sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        let Some(route) = sessions
            .get_mut(node_id)
            .filter(|route| route.session_id == session_id && route.active)
        else {
            return Ok(());
        };
        let Some(activated_at) = route.activated_at else {
            return Ok(());
        };
        let previous = route
            .liveness_evidence
            .as_ref()
            .map_or(activated_at, |evidence| evidence.last_received_at);
        let gap = at
            .as_millis()
            .checked_sub(previous.as_millis())
            .ok_or_else(|| Status::failed_precondition("receive clock regressed"))?;
        if let Some(evidence) = &mut route.liveness_evidence {
            evidence.maximum_gap_ms = evidence.maximum_gap_ms.max(gap);
            evidence.last_sequence = heartbeat.sequence;
            evidence.last_received_at = at;
            if evidence
                .reported_health
                .is_none_or(|previous| previous.health() != health)
            {
                evidence.reported_health_first_sequence = heartbeat.sequence;
            }
            evidence.reported_health = Some(reported);
        } else {
            route.liveness_evidence = Some(domain::NodeSessionLivenessEvidence {
                node_id: domain::NodeId::new(node_id)
                    .map_err(|error| Status::invalid_argument(error.to_string()))?,
                session_id: session_id.into(),
                lease_id: domain::LeaseId::new(&route.lease_id)
                    .map_err(|error| Status::invalid_argument(error.to_string()))?,
                activated_at,
                first_sequence: heartbeat.sequence,
                last_sequence: heartbeat.sequence,
                first_received_at: at,
                last_received_at: at,
                maximum_gap_ms: gap,
                reported_health_first_sequence: heartbeat.sequence,
                reported_health: Some(reported),
            });
        }
        Ok(())
    }
    /// Returns current session/heartbeat-age diagnostics without changing route or Control state.
    pub fn diagnostic_session(
        &self,
        node_id: &str,
    ) -> Result<Option<(String, std::time::Duration)>, Status> {
        let sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        Ok(sessions
            .get(node_id)
            .map(|route| (route.session_id.clone(), route.last_heartbeat.elapsed())))
    }
    /// Returns whether a route still belongs to the supplied session, regardless of lease state.
    pub fn session_matches(&self, node_id: &str, session_id: &str) -> Result<bool, Status> {
        Ok(self.routed_session_matches(node_id, session_id)? == Some(true))
    }

    /// Compares the session against one route-table snapshot. None denotes an absent route.
    pub fn routed_session_matches(
        &self,
        node_id: &str,
        session_id: &str,
    ) -> Result<Option<bool>, Status> {
        let sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        Ok(sessions
            .get(node_id)
            .map(|route| route.session_id == session_id))
    }

    /// Returns whether any route currently exists for a Node.
    pub fn has_session(&self, node_id: &str) -> Result<bool, Status> {
        let sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        Ok(sessions.contains_key(node_id))
    }

    /// Returns whether one identity names the active, unexpired session for a Node.
    pub fn session_is_current(&self, node_id: &str, session_id: &str) -> Result<bool, Status> {
        if self.validate_identity(node_id, session_id).is_err() {
            return Ok(false);
        }
        let sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        Ok(sessions.get(node_id).is_some_and(|route| {
            route.active
                && self.validate_certificate_expiry(route).is_ok()
                && route.session_id == session_id
                && route.last_heartbeat.elapsed() < route.lease_duration
        }))
    }

    /// Fences commands to an exactly rejected session while its completion terminates the stream.
    pub fn fence_current_session(&self, node_id: &str, session_id: &str) -> Result<(), Status> {
        let mut sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        if let Some(route) = sessions
            .get_mut(node_id)
            .filter(|route| route.session_id == session_id)
        {
            route.active = false;
            route.activated_at = None;
            route.liveness_evidence = None;
        }
        Ok(())
    }

    /// Sends a canonical Execute through the node's current session.
    pub fn execute(
        &self,
        node_id: &str,
        command_id: String,
        execution_id: String,
        invocation: crate::grpc::v0_4::CanonicalInvocation,
        resource_ids: Vec<String>,
    ) -> Result<(), Status> {
        self.execute_with_session(
            node_id,
            command_id,
            execution_id,
            invocation,
            resource_ids,
            String::new(),
        )
    }

    /// Sends an Execute with immutable accepted-plan topology outside semantic intent.
    pub fn execute_with_session(
        &self,
        node_id: &str,
        command_id: String,
        execution_id: String,
        invocation: crate::grpc::v0_4::CanonicalInvocation,
        resource_ids: Vec<String>,
        execution_session_json: String,
    ) -> Result<(), Status> {
        self.execute_with_session_generation(
            node_id,
            command_id,
            execution_id,
            invocation,
            resource_ids,
            execution_session_json,
            0,
        )
    }

    /// Sends Execute with exact topology and Runtime attempt-generation evidence.
    #[allow(clippy::too_many_arguments)]
    pub fn execute_with_session_generation(
        &self,
        node_id: &str,
        command_id: String,
        execution_id: String,
        invocation: crate::grpc::v0_4::CanonicalInvocation,
        resource_ids: Vec<String>,
        execution_session_json: String,
        execution_generation: u64,
    ) -> Result<(), Status> {
        self.check_command_delivery()?;
        if command_id.trim().is_empty()
            || execution_id.trim().is_empty()
            || invocation.mission_id.trim().is_empty()
            || invocation.task_id.trim().is_empty()
            || invocation.group_id.trim().is_empty()
            || invocation.role_id.trim().is_empty()
        {
            return Err(Status::invalid_argument(
                "Execute identity and canonical invocation fields must be nonblank",
            ));
        }
        let resource_set = resource_ids.iter().collect::<BTreeSet<_>>();
        if resource_set.len() != resource_ids.len()
            || resource_ids
                .iter()
                .any(|resource_id| resource_id.trim().is_empty())
        {
            return Err(Status::invalid_argument(
                "Execute resource IDs must be nonblank and unique",
            ));
        }
        let sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        let route = sessions
            .get(node_id)
            .ok_or_else(|| Status::unavailable("node is not connected"))?;
        self.validate_identity(node_id, &route.session_id)?;
        self.validate_certificate_expiry(route)?;
        if !route.active {
            return Err(Status::unavailable("node registration is pending"));
        }
        if !execution_session_json.is_empty() && !route.supports_execution_session {
            return Err(Status::failed_precondition(
                "Node registration does not advertise roboguide.execution-session/v0.1",
            ));
        }
        if crate::grpc::v0_4::supports_safety(&route.node_contract_version)
            && execution_generation == 0
        {
            return Err(Status::failed_precondition(
                "safety-capable Node requires non-zero execution generation",
            ));
        }
        if route.last_heartbeat.elapsed() >= route.lease_duration {
            return Err(Status::unavailable("node lease expired"));
        }
        let invocation = invocation_for_contract(invocation, &route.node_contract_version)?;
        let controller_epoch = self.controller_epoch()?;
        route
            .sender
            .send(Ok(ServerMessage {
                message: Some(ServerPayload::Execute(Execute {
                    session_id: route.session_id.clone(),
                    execution_id,
                    invocation: Some(invocation),
                    resource_ids,
                    command_id,
                    execution_session_json,
                    controller_epoch,
                    execution_generation,
                    memory_preparation_id: String::new(),
                    memory_preparation_digest: String::new(),
                    memory_requirements_json: if crate::grpc::v0_4::supports_memory_preparation(
                        &route.node_contract_version,
                    ) {
                        "[]".into()
                    } else {
                        String::new()
                    },
                })),
            }))
            .map_err(|_| Status::unavailable("node session closed"))
    }

    /// Sends Cancel through the node's current session.
    pub fn cancel(
        &self,
        node_id: &str,
        command_id: String,
        execution_id: String,
    ) -> Result<(), Status> {
        self.check_command_delivery()?;
        if command_id.trim().is_empty() || execution_id.trim().is_empty() {
            return Err(Status::invalid_argument(
                "Cancel command and execution identities must be nonblank",
            ));
        }
        let sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        let route = sessions
            .get(node_id)
            .ok_or_else(|| Status::unavailable("node is not connected"))?;
        self.validate_identity(node_id, &route.session_id)?;
        self.validate_certificate_expiry(route)?;
        if !route.active {
            return Err(Status::unavailable("node registration is pending"));
        }
        if route.last_heartbeat.elapsed() >= route.lease_duration {
            return Err(Status::unavailable("node lease expired"));
        }
        let controller_epoch = self.controller_epoch()?;
        route
            .sender
            .send(Ok(ServerMessage {
                message: Some(ServerPayload::Cancel(Cancel {
                    session_id: route.session_id.clone(),
                    execution_id,
                    command_id,
                    controller_epoch,
                })),
            }))
            .map_err(|_| Status::unavailable("node session closed"))
    }

    /// Sends one Controller-authorized selective Memory import through the current Node session.
    #[allow(clippy::too_many_arguments)]
    pub fn import_memory(
        &self,
        node_id: &str,
        import_id: String,
        command_id: String,
        consumer_provider_id: String,
        manifest_json: String,
        mission_id: String,
        group_id: String,
        task_id: String,
        role_id: String,
        execution_id: String,
    ) -> Result<(), Status> {
        self.check_command_delivery()?;
        if import_id.trim().is_empty()
            || command_id != format!("memory-import-{import_id}")
            || consumer_provider_id.trim().is_empty()
            || manifest_json.trim().is_empty()
            || manifest_json.len() > MAX_MEMORY_IMPORT_MANIFEST_BYTES
            || mission_id.trim().is_empty()
            || group_id.trim().is_empty()
            || task_id.trim().is_empty()
            || role_id.trim().is_empty()
            || execution_id.trim().is_empty()
        {
            return Err(Status::invalid_argument(
                "Memory import identity and manifest fields must be valid",
            ));
        }
        let sessions = self
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        let route = sessions
            .get(node_id)
            .ok_or_else(|| Status::unavailable("node is not connected"))?;
        self.validate_identity(node_id, &route.session_id)?;
        self.validate_certificate_expiry(route)?;
        if !route.active {
            return Err(Status::unavailable("node registration is pending"));
        }
        if !route.supports_memory_import {
            return Err(Status::failed_precondition(
                "Node registration does not advertise roboguide.memory-import/v0.1",
            ));
        }
        if route.last_heartbeat.elapsed() >= route.lease_duration {
            return Err(Status::unavailable("node lease expired"));
        }
        let controller_epoch = self.controller_epoch()?;
        let authorization_digest = memory_import_authorization_digest(
            &import_id,
            &command_id,
            &consumer_provider_id,
            &manifest_json,
            &mission_id,
            &group_id,
            &task_id,
            &role_id,
            &execution_id,
            &controller_epoch,
        );
        route
            .sender
            .send(Ok(ServerMessage {
                message: Some(ServerPayload::MemoryImport(MemoryImport {
                    session_id: route.session_id.clone(),
                    import_id,
                    command_id,
                    consumer_provider_id,
                    manifest_json,
                    mission_id,
                    group_id,
                    task_id,
                    role_id,
                    execution_id,
                    controller_epoch,
                    authorization_digest,
                    memory_preparation_id: String::new(),
                    typed_map_manifest_json: String::new(),
                })),
            }))
            .map_err(|_| Status::unavailable("node session closed"))
    }
}

/// Formal gRPC service implementation supporting concurrent bidirectional sessions.
pub struct GrpcIntegrationService {
    /// Current session command routes.
    router: GrpcNodeRouter,
    /// Cross-session event sink for Runtime composition.
    events: mpsc::UnboundedSender<GrpcNodeEventDelivery>,
    /// Process-local unique session/lease source.
    next_session: Arc<AtomicU64>,
    /// Boot-unique nonce preventing session identity reuse after process restart.
    boot_nonce: String,
    /// Shared heartbeat and transport lease policy.
    node_policy: NodeProtocolPolicy,
    /// Injected process Clock and optional observer, independent of application authority.
    observation: GrpcSessionObservation,
    /// Startup-frozen peer identity policy.
    identity_policy: NodeIdentityPolicy,
}

/// Legacy v0.2 service endpoint retained only to return an explicit migration diagnostic.
#[derive(Debug, Clone, Copy, Default)]
pub struct GrpcLegacyV02Service;

#[tonic::async_trait]
impl crate::grpc::v0_2::robo_guide_node_protocol_server::RoboGuideNodeProtocol
    for GrpcLegacyV02Service
{
    type NodeSessionStream = Pin<
        Box<dyn Stream<Item = Result<crate::grpc::v0_2::ServerMessage, Status>> + Send + 'static>,
    >;

    /// Rejects v0.2 sessions because durable commands require Protocol v0.4.
    async fn node_session(
        &self,
        _request: Request<tonic::Streaming<crate::grpc::v0_2::NodeMessage>>,
    ) -> Result<Response<Self::NodeSessionStream>, Status> {
        Err(Status::failed_precondition(
            "Node Protocol v0.2 is retired; configure roboguide.node-protocol/v0.4 and roboguide.node.v0.4",
        ))
    }
}

impl GrpcIntegrationService {
    /// Creates a service and returns its command router.
    pub fn new(events: mpsc::UnboundedSender<GrpcNodeEventDelivery>) -> (Self, GrpcNodeRouter) {
        Self::new_with_policy(events, NodeProtocolPolicy::default())
    }

    /// Creates a service using the application-owned heartbeat and lease policy.
    pub fn new_with_lease_policy(
        events: mpsc::UnboundedSender<GrpcNodeEventDelivery>,
        lease_policy: NodeLeasePolicy,
    ) -> (Self, GrpcNodeRouter) {
        // The default acceptance duration is a documented, representable startup invariant.
        let policy = NodeProtocolPolicy::try_new(
            lease_policy,
            ports::DEFAULT_NODE_APPLICATION_ACCEPTANCE_TIMEOUT_MS,
        )
        .expect("default Node acceptance timeout is representable");
        Self::new_with_policy(events, policy)
    }

    /// Creates transport with one startup-frozen lease and application-completion policy.
    pub fn new_with_policy(
        events: mpsc::UnboundedSender<GrpcNodeEventDelivery>,
        node_policy: NodeProtocolPolicy,
    ) -> (Self, GrpcNodeRouter) {
        Self::new_configured(
            events,
            node_policy,
            GrpcSessionObservation::new(None, DiagnosticHandle::default()),
            NodeIdentityPolicy::TrustedLoopback,
        )
    }

    /// Adds receive-time observation using the application's Clock and a best-effort diagnostic sink.
    pub fn new_with_observer(
        events: mpsc::UnboundedSender<GrpcNodeEventDelivery>,
        node_policy: NodeProtocolPolicy,
        clock: Arc<dyn Clock + Send + Sync>,
        diagnostics: DiagnosticHandle,
    ) -> (Self, GrpcNodeRouter) {
        Self::new_configured(
            events,
            node_policy,
            GrpcSessionObservation::new(Some(clock), diagnostics),
            NodeIdentityPolicy::TrustedLoopback,
        )
    }

    /// Adds receive observation and an explicit TLS certificate-to-Node identity policy.
    pub fn new_with_observer_and_identity(
        events: mpsc::UnboundedSender<GrpcNodeEventDelivery>,
        node_policy: NodeProtocolPolicy,
        clock: Arc<dyn Clock + Send + Sync>,
        diagnostics: DiagnosticHandle,
        identity_policy: NodeIdentityPolicy,
    ) -> (Self, GrpcNodeRouter) {
        Self::new_configured(
            events,
            node_policy,
            GrpcSessionObservation::new(Some(clock), diagnostics),
            identity_policy,
        )
    }

    /// Centralizes construction so timing and observer dependencies remain frozen across sessions.
    fn new_configured(
        events: mpsc::UnboundedSender<GrpcNodeEventDelivery>,
        node_policy: NodeProtocolPolicy,
        observation: GrpcSessionObservation,
        identity_policy: NodeIdentityPolicy,
    ) -> (Self, GrpcNodeRouter) {
        let router = GrpcNodeRouter::default();
        *router.identity_clock.lock().expect("new router clock lock") = observation.clock.clone();
        *router
            .identity_policy
            .lock()
            .expect("new router identity lock") = identity_policy.clone();
        (
            Self {
                router: router.clone(),
                events,
                next_session: Arc::new(AtomicU64::new(1)),
                boot_nonce: format!(
                    "{}-{}",
                    std::process::id(),
                    std::time::SystemTime::now()
                        .duration_since(std::time::UNIX_EPOCH)
                        .map(|duration| duration.as_nanos())
                        .unwrap_or_default()
                ),
                node_policy,
                observation,
                identity_policy,
            },
            router,
        )
    }
}

#[tonic::async_trait]
impl RoboGuideNodeProtocol for GrpcIntegrationService {
    type NodeSessionStream = Pin<Box<dyn Stream<Item = Result<ServerMessage, Status>> + Send>>;

    /// Negotiates and runs one independent bidirectional Node session.
    async fn node_session(
        &self,
        request: Request<tonic::Streaming<NodeMessage>>,
    ) -> Result<Response<Self::NodeSessionStream>, Status> {
        let (outbound, receiver) = mpsc::unbounded_channel();
        let certificate_digest = peer_certificate_digest(&request);
        let certificate_expires_at_ms = request.extensions().get::<tonic::transport::server::TlsConnectInfo<tonic::transport::server::TcpConnectInfo>>()
            .and_then(|info| info.peer_certs()).and_then(|certificates| certificates.first().cloned())
            .map(|leaf| certificate::expires_at_ms(leaf.as_ref())).transpose()?;
        let inbound = request.into_inner();
        let router = self.router.clone();
        let events = self.events.clone();
        let identity = self.next_session.fetch_add(1, Ordering::Relaxed);
        let boot_nonce = self.boot_nonce.clone();
        let node_policy = self.node_policy;
        let observation = self.observation.clone();
        let identity_policy = self.identity_policy.clone();
        tokio::spawn(async move {
            if let Err(status) = run_grpc_session(
                inbound,
                outbound.clone(),
                router,
                events,
                identity,
                boot_nonce,
                GrpcSessionSettings {
                    policy: node_policy,
                    observation,
                    identity_policy,
                    certificate_digest,
                    certificate_expires_at_ms,
                },
            )
            .await
            {
                eprintln!("RoboGuide gRPC node session {identity} ended: {status}");
                let _ = outbound.send(Err(status));
            }
        });
        Ok(Response::new(Box::pin(UnboundedReceiverStream::new(
            receiver,
        ))))
    }
}

/// Negotiates and consumes one formal gRPC session after its response stream is live.
async fn run_grpc_session(
    mut inbound: tonic::Streaming<NodeMessage>,
    outbound: mpsc::UnboundedSender<Result<ServerMessage, Status>>,
    router: GrpcNodeRouter,
    events: mpsc::UnboundedSender<GrpcNodeEventDelivery>,
    identity: u64,
    boot_nonce: String,
    settings: GrpcSessionSettings,
) -> Result<(), Status> {
    let node_policy = settings.policy;
    let observation = settings.observation;
    let _startup_identity_policy = settings.identity_policy;
    let certificate_digest = settings.certificate_digest;
    let certificate_expires_at_ms = settings.certificate_expires_at_ms;
    let lease_policy = node_policy.lease_policy();
    let first = inbound
        .next()
        .await
        .ok_or_else(|| Status::invalid_argument("Hello required"))??;
    let Some(NodePayload::Hello(hello)) = first.message else {
        return Err(Status::invalid_argument("first message must be Hello"));
    };
    {
        let policy = router
            .identity_policy
            .lock()
            .map_err(|_| Status::internal("identity projection unavailable"))?;
        router.validate_peer_policy(&policy, &hello.node_id, certificate_digest.as_deref())?;
    }
    if !hello
        .protocol_versions
        .iter()
        .any(|version| version == PROTOCOL_VERSION)
    {
        return Err(Status::failed_precondition(
            "no compatible protocol version",
        ));
    }
    let node_contract = [
        crate::grpc::v0_4::SCOPED_MAP_NODE_CONTRACT_VERSION,
        crate::grpc::v0_4::CAPACITY_NODE_CONTRACT_VERSION,
        SAFETY_NODE_CONTRACT_VERSION,
        crate::grpc::v0_4::MEMORY_USE_QUERY_NODE_CONTRACT_VERSION,
        MEMORY_USE_NODE_CONTRACT_VERSION,
        PREPARATION_NODE_CONTRACT_VERSION,
        PROVIDER_MAP_NODE_CONTRACT_VERSION,
        CONTINUITY_NODE_CONTRACT_VERSION,
        NODE_CONTRACT_VERSION,
        PREVIOUS_NODE_CONTRACT_VERSION,
        LEGACY_NODE_CONTRACT_VERSION,
    ]
    .into_iter()
    .find(|supported| {
        hello
            .node_contract_versions
            .iter()
            .any(|offered| offered == supported)
    })
    .map(str::to_string)
    .ok_or_else(|| Status::failed_precondition("no compatible Node Contract version"))?;
    outbound
        .send(Ok(ServerMessage {
            message: Some(ServerPayload::Welcome(Welcome {
                server_version: SERVER_VERSION.to_string(),
                selected_protocol_version: PROTOCOL_VERSION.to_string(),
                selected_node_contract_version: node_contract.clone(),
                heartbeat_interval_ms: lease_policy.heartbeat_interval_ms(),
                lease_duration_ms: lease_policy.lease_duration_ms(),
            })),
        }))
        .map_err(|_| Status::unavailable("response stream closed"))?;
    let second = inbound
        .next()
        .await
        .ok_or_else(|| Status::invalid_argument("Register required"))??;
    let registration_received = observation.received();
    let registration_bytes = wire_size(&second);
    let Some(NodePayload::Register(register)) = second.message else {
        return Err(Status::invalid_argument("second message must be Register"));
    };
    let registration = register
        .registration
        .ok_or_else(|| Status::invalid_argument("registration required"))?;
    if registration.node_id != hello.node_id || registration.node_contract_version != node_contract
    {
        return Err(Status::invalid_argument(
            "registration differs from negotiation",
        ));
    }
    validate_registration(&registration)?;
    let session_id = format!("grpc-session-{boot_nonce}-{identity}");
    let lease_id = format!("grpc-lease-{boot_nonce}-{identity}");
    let previous = {
        let mut sessions = router
            .sessions
            .lock()
            .map_err(|_| Status::internal("session registry unavailable"))?;
        if sessions.get(&registration.node_id).is_some_and(|route| {
            route.active && route.last_heartbeat.elapsed() < route.lease_duration
        }) {
            // A live route is already the Controller's current owner for this Node identity.  Do
            // not let an unauthenticated duplicate registration evict it before application
            // acceptance. Legitimate reconnects are admitted after the old route has been fenced
            // or its lease has expired; the old stream remains subject to the session check.
            return Err(Status::already_exists(
                "Node identity already has a live session",
            ));
        }
        sessions.insert(
            registration.node_id.clone(),
            RoutedSession {
                certificate_expires_at_ms,
                liveness_evidence: None,
                activated_at: None,
                session_id: session_id.clone(),
                sender: outbound.clone(),
                lease_id: lease_id.clone(),
                last_heartbeat: std::time::Instant::now(),
                lease_duration: lease_policy.lease_duration(),
                node_contract_version: node_contract,
                management_sequence: 0,
                state_export_ids: registration
                    .state_exports
                    .iter()
                    .map(|export| export.export_id.clone())
                    .collect(),
                active: false,
                supports_execution_session: registration.local_systems.iter().any(|system| {
                    system
                        .metadata
                        .get(EXECUTION_SESSION_METADATA_KEY)
                        .map(String::as_str)
                        == Some(EXECUTION_SESSION_METADATA_VALUE)
                }),
                supports_memory_import: registration
                    .metadata
                    .get(MEMORY_IMPORT_METADATA_KEY)
                    .map(String::as_str)
                    == Some(MEMORY_IMPORT_METADATA_VALUE),
            },
        )
    };
    if let Some(previous) = previous {
        let _ = previous
            .sender
            .send(Err(Status::aborted("session superseded by reconnect")));
    }
    let node_id = registration.node_id.clone();
    if let Some(digest) = &certificate_digest {
        router
            .identity_peers
            .lock()
            .map_err(|_| Status::internal("identity attribution unavailable"))?
            .insert(session_id.clone(), digest.clone());
    }
    router.validate_identity(&node_id, &session_id)?;
    let registration_metadata = observation.metadata(
        registration_received,
        &node_id,
        &session_id,
        ports::DiagnosticKind::Registration,
        registration_bytes,
    );
    let registration_result = deliver_received_fact(
        &events,
        GrpcNodeEvent::Registered {
            certificate_expires_at_ms,
            certificate_digest,
            session_id: session_id.clone(),
            lease_id: lease_id.clone(),
            registration,
        },
        node_policy.application_acceptance_timeout(),
        registration_metadata,
        &observation,
    )
    .await;
    if let Err(status) = registration_result {
        let removed = remove_current_route(&router, &node_id, &session_id)?;
        if removed && status.code() != tonic::Code::FailedPrecondition {
            emit_unavailable_observed(&events, node_id.clone(), session_id.clone(), &observation);
        }
        return Err(status);
    }
    if let Err(status) = activate_current_route(&router, &node_id, &session_id, &lease_id) {
        let removed = remove_current_route(&router, &node_id, &session_id)?;
        if removed {
            emit_unavailable_observed(&events, node_id.clone(), session_id.clone(), &observation);
        }
        return Err(status);
    }
    if let Some(clock) = &observation.clock {
        router.anchor_liveness(&node_id, &session_id, clock.now())?;
    }
    // Keep reading and validating the transport stream while Controller application acceptance
    // may be slow. ACKs are emitted only by the serial application loop after durable acceptance.
    let (validated_sender, mut validated_receiver) =
        mpsc::channel::<Result<ReceivedNodeMessage, Status>>(VALIDATED_INGRESS_CAPACITY);
    let reader_router = router.clone();
    let reader_node_id = node_id.clone();
    let reader_session_id = session_id.clone();
    let reader_observation = observation.clone();
    let ingress_queue = ports::DiagnosticQueue::new(
        observation.diagnostics.clone(),
        DiagnosticStage::IngressQueue,
    );
    let reader_task = tokio::spawn(async move {
        let mut lease_check = tokio::time::interval(std::time::Duration::from_millis(250));
        loop {
            let message = tokio::select! {
                message = inbound.next() => match message {
                    Some(Ok(message)) => message,
                    Some(Err(error)) => {
                        let _ = validated_sender.send(Err(error)).await;
                        break;
                    }
                    None => break,
                },
                _ = lease_check.tick() => {
                    match route_is_expired(&reader_router, &reader_node_id, &reader_session_id) {
                        Ok(true) => {
                            let _ = validated_sender.send(Err(Status::deadline_exceeded(
                                "node heartbeat lease expired",
                            ))).await;
                            break;
                        }
                        Ok(false) => continue,
                        Err(error) => {
                            let _ = validated_sender.send(Err(error)).await;
                            break;
                        }
                    }
                }
            };
            let received = reader_observation.received();
            match reader_router.session_matches(&reader_node_id, &reader_session_id) {
                Ok(true) => {}
                Ok(false) => {
                    let _ = validated_sender
                        .send(Err(Status::aborted("session superseded by reconnect")))
                        .await;
                    break;
                }
                Err(error) => {
                    let _ = validated_sender.send(Err(error)).await;
                    break;
                }
            }
            match accept_current_message(
                &reader_router,
                &reader_node_id,
                &reader_session_id,
                &message,
            ) {
                Ok(true) => {}
                Ok(false) => continue,
                Err(error) => {
                    let _ = validated_sender.send(Err(error)).await;
                    break;
                }
            }
            if let Some((at, _)) = received
                && let Err(error) = reader_router.observe_received_heartbeat(
                    &reader_node_id,
                    &reader_session_id,
                    &message,
                    at,
                )
            {
                let _ = validated_sender.send(Err(error)).await;
                break;
            }
            let metadata = reader_observation.metadata(
                received,
                &reader_node_id,
                &reader_session_id,
                diagnostic_kind(&message),
                wire_size(&message),
            );
            let queue_ticket = metadata
                .as_ref()
                .and_then(|metadata| ingress_queue.enqueue(metadata));
            if validated_sender
                .send(Ok(ReceivedNodeMessage {
                    message,
                    metadata,
                    queue_ticket,
                }))
                .await
                .is_err()
            {
                break;
            }
        }
    });
    let session_result = pipeline::ApplicationSession {
        events: &events,
        node_id: &node_id,
        session_id: &session_id,
        acceptance_timeout: node_policy.application_acceptance_timeout(),
        observation: &observation,
        outbound: &outbound,
    }
    .run(&mut validated_receiver)
    .await;
    reader_task.abort();
    let removed = remove_current_route(&router, &node_id, &session_id)?;
    if removed {
        emit_unavailable_observed(&events, node_id, session_id, &observation);
    }
    session_result
}

/// Adapts and validates the invocation representation selected during contract negotiation.
fn invocation_for_contract(
    mut invocation: crate::grpc::v0_4::CanonicalInvocation,
    node_contract_version: &str,
) -> Result<crate::grpc::v0_4::CanonicalInvocation, Status> {
    if !crate::grpc::v0_4::supports_capacity(node_contract_version)
        && !invocation.resource_grants_json.is_empty()
    {
        return Err(Status::failed_precondition(
            "quantitative invocation cannot pass through a historical Node contract",
        ));
    }
    if crate::grpc::v0_4::supports_capacity(node_contract_version) {
        if invocation.resource_grants_json.len() > 131072 {
            return Err(Status::invalid_argument(
                "resource grants exceed their bound",
            ));
        }
        let grants: Vec<domain::ResourceAllocationGrant> =
            serde_json::from_str(&invocation.resource_grants_json).map_err(|_| {
                Status::invalid_argument(
                    "Node v0.13 requires an explicit exact resource grant array",
                )
            })?;
        if grants.len() > 64 {
            return Err(Status::invalid_argument(
                "resource grant count exceeds its bound",
            ));
        }
        for grant in grants {
            grant.validate().map_err(Status::invalid_argument)?;
            if grant.task_ref.mission_id().as_str() != invocation.mission_id
                || grant.task_ref.task_id().as_str() != invocation.task_id
                || grant.role_id.as_str() != invocation.role_id
                || grant.group_id.as_str() != invocation.group_id
            {
                return Err(Status::invalid_argument(
                    "resource grant differs from original invocation owner",
                ));
            }
        }
    }
    match node_contract_version {
        crate::grpc::v0_4::SCOPED_MAP_NODE_CONTRACT_VERSION
        | crate::grpc::v0_4::CAPACITY_NODE_CONTRACT_VERSION
        | SAFETY_NODE_CONTRACT_VERSION
        | MEMORY_USE_NODE_CONTRACT_VERSION
        | crate::grpc::v0_4::MEMORY_USE_QUERY_NODE_CONTRACT_VERSION
        | PREPARATION_NODE_CONTRACT_VERSION
        | PROVIDER_MAP_NODE_CONTRACT_VERSION
        | CONTINUITY_NODE_CONTRACT_VERSION
        | NODE_CONTRACT_VERSION
        | PREVIOUS_NODE_CONTRACT_VERSION => {
            if !invocation.capability_contract.is_empty() || !invocation.parameters.is_empty() {
                return Err(Status::invalid_argument(
                    "semantic Node Contract invocation cannot mix legacy fields with ExecutionIntent",
                ));
            }
            let intent = invocation.intent.as_ref().ok_or_else(|| {
                Status::failed_precondition("semantic Node Contract requires ExecutionIntent")
            })?;
            let operation = intent
                .operation
                .as_ref()
                .ok_or_else(|| Status::invalid_argument("ExecutionIntent requires OperationRef"))?;
            if intent.objective.trim().is_empty()
                || operation.namespace.trim().is_empty()
                || operation.name.trim().is_empty()
                || operation.version.trim().is_empty()
            {
                return Err(Status::invalid_argument(
                    "ExecutionIntent operation and objective must be nonblank",
                ));
            }
            validate_scalar_map(&intent.parameters, "ExecutionIntent parameters")?;
            Ok(invocation)
        }
        LEGACY_NODE_CONTRACT_VERSION => {
            if let Some(intent) = invocation.intent.take() {
                if !invocation.capability_contract.is_empty() || !invocation.parameters.is_empty() {
                    return Err(Status::invalid_argument(
                        "legacy compatibility invocation cannot mix legacy and semantic fields",
                    ));
                }
                let operation = intent.operation.as_ref().ok_or_else(|| {
                    Status::invalid_argument("ExecutionIntent requires OperationRef")
                })?;
                let canonical_operation = format!(
                    "{}.{}@{}",
                    operation.namespace, operation.name, operation.version
                );
                if operation.namespace.trim().is_empty()
                    || operation.name.trim().is_empty()
                    || operation.version.trim().is_empty()
                    || intent.objective != canonical_operation
                {
                    return Err(Status::failed_precondition(
                        "legacy Node Contract v0.4 cannot preserve semantic objective",
                    ));
                }
                validate_scalar_map(&intent.parameters, "legacy invocation parameters")?;
                invocation.capability_contract = canonical_operation;
                invocation.parameters = intent.parameters;
            }
            if invocation.capability_contract.trim().is_empty() {
                return Err(Status::failed_precondition(
                    "legacy Node Contract v0.4 requires capability contract",
                ));
            }
            validate_scalar_map(&invocation.parameters, "legacy invocation parameters")?;
            Ok(invocation)
        }
        _ => Err(Status::failed_precondition(
            "route negotiated an unsupported Node Contract",
        )),
    }
}

/// Rejects absent and non-finite scalar values before they reach a Node workflow.
fn validate_scalar_map(
    values: &std::collections::HashMap<String, crate::grpc::v0_4::ScalarValue>,
    kind: &str,
) -> Result<(), Status> {
    use crate::grpc::v0_4::scalar_value::Value;
    if values.iter().any(|(key, value)| {
        key.trim().is_empty()
            || value.value.as_ref().is_none_or(
                |value| matches!(value, Value::FloatValue(number) if !number.is_finite()),
            )
    }) {
        return Err(Status::invalid_argument(format!(
            "{kind} must have nonblank keys and finite typed values"
        )));
    }
    Ok(())
}

pub(crate) mod certificate;
mod diagnostics;
mod memory_control;
mod pipeline;
mod session;
pub use memory_control::prepared_memory_import_digest;

use diagnostics::{
    GrpcSessionObservation, GrpcSessionSettings, ReceivedNodeMessage, deliver_received_fact,
    diagnostic_kind, emit_unavailable_observed, wire_size,
};

use session::{
    accept_current_message, activate_current_route, remove_current_route, route_is_expired,
    validate_registration,
};

#[cfg(test)]
use session::deliver_for_acceptance;

#[cfg(test)]
mod tests;
