//! Isolated measurement of two exact Runtime fields from the all-terminal synthetic cohort.
pub(in crate::tests) mod mission_plans;
use crate::ServerCheckpoint;
use serde::Deserialize;
use serde_json::value::RawValue;
use sha2::{Digest, Sha256};
use std::{cell::RefCell, error::Error, fs, io::Write, path::Path};

/// Errors raised by this benchmark codec.
type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;

/// Borrows the original Runtime bytes inside Integration.
#[derive(Deserialize)]
struct Integration<'a> {
    #[serde(borrow)]
    /// Exact serialized Runtime.
    runtime: &'a RawValue,
}

/// Borrows the two immutable values in this fixture.
#[derive(Deserialize)]
struct Fields<'a> {
    #[serde(borrow)]
    /// Accepted commands and their resource bindings.
    executions: &'a RawValue,
    #[serde(borrow)]
    /// Delivery intents and evidence.
    dispatch_outbox: &'a RawValue,
}

// Only the single-threaded ignored benchmark installs a projection on its own test thread.
thread_local! {
    /// Original and projected escaped Runtime values for this benchmark thread.
    static RUNTIME_FRAGMENTS: RefCell<Option<(String, String)>> = const { RefCell::new(None) };
}

/// Replaces only the two original raw tokens, preserving every intervening byte and field order.
fn substitute(runtime: &str, executions: &str, outbox: &str) -> Result<String> {
    let fields: Fields = serde_json::from_str(runtime)?;
    let mut result = runtime.to_owned();
    let mut replacements = [
        (fields.dispatch_outbox, outbox),
        (fields.executions, executions),
    ];
    replacements.sort_by_key(|(field, _)| std::cmp::Reverse(field.get().as_ptr()));
    for (field, value) in replacements {
        let raw = field.get();
        let start = raw.as_ptr() as usize - runtime.as_ptr() as usize;
        result.replace_range(start..start + raw.len(), value);
    }
    Ok(result)
}

/// Includes the serializer's fixed field boundary in a complete escaped Runtime fragment.
fn escaped(runtime: &str) -> Result<String> {
    let token = serde_json::to_string(runtime)?;
    Ok(format!(r#",\"runtime\":{}"#, &token[1..token.len() - 1]))
}

/// Publishes a private, immutable pair of original JSON values before measuring any hot revisions.
pub(super) fn install(wrapper: &str, dir: &Path, history: usize) -> Result<()> {
    let server: ServerCheckpoint = serde_json::from_str(wrapper)?;
    if std::env::var_os("RG_BENCH_MISSION_PLANS").is_some() {
        mission_plans::install(&server.orchestration_json, dir, history)?;
    }
    let integration: Integration = serde_json::from_str(&server.integration_json)?;
    let runtime = integration.runtime.get();
    let fields: Fields = serde_json::from_str(runtime)?;
    let facts: serde_json::Value = serde_json::from_str(runtime)?;
    let statuses = facts["execution_status"]
        .as_object()
        .ok_or("missing statuses")?;
    let contexts = facts["executions"].as_object().ok_or("missing contexts")?;
    let outbox = facts["dispatch_outbox"]
        .as_array()
        .ok_or("missing outbox")?;
    if history == 0
        || statuses.len() != history
        || contexts.len() != history
        || outbox.len() != history
        || !contexts.keys().all(|id| statuses[id] == "Completed")
        || !outbox.iter().all(|row| {
            row["delivered"] == true
                && row["execution_id"]
                    .as_str()
                    .is_some_and(|id| contexts.contains_key(id))
        })
        || !facts["cancellation_intents"]
            .as_array()
            .is_some_and(Vec::is_empty)
    {
        return Err("fixture requires closed delivered work".into());
    }
    let pack = serde_json::to_vec(&[fields.executions, fields.dispatch_outbox])?;
    let id = serde_json::to_string(&format!(
        "bench-terminal-pair-v1:{:x}",
        Sha256::digest(&pack)
    ))?;
    let file = dir.join("terminal-pair.json");
    let mut out = fs::File::create_new(file)?;
    out.write_all(&pack)?;
    out.sync_all()?;
    fs::File::open(dir)?.sync_all()?;
    let hot = substitute(runtime, &id, &id)?;
    let full = escaped(runtime)?;
    if !wrapper.contains(&full) {
        return Err("original Runtime fragment missing".into());
    }
    let hot = escaped(&hot)?;
    RUNTIME_FRAGMENTS.with(|w| w.replace(Some((full, hot))));
    println!("sealed_bytes={}", pack.len());
    Ok(())
}

/// The caller will keep the complete wrapper if even one original Runtime byte changed.
pub(crate) fn project(wrapper: &mut String) {
    mission_plans::project(wrapper);
    RUNTIME_FRAGMENTS.with_borrow(|words| {
        if let Some((full, hot)) = words
            && let Some(at) = wrapper
                .match_indices(r#",\"runtime\":"#)
                .map(|(at, _)| at)
                .find(|at| wrapper[*at..].starts_with(full))
        {
            wrapper.replace_range(at..at + full.len(), hot);
        }
    });
}

/// Drops both process-local strings before exercising recovery from the stored reference and file.
pub(super) fn reset() {
    mission_plans::reset();
    RUNTIME_FRAGMENTS.with(|w| w.replace(None));
}

/// Reconstructs the original Runtime from durable bytes alone, verifying the bound package first.
pub(super) fn restore(wrapper: &str, path: &Path) -> Result<String> {
    let server: ServerCheckpoint = serde_json::from_str(wrapper)?;
    let integration: Integration = serde_json::from_str(&server.integration_json)?;
    let runtime = integration.runtime.get();
    let fields: Fields = serde_json::from_str(runtime)?;
    let pack = fs::read(path)?;
    let expected = serde_json::to_string(&format!(
        "bench-terminal-pair-v1:{:x}",
        Sha256::digest(&pack)
    ))?;
    if fields.executions.get() != expected || fields.dispatch_outbox.get() != expected {
        return Err("terminal pair digest or field identity mismatch".into());
    }
    let [executions, outbox]: [&RawValue; 2] = serde_json::from_slice(&pack)?;
    let hydrated = substitute(runtime, executions.get(), outbox.get())?;
    let needle = escaped(runtime)?;
    let at = wrapper
        .find(&needle)
        .ok_or("hot Runtime fragment missing")?;
    let mut result = wrapper.to_owned();
    result.replace_range(at..at + needle.len(), &escaped(&hydrated)?);
    Ok(result)
}

/// Keeps byte order, Unicode and unrelated nested Runtime fields intact on the fixture wire.
#[test]
fn exact_tokens_survive_field_order_and_other_runtime_objects() {
    for runtime in [
        r#"{"executions":{"a":"π"},"audit":"保留","dispatch_outbox":[true]}"#,
        r#"{"dispatch_outbox":[true],"audit":"保留","executions":{"a":"π"}}"#,
    ] {
        let hot = substitute(runtime, "null", "null").unwrap();
        assert_eq!(substitute(&hot, r#"{"a":"π"}"#, "[true]").unwrap(), runtime);
        let full = escaped(runtime).unwrap();
        let hot = escaped(&hot).unwrap();
        RUNTIME_FRAGMENTS.with(|w| w.replace(Some((full.clone(), hot.clone()))));
        let other = escaped(r#"{"independent":true}"#).unwrap();
        let mut wrapper = format!("{other}{full}");
        project(&mut wrapper);
        assert_eq!(wrapper, format!("{other}{hot}"));
        let changed = full.replace("true", "false");
        let mut wrapper = format!("{other}{changed}");
        project(&mut wrapper);
        assert_eq!(wrapper, format!("{other}{changed}"));
        reset();
    }
}
