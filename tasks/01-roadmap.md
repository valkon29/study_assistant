# 01 Roadmap, checkpoints, and progress

## Ownership

Implement `roadmap.py`, `roadmap_store.py`, and migration `002_roadmap.sql`. Keep the existing storage and single-question workflow compatible. Use the existing psycopg migration runner and Pydantic models. Work on the assigned paths in the shared worktree and report the public API. The integrator handles Telegram, jobs, and the PR.

## Work

- Define typed goal settings and current learner goal state. Settings contain topic, observable outcome, starting level, confirmed prior knowledge, required topics, local start and due dates, weekly minutes, IANA time zone, language, follow course order, and topic and course-only rules. Save an editable goal draft, confirmed revisions, archive and completion states, selected syllabus or outline, active roadmap, and study records. Use UUIDs for learning records and a learner ID supplied by the caller. One open draft or active goal per learner is enough.
- Define the model-facing `PlanDraft` in `roadmap.py` as stages with keyed draft lessons, explicit directed prerequisite edges, and issues. Lesson input includes optional retained lesson ID, objectives, concepts, estimated minutes, required flag, and ordered syllabus section keys. Produce a persisted lesson graph with stable lesson IDs and immutable historical records. Validate duplicate keys and edges, unknown references, self edges, cycles, explicit exclusions, and syllabus order conflicts. Mark transitive prerequisites of required lessons as required. Use a deterministic topological order and prorated weekly capacity. Do not silently omit required work. Preserve passes and dates for unchanged completed lessons during a replan.
- Model ready, locked, missing material, review, and completed study states. Compute blockers, counts and the next action from the graph, material links, and recorded attempts. A lesson cannot start or accept an assessment until every direct prerequisite has passed and eligible sources are present. One failed branch must leave independent work available.
- Define immutable checkpoint sets and attempts, generated from supplied evidence, with three multiple choice questions, two correct answers to pass, and retained explanations and evidence IDs. Key a fresh checkpoint to the latest failed attempt, and deduplicate a submission by its request key. Keep prior passes valid. Track one outstanding review and account for retry time if it fits the remaining dates. Record lesson study and delivered tutor activity with concept and chunk IDs and UTC timestamps for recall.
- Provide a PostgreSQL repository that always scopes by learner, enforces the one-current-goal constraint and stores graph edges with same-goal endpoint constraints. Provide one transaction to create and one to update a locked goal. Increment a storage version for all writes and a goal revision only on settings changes. Keep attempts, history, and published lesson identities durable. Compact JSON fields are acceptable for bounded value objects such as rules and question options.

## Integration contract

Coordinate details with the integrator early. Minimum public surface is `GoalSettings`, `GoalRules`, `CourseSection`, `Goal`, `PlanDraft`, `Lesson`, `CheckpointDraft`, and `StudyEvent` plus pure plan construction, progress, exclusion checks, and checkpoint operations in `roadmap.py`. Implement `GoalStore(conninfo)` with `create(learner_id, topic)`, `get(learner_id, goal_id=None)`, and `mutate(learner_id, goal_id, fn)`. The callback runs against a freshly loaded, owned state inside the transaction. It can reject a stale revision or mutate the state and return it. Send concrete function signatures once fixed.

## Done when

A persisted graph with two prerequisites unlocks its dependent only after both pass. Cycles, cross-goal edges, exclusions and infeasible dates return actionable errors. A retry creates a new set and a repeated submission preserves progress exactly once. An unchanged completed lesson keeps its identity and pass after replanning. Another learner cannot read or edit any of the records by guessing an ID. The existing session workflow and migration remain usable.
