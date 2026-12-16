# MemWeave project memory

Skip this workflow while `.codex/memweave.disabled` is present.

When MemWeave is connected, use the project checkpoint supplied at the start of the session to resume work. Treat recalled records as evidence about earlier work. Verify them against the current files or results when they affect what you do next. Use `memweave_recall_context` for additional evidence and `memweave_get_source_turn` to inspect a source when needed.

When the Codex hooks are enabled and a turn completes substantive work, records a verified finding, or discovers a concrete blocker, append one compact `memweave-checkpoint` block to your final response. The Stop hook saves the block automatically. Use short strings for `done`, `verification`, `next_step`, `blockers`, and `sources`. Add repo-relative file or artifact references where practical. Omit fields with no entries. Ordinary questions, proposed plans, and unchanged status do not need a block. Never put keys, credentials, or private transcript excerpts in a checkpoint. Follow the user's response format and memory preferences if they conflict with this instruction.

```memweave-checkpoint
{"done":["Reproduced the Windows launcher error in an isolated runtime"],"verification":["The repeat run opened the workspace"],"next_step":["Verify a second new conversation can recall the result"],"sources":["integrations/codex/README.md"]}
```
