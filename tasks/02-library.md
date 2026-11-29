# 02 Library and retrieval

## Ownership

Implement `library.py` and migration `003_library.sql`. Coordinate the pypdf dependency with the integrator, who owns the manifest and lockfiles. Keep the original migration runner and search integration available. Work in the shared worktree and report the public API.

## Work

- Store learner and goal scoped resources, course membership, origin, status, checksums, and stable chunk citations in PostgreSQL. Support PDF with selectable text, plain text, Markdown, and HTML from public URLs. Store originals in a mounted private volume and return them through the application. Handle limits, unreadable scans, unsupported input, download timeouts, and retryable status. Stage returned files under generated keys. Reusing a URL or file within one goal must preserve course membership and usable citations. Separate learners' inputs and queries.
- Provide ingestion from staged bytes or a URL, with chunks by page or section and locators for PDF and web citations. Implement full text retrieval in PostgreSQL. Prefer previous citation IDs and lesson-linked IDs, then search eligible goal passages. Apply course membership and confirmed topic exclusions to eligible passages. Provide a bounded context for course syllabus headings and content.
- Implement a replaceable web search contract using the existing Tavily settings for live search and original bundled source content for the demo. Discover from allowed concept terms and process selected results through the normal extraction path. Keep downloaded content separate from search snippets. Public URL downloads must use bounded requests, revalidate public destinations on redirects, and reject unsupported formats. Support an injected search and fetch provider for the independent review.
- Keep the MVP path keyword based and use the existing pgvector database. The private volume adapter must have a small `put/get/delete` contract for later S3 use.

## Integration contract

Use Pydantic `Resource`, `Evidence` (at least `chunk_id, resource_id, title, text, locator`), and `SearchResult` models from `library.py`. Propose public signatures early for `Library(conninfo, blob_store, ...)`, registering and ingesting bytes or URLs, listing resources, reading a private file, retrieving scoped evidence, loading evidence by ID, and collecting syllabus excerpts. Expose a bundled catalog path that the integrator can enable without network access. The workflow layer chooses lesson queries, connects model-selected chunk IDs to lessons, and queues work. It supplies IDs, rules, and the course flag. The Telegram and terminal adapters handle input delivery.

## Done when

Two goals can upload the same PDF independently and retrieve their own stable page citations. An uploaded course file is eligible in course-only mode, an outside supplement is excluded, and removing an excluded passage from the candidate set works. Failed extraction is visible and recoverable. A demo query can discover and ingest a bundled source without credentials or network. A retrieved source can be reopened by its owner.
