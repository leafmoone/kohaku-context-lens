import asyncio
import re
from collections.abc import Callable, Coroutine, Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from typing import Any
from weakref import ref

from kohakuterrarium.core.compact.manager import CompactConfig
from kohakuterrarium.core.token_ledger import TokenLedger, context_window
from kohakuterrarium.session.conversation.chosen import (
    branch_view_state_key,
    live_branch_path,
    normalize_branch_view,
)
from kohakuterrarium.session.history.replay import (
    replay_conversation,
    select_live_event_ids,
)
from kohakuterrarium.session.store import SessionStore
from kohakuterrarium.session.store.events.discovery import discover_agents
from kohakuterrarium.session.vault.io import (
    key_text,
    read_values,
    scan_keys,
)
from kohakuterrarium.studio.persistence.viewer.paths import (
    normalize_session_stem,
    pick_canonical_per_session,
)
from kohakuterrarium.studio.sessions.registry import get_session_meta, get_session_store
from kohakuterrarium.terrarium import LocalTerrariumService, TerrariumService
from kohakuterrarium.terrarium.creature.host import Creature
from kohakuterrarium.terrarium.creature.naming import record_key

from .anatomy import (
    Row,
    analyze_messages,
    cost_summary,
    risk_flags,
    row_value,
    signature_fragile,
    text_value,
    turn_index,
)
from .cache import (
    cache_reading,
    event_kind,
    hit_rate,
    timestamp,
    token_counts,
    usage_summary,
)
from .event_projection import (
    Segment,
    Sentinel,
    event_stream,
    project_events,
    read_range,
    select_segments,
    sentinel,
    summary_tail,
)
from .handoff import Peer, packet
from .models import (
    Analysis,
    Anatomy,
    Basis,
    CacheTurn,
    Context,
    CostSummary,
    CreatureSummary,
    CreatureTarget,
    HandoffResult,
    PerfMetrics,
    Target,
    Targets,
)
from .perf import ensure_perf_taps, latest_live_sample, metrics, perf_key


@dataclass(frozen=True, slots=True)
class Usage:
    last_prompt: int | None
    hit_rate: float | None
    events: list[dict[str, Any]]
    cache_turns: list[CacheTurn]
    llm_name: str | None
    perf: PerfMetrics
    branch_selected: bool
    cost_summary: CostSummary | None


_CONTEXT_SELECTOR = re.compile(
    r"(?:@|,)context\s*=\s*([1-9][0-9]{0,8})\s*([km])(?=,|\s|$)", re.IGNORECASE
)
_NO_USAGE = Usage(None, None, [], [], None, metrics(None, None, 0, 0), False, None)
type AnalysisRow = tuple[CreatureTarget, Context, Anatomy, Usage]


class TargetNotFound(LookupError):
    pass


class InvalidTarget(ValueError):
    pass


class RemoteLiveUnsupported(RuntimeError):
    pass


def local_members(service: LocalTerrariumService, session_id: str) -> list[Creature]:
    try:
        graph = service.engine.get_graph(session_id)
    except KeyError as exc:
        raise TargetNotFound("Live session not found") from exc
    members = [service.engine.get_creature(cid) for cid in sorted(graph.creature_ids)]
    # Match the Studio graph's privileged-root ordering; otherwise use the first member.
    return sorted(
        members,
        key=lambda c: (
            not c.is_privileged,
            c.creature_id != "root",
            c.name != "root",
            c.creature_id,
        ),
    )


def live_target(creature: Creature, is_root: bool) -> CreatureTarget:
    agent = creature.agent
    return {
        "creature_id": creature.creature_id,
        "agent": record_key(creature),
        "is_root": is_root,
        "llm_name": agent.llm_identifier()
        or text_value(getattr(agent.llm, "model", None)),
    }


def normalized_saved_path(session_dir: Path, saved_name: str) -> Path:
    if saved_name in ("", ".", "..") or any(
        char in saved_name for char in '/\\:*?[]<>|"\x00'
    ):
        raise InvalidTarget("saved_name must be a session stem, not a path")
    for name, path in scoped_saved_paths(session_dir):
        if name == saved_name and path.is_file():
            return path
    raise TargetNotFound("Saved session not found")


def is_kohakutr(path: Path) -> bool:
    return re.fullmatch(r".+\.kohakutr(?:[.-]v[0-9]+)?", path.name) is not None


def scoped_saved_paths(session_dir: Path) -> Iterator[tuple[str, Path]]:
    base = session_dir.resolve()
    for path in pick_canonical_per_session(session_dir):
        if is_kohakutr(path):
            resolved = path.resolve()
            if resolved.is_relative_to(base):
                yield normalize_session_stem(path), resolved


def saved_candidates(session_dir: Path) -> list[tuple[str, Path, float, int, int, int]]:
    candidates = []
    for name, path in scoped_saved_paths(session_dir):
        info = path.stat()
        if S_ISREG(info.st_mode):
            candidates.append(
                (name, path, info.st_mtime, info.st_size, info.st_mtime_ns, info.st_ino)
            )
    return sorted(candidates, key=lambda row: (-row[2], row[0]))[:50]


def attached_stores(service: TerrariumService) -> dict[Path, SessionStore]:
    if not isinstance(service, LocalTerrariumService):
        return {}
    stores: dict[Path, SessionStore] = {}
    for creature in service.engine.list_creatures():
        store = creature.agent.session_store
        if store is not None and not store._closed:
            stores[Path(store.path).resolve()] = store
    return stores


def read_saved[T](path: Path, reader: Callable[[SessionStore], T]) -> T:
    with closing(SessionStore.open_readonly(path)) as store:
        return reader(store)


def saved_agents(store: SessionStore) -> list[str]:
    # Avoid load_meta(): it discovers event namespaces through a flush-capable read.
    names = [
        name
        for name in (store.meta.get("agents") or [])
        if isinstance(name, str) and name
    ]
    names = store.joined.agents(names)
    if len(names) == 1:
        return names
    # SessionStore already restored these namespaces from the physical event keys.
    discovered = (
        [name for name in names if store.event_sequence(name)]
        if names else discover_agents(map(key_text, scan_keys(store.events)))
    )
    stored = list(map(key_text, scan_keys(store.conversation)))
    members = saved_members(store)
    if not names:
        names = store.joined.agents(discovered + stored)
    else:
        active = set(discovered) | members.keys()
        nonempty = [
            name
            for name in names
            if name in active
            or positive_int(store.load_token_usage(name).get("last_prompt_tokens"))
            is not None
            or (name in stored and store.load_conversation(name))
        ]
        names = nonempty or names
    order = {name: i for i, name in enumerate(names)}
    return sorted(
        names,
        key=lambda name: (
            not bool(members.get(name, {}).get("is_privileged")),
            members.get(name, {}).get("creature_id") != "root",
            name != "root",
            order[name],
        ),
    )


@lru_cache(maxsize=256)
def _cached_saved_agents(path: Path, mtime_ns: int, size: int, inode: int) -> tuple[str, ...]:
    return tuple(read_saved(path, saved_agents))


async def list_targets(service: TerrariumService, session_dir: Path) -> Targets:
    targets: Targets = {"live_sessions": [], "saved_sessions": []}
    if isinstance(service, LocalTerrariumService):
        ensure_perf_taps(service)
        for graph in service.engine.list_graphs():
            sid = graph.graph_id
            members = local_members(service, sid)
            if members:
                targets["live_sessions"].append(
                    {
                        "session_id": sid,
                        "label": get_session_meta(service, sid).get("name") or sid,
                        "creatures": [
                            live_target(c, i == 0) for i, c in enumerate(members)
                        ],
                    }
                )
    attached = attached_stores(service)
    for name, path, mtime, size, mtime_ns, inode in await asyncio.to_thread(
        saved_candidates, session_dir
    ):
        store = attached.get(path)
        agents = (
            await store.run(saved_agents, store)
            if store is not None
            else list(
                await asyncio.to_thread(_cached_saved_agents, path, mtime_ns, size, inode)
            )
        )
        targets["saved_sessions"].append(
            {
                "saved_name": name,
                "updated_at": mtime,
                "size_bytes": size,
                "agents": agents,
            }
        )
    return targets


def positive_int(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def context_override(llm_name: str | None) -> int | None:
    match = _CONTEXT_SELECTOR.search(llm_name or "")
    if match is None:
        return None
    return int(match[1]) * (1_000 if match[2].lower() == "k" else 1_000_000)


def event_rows(store: SessionStore, namespace: str) -> list[dict[str, Any]]:
    return list(event_stream(store, namespace))


def selected_events(
    events: list[dict[str, Any]], branch_view: dict[int, int] | None
) -> list[dict[str, Any]]:
    ids = select_live_event_ids(events, branch_view=branch_view)
    return [
        row
        for row in events
        if type(row.get("event_id")) is not int or row["event_id"] in ids
    ]


def recorded_model(events: Sequence[Row]) -> str | None:
    for row in reversed(events):
        if event_kind(row) not in ("session_info", "llm_call", "token_usage"):
            continue
        fields = {**row_value(row.get("metadata")), **row}
        if name := text_value(fields.get("llm_name") or fields.get("llm")):
            return name
        if model := text_value(fields.get("model")):
            provider = text_value(fields.get("provider"))
            return f"{provider}/{model}" if provider and "/" not in model else model
    return None


def stored_branch_view(store: SessionStore, namespace: str) -> dict[int, int] | None:
    return normalize_branch_view(store.state.get(branch_view_state_key(namespace)))


@dataclass(frozen=True, slots=True)
class _Projection:
    cursor: int = 0
    maximum: int = -1
    last: Sentinel | None = None
    segments: list[Segment] = field(default_factory=list)


@dataclass(slots=True)
class _EventIndex:
    lock: Lock = field(default_factory=Lock)
    head: _Projection = field(default_factory=_Projection)
    revision: tuple = ()
    results: dict[bool, Usage] = field(default_factory=dict)


@lru_cache(maxsize=64)
def _event_index(owner: object, namespace: str) -> _EventIndex:
    return _EventIndex()


type FileVersion = tuple[Path, int, int, int]


def _file_version(path: Path) -> FileVersion:
    info = path.stat()
    return path, info.st_mtime_ns, info.st_size, info.st_ino


@dataclass(frozen=True, slots=True)
class _UsageInput:
    start: int
    stop: int
    maximum: int
    view: dict[int, int] | None
    state: Row
    rollups: list[dict]
    perf: list[dict]


def _read_usage(
    store: SessionStore, namespace: str, previous: _Projection, branch_view: dict[int, int] | None
) -> _UsageInput:
    stop = store.event_sequence(namespace)
    maximum = store.max_event_id(namespace)
    start = previous.cursor
    if stop < start or maximum < previous.maximum:
        start = 0
    elif start and stop > start:
        # Only a growing namespace pays for a single physical predecessor check.
        last = previous.last
        prior = next(store.iter_events(namespace, last[0], last[0] + 1), None) if last else None
        if prior is None or sentinel(*prior) != last:
            start = 0
    return _UsageInput(
        start, stop, maximum, stored_branch_view(store, namespace) or branch_view,
        store.load_token_usage(namespace), store.list_turn_rollups(namespace),
        store.state.get(perf_key(namespace), []),
    )


def _publish_projection(
    index: _EventIndex, previous: _Projection, data: _UsageInput,
    tail: list[Segment], last: Sentinel | None,
) -> _Projection:
    # Publish the physical cursor before the expensive summary. Other readers
    # can now use the new tail even while a different target is being priced.
    head = _Projection() if not data.start and previous.cursor else previous
    if last is not None:
        head = _Projection(last[0] + 1, data.maximum, last, [*head.segments, *tail])
    elif data.maximum != head.maximum:
        head = replace(head, maximum=data.maximum)
    with index.lock:
        if index.head is previous:
            if head.segments is not previous.segments:
                index.results.clear()
            index.head = head
    return head


def _project_usage(
    index: _EventIndex, head: _Projection, data: _UsageInput, detail: bool, model: str | None,
) -> Usage:
    # The store never takes this lock. A late result belongs to its reader only.
    revision = (data.view, data.state, data.rollups, data.perf, model)
    with index.lock:
        if index.head.segments is head.segments and index.revision == revision and detail in index.results:
            return index.results[detail]
        raw, events = select_segments(head.segments, data.view)
        result = _usage(raw, events, bool(data.view), detail, data.state, data.rollups,
                        {row['event_id']: row for row in data.perf}, model)
        if index.head is head:
            if index.revision != revision:
                index.results.clear()
                index.revision = revision
            index.results[detail] = result
        return result


_IN_FLIGHT: dict[tuple, asyncio.Task] = {}


async def _share[T](key: tuple, start: Callable[[], Coroutine[None, None, T]]) -> T:
    # Only concurrent readers share work. Cancellation of a waiter must not cancel its peers.
    key = (asyncio.get_running_loop(), *key)
    task = _IN_FLIGHT.get(key)
    if task is None:
        async def run() -> T:
            try:
                return await start()
            finally:
                _IN_FLIGHT.pop(key, None)

        task = _IN_FLIGHT[key] = asyncio.create_task(run())
    return await asyncio.shield(task)


async def _read_projection(
    store: SessionStore, namespace: str, index: _EventIndex, branch_view: dict[int, int] | None
) -> tuple[_UsageInput, _Projection]:
    previous = index.head
    data = await store.run(_read_usage, store, namespace, previous, branch_view)
    tail: list[Segment] = []
    last = None
    # Bound the duration of cold reads on a live writer. No lazy vault rows escape.
    for start in range(data.start, data.stop, 256):
        rows, mark = await store.run(read_range, store, namespace, start, min(start + 256, data.stop))
        if rows:
            last = mark
            tail.extend(await asyncio.to_thread(project_events, rows))
    head = await asyncio.to_thread(_publish_projection, index, previous, data, tail, last)
    return data, head


async def _attached_usage(
    store: SessionStore, namespace: str, detail: bool, branch_view: dict[int, int] | None,
    model: str | None,
) -> Usage:
    index = _event_index(ref(store), namespace)
    data, head = await _share(
        ('read', store, namespace, tuple((branch_view or {}).items())),
        lambda: _read_projection(store, namespace, index, branch_view),
    )
    return await asyncio.to_thread(_project_usage, index, head, data, detail, model)


def _indexed_usage(
    store: SessionStore, namespace: str, detail: bool, branch_view: dict[int, int] | None,
    configured_model: str | None,
) -> Usage:
    # The unmounted archive reader already runs in a worker.
    owner = _file_version(Path(store.path)) if store._readonly else ref(store)
    index = _event_index(owner, namespace)
    previous = index.head
    data = _read_usage(store, namespace, previous, branch_view)
    if store._readonly and not detail and configured_model and not data.start and data.view and data.rollups:
        suffix = summary_tail(store, namespace, data.stop, data.view, data.rollups[-1])
        if suffix:
            rows = suffix[0].rows
            return _usage(rows, rows, True, False, data.state, data.rollups,
                          {row['event_id']: row for row in data.perf}, configured_model)
    # Keep archival reads streaming: full tool outputs can dwarf their projection.
    def stream() -> Iterator[dict]:
        nonlocal last
        for seq, row in store.iter_events(namespace, data.start, data.stop):
            last = sentinel(seq, row)
            yield row

    last = None
    segments = project_events(stream())
    head = _publish_projection(index, previous, data, segments, last)
    return _project_usage(index, head, data, detail, configured_model)


def _usage(
    raw_events: list[dict],
    events: list[dict],
    branch_selected: bool,
    detail: bool,
    state: Row,
    rollups: list[dict],
    samples: dict[int, Row],
    configured_model: str | None,
) -> Usage:
    last_prompt = positive_int(state.get("last_prompt_tokens"))
    latest_call = next(
        (row for row in reversed(events) if event_kind(row) == "token_usage"), {}
    )
    if branch_selected or "last_prompt_tokens" not in state:
        last_prompt = positive_int(
            latest_call.get("prompt_tokens", latest_call.get("tokens_in"))
        )
    # KT rollups share one key per turn. A newer sibling total invalidates that row on this branch.
    chosen_ids = {row.get("event_id") for row in events}
    latest_totals = {
        turn_index(row): row.get("event_id")
        for row in raw_events
        if event_kind(row) == "turn_token_usage"
    }
    sibling_turns = {
        turn_index(row)
        for row in raw_events
        if event_kind(row) == "token_usage" and row.get("event_id") not in chosen_ids
    }
    comparable = [
        row
        for row in rollups
        if (
            turn_index(row) not in sibling_turns
            and turn_index(row) not in latest_totals
        )
        or (
            turn_index(row) in latest_totals
            and latest_totals[turn_index(row)] in chosen_ids
        )
    ]
    model = recorded_model(events)
    costs = None
    if detail:
        series, perf = cache_reading(comparable, events, samples)
        totals: dict[int, Row] = {}
        calls: dict[int, list[tuple[Row, str]]] = {}
        selector = configured_model or model or ''
        trigger = 1 if not comparable and not any(turn_index(e) for e in events) else 0
        for event in events:
            kind = event_kind(event)
            if kind in ('session_info', 'llm_call', 'token_usage'):
                selector = recorded_model([event]) or selector
            index = turn_index(event) or trigger
            if kind == 'turn_token_usage':
                totals[index] = event
                if trigger:
                    trigger += 1
            elif kind == 'token_usage':
                calls.setdefault(index, []).append((event, selector))
        totals.update((row['turn_index'], row) for row in comparable if row.get('cost_usd') is not None)
        series, costs = cost_summary(series, totals, calls, state, branch_selected, selector)
        ratio = (
            series[-1]["hit_rate"]
            if series
            else hit_rate(*token_counts(latest_call)[:2])
        )
    else:
        series = []
        ratio, perf = usage_summary(comparable, events, samples)
    if branch_selected and not latest_call:
        last_prompt = positive_int(
            token_counts(
                next(
                    (
                        row
                        for row in reversed(events)
                        if event_kind(row) == "turn_token_usage"
                    ),
                    comparable[-1] if comparable else {},
                )
            )[0]
        )
    return Usage(
        last_prompt,
        ratio,
        events,
        series,
        model,
        perf,
        branch_selected,
        costs,
    )


def make_context(
    llm_name: str | None,
    window: int | None,
    compact_at: int | None,
    enabled: bool | None,
    usage: Usage,
) -> Context:
    return {
        "llm_name": llm_name,
        "last_prompt_tokens": usage.last_prompt,
        "max_context_tokens": window or context_override(llm_name),
        "compact_at_tokens": compact_at if enabled is not False else None,
        "compact_enabled": enabled,
        "cache_hit_rate": usage.hit_rate,
        "signature_fragile": signature_fragile(llm_name, enabled),
        "last_duration_ms": usage.perf["duration_ms"],
        "last_ttft_ms": usage.perf["ttft_ms"],
        "last_prefill_tps": usage.perf["prefill_tps"],
        "last_decode_tps": usage.perf["decode_tps"],
        "last_e2e_tps": usage.perf["e2e_tps"],
    }


def summary_for(
    target: CreatureTarget, context: Context, anatomy: Anatomy
) -> CreatureSummary:
    return {
        **context,
        "creature_id": target["creature_id"],
        "agent": target["agent"],
        "is_root": target["is_root"],
        "estimated_tokens": anatomy["estimated_tokens"],
    }


def result_for(
    target: Target,
    index: int,
    rows: list[AnalysisRow],
) -> Analysis:
    _, context, anatomy, usage = rows[index]
    return {
        "target": target,
        "creatures": [
            summary_for(creature, context, anatomy)
            for creature, context, anatomy, _ in rows
        ],
        "context": context,
        "anatomy": anatomy,
        "cache_turns": usage.cache_turns,
        "cost_summary": usage.cost_summary,
        "risk_flags": risk_flags(context, anatomy["estimated_tokens"]),
    }


async def live_row(
    service: LocalTerrariumService,
    creature: Creature,
    is_root: bool,
    selected: bool,
) -> AnalysisRow:
    agent = creature.agent
    target = live_target(creature, is_root)
    snapshot = agent.capture_context()
    window, compact_at = context_window(agent)
    config = getattr(agent.compact_manager, "config", None)
    enabled = config.enabled if config is not None else None
    # Reading the existing ledger avoids token_snapshot(), which can seed or create it.
    ledger = getattr(agent, "_token_ledger", None)
    known_ledger = (
        ledger if isinstance(ledger, TokenLedger) and ledger._context_known else None
    )
    live_prompt = (
        positive_int(known_ledger.context_tokens) if known_ledger is not None else None
    )
    store = live_store(service, creature)
    usage = (
        await _attached_usage(
            store,
            target["agent"],
            selected,
            live_branch_path(agent),
            target["llm_name"],
        )
        if store is not None
        else _NO_USAGE
    )
    if (
        not usage.events
        and (sample := latest_live_sample(agent, store, target["agent"])) is not None
    ):
        usage = replace(usage, perf=sample)
    if known_ledger is not None and not usage.branch_selected:
        usage = replace(usage, last_prompt=live_prompt)
    context = make_context(
        target["llm_name"],
        getattr(agent.llm, "_profile_max_context", None)
        or context_override(target["llm_name"])
        or window
        or None,
        compact_at or None,
        enabled,
        usage,
    )
    anatomy = await asyncio.to_thread(
        lambda: analyze_messages(snapshot.messages, "live_context", usage.events, selected)
    )
    return target, context, anatomy, usage


def live_store(
    service: LocalTerrariumService, creature: Creature
) -> SessionStore | None:
    store = creature.agent.session_store
    if store is None or store._closed:
        store = get_session_store(service, creature.graph_id)
    return store if store is not None and not store._closed else None


def select_live(
    service: TerrariumService,
    session_id: str,
    creature_id: str | None,
) -> tuple[LocalTerrariumService, list[Creature], int]:
    if not isinstance(service, LocalTerrariumService):
        raise RemoteLiveUnsupported("Live analysis requires a local creature store")
    creatures = local_members(service, session_id)
    if not creatures:
        raise TargetNotFound("Live session has no creatures")
    index = 0
    if creature_id not in (None, "", "root"):
        index = next(
            (i for i, c in enumerate(creatures) if c.creature_id == creature_id), -1
        )
        if index < 0:
            index = next(
                (i for i, c in enumerate(creatures) if c.name == creature_id), -1
            )
        if index < 0:
            raise TargetNotFound("Creature not found in this live session")
    return service, creatures, index


def live_ref(session_id: str, member: Creature) -> Target:
    return {
        "source": "live",
        "session_id": session_id,
        "creature_id": member.creature_id,
        "saved_name": None,
        "agent": record_key(member),
    }


async def analyze_live(
    service: TerrariumService,
    session_id: str,
    creature_id: str | None,
) -> Analysis:
    service, creatures, index = select_live(service, session_id, creature_id)
    async def analyze() -> Analysis:
        ensure_perf_taps(service)
        rows = await asyncio.gather(
            *(
                live_row(service, creature, i == 0, i == index)
                for i, creature in enumerate(creatures)
            )
        )
        return result_for(live_ref(session_id, creatures[index]), index, list(rows))

    return await _share(('live', id(service.engine), session_id, id(creatures[index])), analyze)


def saved_row(
    store: SessionStore,
    agent: str,
    member: dict[str, Any],
    is_root: bool,
    selected: bool,
) -> AnalysisRow:
    config = row_value(member.get("config_snapshot"))
    snapshot = store.load_conversation(agent)
    model = config_model(config)
    usage = _indexed_usage(store, agent, selected, None, model)
    replay = handoff_events(store, agent, {}) if snapshot is None else []
    return _saved_row(agent, member, is_root, selected, usage, snapshot, replay)


def _saved_row(
    agent: str, member: dict, is_root: bool, selected: bool, usage: Usage,
    snapshot: list[dict] | None, replay: list[dict],
) -> AnalysisRow:
    config = row_value(member.get('config_snapshot'))
    model = config_model(config)
    basis: Basis = "saved_snapshot"
    if snapshot is None:
        snapshot = replay_conversation(replay, include_metadata=True)
        basis = "event_replay"
    llm_name = model or usage.llm_name
    compact = row_value(config.get("compact"))
    enabled = compact.get("enabled")
    compact_max = positive_int(compact.get("max_tokens"))
    threshold = compact.get("threshold", CompactConfig.threshold)
    compact_at = (
        int(compact_max * threshold)
        if compact_max and type(threshold) in (int, float) and 0 < threshold <= 1
        else None
    )
    context = make_context(
        llm_name, None, compact_at, enabled if type(enabled) is bool else None, usage
    )
    return (
        {
            "creature_id": text_value(member.get("creature_id")),
            "agent": agent,
            "is_root": is_root,
            "llm_name": llm_name,
        },
        context,
        analyze_messages(snapshot, basis, usage.events, selected),
        usage,
    )


def config_model(config: Row) -> str | None:
    model = text_value(config.get("model"))
    provider = text_value(config.get("provider"))
    return (
        text_value(config.get("llm_profile"))
        or text_value(row_value(config.get("controller")).get("llm"))
        or (f"{provider}/{model}" if provider and model and "/" not in model else model)
    )


def saved_members(store: SessionStore) -> dict[str, dict[str, Any]]:
    manifest = row_value(store.meta.get("live_graph_manifest"))
    return {
        store.joined.head(row["name"]): row
        for row in manifest.get("creatures", [])
        if isinstance(row, dict) and "name" in row
    }


def select_saved(
    store: SessionStore, agent: str | None
) -> tuple[list[str], str, dict[str, dict[str, Any]]]:
    names = saved_agents(store)
    if not names:
        raise TargetNotFound("Saved session contains no agents")
    members = saved_members(store)
    key = store.joined.head(agent) if agent else None
    selected = key if key in names else None
    if selected is None and agent:
        selected = next(
            (
                name
                for name in names
                if members.get(name, {}).get("creature_id") == agent
            ),
            None,
        )
    if selected is None:
        if agent not in (None, "", "root"):
            raise TargetNotFound("Agent not found in this saved session")
        selected = names[0]
    if names[0] not in members and store.meta.get("config_type") == "agent":
        members[names[0]] = {"config_snapshot": store.meta.get("config_snapshot")}
    return names, selected, members


def saved_ref(saved_name: str, agent: str) -> Target:
    return {
        "source": "saved",
        "session_id": None,
        "creature_id": None,
        "saved_name": saved_name,
        "agent": agent,
    }


def _saved_result(store: SessionStore, saved_name: str, agent: str | None) -> Analysis:
    names, selected, members = select_saved(store, agent)
    has_privileged = any(
        member.get("is_privileged") is True for member in members.values()
    )
    rows = [
        saved_row(
            store,
            name,
            member,
            bool(member.get("is_privileged")) if has_privileged else i == 0,
            name == selected,
        )
        for i, name in enumerate(names)
        for member in (members.get(name, {}),)
    ]
    return _combine_saved(saved_name, selected, names, rows)


def _combine_saved(saved_name: str, selected: str, names: list[str], rows: list[AnalysisRow]) -> Analysis:
    populated = [
        row
        for row in rows
        if row[0]["creature_id"] is not None
        or row[1]["last_prompt_tokens"] is not None
        or row[2]["estimated_tokens"] > 0
    ]
    index = names.index(selected)
    result = result_for(saved_ref(saved_name, selected), index, rows)
    if populated:
        result["creatures"] = [
            summary_for(creature, context, anatomy)
            for creature, context, anatomy, _ in populated
        ]
    return result


@dataclass(slots=True)
class _ArchivedResult:
    lock: Lock = field(default_factory=Lock)
    analysis: Analysis | None = None


@lru_cache(maxsize=64)
def _archive(
    version: FileVersion, saved_name: str, agent: str | None
) -> _ArchivedResult:
    return _ArchivedResult()


def _archived_result(
    path: Path, saved_name: str, agent: str | None, store: SessionStore | None
) -> Analysis:
    slot = _archive(_file_version(path), saved_name, agent)
    with slot.lock:
        if slot.analysis is None:
            slot.analysis = (
                _saved_result(store, saved_name, agent)
                if store is not None
                else read_saved(
                    path, lambda reader: _saved_result(reader, saved_name, agent)
                )
            )
        return slot.analysis


def saved_result(store: SessionStore, saved_name: str, agent: str | None) -> Analysis:
    if store._readonly:
        return _archived_result(Path(store.path), saved_name, agent, store)
    return _saved_result(store, saved_name, agent)


def clear_analysis_cache() -> None:
    _archive.cache_clear()
    _event_index.cache_clear()
    _cached_saved_agents.cache_clear()


async def _attached_events(store: SessionStore, name: str, view: dict[int, int]) -> list[dict]:
    stop, chosen = await store.run(lambda: (store.event_sequence(name), stored_branch_view(store, name)))
    rows = []
    for start in range(0, stop, 256):
        chunk, _ = await store.run(read_range, store, name, start, min(start + 256, stop))
        rows.extend(chunk)
    return await asyncio.to_thread(selected_events, rows, chosen or view)


async def _mounted_row(
    store: SessionStore, name: str, member: dict, is_root: bool, selected: bool,
) -> AnalysisRow:
    model = config_model(row_value(member.get('config_snapshot')))
    snapshot = await store.run(store.load_conversation, name)
    usage = await _attached_usage(store, name, selected, None, model)
    events = await _attached_events(store, name, {}) if snapshot is None else []
    return await asyncio.to_thread(_saved_row, name, member, is_root, selected, usage, snapshot, events)


async def _mounted_result(store: SessionStore, saved_name: str, agent: str | None) -> Analysis:
    names, selected, members = await store.run(select_saved, store, agent)
    has_privileged = any(member.get('is_privileged') is True for member in members.values())
    async def row(name: str, i: int) -> AnalysisRow:
        member = members.get(name, {})
        root = bool(member.get('is_privileged')) if has_privileged else i == 0
        return await _share(
            ('row', store, name, name == selected),
            lambda: _mounted_row(store, name, member, root, name == selected),
        )

    rows = await asyncio.gather(*(row(name, i) for i, name in enumerate(names)))
    return _combine_saved(saved_name, selected, names, list(rows))


async def analyze_saved(
    service: TerrariumService,
    session_dir: Path,
    saved_name: str,
    agent: str | None,
) -> Analysis:
    path = await asyncio.to_thread(normalized_saved_path, session_dir, saved_name)
    store = attached_stores(service).get(path)
    async def analyze() -> Analysis:
        if store is not None:
            return await _mounted_result(store, saved_name, agent)
        return await asyncio.to_thread(_archived_result, path, saved_name, agent, None)

    return await _share(('saved', path, store, saved_name, agent), analyze)


def recent_channels(store: SessionStore) -> list[tuple[str, Row]]:
    # Only decode the last eight persisted messages per channel.
    keys: dict[str, list[Any]] = {}
    for key in scan_keys(store.channels):
        channel, marker, index = key_text(key).rpartition(":m")
        if marker and index.isdecimal():
            keys.setdefault(channel, []).append(key)
    return [
        (channel, row)
        for channel, channel_keys in keys.items()
        for _, row in read_values(
            store.channels, channel_keys[-8:], what="handoff channel message"
        )
    ]


def channel_tail(rows: list[tuple[str, Row]]) -> list[tuple[str, Row]]:
    unique = {}
    for index, (channel, row) in enumerate(rows):
        unique.setdefault((channel, row.get("message_id") or index), (channel, row))
    return sorted(
        unique.values(),
        key=lambda item: timestamp(item[1].get("ts", item[1].get("timestamp"))) or 0.0,
    )[-8:]


def output_destinations(config: Row) -> list[str]:
    return [
        dest
        for item in (config.get("output_wiring") or ())
        if (dest := text_value(row_value(item).get("to"))) is not None
    ]


def manifest_wiring(manifest: Row, field: str, cid: str | None) -> list[str]:
    return [
        edge[1]
        for edge in manifest.get(field, ())
        if isinstance(edge, (list, tuple))
        and len(edge) == 2
        and edge[0] == cid
        and isinstance(edge[1], str)
    ]


def saved_handoff_source(store: SessionStore, name: str) -> Peer:
    events = handoff_events(store, name, {})
    messages = store.load_conversation(name)
    if messages is None:
        messages = replay_conversation(events, include_metadata=True)
    return name, events, messages


def saved_handoff(
    store: SessionStore, saved_name: str, agent: str | None
) -> HandoffResult:
    names, selected, members = select_saved(store, agent)
    member = members.get(selected, {})
    _, events, messages = saved_handoff_source(store, selected)
    peers = [saved_handoff_source(store, name) for name in names if name != selected]
    manifest = row_value(store.meta.get('live_graph_manifest'))
    return _saved_packet(saved_name, selected, member, manifest, messages, events, recent_channels(store), peers)


def _saved_packet(
    saved_name: str, selected: str, member: Row, manifest: Row, messages: Sequence[Row],
    events: Sequence[Row], channels: list[tuple[str, Row]], peers: list[Peer],
) -> HandoffResult:
    config = row_value(member.get('config_snapshot'))
    cid = text_value(member.get('creature_id'))
    return packet(
        saved_ref(saved_name, selected),
        messages,
        events,
        channel_tail(channels),
        config_model(config) or recorded_model(events),
        manifest_wiring(manifest, "listen", cid),
        manifest_wiring(manifest, "send", cid) + output_destinations(config),
        peers,
    )


async def handoff_saved(
    service: TerrariumService,
    session_dir: Path,
    saved_name: str,
    agent: str | None,
) -> HandoffResult:
    path = await asyncio.to_thread(normalized_saved_path, session_dir, saved_name)
    store = attached_stores(service).get(path)
    if store is None:
        return await asyncio.to_thread(read_saved, path, lambda reader: saved_handoff(reader, saved_name, agent))
    names, selected, members = await store.run(select_saved, store, agent)
    sources: list[Peer] = []
    for name in names:
        events = await _attached_events(store, name, {})
        messages = await store.run(store.load_conversation, name)
        if messages is None:
            messages = await asyncio.to_thread(replay_conversation, events, include_metadata=True)
        sources.append((name, events, messages))
    _, events, messages = sources.pop(names.index(selected))
    manifest = await store.run(lambda: row_value(store.meta.get('live_graph_manifest')))
    channels = await store.run(recent_channels, store)
    return await asyncio.to_thread(_saved_packet, saved_name, selected, members.get(selected, {}),
                                   manifest, messages, events, channels, sources)


def handoff_events(
    store: SessionStore, namespace: str, branch_view: dict[int, int]
) -> list[dict[str, Any]]:
    view = stored_branch_view(store, namespace) or branch_view
    return selected_events(event_rows(store, namespace), view)


async def live_handoff_source(
    service: LocalTerrariumService, creature: Creature
) -> Peer:
    agent = creature.agent
    name = record_key(creature)
    snapshot = agent.capture_context()
    store = live_store(service, creature)
    events = (
        await _attached_events(store, name, live_branch_path(agent))
        if store is not None
        else []
    )
    return name, events, await asyncio.to_thread(lambda: snapshot.messages)


async def handoff_live(
    service: TerrariumService,
    session_id: str,
    creature_id: str | None,
) -> HandoffResult:
    local, creatures, index = select_live(service, session_id, creature_id)
    creature = creatures[index]
    agent = creature.agent
    target = live_ref(session_id, creature)
    sources = await asyncio.gather(
        *(live_handoff_source(local, member) for member in creatures)
    )
    _, events, messages = sources[index]
    peers = sources[:index] + sources[index + 1 :]
    store = live_store(local, creature)
    channels = await store.run(recent_channels, store) if store is not None else []
    graph = local.engine.get_graph(session_id)
    for name in sorted(getattr(graph, "channels", ())):
        channels.extend(
            (name, row)
            for row in await local.channel_history(session_id, name, limit=8)
        )
    listen = list(getattr(creature, "listen_channels", ()))
    send: list[str] = list(getattr(creature, "send_channels", ()))
    send.extend(
        dest
        for item in getattr(agent.config, "output_wiring", ())
        if (dest := text_value(item.to))
    )
    return await asyncio.to_thread(
        packet,
        target,
        messages,
        events,
        channel_tail(channels),
        live_target(creature, index == 0)["llm_name"],
        listen,
        send,
        peers,
    )
