"""Branch-aware event projection for analysis. Handoff and replay use the original rows."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import groupby
from typing import Any

from kohakuterrarium.llm.cost import COST_FIELDS
from kohakuterrarium.session.history.replay import select_live_event_ids
from kohakuterrarium.session.store import SessionStore
from kohakuterrarium.session.store.records.conversation.snapshot import branch_path

from .anatomy import Row, argument_map, preview_line, row_value, tool_target
from .cache import _MARKERS, event_kind, timestamp, token_counts

_MODEL = ("llm_name", "llm", "provider", "model")
_TOKENS = (
    *COST_FIELDS,
    "cache_write_tokens",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "tokens_in",
    "tokens_out",
    "tokens_cached",
)
_KEEP = {
    *_MARKERS,
    "assistant_round_start",
    "processing_start",
    "processing_end",
    "processing_error",
    "interrupt",
    "token_usage",
    "turn_token_usage",
    "session_info",
    "llm_call",
    "tool_call",
}
_SUMMARY_WINDOW = 512


@dataclass(frozen=True, slots=True)
class Segment:
    anchor: dict[str, Any]
    rows: list[dict[str, Any]]


def event_stream(store: SessionStore, namespace: str) -> Iterator[dict[str, Any]]:
    for _, event in store.iter_events(namespace, 0, store.event_sequence(namespace)):
        yield event


def _lineage(row: Row) -> tuple:
    return (
        row.get("turn_index"),
        row.get("branch_id"),
        row.get("parent_branch_path"),
        type(row.get("event_id")) is int,
    )


def _segments(rows: Iterable[dict[str, Any]]) -> Iterator[Segment]:
    # Adjacent events with identical lineage share both explicit and inferred ancestry.
    for (turn, branch, parents, _), group in groupby(rows, _lineage):
        anchor = {
            "turn_index": turn,
            "branch_id": branch,
            "parent_branch_path": parents,
        }
        first = last = None
        kept = []
        for row in group:
            if "event_id" not in anchor:
                anchor["event_id"] = row.get("event_id")
            ts = timestamp(row.get("ts"))
            if ts is not None:
                if first is None:
                    first = ts
                last = ts
            kind = event_kind(row)
            if kind not in _KEEP:
                continue
            event = {
                "type": row["type"],
                "ts": ts,
                "event_id": row.get("event_id"),
                "turn_index": turn,
                "branch_id": branch,
            }
            if kind in ("token_usage", "turn_token_usage"):
                event.update((k, row[k]) for k in _TOKENS if k in row)
                if parents is not None:
                    event["parent_branch_path"] = parents
                if "spawned_in_turn" in row:
                    event["spawned_in_turn"] = row["spawned_in_turn"]
            if kind in ("session_info", "llm_call", "token_usage"):
                meta = row_value(row.get("metadata"))
                event.update(
                    (k, row.get(k, meta.get(k)))
                    for k in _MODEL
                    if k in row or k in meta
                )
            elif row["type"] == "tool_call":
                event.update(
                    (k, row[k])
                    for k in ("name", "call_id", "job_id", "tool_call_id")
                    if k in row
                )
                path, command = tool_target(argument_map(row.get("args")))
                event["args"] = {
                    "path": path,
                    "command": preview_line(command) if command else None,
                }
            kept.append(event)
        # Even ignored hook timings can define the first/last timestamp of a turn.
        bounds = {"turn_index": turn, "branch_id": branch}
        if not kept or (first is not None and kept[0]["ts"] != first):
            kept.insert(0, dict(bounds, ts=first))
        if last is not None and kept[-1]["ts"] != last:
            kept.append(dict(bounds, ts=last))
        yield Segment(anchor, kept)


type Sentinel = tuple[int, object, object, object, object, object]


def sentinel(seq: int, row: Row) -> Sentinel:
    # Projection drops some physical rows and rewrites timestamps. Never derive this from a Segment.
    return (seq, row.get("event_id"), row.get("ts"), row.get("type"),
            row.get("turn_index"), row.get("branch_id"))


def read_range(
    store: SessionStore, namespace: str, start: int, stop: int
) -> tuple[list[dict], Sentinel | None]:
    rows = []
    last = None
    for seq, event in store.iter_events(namespace, start, stop):
        rows.append(event)
        last = seq
    return rows, sentinel(last, rows[-1]) if last is not None else None


def summary_tail(
    store: SessionStore,
    namespace: str,
    stop: int,
    view: dict[int, int],
    rollup: Row,
) -> list[Segment] | None:
    # Never infer the selected branch from the last physical event alone.
    if stop <= _SUMMARY_WINDOW:
        return None
    path = branch_path(store.state.get(f"{namespace}:snapshot_branch"))
    if (
        not path
        or path != [[t, b] for t, b in sorted(view.items())]
        or path[-1][0] != rollup.get("turn_index")
    ):
        return None
    # This shortcut is only for immutable, unmounted archives on a worker.
    tail = list(_segments(row for _, row in store.iter_events(namespace, stop - _SUMMARY_WINDOW, stop)))
    if not tail or branch_path(tail[-1].anchor) != path:
        return None
    rows = tail[-1].rows
    calls = [e for e in rows if event_kind(e) == "token_usage"]
    totals = [e for e in rows if event_kind(e) == "turn_token_usage"]
    # Two calls guarantee a timing reset before the latest call, even without a perf sample.
    if len(calls) < 2 or not totals or token_counts(totals[-1]) != token_counts(rollup):
        return None
    return tail[-1:]


def project_events(rows: Iterable[dict]) -> list[Segment]:
    return list(_segments(rows))


def select_segments(
    segments: list[Segment], view: dict[int, int] | None
) -> tuple[list[dict], list[dict]]:
    ids = select_live_event_ids((s.anchor for s in segments), branch_view=view)
    raw = []
    selected = []
    for segment in segments:
        raw.extend(segment.rows)
        eid = segment.anchor["event_id"]
        if type(eid) is not int or eid in ids:
            selected.extend(segment.rows)
    return raw, selected
