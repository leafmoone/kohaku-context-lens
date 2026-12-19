# Kohaku Context Lens

A zero-configuration UI extension for KohakuTerrarium 2.2+. Inspect live local creatures and saved `.kohakutr` sessions without resuming or changing them. No Creature configuration changes are needed.

## Install and use

From a checkout of this package, run `kt install . -e` and open or reload KT Studio. On multi-user hosts, the host administrator must enable the package UI under KT’s extension policy.

Open the **Context Lens** tab to compare creatures or filter and select a saved session by name or ID; refreshing the same target preserves your turn-history pagination. The session dock shows the focused creature; graph badges show the other creatures in the graph. Use **Ctrl+Alt+C** to toggle the lens and the **Context Lens** settings to set display thresholds.

## What Context Lens shows

- **Six-dimension context anatomy:** Estimate tokens for the system prompt, rules and memory, skills and tools, tool outputs, chat and channels, and reasoning and compaction. See up to ten tool outputs ranked by estimated text tokens in the inspected context, with previews and their share of the estimate.
- **Turn-by-turn KV cache & speed telemetry:** Compare prompt, cached, and completion tokens, cache hit rates, and per-turn generation speed (`TTFT`, `FTPS` prefill rate, pure `Decode TPS`, `E2E TPS`, and call latency). Sharp cache drops show primary attribution (recorded compaction, system-prompt or tool-schema changes, or a long idle gap) alongside before/after hit rates, time gap (`gap_s`), and non-causal observed events recorded in the same interval. Unexplained drops stay marked as unknown, and unavailable first-token fields on un-observed historical archives remain blank rather than zero.
- **Compaction risk radar:** See when context approaches the model window or compaction threshold, and get a model-based signature-chain warning when compaction is not explicitly disabled.
- **One-click Markdown handoff:** Select a live local creature or saved `.kohakutr` session and click **Generate Handoff** to extract the goal, decisions, files touched, recent channel activity, and blockers or next steps (supporting both English and Chinese section headings without truncating extracted items). The packet helps start a fresh session and is generated deterministically from the recorded context, without a model call.

Repeated inspections of large live sessions and read-only `.kohakutr` archives use incremental event projection, branch-segment compaction, and a bounded analysis cache so refreshes avoid re-scanning unchanged history. Token estimates exclude unrecorded prompt injections, provider framing, and image or file token costs. Unavailable context limits and hit rates are not shown as zero.

## License

Released under the [MIT License](LICENSE). Built as an extension package for [KohakuTerrarium](https://github.com/Kohaku-Lab/KohakuTerrarium).
