# Study Assistant MVP implementation plan

## 1. Scope

Ship the learning loop as a Telegram bot that runs on the owner's MacBook and serves several learners in private chats. Use one active goal per learner. Each learner confirms what they want to achieve and by when, receives a roadmap and library, studies lessons with citations, takes checkpoints, and returns to saved progress. A goal completes when every required checkpoint passes. A learner can also archive their goal and start another. The bot sends deadline reminders to the learner's chat. Assessment questions are part of the product. Automated software tests are outside this implementation plan.

Use the Telegram user ID to find the learner and the private chat ID to send their replies. Start with an allowlist of Telegram account IDs for the local demo. A course plan follows the supplied syllabus. The tutor may select and label outside supplements when the learner leaves that choice open. The learner can set an explicit course-only rule during intake or later in goal settings. Use direct providers by default, with MCP available as an adapter if a service requires it. This reflects the updated MVP scope for the README's interface, user count, and MCP assumptions.

The first build has a runnable demo with sample goals and zero AI or search credentials. Telegram itself needs a bot token and an internet connection. A small terminal entry point calls the same application commands for local work before that token is available. Document processing and keyword retrieval work on actual local files. A structured generation provider enables new topics and bespoke tutoring. Live web discovery uses a search provider.

## 2. Learner flow

### Clarify and confirm the goal

Collect a topic, observable outcome, deadline or duration, realistic weekly minutes, and current level. The intake model proposes known fields from the opening message and asks a few focused questions for missing or ambiguous answers. A fixed set of prompts collects the same fields if generation is unavailable. The bot displays an editable goal summary and a Confirm button. Capture a time zone, topics to include or exclude, and the source policy. For course goals, ask whether to follow syllabus order, which parts matter most, and whether outside supplements are allowed. Start date defaults to the learner's local date. Convert a duration to a concrete deadline and show both before saving.

For “I want to prepare for an NLP interview,” ask the learner questions like these:

- When is the interview, and how many hours can you spend each week?
- What kind of role is it? What should you be able to explain or do by the interview?
- Which NLP or machine learning topics can you already explain confidently?
- What should we include or skip? If you say “older NLP,” which topics do you mean?
- Are there notes, lecture PDFs, or a syllabus you want to follow?

Example goal: an applied NLP interview in four weeks, six hours a week, with Python and basic ML already covered. The learner wants to explain attention, embeddings, retrieval, and model evaluation, and explicitly excludes HMMs and CRFs. A possible 21-hour roadmap uses five hours each for attention and embeddings, and five and a half hours each for retrieval and evaluation. This leaves three hours for review or delays within the 24-hour budget. Each stage has lessons, and every required lesson ends with a multiple choice checkpoint. One 55-minute lesson covers attention masking, including ten minutes for its checkpoint.

### Draft the roadmap and populate the library

1. Save the confirmed goal and queue planning immediately for ordinary goals. If the learner chooses syllabus order, wait until either its syllabus is ready or the learner has confirmed a text outline. A syllabus uploaded during intake can be indexed on a draft, and planning starts after goal confirmation. Give the planner excerpts showing the syllabus's ordered headings or agenda with chunk references. If the order is unclear or the syllabus is unreadable, offer a replacement file or a text outline. Confirmed outline rows use `{key, title, chunk_ids[]}` in their original order. Treat the designated syllabus as evidence for course order. A lecture or other reading supplies evidence for lesson content. A ready lecture file triggers a coverage check while preserving course order.
2. The model proposes a graph of lessons with prerequisite edges, objectives, concepts, estimates inclusive of checkpoints, and references to syllabus sections. Backend code validates the graph and builds a suggested schedule from it.
3. Send the roadmap with lesson prerequisites and material status. Look in the existing library first, prioritizing material marked as part of the course. In `mixed` mode, search for uncovered concepts using the lesson's allowed concepts and objectives. Collect evidence for lessons with satisfied prerequisites first, starting with the recommended next lesson. Save selected passages with page or section references and label outside supplements. Mark material `ready` once selected evidence covers all concepts in the lesson. If material is missing, show the gap and offer an upload, a course URL, or Retry search in mixed mode. Retry starts a fresh coverage job after any prior attempt, including a successful search that found nothing. In `course_only` mode, offer to add course material or let the learner change the rule explicitly.
4. A learner can start a lesson and take its checkpoint once all prerequisites have passed and its material is ready. Show the learner its objective, linked reading, and an option to ask for a cited explanation. The app records which material the learner marked as studied, which topics the tutor explained in sent messages, and which concepts were assessed. Opening a lesson alone does not count as studying its concepts.

### Prerequisite graph and schedule

Each lesson is a node in a directed acyclic graph. A directed edge from A to B means passing A's checkpoint is required to start B. Stages group lessons by theme and can contain parallel branches. Split a lesson when another lesson depends on a concept that the learner should be able to demonstrate separately. The planner may omit foundations that the learner confirmed during intake.

For example, “Evaluate retrieval quality” requires both “Dense retrieval” and “Ranking metrics.” The learner can study those prerequisites in either order. “Dense retrieval” itself requires “Embeddings.” A lesson on attention masking can remain independent of this branch.

```mermaid
flowchart LR
    E[Embeddings] --> D[Dense retrieval]
    D --> Q[Evaluate retrieval quality]
    M[Ranking metrics] --> Q
    A[Attention masking]
```

The backend checks that each draft lesson key is unique, each prerequisite refers to two distinct lessons in the same roadmap, each edge is unique, and the graph is acyclic. Every prerequisite of a required lesson is itself required, including prerequisites further upstream. If a goal exclusion conflicts with a needed prerequisite, propose a valid alternative or ask the learner to adjust the outcome or rule. Publish only after prerequisites and required outcomes agree.

To schedule required lessons, use a topological sort so each prerequisite appears before its dependents. When several lessons can go next, use the proposed display order to pick one. For courses that follow a syllabus, schedule in syllabus order wherever a prerequisite permits it. If a lesson depends on material from a later section and the two orders cannot both hold, show the conflict and ask the learner to confirm a resolution. Pack the resulting order into seven-day blocks from the start date. Prorate a partial final block, rounded down. A lesson can span blocks and is due at the end of its last block. Optional lessons have no deadline. If required work does not fit, show estimated and available minutes and offer a narrower scope, more weekly time, or a later deadline for confirmation.

Telegram shows the recommended next lesson, other available lessons, and the prerequisites blocking each locked lesson. When the learner has chosen to follow syllabus order, Continue stays in the earliest unfinished required section. Passing a checkpoint can unlock several lessons. Until a prerequisite passes, its dependents stay locked and the learner can continue an independent branch. A lesson that lacks material shows what to add.

### Tutor with memory and rules

Save `GoalRules` with the goal. Each exclusion has a label and confirmed aliases, for example `hidden Markov model`, `HMM`, and `HMMs`. Provide those rules to the planner, evidence selector, tutor, and checkpoint writer. The backend rejects excluded or unknown concept references and checks confirmed terms and aliases in proposed material, queries, and generated teaching content. Normalize case and match whole terms. Broad web pages can remain in the library while only eligible passages reach study content. Ask for clarification about ambiguous exclusions when the learner sets them. The learner changes rules in goal settings. A tutor request alone does not change the saved rules.

For “Explain what we covered yesterday,” resolve yesterday in the goal's time zone and load study events and quiz submissions from that date. The tutor gets relevant prior turns, lesson and concept references, and the passages used if they are still eligible. One clear match, such as attention masking, leads to a new cited explanation. Several plausible matches lead to buttons naming the choices. If there was no eligible recorded study that day, offer the most recent eligible topic and show its actual date. Current source and topic rules apply to historical questions as well. Progress history can still display work completed under earlier rules.

## 3. Runtime, storage, and providers

Use the existing Python codebase with aiogram, PydanticAI, and psycopg migrations. Docker Compose on the MacBook runs three services.

| Service | Responsibility |
| --- | --- |
| `app` | One outbound Telegram long poller. Resolves private-chat identity, handles short actions, and enqueues slow ones. Buttons and chat messages call the same typed application commands as the local terminal entry point. |
| `worker` | Same image, separate command. Runs slow intake, planning, ingestion, resource search, tutoring, and checkpoint generation. A periodic tick enqueues due reminders. Polls the PostgreSQL jobs table and saves typed results for delivery or terminal reads. |
| `db` | PostgreSQL with a persistent volume. Stores learner-scoped goals, lessons, library metadata, chunks, attempts, history, chat state, and jobs. Relational constraints and transactions keep related writes consistent. |

Apply migrations before starting `app` and `worker`. Long polling needs outbound access to Telegram and no incoming port on the MacBook. Deduplicate Telegram updates by `update_id`. Commit the receipt with the action or job before acknowledging it through the polling offset. Scope every command, callback, resource read, and job to its learner and goal. A private shared volume stores originals through `BlobStore`. Use private object keys and send cited files back to the same authorized chat. An S3 compatible private bucket is an optional replacement for the volume. Copy existing keys before changing storage. [Telegram long polling](https://core.telegram.org/bots/api#getupdates) · [Amazon S3 PutObject API](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html)

Send reminders at the learner's chosen time, starting with 09:00 in the goal's time zone on the day before a required lesson or goal is due. If the Mac was asleep, send still-relevant reminders after restart, labeled overdue where applicable. Suppress reminders for completed, archived, superseded, or opted-out work. Store a delivery key per learner, item, and scheduled date. Retry rate limits using Telegram's delay, and stop retrying if the learner blocks the bot. A lost send acknowledgement can result in a duplicate chat message. The owner must keep the Mac, containers, and network available for prompt delivery. Telegram keeps incoming updates for up to 24 hours. [Telegram update retention and API responses](https://core.telegram.org/bots/api#getting-updates)

### Provider contracts

| Contract | No external credentials | Reference live or optional provider |
| --- | --- | --- |
| `StructuredGenerator.generate(task, input, output_schema) -> validated output or typed error` | Sample responses for the NLP and course demos, with citations bound to IDs returned by real retrieval. The chat can still save any goal draft and search user files. Unsupported generation returns `generation_unavailable` and keeps the draft. | Use one configurable structured model for all steps. `gpt-5-mini` is a reference choice subject to availability and credentials. A local Ollama model can serve the same contract for bespoke study without hosted AI access. [GPT-5 mini](https://developers.openai.com/api/docs/models/gpt-5-mini) · [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs) |
| `WebSearch.search(query, language, limit) -> Result[]` | Local curated catalog with sample files bundled for the demo. Catalog results use stable URLs that resolve to bundled bytes, so discovery uses the normal ingestion flow with no internet fetch for sample sources. | A search adapter returns `url`, `title`, and `snippet`. Use the existing Tavily configuration when available. The worker fetches the actual public pages or PDFs used as evidence. |
| `Embedder.embed(texts) -> vectors` | Omit the embedder and use real PostgreSQL full text retrieval. | Optional semantic retrieval with `text-embedding-3-small` or a compatible embedding provider. Keep the configured model identifier with each vector. [OpenAI embedding model](https://developers.openai.com/api/docs/models/text-embedding-3-small) |
| `BlobStore.put/get/delete(key, ...)` | Private mounted directory shared by app processes. | Private S3 compatible object storage. PostgreSQL tracks resource and citation metadata. |

Application settings select providers at startup, so a driver and credentials can be added without changing persisted learning objects or workflow code. Show demo mode in the interface. General goals need a real generation provider for bespoke roadmaps and explanations. Keep uploaded content out of search queries. With a hosted model or embedder configured, send only the excerpts required for the current operation and tell the learner which provider processes them before enabling that mode. On provider failure, keep existing plans, materials, and progress visible. Return a retryable status for transient failures and offer an action to resolve missing credentials or evidence. Demo responses run only in demo mode.

The app orchestrates bounded steps in code. Start with a direct `WebSearch` adapter. If the selected search service is MCP-based, implement that same contract through an MCP client and validate the tool result. Retrieval, storage, and checkpoint scoring are backend service functions. [MCP tools specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

## 4. Application schemas

Types below are the logical contracts. `Id` is a server-issued UUID. `Date` is a local calendar date and `Instant` is UTC. `ConceptKey` is a goal-local stable key with a display label, reused across lessons and attempts. Use PostgreSQL foreign keys for entity relations and JSON for bounded values such as rules, evidence references, question options, and event payloads. Model-facing schemas are separate from the stored records.

| Object | Fields and invariants |
| --- | --- |
| `Learner` | `id`, unique `telegram_user_id?`, `private_chat_id?`, `timezone`, `language`, `reminders_enabled`, `reminder_local_time`. Telegram IDs are 64-bit. Terminal learners use separate local identities with both Telegram fields empty. |
| `ChatState` | `learner_id`, `selected_goal_id?`, `selected_lesson_id?`, `awaiting: goal_answer / upload / tutor / checkpoint_answer / idle`, `pending_checkpoint_id?`, `pending_answers[]`, `updated_at`. Keep pending input across restarts. Callback actions carry compact IDs and are resolved with current ownership and revision checks. |
| `StudyGoal` | `id`, `learner_id`, `revision`, `status: draft / active / completed / archived`, `topic`, `target_outcome`, `starting_level`, `prior_knowledge[]`, `required_topics[]`, `start_on`, `due_on`, `weekly_minutes`, `timezone`, `language`, `rules: GoalRules`, `follow_course_order`, `syllabus_resource_id?`, `course_outline?`. Confirm valid dates and a positive time budget. The database permits one active goal per learner. |
| `GoalRules` | `source_mode: mixed / course_only`, `excluded_topics: [{label, aliases[]}]`. Default `mixed` prioritizes course material and permits supplements. `course_only` admits only material explicitly marked as belonging to the course. Changing goal constraints increments `StudyGoal.revision`. |
| `Roadmap` | `id`, `goal_id`, `goal_revision`, `revision`, `stages: [{key, title, objectives[]}]`, `status: planning / needs_input / ready / failed`, `estimated_minutes`, `available_minutes`, `planning_issue?`, `updated_at`. One current roadmap per goal. `ready` means the lesson graph, required work, and schedule are valid. |
| `Lesson` | `id`, `roadmap_id`, `stage_key`, `schedule_order?`, `title`, `objectives[]`, `concepts: [{key, label}]`, `estimated_minutes`, `due_on?`, `review_due_on?`, `required`, `material_status: needs_sources / ready`, `outline_section_keys[]`, `removed_at?`. `schedule_order` is the recommended order calculated from dependencies. If an objective or concept changes, retire the old lesson and give its replacement a new ID. |
| `LessonPrerequisite` | `roadmap_id`, `prerequisite_lesson_id`, `lesson_id`. Store one row per directed edge in PostgreSQL. The two foreign keys constrain both endpoints to the same roadmap. The pair is unique, and the backend checks for cycles before publishing. |
| `Resource` | `id`, `goal_id`, `origin: upload / added_url / discovered`, `course_material`, `kind: pdf / web / text`, `title`, `canonical_url?`, `object_key?`, `content_sha256?`, `status: queued / processing / ready / failed`, `error_code?`, `created_at`. Deduplicate within the goal. Set `course_material` for the syllabus or when the learner designates a file or URL as part of the course, including a matching discovered URL. Generic uploads and supplements do not qualify automatically. A replacement with different content gets a new ID, preserving prior citations. |
| `Chunk` | `id`, `resource_id`, `ordinal`, `text`, `locator: {page?, heading?, anchor?}`, `search_vector`, `embedding?`, `embedding_model?`. PDF page indexes presented to users are one-based. `LessonSource` joins `lesson_id` to `chunk_id` and the supported `concept_keys[]`, with a unique key on lesson and chunk. |
| `Checkpoint` | `id`, `lesson_id`, `goal_revision`, `retry_of_attempt_id?`, `pass_correct_count`, `questions: [{id, concept_key, prompt, choices: [{id, text}], correct_choice_id, explanation, evidence_chunk_ids[]}]`, `created_at`. Publish at most one set per lesson, goal revision, and retry point, treating the initial set as one distinct key. Store immutable question sets with model provenance. Reveal answers and explanations after scoring. |
| `CheckpointAttempt` | `id`, `checkpoint_id`, `request_key`, `answers: [{question_id, choice_id}]`, `correct_count`, `passed`, `missed_concept_keys[]`, `submitted_at`. Unique submission key. Score from the saved answers using code. Store attempts even after replanning. |
| `StudyEvent` | `id`, `goal_id`, `lesson_id?`, `kind: lesson_started / material_studied / tutor_turn`, `concept_keys[]`, `chunk_ids[]`, `message?`, `reply?`, `occurred_at`. Only a delivered explanation, an explicit studied action, or a submitted assessment establishes topics for recall. |
| `Progress` | Derived view: `goal_id`, `roadmap_revision`, `required_count`, `completed_count`, `completion_percent`, `lessons: [{lesson_id, status: locked / pending / in_progress / review_needed / completed, blocked_by_lesson_ids[], material_status, last_attempt_at?, best_score?, missed_concept_keys[]}]`, `next_action: {kind: wait_for_plan / adjust_goal / add_sources / study / review / take_checkpoint / goal_complete, lesson_id?, due_on?, reason?}`, `updated_at`. Derive locks for unfinished lessons from prerequisite edges and passed attempts. Recommend the earliest scheduled unlocked required lesson with material, within the current syllabus section when following course order. If none has material, prompt for sources for the earliest unlocked required lesson in scope. A pending graph revision takes precedence. |
| `Reminder` | `id`, `learner_id`, `goal_id`, `lesson_id?`, `kind: lesson_due / goal_deadline`, `scheduled_on`, `send_after`, `status: pending / sent / canceled / failed`, `sent_at?`, `telegram_message_id?`. Unique per learner, scheduled item, kind, and date. Check current work and opt-in again when sending. |
| `Job` | `id`, `learner_id`, `kind`, `entity_id`, `expected_goal_revision?`, `expected_roadmap_revision?`, `idempotency_key`, `payload`, `result?`, `status: queued / running / succeeded / failed / superseded`, `attempt_count`, `run_after`, `lease_until?`, `last_error?`. Include request or input revision in the unique key. Keep model ID and duration for model jobs. |

## 5. Model and tool schemas

Each model step receives one typed input and returns one typed result. Small reference types carry only the fields needed for the call. `GoalContext` carries the confirmed goal fields, rules, and assigned concept keys. `LessonContext` carries its objectives and concepts. `Evidence` carries `{chunk_id, resource_id, title, locator, text}`. The orchestrator supplies these references and resolves them from storage. `ConceptRef` carries `{label, existing_key?}`. The backend assigns stable keys to accepted new concepts. The planner can introduce new concepts, and other roles use the IDs already accepted for the goal.

| Model step | Input | Output |
| --- | --- | --- |
| Intake | `GoalDraft` with nullable editable goal fields and the opening message, `recent_answers[]`, `local_today`, `language` | `GoalIntakeResult { proposed_fields: GoalFieldPatch, questions: [{field, prompt}], conflicts: string[] }`. `GoalFieldPatch` contains editable goal fields, each proposed value or null. The app shows them for confirmation. |
| Syllabus outline | `Evidence[]` ordered by source position | `SyllabusOutline {sections: [{title, chunk_id}]}`. Use when extraction yields readable text without clear headings. The app checks the cited text and uses its ordering. |
| Roadmap planner | `GoalContext`, `available_minutes`, `course_outline?`, `syllabus_evidence[]`, `retained_lessons[]` with IDs, objectives, and completion, `current_prerequisites[]` for revision | `PlanDraft { stages: [{title, objectives[], lessons: [{key, existing_lesson_id?, title, objectives[], concepts: ConceptRef[], estimated_minutes, required, outline_section_keys[]}]}], prerequisites: [{prerequisite_key, lesson_key}], issues: [{kind, message}] }`. The model uses draft keys for edge endpoints. The app verifies unchanged objectives before reusing IDs, validates the graph and goal coverage, then resolves keys to lesson IDs and calculates the schedule. |
| Resource selector | `GoalContext`, `LessonContext`, `candidates: Evidence[]` from eligible search and fetch results or the existing library | `ResourceSelection { matches: [{chunk_id, concept_keys[]}], uncovered_concept_keys[] }`. Empty matches are valid. Source collection and writes are backend operations. |
| Tutor context | `GoalContext`, `user_message`, `selected_lesson?`, `recent_turns[]`, `local_today`, `yesterday_studied_topics[]`, `latest_eligible_studied_topic?` with date and lesson ID | `TutorIntent { kind: lesson_question / recall / clarify / out_of_scope, lesson_id?, concept_keys[], retrieval_query?, clarification? }`. The server resolves history and checks access. Clarification buttons correspond to eligible IDs supplied as input. |
| Tutor answer | `GoalContext`, `TutorIntent`, `user_message`, `relevant_turns[]`, `evidence: Evidence[]` | `TutorReply { kind: answer / needs_sources / clarify, blocks: [{text, chunk_ids[]}], covered_concept_keys[], follow_up? }`. Each factual answer block needs evidence from the passages supplied. The bot resolves citations from saved chunk IDs. |
| Checkpoint writer | `GoalContext`, `LessonContext`, `evidence: Evidence[]`, `question_count`, `missed_concept_keys[]` for a retry | `CheckpointDraft { questions: [{concept_key, prompt, choices: string[], correct_choice_index, explanation, evidence_chunk_ids[]}] }`. The app assigns IDs, keeps the key private, and determines the pass rule. |

Use Pydantic to generate strict JSON Schema per task. Keep fields and errors stable across adapters. Represent optional fields as nullable where the provider requires every field. Use a versioned prompt and schema per task, and validate twice: parse the response, then check domain rules such as references, eligibility, date feasibility, citations, and question answer keys. If a structured response is invalid, make one repair request with the validation error. A refusal, timeout, or second invalid result becomes a typed failure. Prior saved state remains available while the learner retries. Only validated application logic commits records. [Structured Outputs documentation](https://developers.openai.com/api/docs/guides/structured-outputs)

The deterministic operations called by these steps have explicit boundaries:

| Operation | Input and output |
| --- | --- |
| Discover | `SearchRequest {query, language, max_results}` → `SearchResult[] {url, title, snippet}`. Use goal and lesson context to derive a query from allowed concepts; the worker uses result URLs as candidates. |
| Ingest | `ResourceId` → `ResourceStatus {id, status, chunk_count, error_code?}`. The worker owns byte fetching, extraction, chunking, and writes. |
| Retrieve | `RetrieveRequest {goal_id, query, lesson_id?, preferred_chunk_ids[], limit}` → `Evidence[]`. Resolve current rules from storage, scope the query to eligible resources, and preserve source metadata. |
| Score | `SubmitAttempt {checkpoint_id, answers[], request_key}` → `AttemptResult {attempt_id, correct_count, total, passed, feedback[], progress}`. Recheck prerequisite passes and eligibility before scoring. Feedback carries the question ID, result, explanation, and citations. Progress includes any resulting unlocks. |
| Store | App commands persist goal confirmations, uploaded resources, study actions, attempts, and plan revisions. Each takes a verified learner identity and resolves ownership of every referenced record. |

### Example from the NLP interview goal

The planner proposes an “Attention” stage with a required lesson whose objective is “Explain why padding tokens are masked.” It gives the lesson 55 minutes and concept `{label: "attention masking", existing_key: null}`. The server assigns a lesson ID and the concept key `attention-masking`. Here are illustrative references after saving, using short IDs for readability:

```json
{
  "lesson_source": {"lesson_id": "L1", "chunk_id": "C7", "concept_keys": ["attention-masking"]},
  "chunk": {"id": "C7", "resource_id": "R2", "locator": {"page": 12}},
  "tutor_reply": {
    "kind": "answer",
    "blocks": [{"text": "A padding mask prevents attention to padding tokens.", "chunk_ids": ["C7"]}],
    "covered_concept_keys": ["attention-masking"],
    "follow_up": null
  },
  "checkpoint_attempt_excerpt": {"checkpoint_id": "Q1", "correct_count": 2, "passed": true}
}
```

`C7` resolves to page 12 of `R2`. After Telegram accepts the answer, a study event records `L1`, `attention-masking`, `C7`, and the send time. The checkpoint submission is stored separately, and its pass contributes one completed required lesson to progress. These records let the tutor find the topic again the next day.

## 6. Resource ingestion and retrieval

1. Accept PDF with selectable text, TXT, Markdown, and public HTTP(S) URLs returning PDF or HTML. Telegram documents use the standard Bot API download limit of 20 MB. Register the resource and job when the document arrives. The worker obtains the file via `getFile`, streams it into the private store with a size limit, and then indexes it. For public URLs, check that the destination remains public on redirects, accept supported content types, and cap the response. Store a failure code for inaccessible, unreadable, oversized, or unsupported files. Ask for a text version when a scan has no usable text. [Telegram file downloads](https://core.telegram.org/bots/api#getfile) · [pypdf text extraction](https://pypdf.readthedocs.io/en/latest/user/extract-text.html)
2. Extract PDF text by page and HTML or Markdown by heading. Start with chunks of roughly 500 tokens with small overlap within each page or section. Preserve text and locators as captured. Save PDF/TXT/Markdown originals and extracted website text where permitted. A website citation shows the original URL and heading. A PDF citation shows the file and page. An inaccessible URL can be shown as a library link with its status, and only successfully extracted text is eligible for citations.
3. Index chunk text with PostgreSQL full text search. Filter by learner, goal, current source policy, and confirmed topic exclusions before ranking. Search the linked lesson passages first, then other eligible goal passages if needed. Prefer passages from the earlier session when the learner asks about that session. If embeddings are enabled, query exact cosine similarity for the same eligible subset and combine keyword and semantic ranks. When the embedding model changes, rebuild vectors for existing chunks and use keyword retrieval during the rebuild. Keep chunk IDs and citations stable. [PostgreSQL text search](https://www.postgresql.org/docs/current/textsearch-controls.html) · [pgvector filtering and similarity search](https://github.com/pgvector/pgvector#filtering)
4. Pass a small set of top passages and their stable IDs to the relevant model step. Search snippets are hints for discovery. Require extracted evidence and a supported concept for each selected lesson link, answer block, or checkpoint question. Validate every reference against the allowed passages and ask the model to report insufficient support. If evidence is missing, return `needs_sources` and show what the learner can add. If generation is unavailable, the bot can still display matching passages with their citations. Treat document text as study material even when it contains instructions addressed to a model.

## 7. Checkpoints, revisions, and recovery

- Each lesson gets three multiple choice questions with one correct option each. Default pass is two of three. The planner splits lessons with more concepts than a checkpoint can cover. Generate questions on demand from eligible lesson chunks. Send one question at a time with choice buttons. Store the learner's pending answers in `ChatState` and reveal explanations after the full submission.
- Score a complete submission once in a transaction. A pass completes the lesson and releases its dependents whose other prerequisites have passed. Later review preserves completion. A failed attempt stores missed concepts and offers an explanation followed by a fresh set keyed to that failed attempt. Reload the same fresh set after a restart or repeated request. Keep one outstanding review per lesson and clear it on passing. Budget 15 minutes for review and retry, preserving prerequisite order when moving future dates. If the work will not fit, show the conflict and let the learner adjust the goal. Independent lessons remain available when their prerequisites pass and their material is ready.
- Replan remaining work after a change to dates, budget, topics, or source policy. Schedule from the later of today and the goal's start date, preserving historical dates. For the current seven-day block, use the smaller of its prorated remaining capacity and its original allocation minus estimates for lessons already completed in that block. Compute prerequisite requirements for unfinished lessons and treat retained completed lessons as satisfied. Preserve their passed checkpoints when objectives are unchanged. Validate the replacement edges against the active nodes and publish the graph and schedule together in one transaction. If an edit conflicts with a required prerequisite, objective, or syllabus section, show the conflict and ask the learner to confirm a resolution. Apply stricter rules immediately. While planning, show the last valid roadmap with a pending revision label and recheck what remains eligible. A checkpoint from a superseded goal revision needs a fresh set before it accepts new answers. Enqueue coverage work for lessons still missing sources.
- Put slow generation, ingestion, and scheduled sends in durable jobs. Claim a job with a short database transaction, then release it before calling a model, parser, or Telegram. Check expected goal and roadmap revisions and the target lesson again before committing. Use a lease to recover after a crash and bounded retries for transient failures. On failure, send an actionable status to the learner. Related database writes use one transaction and stable request keys. File writes use a deterministic object key and an atomic final publish. Cancel obsolete jobs and unsent reminders once their target state changes.

## 8. App entry points and implementation order

Use Telegram commands and inline buttons. Slow operations send an acknowledgement and then report the result in the originating private chat. Bot callbacks resolve the actor from the Telegram update and verify ownership and revision against the database. Keep messages within Telegram's limit and paginate longer roadmaps and libraries. [Telegram sendMessage](https://core.telegram.org/bots/api#sendmessage)

| Telegram entry point | Typed command and response |
| --- | --- |
| `/start`, `/goal`, chat replies, Confirm | `StartGoal {message}` or `AnswerIntake {draft_id, answer}` → draft fields and focused questions. `ConfirmGoal {goal_id, expected_revision, fields}` → saved goal and planning status or job ID. |
| `/settings`, Archive | `EditGoal {goal_id, expected_revision, patch}` → saved settings or a conflict to resolve. `EditReminderSettings {enabled, local_time}` → learner settings. `ArchiveGoal {goal_id, expected_revision}` → archived goal. |
| `/roadmap`, `/library`, `/progress`, Continue | `GetStudyView {goal_id}` → lessons and prerequisite edges, suggested schedule, library, progress, and next action. `SelectLesson {lesson_id}` → lesson actions when available, or its outstanding prerequisites or material gap. |
| Uploaded file, added URL, Add course material, Add syllabus | `AddResource {goal_id, source, title?, course_material, is_syllabus}` → resource and ingestion job. `source` is a Telegram file reference, a public URL, or a local upload staged through the terminal adapter. `ConfirmCourseOutline {goal_id, sections[]}` can unblock a goal waiting for a syllabus. Open source resolves the URL or sends the authorized original file. |
| Mark studied, Ask tutor | `RecordStudy {lesson_id, chunk_ids[]}` → saved activity. `AskTutor {goal_id, lesson_id?, message}` → job and then cited reply or a clarification or add-material action. |
| Start checkpoint, choice buttons, Submit | `GetCheckpoint {lesson_id}` → current question set or generation job. `ChooseAnswer` saves a pending choice. `SubmitAttempt` returns the score, explanations, and updated progress. |
| Retry, Retry search | `RetryJob {job_id}` → retry status for current work. `RefreshLessonSources {lesson_id}` → a new coverage job with current inputs. |

The `python -m study_assistant cli` entry point stages local files through `BlobStore` and uses `ReadJob {job_id}` to show worker status and the typed result in its local session. Both adapters record tutor activity when they deliver an explanation. Reminder delivery for Telegram learners uses the saved private chat ID.

Implement in this order:

1. Implement the Compose stack, migrations, Telegram and terminal entry points, learner ownership, provider contracts, and goal intake. Save and reload confirmed goals independently of generation. Provide original sample content and typed demo responses for the interview and course goals.
2. Implement the worker, lesson identities, prerequisite validation, scheduling and capacity rules, and chat views for available and blocked lessons. A missing material slot remains actionable in the chat.
3. Add Telegram uploads and links, course outline ingestion, library and resource selection, citation locations, and keyword retrieval. Walk through loading a syllabus and adding a lecture file to fill a gap.
4. Add tutoring and history lookup, checkpoints and scoring, prerequisite unlocks, progress, review scheduling, and Telegram reminders. Walk through the interview goal over two local dates. Confirm that a failed checkpoint leaves its dependents locked while an independent branch stays available, and that a lesson with two prerequisites unlocks only after both pass. Repeat with two Telegram accounts to check isolation.
5. Implement one structured generation adapter and one web search adapter against their published contracts. Enable them once credentials are available and walk through a new topic and a new course file. A local generation adapter can cover new goals before hosted model access. Without live search, the provider uses the installed catalog and learner additions. Add vector retrieval and S3 when needed.

The runnable demo is complete when both example goals work end to end with real persistence and retrieval, and two learners can use the bot independently. The full MVP is complete when those learners can set new goals, get sourced plans, add course files, recover prior sessions with citations, receive chat reminders, and see durable checkpoint results and updated progress. Course-only material gaps and infeasible deadlines each produce an action the learner can take.

## 9. Public implementations reviewed

- LearnSphere AI covers learning analysis, roadmap generation, quizzes, live discovery, and PDF tutoring. It supports the choice of separate task schemas and an explicit sequence for planning and indexing. [LearnSphere AI repository](https://github.com/UtkarshRai14/LearnSphere-AI)
- Course Tutor shows retrieval over uploaded material, Pydantic validation, server-side answer keys, and saved attempts. It informed the checkpoint contract and the syllabus-aware tutor response. [Course Tutor repository](https://github.com/riya0920/course-tutor)
- SkillMap AI links a target role and prior skills to a roadmap backed by a local resource catalog. It informed the keyless discovery fallback and the rule that current learning state is an input to replanning. [SkillMap AI repository](https://github.com/dhatrimanne/skillmap-ai)
