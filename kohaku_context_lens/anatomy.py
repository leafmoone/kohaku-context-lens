import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from heapq import nlargest
from typing import Any, cast

from kohakuterrarium.core.conversation.sent_prompt import PROMPT
from kohakuterrarium.core.conversation.slips import placed_slips
from kohakuterrarium.llm.cost import add_cost, cost_fields, estimated_cost, provider_of
from kohakuterrarium.llm.profiles.backends import is_subscription
from kohakuterrarium.utils.file.look import one_look

from .models import (
    Anatomy,
    Basis,
    Bucket,
    Buckets,
    CacheTurn,
    Context,
    CostSummary,
    PromptSection,
    RiskFlag,
    ToolOutput,
)

Row = Mapping[str, Any]

BUCKETS = (
    "system_prompt",
    "rules_memory",
    "skills_tools",
    "tool_outputs",
    "chat_channels",
    "reasoning_compaction",
)
_CONTEXT_FILES = re.compile(
    r"<!-- kt-context-files -->.*?(?:<!-- /?kt-context-files -->|\Z)", re.DOTALL
)
_HEADING = re.compile(
    r"^(?:(#{1,6})[ \t]+([^\r\n]+)|<([\w:.-]+)>|\[([^\]\r\n]+)\][ \t]*\r?$)",
    re.MULTILINE,
)
_TOOL_BOUNDARY = re.compile(
    r"^\[Tool ([^\s\]]+) (?:completed|cancelled|failed(?:, exit [^\]]+)?)\]",
    re.MULTILINE,
)
_RULES_HEADINGS = {
    "working memory",
    "memory",
    "rules",
    "琥珀生态瓶通用项目工作约定",
    "kt 全局项目约束",
    "仓库内容边界",
}
_SKILLS_HEADINGS = {
    "skills",
    "tools",
    "available tools",
    "available mcp tools",
    "available functions",
    "function documentation",
    "tool guidance",
}
_PATH_KEYS = ("path", "file_path", "filepath", "target_path", "filename", "file")


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str | None
    arguments: object
    turn_index: int | None


def estimate_tokens(text: str) -> int:
    return (len(text.encode("utf-8", errors="replace")) + 3) // 4


def text_value(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def row_value(value: object) -> Row:
    return value if isinstance(value, Mapping) else {}


def turn_index(record: Row) -> int | None:
    turn = record.get("turn_index")
    return turn if type(turn) is int and turn > 0 else None


def usage_cost(row: Row, model: str, subscriptions: dict[str, bool]) -> dict[str, float]:
    if saved := cost_fields(row):
        return saved
    usage = {
        'prompt_tokens': row.get('prompt_tokens', row.get('tokens_in', row.get('total_input_tokens'))),
        'completion_tokens': row.get('completion_tokens', row.get('tokens_out', row.get('total_output_tokens'))),
        'cached_tokens': row.get('cached_tokens', row.get('tokens_cached', row.get('total_cached_tokens'))),
        'cache_write_tokens': row.get('cache_write_tokens'),
    }
    if not usage['prompt_tokens'] and not usage['completion_tokens']:
        return {}
    provider = provider_of(model)
    if provider not in subscriptions:
        subscriptions[provider] = is_subscription(provider)
    return estimated_cost(model, usage, covered=subscriptions[provider])


def cost_summary(
    turns: list[CacheTurn], totals: Mapping[int, Row], calls: Mapping[int, list[tuple[Row, str]]],
    state: Row, branch: bool, model: str,
) -> tuple[list[CacheTurn], CostSummary | None]:
    """Share KT's file lookups only for the duration of this cost projection."""
    with one_look():
        return _cost_summary(turns, totals, calls, state, branch, model)


def _cost_summary(
    turns: list[CacheTurn], totals: Mapping[int, Row], calls: Mapping[int, list[tuple[Row, str]]],
    state: Row, branch: bool, model: str,
) -> tuple[list[CacheTurn], CostSummary | None]:
    """Count each turn once. The cumulative ledger includes unselected branches."""
    subscriptions: dict[str, bool] = {}
    rows: list[CacheTurn] = []
    selected: dict[str, float] = {}
    has_priced = False
    for turn in turns:
        index = turn['turn_index']
        cost = cost_fields(totals.get(index, {}))
        if not cost:
            for call, selector in calls.get(index, ()):
                add_cost(cost, usage_cost(call, selector, subscriptions))
        if not cost:
            cost = usage_cost(turn, model, subscriptions)
        unpriced = int(cost['unpriced_tokens']) if cost else None
        priced = bool(cost) and (not unpriced or cost['cost_usd'] > 0
                                 or unpriced < turn['prompt_tokens'] + turn['completion_tokens'])
        rows.append({**turn, 'cost_usd': cost['cost_usd'] if priced else None,
                     'covered_usd': cost['covered_usd'] if priced else None,
                     'unpriced_tokens': unpriced})
        has_priced |= priced
        add_cost(selected, cost)
    session = cost_fields(state)
    if not session and (branch or not selected):
        session = usage_cost(state, model, subscriptions)
    session_priced = bool(session) and (not session['unpriced_tokens'] or session['cost_usd'] > 0)
    if not branch and session:
        selected = session
        has_priced = session_priced
    if not selected:
        return rows, None
    return rows, {
        'scope': 'branch' if branch else 'session', 'has_priced': has_priced,
        'cost_usd': selected['cost_usd'], 'covered_usd': selected['covered_usd'],
        'covered_tokens': int(selected['covered_tokens']), 'unpriced_tokens': int(selected['unpriced_tokens']),
        'session_cost_usd': session['cost_usd'] if session_priced else None,
        'session_covered_usd': session['covered_usd'] if session_priced else None,
    }


def content_texts(content: object) -> Iterator[str]:
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for item in content:
            part = row_value(item)
            if part.get("type") in ("text", "input_text", "output_text") and (
                text := text_value(part.get("text"))
            ):
                yield text


def reasoning_texts(message: Row) -> Iterator[str]:
    # Providers may mirror reasoning in multiple fields. Use one representation.
    for field in ("reasoning_content", "reasoning", "reasoning_summary"):
        if text := text_value(message.get(field)):
            yield text
            return
    details = message.get("reasoning_details")
    if isinstance(details, list):
        texts = [
            text
            for item in details
            if (detail := row_value(item))
            and (text := text_value(detail.get("text") or detail.get("summary")))
        ]
        if texts:
            yield from texts
            return
    for item in row_value(message.get("_kt_antigravity_content")).get("parts", ()):
        part = row_value(item)
        if part.get("thought") is True and (text := text_value(part.get("text"))):
            yield text


def prompt_sections(text: str, base: Bucket) -> Iterator[tuple[Bucket, str]]:
    if base != "system_prompt":
        yield base, text
        return
    cursor = 0
    current: Bucket = base
    scopes: list[tuple[int, Bucket]] = [(0, base)]
    for marker in _HEADING.finditer(text):
        heading = (marker[2] or marker[3] or marker[4]).strip().lower().rstrip(":")
        level = len(marker[1]) if marker[1] else 1
        while scopes[-1][0] >= level:
            scopes.pop()
        bucket = scopes[-1][1]
        if heading in _RULES_HEADINGS or heading.endswith(
            (" guidelines", "agents.md", "memory.md")
        ):
            bucket = "rules_memory"
        elif heading in _SKILLS_HEADINGS:
            bucket = "skills_tools"
        scopes.append((level, bucket))
        if marker.start() > cursor:
            yield current, text[cursor : marker.start()]
        cursor, current = marker.start(), bucket
    yield current, text[cursor:]


def context_sections(text: str, base: Bucket) -> Iterator[tuple[Bucket, str]]:
    cursor = 0
    for block in _CONTEXT_FILES.finditer(text):
        yield from prompt_sections(text[cursor : block.start()], base)
        yield "rules_memory", block[0]
        cursor = block.end()
    yield from prompt_sections(text[cursor:], base)


def message_bucket(message: Row, meta: Row) -> Bucket:
    role = message.get("role")
    kind = meta.get("kind")
    if role == "tool" or kind == "tool_results":
        return "tool_outputs"
    content = message.get("content")
    if meta.get("compact_summary") or (
        role == "assistant"
        and isinstance(content, str)
        and content.startswith("[Previous context summary (compact round ")
    ):
        return "reasoning_compaction"
    if kind in ("rules", "memory", "rules_memory", "context_files"):
        return "rules_memory"
    if kind in ("skills", "tools", "skills_tools", "tool_schema"):
        return "skills_tools"
    return "system_prompt" if role in ("system", "developer") else "chat_channels"


def feedback_segments(
    text: str, job_ids: list[str]
) -> Iterator[tuple[str | None, str]]:
    headers = [
        header for header in _TOOL_BOUNDARY.finditer(text) if header[1] in job_ids
    ]
    if not headers or headers[0].start() != 0:
        yield (job_ids[0] if len(job_ids) == 1 else None), text
        return
    for index, header in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        yield header[1], text[header.start() : end]


def tool_event_calls(events: Sequence[Row]) -> dict[str, ToolCall]:
    calls: dict[str, ToolCall] = {}
    for event in events:
        if event.get("type") != "tool_call":
            continue
        call = ToolCall(
            text_value(event.get("name")), event.get("args"), turn_index(event)
        )
        for key in ("call_id", "job_id", "tool_call_id"):
            if identity := text_value(event.get(key)):
                calls[identity] = call
    return calls


def argument_map(arguments: object) -> Row:
    if isinstance(arguments, str):
        try:
            return row_value(json.loads(arguments))
        except json.JSONDecodeError:
            return {}
    return row_value(arguments)


def preview_line(text: str) -> str:
    # Stop after 180 visible characters without copying the whole tool output.
    words: list[str] = []
    length = 0
    for match in re.finditer(r"\S+", text):
        room = 180 - length - bool(words)
        if match.end() - match.start() > room:
            if room > 0:
                words.append(text[match.start() : match.start() + room])
            return " ".join(words)[:179].rstrip() + "…"
        words.append(match[0])
        length += len(match[0]) + (len(words) > 1)
    return " ".join(words)


def tool_target(args: Row) -> tuple[str | None, str | None]:
    path = next(
        (value for key in _PATH_KEYS if (value := text_value(args.get(key)))), None
    )
    return path, text_value(args.get("command") or args.get("cmd"))


def output_row(
    message: Row,
    identity: str | None,
    text: str,
    count: int,
    calls: Mapping[str, ToolCall],
    active_turn: int | None,
) -> ToolOutput:
    call = calls.get(identity) if identity is not None else None
    args = argument_map(call.arguments) if call is not None else {}
    path, command = tool_target(args)
    preview = preview_line(text)
    if command is not None and path is None:
        preview = preview_line(f"{preview_line(command)} — {preview}")
    return {
        "tool_name": (call.name if call is not None else None)
        or text_value(message.get("name")),
        "turn_index": (call.turn_index if call is not None else None) or active_turn,
        "call_id": identity,
        "target_path": path,
        "preview": preview,
        "estimated_tokens": count,
        "share": 0.0,
    }


def analyze_messages(
    messages: Sequence[Row],
    basis: Basis,
    events: Sequence[Row],
    include_outputs: bool,
) -> Anatomy:
    buckets = dict.fromkeys(BUCKETS, 0)
    calls = tool_event_calls(events) if include_outputs else {}
    outputs: list[ToolOutput] = []
    sections: list[PromptSection] = []

    def count_prompt(text: str, base: Bucket) -> None:
        for section, body in context_sections(text, base):
            count = estimate_tokens(body)
            buckets[section] += count
            if include_outputs and body.strip():
                marker = _HEADING.match(body)
                sections.append(PromptSection(
                    title=marker[0].strip() if marker else "Base Prompt",
                    bucket=section,
                    estimated_tokens=count,
                    share=0.0,
                ))

    active_turn = None
    for message in messages:
        meta = row_value(message.get("metadata"))
        active_turn = turn_index(meta) or active_turn
        bucket = message_bucket(message, meta)
        texts = content_texts(message.get("content"))
        # A sent KT prompt stays frozen; subsequent system sections travel on slips.
        for slip in placed_slips(message.get("metadata")):
            if slip.source == PROMPT:
                count_prompt(slip.text, "system_prompt")

        for item in message.get("tool_calls") or ():
            item = row_value(item)
            function = row_value(item.get("function"))
            name = text_value(function.get("name"))
            arguments = function.get("arguments")
            arg_text = (
                arguments
                if isinstance(arguments, str)
                else (
                    json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
                    if arguments is not None
                    else ""
                )
            )
            buckets["skills_tools"] += estimate_tokens(name or "") + estimate_tokens(
                arg_text
            )
            if include_outputs and (identity := text_value(item.get("id"))):
                event = calls.get(identity)
                calls[identity] = ToolCall(
                    name or (event.name if event else None),
                    arguments
                    if arguments is not None
                    else (event.arguments if event else None),
                    (event.turn_index if event else None) or active_turn,
                )

        if bucket == "tool_outputs":
            identity = text_value(message.get("tool_call_id") or meta.get("job_id"))
            job_ids = [
                job for job in (meta.get("job_ids") or ()) if isinstance(job, str)
            ]
            if message.get("role") != "tool" and job_ids:
                segments = feedback_segments("\n\n".join(texts), job_ids)
            else:
                segments = ((identity, "\n".join(texts)),)
            for result_id, text in segments:
                count = estimate_tokens(text)
                buckets[bucket] += count
                if include_outputs and count:
                    outputs.append(
                        output_row(message, result_id, text, count, calls, active_turn)
                    )
        else:
            for text in texts:
                if message.get("role") in ("system", "developer"):
                    count_prompt(text, bucket)
                elif bucket == "chat_channels":
                    for section, body in context_sections(text, bucket):
                        buckets[section] += estimate_tokens(body)
                else:
                    buckets[bucket] += estimate_tokens(text)
        if message.get("role") == "assistant":
            buckets["reasoning_compaction"] += sum(
                map(estimate_tokens, reasoning_texts(message))
            )

    total = sum(buckets.values())
    top = nlargest(10, outputs, key=lambda item: item["estimated_tokens"])
    for item in top:
        item["share"] = item["estimated_tokens"] / total
    top_sections = nlargest(8, sections, key=lambda row: row["estimated_tokens"])
    for row in top_sections:
        row["share"] = row["estimated_tokens"] / total
    return {
        "basis": basis,
        "message_count": len(messages),
        "estimated_tokens": total,
        "buckets": cast(Buckets, buckets),
        "top_tool_outputs": top,
        "top_prompt_sections": top_sections,
    }


def signature_fragile(llm_name: str | None, enabled: bool | None) -> bool:
    name = (llm_name or "").lower()
    return enabled is not False and "antigravity" in name and "gemini" in name


def risk_flags(context: Context, estimated_tokens: int) -> list[RiskFlag]:
    used = context["last_prompt_tokens"] or estimated_tokens
    compact_at = context["compact_at_tokens"]
    window = context["max_context_tokens"]
    flags: list[RiskFlag] = []
    if (
        context["compact_enabled"] is not False
        and compact_at
        and used * 5 >= compact_at * 4
    ):
        flags.append("near_compaction")
    if window and used * 5 >= window * 4:
        flags.append("near_context_window")
    if context["signature_fragile"]:
        flags.append("signature_chain")
    return flags
