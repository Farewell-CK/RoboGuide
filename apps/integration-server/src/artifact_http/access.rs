//! Read filtering and per-chunk content checks preserve tenant, immutable scope and current identity.

use super::*;

/// Projects exact known typed-map ownership for content policy, refusing missing historical LocalSystem.
pub(crate) fn map_authorization_manifest(
    map: &MapArtifactManifest,
) -> Result<MemoryArtifactManifest, String> {
    domain::map_memory_manifest(map)
}

/// Checks typed resource bounds and its original producer namespace without inventing missing ownership.
pub(super) fn authorized_map_read(
    catalog: &ArtifactCatalog,
    authority: &dyn MemoryProviderAdmission,
    principal: &ArtifactPrincipal,
    map: &MapArtifactManifest,
    operation: domain::MemoryAccessOperation,
    import_id: Option<&str>,
) -> Result<(), HttpError> {
    if operation != domain::MemoryAccessOperation::Discover {
        catalog
            .require_live_map_publication(map)
            .map_err(HttpError::forbidden)?;
    }
    if import_id.is_none()
        && principal.grant.role != ArtifactRole::Admin
        && !principal
            .grant
            .map_ids
            .contains(map.selector().map_id().as_str())
    {
        return Err(HttpError::forbidden(
            "typed map is outside the current resource grant",
        ));
    }
    authority
        .authorize_map_access(principal, map, operation, import_id)
        .map_err(HttpError::forbidden)
}

/// Maximum bounded item count accepted by `GET /v1/memories?limit=`.
const MAX_MEMORY_LIST_LIMIT: usize = 512;

/// Closed optional filter criteria for `GET /v1/memories`, applied strictly after authorization.
#[derive(Debug, Default, PartialEq, Eq)]
struct MemoryListFilter {
    /// Exact `kind` value (`execution`, `spatial`, `semantic`, `experience`, or `artifact`).
    kind: Option<String>,
    /// Exact `payload_schema` identifier.
    payload_schema: Option<String>,
    /// Bounded `selector.memory_id` prefix filter.
    memory_id_prefix: Option<String>,
    /// Inclusive lower bound on `created_at` in Unix milliseconds.
    since_ms: Option<u64>,
    /// Maximum returned manifests (`1..=512`), ordered newest `created_at` first.
    limit: Option<usize>,
    /// Tracks whether any query parameter was supplied so unparameterized calls keep legacy order.
    parameterized: bool,
}

/// Decodes RFC 3986 percent-encoded UTF-8 query components, rejecting malformed hex sequences.
fn percent_decode_query_component(raw: &str) -> Result<String, HttpError> {
    let bytes = raw.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' {
            if index + 2 >= bytes.len() {
                return Err(HttpError::bad_request("truncated percent-escape in query"));
            }
            let hi = (bytes[index + 1] as char)
                .to_digit(16)
                .ok_or_else(|| HttpError::bad_request("invalid percent-escape in query"))?;
            let lo = (bytes[index + 2] as char)
                .to_digit(16)
                .ok_or_else(|| HttpError::bad_request("invalid percent-escape in query"))?;
            out.push(((hi << 4) | lo) as u8);
            index += 3;
        } else if bytes[index] == b'+' {
            out.push(b' ');
            index += 1;
        } else {
            out.push(bytes[index]);
            index += 1;
        }
    }
    let decoded = String::from_utf8(out)
        .map_err(|_| HttpError::bad_request("query component is not valid UTF-8"))?;
    if decoded.chars().any(char::is_control) {
        return Err(HttpError::bad_request(
            "query component must not contain control characters",
        ));
    }
    Ok(decoded)
}

/// Parses and validates a closed `GET /v1/memories` query string, failing closed on unknown keys.
fn parse_memory_list_filter(raw_query: Option<&str>) -> Result<MemoryListFilter, HttpError> {
    let Some(raw) = raw_query else {
        return Ok(MemoryListFilter::default());
    };
    if raw.is_empty() {
        return Ok(MemoryListFilter::default());
    }
    let mut filter = MemoryListFilter {
        parameterized: true,
        ..MemoryListFilter::default()
    };
    for pair in raw.split('&') {
        if pair.is_empty() {
            return Err(HttpError::bad_request("empty query parameter segment"));
        }
        let (raw_key, raw_val) = pair
            .split_once('=')
            .ok_or_else(|| HttpError::bad_request("query parameter must be key=value"))?;
        let key = percent_decode_query_component(raw_key)?;
        let val = percent_decode_query_component(raw_val)?;
        if val.is_empty() || val.len() > 256 || val.trim() != val {
            return Err(HttpError::bad_request(
                "query parameter value must be non-empty trimmed text up to 256 bytes",
            ));
        }
        match key.as_str() {
            "kind" => {
                if !matches!(
                    val.as_str(),
                    "execution" | "spatial" | "semantic" | "experience" | "artifact"
                ) {
                    return Err(HttpError::bad_request("unsupported Memory kind filter"));
                }
                if filter.kind.replace(val).is_some() {
                    return Err(HttpError::bad_request("duplicate kind query parameter"));
                }
            }
            "payload_schema" => {
                if filter.payload_schema.replace(val).is_some() {
                    return Err(HttpError::bad_request(
                        "duplicate payload_schema query parameter",
                    ));
                }
            }
            "memory_id_prefix" => {
                if filter.memory_id_prefix.replace(val).is_some() {
                    return Err(HttpError::bad_request(
                        "duplicate memory_id_prefix query parameter",
                    ));
                }
            }
            "since_ms" => {
                let parsed = val
                    .parse::<u64>()
                    .map_err(|_| HttpError::bad_request("since_ms must be a u64 integer"))?;
                if filter.since_ms.replace(parsed).is_some() {
                    return Err(HttpError::bad_request("duplicate since_ms query parameter"));
                }
            }
            "limit" => {
                let parsed = val
                    .parse::<usize>()
                    .map_err(|_| HttpError::bad_request("limit must be a positive integer"))?;
                if !(1..=MAX_MEMORY_LIST_LIMIT).contains(&parsed) {
                    return Err(HttpError::bad_request("limit must be between 1 and 512"));
                }
                if filter.limit.replace(parsed).is_some() {
                    return Err(HttpError::bad_request("duplicate limit query parameter"));
                }
            }
            _ => {
                return Err(HttpError::bad_request(
                    "unsupported query parameter for /v1/memories",
                ));
            }
        }
    }
    Ok(filter)
}

/// Extracts `created_at` milliseconds from either scalar or `{ "millis": u64 }` JSON encodings.
fn manifest_created_at_ms(item: &serde_json::Value) -> u64 {
    item.get("created_at")
        .and_then(|value| {
            value
                .as_u64()
                .or_else(|| value.get("millis").and_then(serde_json::Value::as_u64))
        })
        .unwrap_or(0)
}

/// Evaluates whether one serialized manifest satisfies all optional query predicates.
fn manifest_matches_filter(item: &serde_json::Value, filter: &MemoryListFilter) -> bool {
    if let Some(expected_kind) = filter.kind.as_deref()
        && item.get("kind").and_then(serde_json::Value::as_str) != Some(expected_kind)
    {
        return false;
    }
    if let Some(expected_schema) = filter.payload_schema.as_deref()
        && item
            .get("payload_schema")
            .and_then(serde_json::Value::as_str)
            != Some(expected_schema)
    {
        return false;
    }
    if let Some(prefix) = filter.memory_id_prefix.as_deref() {
        let matches_prefix = item
            .get("selector")
            .and_then(|s| s.get("memory_id"))
            .and_then(serde_json::Value::as_str)
            .is_some_and(|id| id.starts_with(prefix));
        if !matches_prefix {
            return false;
        }
    }
    if let Some(since_ms) = filter.since_ms
        && manifest_created_at_ms(item) < since_ms
    {
        return false;
    }
    true
}

/// Produces a stable filtered discovery view; resource grants never reveal foreign tenant manifests.
pub(super) fn list_authorized_memories(
    catalog: &ArtifactCatalog,
    authority: &dyn MemoryProviderAdmission,
    principal: &ArtifactPrincipal,
    raw_query: Option<&str>,
) -> Result<Response, HttpError> {
    let filter = parse_memory_list_filter(raw_query)?;
    let mut permitted = std::collections::BTreeSet::new();
    for manifest in catalog.memories()? {
        if (principal.grant.role == ArtifactRole::Admin
            || principal
                .grant
                .memory_ids
                .contains(manifest.selector().memory_id().as_str()))
            && authority
                .authorize_memory_access(
                    principal,
                    &manifest,
                    domain::MemoryAccessOperation::Discover,
                    None,
                )
                .is_ok()
        {
            permitted.insert((
                manifest.selector().memory_id().as_str().to_string(),
                manifest.selector().revision_id().as_str().to_string(),
            ));
        }
    }
    for map in catalog.revisions()? {
        if authorized_map_read(
            catalog,
            authority,
            principal,
            map.manifest(),
            domain::MemoryAccessOperation::Discover,
            None,
        )
        .is_ok()
        {
            permitted.insert((
                map.manifest().selector().map_id().as_str().to_string(),
                map.manifest().selector().revision_id().as_str().to_string(),
            ));
        }
    }
    let mut response = super::server::list_memories(catalog)?;
    let Response::Json(_, value) = &mut response else {
        return Err(HttpError::internal(
            "memory listing returned a non-JSON response",
        ));
    };
    if let Some(items) = value
        .get_mut("memories")
        .and_then(serde_json::Value::as_array_mut)
    {
        items.retain(|item| {
            item.get("selector").is_some_and(|s| {
                s.get("memory_id")
                    .and_then(serde_json::Value::as_str)
                    .zip(s.get("revision_id").and_then(serde_json::Value::as_str))
                    .is_some_and(|(m, r)| permitted.contains(&(m.to_string(), r.to_string())))
            }) && manifest_matches_filter(item, &filter)
        });
        if filter.parameterized {
            items.sort_by(|left, right| {
                let left_ts = manifest_created_at_ms(left);
                let right_ts = manifest_created_at_ms(right);
                let left_sel = (
                    left.get("selector")
                        .and_then(|s| s.get("memory_id"))
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or_default(),
                    left.get("selector")
                        .and_then(|s| s.get("revision_id"))
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or_default(),
                );
                let right_sel = (
                    right
                        .get("selector")
                        .and_then(|s| s.get("memory_id"))
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or_default(),
                    right
                        .get("selector")
                        .and_then(|s| s.get("revision_id"))
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or_default(),
                );
                right_ts
                    .cmp(&left_ts)
                    .then_with(|| left_sel.cmp(&right_sel))
            });
            if let Some(limit) = filter.limit {
                items.truncate(limit);
            }
        }
    }
    Ok(response)
}

/// Rechecks every protected reference before a blob chunk; a new readable alias cannot bypass scope.
pub(super) fn authorize_blob_read(
    catalog: &ArtifactCatalog,
    authority: &dyn MemoryProviderAdmission,
    principal: &ArtifactPrincipal,
    digest: &str,
    import_id: Option<&str>,
) -> Result<(), HttpError> {
    let _gate = catalog
        .write_gate
        .lock()
        .map_err(|_| HttpError::service_unavailable("content authority ordering unavailable"))?;
    catalog
        .event_log
        .require_writes_enabled()
        .map_err(|_| HttpError::service_unavailable("content authority is write-disabled"))?;
    catalog.event_log.require_read_authority().map_err(|_| {
        HttpError::service_unavailable("current content authority epoch or quorum is unavailable")
    })?;
    authority
        .revalidate_artifact_principal(principal)
        .map_err(HttpError::forbidden)?;
    if catalog.event_log.coordinated_archive_enabled()
        && catalog
            .event_log
            .coordinated_archive_operations()
            .map_err(|e| HttpError::service_unavailable(e.to_string()))?
            .iter()
            .any(|row| row.intent.package.content_digest == digest)
    {
        return Err(HttpError::forbidden(
            "private original Archive packages require the independent maintenance/recovery boundary",
        ));
    }
    let mut referenced = false;
    for manifest in catalog.memories()? {
        if manifest
            .artifact()
            .is_some_and(|a| a.content_digest().as_str() == digest)
        {
            referenced = true;
            if manifest.visibility() != domain::MemoryVisibility::Exchangeable {
                return Err(HttpError::forbidden(
                    "discoverable metadata does not offer content exchange",
                ));
            }
            if authority
                .authorize_handoff_blob_reference(principal, &manifest, import_id)
                .map_err(HttpError::forbidden)?
            {
                continue;
            }
            authority
                .authorize_memory_access(
                    principal,
                    &manifest,
                    domain::MemoryAccessOperation::Read,
                    import_id,
                )
                .map_err(HttpError::forbidden)?;
        }
    }
    for map in catalog.revisions()? {
        if map.manifest().artifact().content_digest().as_str() == digest {
            referenced = true;
            if let Ok(projected) = map_authorization_manifest(map.manifest())
                && authority
                    .authorize_handoff_blob_reference(principal, &projected, import_id)
                    .map_err(HttpError::forbidden)?
            {
                continue;
            }
            authorized_map_read(
                catalog,
                authority,
                principal,
                map.manifest(),
                domain::MemoryAccessOperation::Read,
                import_id,
            )?;
        }
    }
    if !referenced
        && principal.grant.role != ArtifactRole::Admin
        && !principal.grant.artifact_digests.contains(digest)
    {
        return Err(HttpError::forbidden(
            "orphan CAS bytes require an explicit digest grant",
        ));
    }
    Ok(())
}
