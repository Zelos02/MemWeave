"""Deterministic comparison of authorized metadata, without repository access."""
from memweave.schemas import RepoState


def verify_anchors(anchors, state: RepoState) -> dict:
    reasons = set()
    complete = bool(anchors)
    hashes = state.file_hashes or {}
    common = set(state.changed_paths) if state.changed_paths is not None else None
    by_commit = state.changes_by_commit or {}
    for anchor in anchors:
        path = anchor.get("rel_path")
        base = anchor.get("commit_sha")
        known = by_commit.get(base, common)
        if path and (path in (state.working_changes or ()) or (known is not None and path in known)):
            reasons.add("path_changed:" + path)
        digest = anchor.get("snippet_hash")
        if path and path in hashes:
            if hashes[path] is None:
                reasons.add("file_missing:" + path)
            elif digest and hashes[path] != digest:
                reasons.add("snippet_changed:" + path)
        if base and state.current_commit and base != state.current_commit and (not path or known is None):
            reasons.add("commit_moved")
        if path:
            complete &= known is not None or bool(digest and path in hashes)
        else:
            complete &= bool(base and state.current_commit)
    return {"needs_reverify": bool(reasons), "reasons": sorted(reasons),
            "verification": "NEEDS_REVERIFY" if reasons else "OK" if complete else "UNKNOWN"}
