"""Branch-aware event projection for analysis. Handoff and replay use the original rows."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import groupby
from typing import Any

from kohakuterrarium.llm.cost import COST_FIELDS
from kohakuterrarium.session.history.replay import select_live_event_ids
from kohakuterrarium.session.store import SessionStore
from kohakuterrarium.session.store.records.conversation.snapshot import branch_path
from kohakuterrarium.session.vault.io import key_text, read_prefix, read_values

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
    # get_events() flushes the live writer. Preserve the vault's physical key order.
    for key, row in read_prefix(
        store.events, f"{namespace}:e", what="context lens event"
    ):
        if key_text(key).rsplit(":e", 1)[0] == namespace:
            yield row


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


def _read_range(
    store: SessionStore, namespace: str, start: int, stop: int
) -> list[Segment] | None:
    keys = [f"{namespace}:e{seq:06d}" for seq in range(start, stop)]
    rows = read_values(store.events, keys, what="context lens event")
    count = 0

    def stream() -> Iterator[dict]:
        nonlocal count
        for _, row in rows:
            count += 1
            yield row

    segments = list(_segments(stream()))
    return segments if count == len(keys) else None


def summary_tail(
    store: SessionStore,
    namespace: str,
    previous: list[Segment],
    start: int,
    stop: int,
    view: dict[int, int],
    rollup: Row,
) -> list[Segment] | None:
    # Never infer the selected branch from the last physical event alone.
    if not _SUMMARY_WINDOW < stop <= 1_000_000:
        return None
    path = branch_path(store.state.get(f"{namespace}:snapshot_branch"))
    if (
        not path
        or path != [[t, b] for t, b in sorted(view.items())]
        or path[-1][0] != rollup.get("turn_index")
    ):
        return None
    tail = _read_range(store, namespace, max(start, stop - _SUMMARY_WINDOW), stop)
    if tail is None:
        return None
    # Reuse a verified suffix across perf-only updates and same-lineage appends.
    if previous and start >= stop - _SUMMARY_WINDOW:
        prior = previous[-1]
        if not tail:
            tail = [prior]
        elif len(tail) == 1 and _lineage(prior.anchor) == _lineage(tail[0].anchor):
            rows = [*prior.rows, *tail[0].rows][-_SUMMARY_WINDOW:]
            tail = [Segment(prior.anchor, rows)]
    if not tail or branch_path(tail[-1].anchor) != path:
        return None
    rows = tail[-1].rows
    calls = [e for e in rows if event_kind(e) == "token_usage"]
    totals = [e for e in rows if event_kind(e) == "turn_token_usage"]
    # Two calls guarantee a timing reset before the latest call, even without a perf sample.
    if len(calls) < 2 or not totals or token_counts(totals[-1]) != token_counts(rollup):
        return None
    return tail[-1:]


def extend_segments(
    store: SessionStore,
    namespace: str,
    previous: list[Segment],
    start: int,
    stop: int | None,
) -> list[Segment]:
    # Six is a minimum width: e1000000 sorts before e999999. Use vault order there.
    if (
        start >= 0
        and stop is not None
        and start <= stop <= 1_000_000
        and not store._readonly
    ):
        tail = _read_range(store, namespace, start, stop)
        if tail is not None:
            return [*previous, *tail]
    return list(_segments(event_stream(store, namespace)))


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
