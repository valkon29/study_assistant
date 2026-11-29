# MVP developer tasks

Read the [architecture](../architecture.md), [requirements](../requirements.md), and repository [guidance](../AGENTS.md) first. Build on the current aiogram, PydanticAI, psycopg, migration runner, and Tavily integration. Each task owns its named files. Coordinate contract changes with the integrator. The three implementation tasks work in the same dedicated worktree. The integrator owns the application entry points, deployment files, integration, and single pull request.

| Task | Boundary |
| --- | --- |
| [Roadmap, checkpoints, and progress](01-roadmap.md) | Learning state, algorithms, and persistence |
| [Library and retrieval](02-library.md) | Resources, private files, ingestion, web discovery, and search |
| [Structured generation](03-generation.md) | Typed language operations, live adapter, and keyless examples |

The integration uses PostgreSQL and real application commands with a deterministic generation provider and bundled sources. A separate reviewer checks the finished integration, including graph behavior, checkpoint retries, uploaded courses, history, reminders, and learner isolation. Keep production credentials out of development and review.
