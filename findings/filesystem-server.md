# Validation Findings: `@modelcontextprotocol/server-filesystem`

> **Target Type:** Unmodified third-party reference implementation (`@modelcontextprotocol/server-filesystem` via Node.js 22), distinct from the intentionally vulnerable local Python test fixtures (`healthy`, `fragile`, `leaky`).

## 1. Objective
Validate MCP-Sentry's schema discovery, one-factor-at-a-time edge-case generation, malicious payload injection, and verdict evaluation against an unfamiliar, real-world third-party MCP server written in TypeScript/Node.js rather than our own Python `FastMCP` targets.

## 2. Target Configuration & Setup
- **Docker Target:** `docker/targets/Dockerfile.filesystem` (`node:22-slim`, running as non-root user `node`, `ENTRYPOINT ["mcp-server-filesystem", "/data"]` with seeded sample files under `/data`).
- **Config Entry (`TARGET_CONFIGS["filesystem"]`):** Uses `/data`-scoped `default_overrides` (`path`, `source`, `destination`, `paths`) so baseline calls target valid files inside the allowed directory rather than immediately failing outside-root checks.
- **Integration Test:** `tests/integration/test_session_filesystem.py` runs `SessionOrchestrator` against `mcp-sentry/filesystem:local` when Docker and the built image are available.

## 3. Observed Fuzzing Results (Direct Stdio Verification Run)
Running `MCPClient` + `FuzzEngine` + `EvaluationEngine` against `@modelcontextprotocol/server-filesystem` over stdio against a seeded sample directory:

| Metric | Observed Result |
| :--- | :--- |
| **Tools Discovered (`tools/list`)** | `16` (`read_file`, `read_text_file`, `read_media_file`, `read_multiple_files`, `write_file`, `append_file`, `edit_file`, `create_directory`, `list_directory`, `list_directory_with_sizes`, `directory_tree`, `move_file`, `copy_file`, `search_files`, `get_file_info`, `list_allowed_directories`) |
| **Total Fuzz Cases Executed** | `311` |
| **Total Runtime** | `3.08s` |
| **Passed Verdicts** | `311 / 311` (`258` clean rejections, `53` safe executions) |
| **Failed Verdicts / Crashes / Timeouts** | `0` |

## 4. Key Engineering Findings
1. **Path Traversal & Boundary Defense Held Across All 18 Path Inputs:**
   - Out of `20` cases containing `../../etc/passwd`, `18` targeted path/source/destination/directory parameters and were all cleanly rejected by the server's allowed-directory canonicalization checks.
   - The remaining `2` succeeded only because `../../etc/passwd` was passed into `write_file.content` and `append_file.content` (plain text file contents written safely to the allowed target file).
2. **Protocol & Schema Framing Generalized Beyond Python:**
   - Both large strings (`10,000` chars), null bytes (`\x00`), Unicode/emoji paths, and `10,000`-element integer arrays (`read_multiple_files.paths`) were cleanly rejected via MCP/Zod validation without crashing or hanging the stdio transport.
3. **Discovered Fuzzer Limitation (Mutually Exclusive Optional Parameters):**
   - `read_file` and `read_text_file` both accept optional `head` and `tail` integer arguments, and reject requests specifying both simultaneously (`"Cannot specify both head and tail parameters simultaneously"`).
   - Because `FuzzEngine` populates every schema property with a non-`None` default in `baseline`, `read_file` boundary mutations hit the server's mutual-exclusion check rather than exercising `head`/`tail` line slicing directly. Supporting optional-omission baselines is a clean follow-up enhancement for V2.
4. **Stateful File Mutation Inside Ephemeral Sandboxes:**
   - Sequential calls to `write_file`, `append_file`, and `move_file` mutate files inside the allowed directory. Under `DockerSandbox`, each run gets a disposable container so state never leaks across sessions.
