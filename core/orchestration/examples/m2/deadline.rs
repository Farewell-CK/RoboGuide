//! Matched six-job bursts on one non-preemptive FakeNode.
use super::*;

pub(super) struct StoreTemplate {
    dir: tempfile::TempDir,
}
impl StoreTemplate {
    pub(super) fn new() -> Self {
        let dir = tempfile::tempdir().unwrap();
        drop(state::SqliteEventLog::open(dir.path().join("empty.sqlite")).unwrap());
        Self { dir }
    }
    fn open(&self, dir: &tempfile::TempDir) -> state::SqliteEventLog {
        let dest = dir.path().join("events.sqlite");
        std::fs::copy(self.dir.path().join("empty.sqlite"), &dest).unwrap();
        state::SqliteEventLog::open(dest).unwrap()
    }
}

pub(super) fn run(round: u64, template: &StoreTemplate) -> Vec<Value> {
    let mut rows = Vec::new();
    let durations: Vec<_> = (0..6)
        .map(|i| 8 + (round * 7 + i * 5 + round / (1 + i)) % 3)
        .collect();
    // Deadlines are fixed from the arrival pattern, independent of sampled service durations.
    let deadlines: Vec<_> = (0..6)
        .map(|i| {
            let tight = (i + round) % 3 == 1;
            let due = if tight {
                11 + 10 * i + ((round / 3 + i) % 9)
            } else {
                100 + i
            };
            (tight, due)
        })
        .collect();
    for arm in if round.is_multiple_of(2) {
        ["edf", "fifo"]
    } else {
        ["fifo", "edf"]
    } {
        let directory = tempfile::tempdir().unwrap();
        let store = template.open(&directory);
        store.begin_batch().unwrap();
        let mut rig = Rig::with_events(&["a"], ResourceKind::Compute, store);
        let mut output = BTreeMap::new();
        let tasks: Vec<_> = deadlines
            .iter()
            .enumerate()
            .map(|(i, (_, due))| {
                rig.submit(
                    plan(&format!("job-{i}"), "work", "compute", Some(due - i as u64)),
                    i as u64,
                )
            })
            .collect();
        rig.events
            .save_checkpoint(
                "m2.orchestration/v1",
                &rig.missions.checkpoint_json().unwrap(),
            )
            .unwrap();
        rig.events.commit_batch().unwrap();
        let accepted_history = MissionOrchestrator::restore_json(
            &rig.events
                .load_checkpoint()
                .unwrap()
                .unwrap()
                .checkpoint_json,
        )
        .unwrap();
        let mut now = 10;
        let mut order = Vec::new();
        rig.events.begin_batch().unwrap();
        for fifo_task in &tasks {
            let start = Instant::now();
            let task = if arm == "edf" {
                rig.missions
                    .next_dispatch_task(&rig.control, ms(now), &BTreeSet::new(), &BTreeSet::new())
                    .unwrap()
                    .unwrap()
            } else {
                fifo_task.clone()
            };
            let order_ns = start.elapsed().as_nanos() as u64;
            rig.missions.record_dispatch_turn(&task).unwrap();
            let bound = rig
                .missions
                .prepare_task(
                    task.mission_id(),
                    &task,
                    &rig.state,
                    &mut rig.control,
                    ms(now),
                    &rig.trace,
                    &mut rig.events,
                )
                .unwrap();
            let command = rig.command(&task, bound.assignments()[0].node_id().clone());
            rig.activate(&command, now);
            write_token(
                rig.nodes.get_mut(command.node_id()).unwrap(),
                &command,
                &mut output,
            );
            let i = tasks.iter().position(|t| t == &task).unwrap();
            now += durations[i];
            rig.settle(&task, now);
            order.push((i, task, order_ns));
        }
        assert!(rig.events.take_error().unwrap().is_none());
        rig.events.commit_batch().unwrap();
        let history = rig.events.decoded_events().unwrap();
        for (i, task, order_ns) in order {
            let events: Vec<_> = history.iter().filter(|e| matches!(e.payload(),
                EventPayload::TaskExecutionReady{task_ref,..} | EventPayload::TaskSchedulingSelected{task_ref,..} |
                EventPayload::TaskSatisfied{task_ref,..} if task_ref==&task)).collect();
            let [ready, selected, terminal] = events.as_slice() else {
                panic!("incomplete persisted Ready/selection/settlement")
            };
            let accepted = accepted_history
                .execution(task.mission_id())
                .unwrap()
                .accepted_at()
                .as_millis();
            let actual = &output[&task];
            rows.push(json!({"suite":"deadline","arm":arm,"round":round,"job":i,"tight":deadlines[i].0,
                "accepted_ms":accepted,"deadline_ms":deadlines[i].1,"service_ms":durations[i],
                "slot_queue_wait_ms":selected.timestamp().as_millis()-ready.timestamp().as_millis(),
                "order_diagnostic_ns":order_ns,"terminal_ms":terminal.timestamp().as_millis(),"expected_token":task.mission_id(),
                "output_token":actual,"deadline_hit":actual==task.mission_id().as_str() && terminal.timestamp().as_millis()<=deadlines[i].1,
                "events":events}));
        }
    }
    rows
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn paired_work_is_conserved_and_hits_require_the_output_token() {
        let rows = run(1, &StoreTemplate::new());
        assert_eq!(rows.len(), 12);
        assert!(
            rows.iter()
                .all(|r| r["expected_token"] == r["output_token"])
        );
        for row in &rows {
            let mate = rows
                .iter()
                .find(|r| r["arm"] != row["arm"] && r["job"] == row["job"])
                .unwrap();
            assert_eq!(mate["service_ms"], row["service_ms"]);
            assert_eq!(mate["deadline_ms"], row["deadline_ms"]);
        }
    }
}
