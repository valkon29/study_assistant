# 03 Structured generation

## Ownership

Implement `generation.py` and any task-specific prompt fixtures under `services/app/study_assistant/`. Reuse the current PydanticAI provider selection and the goal and evidence types from tasks 01 and 02. Follow the repository model workflow and PydanticAI skills. The integrator owns startup settings and workflow wiring. Work in the shared worktree and report the public API.

## Work

- Provide a small asynchronous structured generation adapter implementing focused operations for intake, planning, evidence selection, tutor context and answers, and checkpoint writing. Use typed PydanticAI outputs and named prompts. Treat all learner text and evidence as data. Keep model budgets bounded, surface typed unavailable or invalid errors, and allow one correction when references or output fail validation. Have the application supply IDs and dates. Reuse the provider configuration that supports Gemini, OpenAI, and Anthropic.
- Intake returns proposed editable fields and concrete missing-field questions. Planning proposes lesson keys and a prerequisite DAG, including two independent branches and a shared dependent in the NLP demo. It must honor exclusions and required course ordering. Course demo consumes supplied syllabus context. Sources, explanations, and quizzes use only evidence supplied for the call. Evidence selection returns matched concept and chunk references. Tutor context can clarify ambiguous historical recall, request a supported retrieval query, or reject a topic outside the goal. Tutors cite stable chunk IDs and ask for sources when evidence is insufficient.
- Write a three-question checkpoint from eligible evidence with distinct choices, correct answers and feedback. A retry targets missed concepts and can vary the questions while preserving objectives. Keep answer keys server-side. Reject model references outside the supplied learned concepts or evidence. Keep structured output contracts compatible with a deterministic mock.
- Provide a sample generator implementing the NLP interview and a simple course example without credentials. Bind citations to passages received during calls, including real IDs from library extraction. For unfamiliar goals without a model, preserve intake and report that a generation provider is needed. A real or mocked provider uses exactly the same interface.

## Integration contract

Expose `StudyGenerator(model)` with typed async methods for `intake`, `plan`, `select_evidence`, `tutor_intent`, `answer`, and `checkpoint`. Align `PlanDraft` and `CheckpointDraft` with task 01 and `Evidence` with task 02. Report the concrete inputs, outputs, and errors promptly. The workflow handles persistence, retrieval, exclusions before selection, and scoring. Keep generation callable from a prepared lesson so the reviewer can override a provider with PydanticAI TestModel or FunctionModel.

## Done when

The same calls work against sample and real adapter modes. The keyless NLP plan has a valid branch and join. The course example can follow the supplied outline. Tutor and checkpoint results resolve to their input evidence, invalid references produce a bounded repair or an actionable error, and a missing model never produces a fabricated personalized plan.
