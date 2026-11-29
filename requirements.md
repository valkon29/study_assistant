# Study Assistant MVP requirements

## What this work should deliver

Prepare the implementation plan for a study assistant that takes a learning goal and turns it into a roadmap, a library of study material, and a sequence of study sessions with checkpoints. The app logic should be able to run while external APIs are unavailable and accept real providers later. This task covers planning. Automated software tests are outside the requested implementation scope. Checkpoint questions are a product feature.

The README calls for text materials, multiple choice checkpoints with explanations, plan adjustments after checkpoint results, and reminders about deadlines. For the MVP, a Telegram bot runs locally on the owner's MacBook and serves several learners. Each learner has separate goals, files, and progress. Use one active goal per learner as the initial limit. Use MCP when a provider needs it, such as an MCP-only search service.

## Functional requirements

- Ask the learner targeted questions about what they want to learn, why, what they already know, their deadline, and the time they can spend. Capture explicit topic exclusions and preferences about which materials to use.
- Generate a roadmap as a directed acyclic graph of lessons. Record which lessons are prerequisites for each dependent lesson. Unlock a lesson after the learner passes all of its prerequisites. Allow independent branches to be studied in either order. Use the graph to build a schedule that fits the time budget and surface conflicts when the requested scope will not fit.
- Find websites and PDFs for the roadmap, keep them in a goal library, and link them to the lessons they support. Explain how an S3 compatible storage option would fit.
- Let the learner upload PDFs and add other resources. Support a learner who wants the assistant to follow the structure and materials of a particular course.
- Use the current lesson, the roadmap, the goal rules, and saved study history when tutoring. Ground explanations in retrievable source material and show citations.
- Remember checkpoints, answers, completion, and progress across sessions. On the next day, recover what the learner actually studied and explain a concept from that session.
- Persist learning rules with the goal. Apply them during roadmap generation, resource selection, lessons, and checkpoint generation. Let the learner update the rules deliberately.
- Define the app's main objects, including roadmap, lesson, progress, and resource. Define typed inputs and outputs for each agent or model step, where app state is stored, which containers run, and how retrieval and indexing work.
- Examine comparable public projects and use their relevant design choices to inform the plan. Review the draft using a subagent for contradictions, scenario coverage, and unnecessary complexity.

## Working examples

### Turn a broad topic into a workable goal

Learner: “I want to get ready for an NLP interview.”

Possible follow-up questions: “When is the interview?”, “What is the role and seniority?”, “What can you already explain or implement?”, “How many hours can you spend each week?”, “Are there topics you want to skip?”, and “Do you want to follow any specific course or documents?”

Illustrative answers: “I have four weeks and six hours a week. I know Python and basic machine learning. I want to explain attention, embeddings, retrieval, and language model evaluation in an applied NLP interview. Skip older topics such as HMMs and CRFs.” The specific topics and hours are examples supplied for the plan. The learner should receive a roadmap and library consistent with their answers.

For a lesson on evaluating retrieval quality, the learner first needs dense retrieval and basic ranking metrics. Those prerequisites can be studied in either order. Passing one unlocks any lesson that needs only that prerequisite. The evaluation lesson unlocks when both pass.

### Follow the learner's course

The learner sends a syllabus and lecture PDFs in a private Telegram chat and asks to study the course. The roadmap should follow the course order and track lessons against the documents. If the learner explicitly says “never use anything outside the course,” save that rule, use the supplied materials, and identify missing coverage. Otherwise, the tutor may find and identify outside sources that fill gaps.

### Resume across days

Yesterday the learner studied attention masking and answered a checkpoint. Today they ask, “Can you explain the concept we covered yesterday again?” The tutor retrieves the prior study session and its lesson, checks the matching materials, and explains the concept with citations. If several concepts fit, the tutor asks which one.

### Respect a study rule

The learner excludes older NLP concepts while preparing for the interview. The app keeps those exclusions with the goal so that later resource searches, study sessions, and plan changes continue to honor them.

### Use the same bot with several learners

Two learners message the Telegram bot from different accounts. Each gets their own roadmap, uploaded files, checkpoints, study history, and reminders. The bot uses the Telegram account identity to find the correct learner and sends deadline reminders in that learner's chat. The MacBook runs the bot, worker, and database locally.

## Decisions for the architecture plan

- Which goal questions require answers, and when can the assistant propose a default?
- Which components, containers, and data stores are needed for the first release?
- How do the model steps exchange typed data, and how does the app decide what to save?
- How are websites and PDFs discovered, uploaded, indexed, retrieved, and cited?
- How does the roadmap validate prerequisites, schedule independent branches, and react to checkpoint results or changes to goal rules?
- Which providers are replaceable, and what will the app do while live providers are unavailable?
