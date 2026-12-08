//! Optional exact MissionPlan projection for the all-terminal benchmark.
use super::*;

#[derive(Deserialize)]
/// Original plan token and the Mission lifecycle that owns it.
struct Record<'a> {
    /// Verbatim plan object or digest reference.
    #[serde(borrow)]
    plan: &'a RawValue,
    /// Only completed fixtures participate in the experiment.
    lifecycle: &'a str,
}

/// Splices tokens into the original array while retaining all separators and unknown fields.
fn replace_plans(body: &str, rows: &[Record<'_>], replacements: &[&str]) -> Result<String> {
    if rows.len() != replacements.len() {
        return Err("plan package count mismatch".into());
    }
    let mut result = String::new();
    let mut end = 0;
    for (row, replacement) in rows.iter().zip(replacements) {
        let plan = row.plan.get();
        let start = plan.as_ptr() as usize - body.as_ptr() as usize;
        result.push_str(&body[end..start]);
        result.push_str(replacement);
        end = start + plan.len();
    }
    result.push_str(&body[end..]);
    Ok(result)
}

/// Identifies the exact plan's position in the content-addressed ordered package.
fn references(pack: &[u8], count: usize) -> Vec<String> {
    let digest = format!("{:x}", Sha256::digest(pack));
    (0..count)
        .map(|i| format!("\"bench-plans-v1:{digest}:{i}\""))
        .collect()
}

/// Matches the original serializer's outer property, including both string delimiters.
fn property(inner: &str) -> Result<String> {
    Ok(format!(
        ",\"orchestration_json\":{}",
        serde_json::to_string(inner)?
    ))
}

/// Sealed plan tokens and the most recently seen exact Orchestration string.
struct Projection {
    /// Immutable accepted originals in their original order.
    plans: Vec<String>,
    /// Ordered references to those original bytes.
    references: Vec<String>,
    /// Most recent original property.
    full: String,
    /// Its lossless projected property.
    small: String,
}

thread_local! {
    /// Full and projected property for precisely this immutable synthetic Mission history.
    static PROJECTION: RefCell<Option<Projection>> = const { RefCell::new(None) };
}

/// Seals original plan tokens in a second private package before the measurement starts.
pub(super) fn install(body: &str, dir: &Path, count: usize) -> Result<()> {
    let rows: Vec<Record<'_>> = serde_json::from_str(body)?;
    if count == 0 || rows.len() != count || rows.iter().any(|r| r.lifecycle != "Completed") {
        return Err("plan projection requires completed Mission history".into());
    }
    let pack = serde_json::to_vec(&rows.iter().map(|r| r.plan).collect::<Vec<_>>())?;
    let ids = references(&pack, count);
    let tokens = ids.iter().map(String::as_str).collect::<Vec<_>>();
    let small = replace_plans(body, &rows, &tokens)?;
    let mut file = fs::File::create_new(dir.join("terminal-plans.json"))?;
    file.write_all(&pack)?;
    file.sync_all()?;
    fs::File::open(dir)?.sync_all()?;
    let properties = Projection {
        plans: rows.iter().map(|r| r.plan.get().to_owned()).collect(),
        references: ids,
        full: property(body)?,
        small: property(&small)?,
    };
    PROJECTION.with(|value| value.replace(Some(properties)));
    println!("plan_package_bytes={}", pack.len());
    Ok(())
}

/// Substitutes only the exact admitted original property on this benchmark thread.
pub(super) fn project(wrapper: &mut String) {
    const KEY: &str = ",\"orchestration_json\":";
    PROJECTION.with_borrow_mut(|slot| {
        let Some(projection) = slot else { return };
        let Some(at) = wrapper.rfind(KEY) else { return };
        if !wrapper[at..].starts_with(&projection.full) {
            let input = &wrapper[at + KEY.len()..];
            let mut tokens = serde_json::Deserializer::from_str(input).into_iter::<String>();
            let Some(Ok(body)) = tokens.next() else {
                return;
            };
            let Ok(rows) = serde_json::from_str::<Vec<Record<'_>>>(&body) else {
                return;
            };
            if rows.len() != projection.plans.len()
                || rows
                    .iter()
                    .zip(&projection.plans)
                    .any(|(r, old)| r.lifecycle != "Completed" || r.plan.get() != old)
            {
                return;
            }
            let ids = projection
                .references
                .iter()
                .map(String::as_str)
                .collect::<Vec<_>>();
            let small = replace_plans(&body, &rows, &ids).expect("matching original count");
            projection.small = property(&small).expect("serialized fixture");
            projection.full = wrapper[at..at + KEY.len() + tokens.byte_offset()].to_owned();
        }
        wrapper.replace_range(at..at + projection.full.len(), &projection.small);
    });
}

/// Discards the process-local projection before cold recovery.
pub(super) fn reset() {
    PROJECTION.with(|slot| slot.replace(None));
}

/// Restores original plan tokens after independently validating every ordered reference.
pub(in crate::tests) fn restore(wrapper: &str, file: &Path) -> Result<String> {
    let server: ServerCheckpoint = serde_json::from_str(wrapper)?;
    let body = &server.orchestration_json;
    let rows: Vec<Record<'_>> = serde_json::from_str(body)?;
    let pack = fs::read(file)?;
    let plans: Vec<&RawValue> = serde_json::from_slice(&pack)?;
    let ids = references(&pack, plans.len());
    if rows.len() != plans.len()
        || rows.is_empty()
        || rows
            .iter()
            .zip(&ids)
            .any(|(r, id)| r.lifecycle != "Completed" || r.plan.get() != id)
    {
        return Err("ordered plan package reference mismatch".into());
    }
    let tokens = plans.iter().map(|p| p.get()).collect::<Vec<_>>();
    let full = property(&replace_plans(body, &rows, &tokens)?)?;
    let small = property(body)?;
    let at = wrapper
        .find(&small)
        .ok_or("projected plan property missing")?;
    let mut result = wrapper.to_owned();
    result.replace_range(at..at + small.len(), &full);
    Ok(result)
}

/// Neighboring scheduler changes can reuse original plans, while changed plans or live work stay full.
#[test]
fn projection_requires_original_completed_plans() {
    let dir = tempfile::tempdir().unwrap();
    let initial = r#"[{"plan":{"name":"始"},"lifecycle":"Completed","tick":1}]"#;
    install(initial, dir.path(), 1).unwrap();
    for (body, eligible) in [
        (initial.to_owned(), true),
        (initial.replace("tick\":1", "tick\":2"), true),
        (initial.replace('始', "新"), false),
        (initial.replace("Completed", "Running"), false),
    ] {
        let original = property(&body).unwrap();
        let mut actual = original.clone();
        project(&mut actual);
        assert_eq!(actual.contains("bench-plans-v1:"), eligible);
        if !eligible {
            assert_eq!(actual, original);
        }
    }
    reset();
}
