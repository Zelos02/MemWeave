# MemWeave for Cursor

From a trusted [MemWeave checkout](../../README_EN.md), run the installer for your platform and choose **4** in `memweave setup`. Select the project you open in Cursor.

## Connect an existing installation

Activate the MemWeave environment. In the target project's root, review the preview and run the second command when ready.

```sh
memweave init . --clients cursor
memweave init . --clients cursor --apply
```

Reload the workspace and enable MemWeave in the MCP settings. Cursor starts the local stdio server on demand. The generated `.cursor/mcp.json` pins the executable and project, so you can open Cursor from your desktop. Keep the checkout and virtual environment in place and the generated file out of Git.

To share the same local history with Codex and Antigravity, use `--clients codex,antigravity,cursor` in both commands. Other servers are preserved. If a registration conflicts, review the existing MemWeave entry before replacing it. Use `--portable` only when the editor can find `memweave-mcp` on its own PATH.

The manual commands above select BM25. The installer recommends local E5 search when the extra and verified files are present. To switch an existing registration, run `memweave model status`, then `memweave setup --project . --clients cursor --preset local-hybrid --replace --apply`. Use `local-fast` for BM25. Omit `--apply` first to review data egress. Reload Cursor after switching.

## Check recall

Ask Cursor to save the demo build target as Coral, then correct it to Jade. In a new conversation in the same project, ask for the current target and its source. Expect Jade. Ask for an `as_of` lookup at the first decision's timestamp to see Coral.

You can also run `memweave decisions --project . --verify` or review the optional [Cursor rule](.cursor/rules/memweave.mdc) before adding it to your workspace.
