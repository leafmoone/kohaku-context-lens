/**
 * Full-page Context Lens analytical tab.
 *
 * Displays live/saved session selection, watermark KPI cards, 6-dimension
 * context breakdown, turn-by-turn KV cache telemetry & drop forensics,
 * Top 10 bloated tool outputs, compaction risk advisory, and 1-click
 * lossless Markdown handoff extraction.
 */

import { computed, defineComponent, h, onBeforeUnmount, onMounted, ref, watch } from "vue"
import { notify, useLocale, useWorkContext } from "@kohakuterrarium/ui-sdk"

import { CacheChartSection } from "./CacheChartPanel.js"
import { TurnsHistorySection } from "./TurnsHistoryPanel.js"
import { translateLensText } from "./i18n.js"
import { getLensStore } from "./store.js"
import {
  BUCKET_ORDER,
  buildBucketEntries,
  evaluateWatermarkStatus,
  formatCost,
  formatCostTokens,
  formatDurationMs,
  formatPct,
  formatTokens,
  formatTps,
} from "./utils.js"

function sanitizeFilenameSegment(raw) {
  const cleaned = String(raw || "")
    .trim()
    .replace(/[^a-zA-Z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "")
  return cleaned || "session"
}

async function copyTextToClipboard(text) {
  if (
    typeof navigator !== "undefined" &&
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === "function"
  ) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch (_err) {
      // Fall through to legacy selection copy in restricted desktop WebViews.
    }
  }
  if (typeof document === "undefined" || !document.body) return false
  const area = document.createElement("textarea")
  area.value = text
  area.setAttribute("readonly", "readonly")
  area.style.position = "fixed"
  area.style.left = "-9999px"
  area.style.top = "-9999px"
  document.body.appendChild(area)
  area.select()
  let copied = false
  try {
    copied = Boolean(document.execCommand && document.execCommand("copy"))
  } catch (_err) {
    copied = false
  } finally {
    document.body.removeChild(area)
  }
  return copied
}

function triggerMarkdownDownload(filename, markdown) {
  if (typeof document === "undefined" || typeof URL === "undefined") return false
  const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" })
  const url = URL.createObjectURL(blob)
  const link = document.createElement("a")
  link.href = url
  link.download = filename
  link.style.display = "none"
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return true
}

export const InspectorTab = defineComponent({
  name: "KclInspectorTab",
  setup() {
    const store = getLensStore()
    const locale = useLocale()
    const localWork = useWorkContext({ retainLast: true })

    const tr = (key, params) => translateLensText(locale.value, key, params)

    const browseSource = ref("live")
    const sessionSearch = ref("")
    const sessionSelectEl = ref(null)
    const creatureSelectEl = ref(null)

    watch(
      () => {
        const analysisSource =
          store && store.state.analysis && store.state.analysis.target
            ? store.state.analysis.target.source
            : null
        const pinnedSource =
          store && store.state.pinnedTarget ? store.state.pinnedTarget.source : null
        return analysisSource || pinnedSource || "live"
      },
      (source) => {
        if (source === "live" || source === "saved") {
          browseSource.value = source
        }
      },
      { immediate: true },
    )

    watch(
      localWork,
      (val) => {
        if (!store || !val || !val.sessionId) return
        if (!store.state.work.sessionId && store.state.followActive && !store.state.analysis) {
          const query = { session_id: String(val.sessionId) }
          if (val.creatureId) query.creature_id = String(val.creatureId)
          void store.fetchAnalysis(query)
        }
      },
      { immediate: true },
    )

    onMounted(() => {
      if (!store) return
      store.state.inspectorActive = true
      void store.fetchTargets()
      const query = store.resolveActiveQuery()
      if (query && !store.state.analysis) {
        void store.fetchAnalysis(query)
      }
    })

    onBeforeUnmount(() => {
      if (store) {
        store.state.inspectorActive = false
      }
    })

    const analysis = computed(() => (store ? store.state.analysis : null))

    const watermark = computed(() => {
      if (!store || !analysis.value) {
        return evaluateWatermarkStatus(null, null, [], store ? store.state.prefs : null)
      }
      return evaluateWatermarkStatus(
        analysis.value.context,
        analysis.value.anatomy,
        analysis.value.risk_flags,
        store.state.prefs,
      )
    })

    const bucketEntries = computed(() => {
      const anatomy = analysis.value ? analysis.value.anatomy : null
      if (!anatomy) return []
      return buildBucketEntries(anatomy.buckets, anatomy.estimated_tokens)
    })

    const liveSessions = computed(() =>
      store && Array.isArray(store.state.targets.live_sessions)
        ? store.state.targets.live_sessions
        : [],
    )

    const savedSessions = computed(() =>
      store && Array.isArray(store.state.targets.saved_sessions)
        ? store.state.targets.saved_sessions
        : [],
    )

    const selectedLiveSessionId = computed(() => {
      const pinned = store && !store.state.followActive ? store.state.pinnedTarget : null
      if (pinned) {
        return pinned.source === "live" ? pinned.session_id || "" : ""
      }
      const target = analysis.value ? analysis.value.target : null
      if (target && target.source === "live" && target.session_id) {
        return target.session_id
      }
      return ""
    })

    const selectedSavedName = computed(() => {
      const pinned = store && !store.state.followActive ? store.state.pinnedTarget : null
      if (pinned) {
        return pinned.source === "saved" ? pinned.saved_name || "" : ""
      }
      const target = analysis.value ? analysis.value.target : null
      if (target && target.source === "saved" && target.saved_name) {
        return target.saved_name
      }
      return ""
    })

    const selectedSession = computed(() =>
      browseSource.value === "live" ? selectedLiveSessionId.value : selectedSavedName.value,
    )
    const sessionOptions = computed(() => {
      const live = browseSource.value === "live"
      const sessions = live ? liveSessions.value : savedSessions.value
      const current = selectedSession.value
      const needle = sessionSearch.value.trim().toLowerCase()
      const options = sessions.map((session) => {
        const id = live ? session.session_id : session.saved_name
        return { id, label: session.label || id }
      })
      if (current && !options.some(({ id }) => id === current)) {
        options.unshift({ id: current, label: current })
      }
      if (!needle) return options
      return options.filter(({ id, label }) =>
        id === current || id.toLowerCase().includes(needle) || label.toLowerCase().includes(needle),
      )
    })

    const creatureOptions = computed(() => {
      if (browseSource.value === "live") {
        const sid = selectedLiveSessionId.value
        if (!sid) return []
        const target = analysis.value ? analysis.value.target : null
        if (
          target &&
          target.source === "live" &&
          target.session_id === sid &&
          Array.isArray(analysis.value.creatures) &&
          analysis.value.creatures.length > 0
        ) {
          return analysis.value.creatures.map((c) => ({
            value: c.creature_id || c.agent,
            label: c.is_root ? `${c.agent} (root)` : c.agent,
          }))
        }
        const liveMatch = liveSessions.value.find((s) => s.session_id === sid)
        if (liveMatch && Array.isArray(liveMatch.creatures)) {
          return liveMatch.creatures.map((c) => ({
            value: c.creature_id || c.agent,
            label: c.is_root ? `${c.agent} (root)` : c.agent,
          }))
        }
        return []
      }

      const savedName = selectedSavedName.value
      if (!savedName) return []
      const savedMatch = savedSessions.value.find((s) => s.saved_name === savedName)
      if (savedMatch && Array.isArray(savedMatch.agents) && savedMatch.agents.length > 0) {
        return savedMatch.agents.map((name) => ({ value: name, label: name }))
      }
      const target = analysis.value ? analysis.value.target : null
      if (
        target &&
        target.source === "saved" &&
        target.saved_name === savedName &&
        Array.isArray(analysis.value.creatures)
      ) {
        return analysis.value.creatures.map((c) => ({ value: c.agent, label: c.agent }))
      }
      return []
    })

    const selectedCreatureValue = computed(() => {
      const pinned = store && !store.state.followActive ? store.state.pinnedTarget : null
      if (pinned) {
        if (pinned.source !== browseSource.value) return ""
        if (pinned.source === "live" && pinned.creature_id) return pinned.creature_id
        if (pinned.source === "saved" && pinned.agent) return pinned.agent
      }
      const target = analysis.value ? analysis.value.target : null
      if (!target || target.source !== browseSource.value) return ""
      if (browseSource.value === "live") {
        return target.creature_id || target.agent || ""
      }
      return target.agent || ""
    })

    watch(
      () => [
        browseSource.value,
        selectedSession.value,
        sessionOptions.value.length,
        selectedCreatureValue.value,
        creatureOptions.value.length,
      ],
      () => {
        const expectedSession = selectedSession.value
        if (sessionSelectEl.value && sessionSelectEl.value.value !== expectedSession) {
          sessionSelectEl.value.value = expectedSession
        }
        if (creatureSelectEl.value && creatureSelectEl.value.value !== selectedCreatureValue.value) {
          creatureSelectEl.value.value = selectedCreatureValue.value
        }
      },
      { flush: "post" },
    )

    const cacheTurns = computed(() =>
      analysis.value && Array.isArray(analysis.value.cache_turns)
        ? analysis.value.cache_turns
        : [],
    )

    const dropTurns = computed(() => cacheTurns.value.filter((turn) => Boolean(turn.drop)))

    const topToolOutputs = computed(() => {
      const anatomy = analysis.value ? analysis.value.anatomy : null
      return anatomy && Array.isArray(anatomy.top_tool_outputs) ? anatomy.top_tool_outputs : []
    })

    function onSessionSelectChange(event) {
      if (!store || !event || !event.target) return
      const val = String(event.target.value || "").trim()
      if (!val) return
      if (browseSource.value === "live") {
        const matchesWork = store.state.work.sessionId === val
        const creatureId = matchesWork ? store.state.work.creatureId : null
        void store.selectLiveTarget(val, creatureId, matchesWork)
      } else {
        void store.selectSavedTarget(val, null)
      }
    }

    function onCreatureSelectChange(event) {
      if (!store || !event || !event.target) return
      const val = String(event.target.value || "").trim()
      if (!val) return
      if (browseSource.value === "live") {
        const sid = selectedLiveSessionId.value
        if (!sid) return
        const matchesWork = Boolean(
          store.state.work.sessionId === sid &&
            store.state.work.creatureId &&
            store.state.work.creatureId === val,
        )
        void store.selectLiveTarget(sid, val, matchesWork)
      } else {
        const savedName = selectedSavedName.value
        if (!savedName) return
        void store.selectSavedTarget(savedName, val)
      }
    }

    async function handleCopyHandoff() {
      if (!store || !store.state.handoff.markdown) return
      const ok = await copyTextToClipboard(store.state.handoff.markdown)
      notify(
        tr(ok ? "inspector.handoff.copied" : "inspector.handoff.copyFailed", null),
        ok ? "success" : "error",
      )
    }

    function handleDownloadHandoff() {
      if (!store || !store.state.handoff.markdown) return
      const target = analysis.value ? analysis.value.target : null
      const slug = sanitizeFilenameSegment(
        (target && (target.saved_name || target.agent || target.session_id)) || "session",
      )
      const ok = triggerMarkdownDownload(
        `context-handoff-${slug}.md`,
        store.state.handoff.markdown,
      )
      if (ok) {
        notify(tr("inspector.handoff.downloaded", null), "success")
      }
    }

    function renderRiskBanner() {
      const wm = watermark.value
      if (!wm.flags.length) return null
      return h(
        "div",
        {
          class: [
            "kcl-risk-banner",
            wm.tone === "critical" ? "kcl-tone-critical" : "kcl-tone-warn",
          ],
          role: "status",
          "data-test": "kcl-inspector-risk",
        },
        [
          h("div", { class: "kcl-risk-banner__head" }, [
            h("span", null, tr("risk.title", null)),
            ...wm.flags.map((flag) =>
              h("span", { class: "kcl-risk-pill" }, tr(`risk.badge.${flag}`, null)),
            ),
          ]),
          h(
            "ul",
            { class: "kcl-risk-list" },
            wm.flags.map((flag) =>
              h("li", null, tr(`risk.${flag}`, { pct: formatPct(wm.usageRatio) })),
            ),
          ),
        ],
      )
    }

    function renderKpiCards() {
      const data = analysis.value
      const wm = watermark.value
      const context = data ? data.context : null
      const anatomy = data ? data.anatomy : null
      const basisKey = anatomy && anatomy.basis ? anatomy.basis : "unknown"
      const basisLabel = tr(`inspector.basis.${basisKey}`, null)

      const limitCaption =
        wm.limitKind === "compact" && wm.limit !== null
          ? tr("popover.limitCompact", { limit: formatTokens(wm.limit) })
          : wm.limitKind === "window" && wm.limit !== null
            ? tr("popover.limitWindow", { limit: formatTokens(wm.limit) })
            : tr("popover.limitNone", null)

      const meterPct =
        wm.usageRatio !== null
          ? `${Math.min(100, Math.max(0, wm.usageRatio * 100)).toFixed(1)}%`
          : "0%"

      const exactCount =
        typeof wm.effectiveTokens === "number" && Number.isFinite(wm.effectiveTokens)
          ? `${Math.round(wm.effectiveTokens).toLocaleString()} tok`
          : ""

      const decodeText = formatTps(context ? context.last_decode_tps : null)
      const e2eText = formatTps(context ? context.last_e2e_tps : null)
      const ttftText = formatDurationMs(context ? context.last_ttft_ms : null)
      const prefillText = formatTps(context ? context.last_prefill_tps : null)
      const latencyText = formatDurationMs(context ? context.last_duration_ms : null)
      const hasDecode = decodeText !== "--"
      const hasE2e = e2eText !== "--"
      const speedValue = hasDecode
        ? decodeText
        : hasE2e
          ? `${e2eText} (${tr("inspector.speed.e2eShort", null)})`
          : "--"

      const speedSubParts = []
      if (ttftText !== "--") {
        speedSubParts.push(`${tr("inspector.table.ttft", null)} ${ttftText}`)
      }
      if (prefillText !== "--") {
        speedSubParts.push(`${tr("inspector.table.ftps", null)} ${prefillText}`)
      }
      if (!hasDecode && hasE2e && speedSubParts.length === 0) {
        speedSubParts.push(tr("inspector.speed.e2eBasis", null))
      }
      if (latencyText !== "--") {
        speedSubParts.push(latencyText)
      }
      const speedSub =
        speedSubParts.length > 0 ? speedSubParts.join(" · ") : tr("inspector.speed.noData", null)

      return h("div", { class: "kcl-kpi-grid" }, [
        h("div", { class: "kcl-kpi-card" }, [
          h("div", { class: "kcl-kpi-card__label" }, tr("inspector.kpi.tokens", null)),
          h("div", { class: "kcl-kpi-card__value kcl-mono" }, formatTokens(wm.effectiveTokens)),
          h(
            "div",
            { class: "kcl-kpi-card__sub" },
            exactCount ? `${basisLabel} · ${exactCount}` : basisLabel,
          ),
        ]),
        h("div", { class: "kcl-kpi-card" }, [
          h("div", { class: "kcl-kpi-card__label" }, tr("inspector.kpi.budget", null)),
          h(
            "div",
            { class: "kcl-kpi-card__value kcl-mono" },
            wm.limit !== null
              ? `${formatPct(wm.usageRatio)} / ${formatTokens(wm.limit)}`
              : tr("popover.limitNone", null),
          ),
          h("div", { class: "kcl-kpi-card__sub" }, limitCaption),
          h("div", { class: "kcl-meter" }, [
            h("div", {
              class: ["kcl-meter__fill", `kcl-tone-${wm.tone}`],
              style: { width: meterPct },
            }),
          ]),
        ]),
        h("div", { class: "kcl-kpi-card" }, [
          h("div", { class: "kcl-kpi-card__label" }, tr("inspector.kpi.cache", null)),
          h(
            "div",
            { class: "kcl-kpi-card__value kcl-mono" },
            formatPct(context ? context.cache_hit_rate : null),
          ),
          h(
            "div",
            { class: "kcl-kpi-card__sub" },
            dropTurns.value.length > 0
              ? `${dropTurns.value.length} ${tr("inspector.chart.dropLegend", null)}`
              : tr("inspector.drop.none", null),
          ),
        ]),
        h("div", { class: "kcl-kpi-card", "data-test": "kcl-kpi-speed" }, [
          h("div", { class: "kcl-kpi-card__label" }, tr("inspector.kpi.speed", null)),
          h(
            "div",
            { class: "kcl-kpi-card__value kcl-mono", title: speedValue },
            speedValue,
          ),
          h(
            "div",
            { class: "kcl-kpi-card__sub kcl-mono", title: speedSub },
            speedSub,
          ),
        ]),
        h("div", { class: "kcl-kpi-card" }, [
          h("div", { class: "kcl-kpi-card__label" }, tr("inspector.kpi.model", null)),
          h(
            "div",
            {
              class: "kcl-kpi-card__value kcl-mono",
              title: (context && context.llm_name) || "",
            },
            (context && context.llm_name) || "--",
          ),
          h(
            "div",
            { class: "kcl-kpi-card__sub" },
            tr("inspector.kpi.messages", { count: anatomy ? anatomy.message_count : 0 }),
          ),
        ]),
      ])
    }

    function renderCosts() {
      const cost = analysis.value.cost_summary
      const branch = cost?.scope === "branch"
      const session = tr("inspector.cost.session", null)
      const scope = branch ? tr("inspector.cost.branch", null) : cost ? session : "—"
      const cell = (text) => h("td", { class: "is-num kcl-mono" }, text)
      const row = (label, estimate, covered, unpriced, coveredTokens) =>
        h("tr", null, [
          h("th", { scope: "row" }, label),
          cell(formatCost(estimate)),
          h("td", {
            class: "is-num kcl-mono",
            title: Number.isFinite(coveredTokens)
              ? `${tr("inspector.table.tokens", null)}: ${formatCostTokens(coveredTokens)}`
              : null,
          }, formatCost(covered)),
          cell(formatCostTokens(unpriced)),
        ])
      const priced = cost?.has_priced ? cost : null
      return h("section", { class: "kcl-card", "data-test": "kcl-section-cost" }, [
        h("div", { class: "kcl-table-wrap" }, [
          h("table", { class: "kcl-table" }, [
            h("thead", null, h("tr", null, [
              h("th", null, tr("inspector.cost.title", null)),
              h("th", { class: "is-num" }, tr("inspector.cost.estimate", null)),
              h("th", { class: "is-num" }, tr("inspector.cost.covered", null)),
              h("th", { class: "is-num" }, tr("inspector.cost.unpriced", null)),
            ])),
            h("tbody", null, [
              row(scope, priced?.cost_usd, priced?.covered_usd, cost?.unpriced_tokens, priced?.covered_tokens),
              // The whole session can have prices even when the current branch has none.
              branch ? row(session, cost.session_cost_usd, cost.session_covered_usd, null, null) : null,
            ]),
          ]),
        ]),
      ])
    }

    function renderAnatomySection() {
      return h("section", { class: "kcl-card", "data-test": "kcl-section-anatomy" }, [
        h("div", { class: "kcl-card__head" }, [
          h("div", null, [
            h("h3", { class: "kcl-card__title" }, tr("inspector.section.anatomy", null)),
            h("p", { class: "kcl-card__hint" }, tr("inspector.section.anatomyHint", null)),
          ]),
        ]),
        h(
          "div",
          { class: "kcl-stacked-bar" },
          bucketEntries.value.map((entry, idx) =>
            entry.tokens > 0
              ? h("div", {
                  key: entry.key,
                  class: ["kcl-stacked-seg", `kcl-bucket-color-${idx}`],
                  style: { width: `${(entry.share * 100).toFixed(2)}%` },
                  title: `${tr(`bucket.${entry.key}`, null)}: ${formatTokens(entry.tokens)} (${entry.pctText})`,
                })
              : null,
          ),
        ),
        h("div", { class: "kcl-table-wrap" }, [
          h("table", { class: "kcl-table" }, [
            h("thead", null, [
              h("tr", null, [
                h("th", null, tr("inspector.table.bucket", null)),
                h("th", { class: "is-num" }, tr("inspector.table.tokens", null)),
                h("th", { class: "is-num" }, tr("inspector.table.share", null)),
              ]),
            ]),
            h(
              "tbody",
              null,
              bucketEntries.value.map((entry, idx) =>
                h("tr", { key: entry.key }, [
                  h("td", null, [
                    h("span", { class: "kcl-bucket-item__name" }, [
                      h("span", { class: ["kcl-swatch", `kcl-bucket-color-${idx}`] }),
                      h("span", null, tr(`bucket.${entry.key}`, null)),
                    ]),
                  ]),
                  h(
                    "td",
                    { class: "is-num kcl-mono" },
                    `${entry.tokens.toLocaleString()} (${formatTokens(entry.tokens)})`,
                  ),
                  h("td", { class: "is-num kcl-mono" }, entry.pctText),
                ]),
              ),
            ),
          ]),
        ]),
      ])
    }

    function renderPromptSections() {
      const sections = analysis.value.anatomy?.top_prompt_sections
      return h("section", { class: "kcl-card", "data-test": "kcl-section-prompt-sections" }, [
        h("h3", { class: "kcl-card__title" }, tr("inspector.section.promptSections", null)),
        !Array.isArray(sections) || !sections.length
          ? h("div", { class: "kcl-popover__empty" }, tr("inspector.section.noPromptSections", null))
          : sections.map((section, index) => {
              const color = `kcl-bucket-color-${BUCKET_ORDER.indexOf(section.bucket)}`
              const share = formatPct(section.share)
              return h("div", { key: index, class: "kcl-prompt-row", "data-test": "kcl-prompt-row" }, [
                h("div", { class: "kcl-prompt-line" }, [
                  h("strong", { class: "kcl-prompt-title" }, section.title),
                  h("span", { class: "kcl-prompt-bucket" }, [
                    h("span", { class: ["kcl-swatch", color] }),
                    tr(`bucket.${section.bucket}`, null),
                  ]),
                  h("span", { class: "kcl-mono kcl-prompt-count" },
                    tr("inspector.section.promptTokens", { count: section.estimated_tokens.toLocaleString() }),
                  ),
                  h("span", { class: "kcl-mono kcl-prompt-share" }, share),
                ]),
                h("div", { class: "kcl-meter", "aria-hidden": "true" }, [
                  h("div", {
                    class: ["kcl-meter__fill", color],
                    style: { width: `${(section.share * 100).toFixed(2)}%` },
                  }),
                ]),
              ])
            }),
      ])
    }

    function renderDropDetails(drop) {
      const details = []
      if (Number.isFinite(drop.before_rate)) {
        details.push(tr("inspector.drop.before", { rate: formatPct(drop.before_rate) }))
      }
      if (Number.isFinite(drop.after_rate)) {
        details.push(tr("inspector.drop.after", { rate: formatPct(drop.after_rate) }))
      }
      if (Number.isFinite(drop.gap_s)) {
        details.push(tr("inspector.drop.gap", { seconds: drop.gap_s }))
      }
      const events = Array.isArray(drop.observed_events) ? drop.observed_events : []
      return [
        details.length ? h("div", { class: "kcl-mono" }, details.join(" · ")) : null,
        drop.event_id != null && !events.some((event) => event.event_id === drop.event_id)
          ? h("div", { class: "kcl-mono" }, tr("inspector.drop.event", { id: drop.event_id }))
          : null,
        events.length
          ? h("div", { class: "kcl-drop-events", "data-test": "kcl-drop-events" }, [
              h("div", { class: "kcl-card__hint" }, tr("inspector.drop.observed", null)),
              ...events.map((event) => {
                const label = event.reason ? tr(`drop.reason.${event.reason}`, null) : ""
                const id = event.event_id != null ? tr("inspector.drop.event", { id: event.event_id }) : ""
                return h("div", null, [id, event.kind, label].filter(Boolean).join(" · "))
              }),
            ])
          : null,
      ]
    }

    function renderCacheSection() {
      const turns = cacheTurns.value
      // Keep the pager mounted across same-target refreshes, including empty samples.
      const targetKey = store.buildTargetKey(analysis.value.target)
      return h("section", { class: "kcl-card", "data-test": "kcl-section-cache" }, [
        h("div", { class: "kcl-card__head" }, [
          h("div", null, [
            h("h3", { class: "kcl-card__title" }, tr("inspector.section.cacheTurns", null)),
            h("p", { class: "kcl-card__hint" }, tr("inspector.section.cacheTurnsHint", null)),
          ]),
        ]),
        turns.length === 0
          ? h("div", { class: "kcl-popover__empty" }, tr("inspector.cacheTurns.empty", null))
          : h("div", { style: { display: "flex", flexDirection: "column", gap: "12px" } }, [
              h(CacheChartSection, { turns, tr }),
              h("div", null, [
                h("div", { class: "kcl-section-label" }, tr("inspector.drop.title", null)),
                dropTurns.value.length === 0
                  ? h("div", { class: "kcl-card__hint" }, tr("inspector.drop.none", null))
                  : h(
                      "div",
                      { class: "kcl-drops-grid" },
                      dropTurns.value.map((turn) =>
                        h("div", { key: `drop-${turn.turn_index}`, class: "kcl-drop-card" }, [
                          h("div", { class: "kcl-drop-card__top" }, [
                            h("span", { class: "kcl-mono" }, `#${turn.turn_index}`),
                            h("span", null, tr(`drop.reason.${turn.drop.reason}`, null)),
                          ]),
                          h(
                            "div",
                            { class: "kcl-mono" },
                            tr("inspector.drop.delta", { delta: formatPct(turn.drop.delta) }),
                          ),
                          ...renderDropDetails(turn.drop),
                        ]),
                      ),
                    ),
              ]),
            ]),
        h(TurnsHistorySection, { key: targetKey, turns, tr }),
      ])
    }

    function renderTopToolsSection() {
      const items = topToolOutputs.value
      return h("section", { class: "kcl-card", "data-test": "kcl-section-tools" }, [
        h("div", { class: "kcl-card__head" }, [
          h("div", null, [
            h("h3", { class: "kcl-card__title" }, tr("inspector.section.topTools", null)),
            h("p", { class: "kcl-card__hint" }, tr("inspector.section.topToolsHint", null)),
          ]),
        ]),
        items.length === 0
          ? h("div", { class: "kcl-popover__empty" }, tr("popover.noToolOutputs", null))
          : h("div", { class: "kcl-table-wrap" }, [
              h("table", { class: "kcl-table" }, [
                h("thead", null, [
                  h("tr", null, [
                    h("th", null, tr("inspector.table.rank", null)),
                    h("th", null, tr("inspector.table.tool", null)),
                    h("th", { class: "is-num" }, tr("inspector.table.turn", null)),
                    h("th", null, tr("inspector.table.target", null)),
                    h("th", { class: "is-num" }, tr("inspector.table.tokens", null)),
                    h("th", { class: "is-num" }, tr("inspector.table.share", null)),
                    h("th", null, tr("inspector.table.preview", null)),
                  ]),
                ]),
                h(
                  "tbody",
                  null,
                  items.map((item, idx) =>
                    h("tr", { key: `${item.call_id || idx}` }, [
                      h("td", { class: "kcl-mono" }, String(idx + 1)),
                      h("td", { class: "kcl-mono" }, item.tool_name || "--"),
                      h(
                        "td",
                        { class: "is-num kcl-mono" },
                        item.turn_index !== null && item.turn_index !== undefined
                          ? `#${item.turn_index}`
                          : "--",
                      ),
                      h(
                        "td",
                        { class: "kcl-cell-path kcl-mono", title: item.target_path || "" },
                        item.target_path || "--",
                      ),
                      h("td", { class: "is-num kcl-mono" }, formatTokens(item.estimated_tokens)),
                      h("td", { class: "is-num kcl-mono" }, formatPct(item.share)),
                      h("td", { class: "kcl-cell-preview kcl-mono" }, item.preview || "--"),
                    ]),
                  ),
                ),
              ]),
            ]),
      ])
    }

    function renderHandoffSection() {
      const handoff = store ? store.state.handoff : { loading: false, error: "", markdown: "" }
      const hasMarkdown = Boolean(handoff.markdown)
      return h("section", { class: "kcl-card", "data-test": "kcl-section-handoff" }, [
        h("div", { class: "kcl-card__head" }, [
          h("div", null, [
            h("h3", { class: "kcl-card__title" }, tr("inspector.section.handoff", null)),
            h("p", { class: "kcl-card__hint" }, tr("inspector.section.handoffHint", null)),
          ]),
        ]),
        h("div", { class: "kcl-handoff-actions" }, [
          h(
            "button",
            {
              type: "button",
              class: "kcl-btn kcl-btn--primary",
              disabled: !store || handoff.loading || (!analysis.value && !store.resolveActiveQuery()),
              "data-test": "kcl-handoff-generate",
              onClick: () => store && void store.fetchHandoff(null),
            },
            tr(
              handoff.loading ? "inspector.handoff.generating" : "inspector.handoff.generate",
              null,
            ),
          ),
          h(
            "button",
            {
              type: "button",
              class: "kcl-btn",
              disabled: !hasMarkdown,
              "data-test": "kcl-handoff-copy",
              onClick: () => void handleCopyHandoff(),
            },
            tr("inspector.handoff.copy", null),
          ),
          h(
            "button",
            {
              type: "button",
              class: "kcl-btn",
              disabled: !hasMarkdown,
              "data-test": "kcl-handoff-download",
              onClick: handleDownloadHandoff,
            },
            tr("inspector.handoff.download", null),
          ),
          hasMarkdown
            ? h(
                "span",
                { class: "kcl-handoff-chars kcl-mono" },
                tr("inspector.handoff.chars", { count: handoff.markdown.length }),
              )
            : null,
        ]),
        handoff.error ? h("div", { class: "kcl-error-box", role: "alert" }, handoff.error) : null,
        hasMarkdown
          ? h(
              "pre",
              { class: "kcl-handoff-pre", "data-test": "kcl-handoff-preview" },
              handoff.markdown,
            )
          : h("div", { class: "kcl-popover__empty" }, tr("inspector.handoff.empty", null)),
      ])
    }

    return () => {
      if (!store) {
        return h("div", { class: "kcl-inspector" }, [
          h("div", { class: "kcl-inspector__inner" }, [
            h("div", { class: "kcl-empty-state" }, tr("inspector.noSelection", null)),
          ]),
        ])
      }

      const sessions = sessionOptions.value
      const sessionSelectVal = selectedSession.value

      return h("div", { class: "kcl-inspector", "data-test": "kcl-inspector" }, [
        h("div", { class: "kcl-inspector__inner" }, [
          h("header", { class: "kcl-inspector__header" }, [
            h("div", null, [
              h("h2", { class: "kcl-inspector__title" }, tr("inspector.title", null)),
              h("p", { class: "kcl-inspector__subtitle" }, tr("inspector.subtitle", null)),
            ]),
            h("div", { style: { display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" } }, [
              h(
                "button",
                {
                  type: "button",
                  class: ["kcl-btn", store.state.followActive ? "kcl-btn--active" : ""],
                  "data-test": "kcl-follow-active",
                  onClick: () => void store.setFollowActive(!store.state.followActive),
                },
                tr(
                  store.state.followActive ? "inspector.following" : "inspector.followActive",
                  null,
                ),
              ),
              h(
                "button",
                {
                  type: "button",
                  class: "kcl-btn",
                  disabled: store.state.analysisLoading || store.state.targetsLoading,
                  "data-test": "kcl-inspector-refresh",
                  onClick: () => void store.refreshActive(),
                },
                tr("inspector.refresh", null),
              ),
            ]),
          ]),

          h("div", { class: "kcl-toolbar" }, [
            h("div", { class: "kcl-segmented", role: "group" }, [
              h(
                "button",
                {
                  type: "button",
                  class: ["kcl-segmented__btn", browseSource.value === "live" ? "is-active" : ""],
                  "data-test": "kcl-source-live",
                  onClick: () => {
                    browseSource.value = "live"
                  },
                },
                `${tr("inspector.sourceLive", null)} (${liveSessions.value.length})`,
              ),
              h(
                "button",
                {
                  type: "button",
                  class: ["kcl-segmented__btn", browseSource.value === "saved" ? "is-active" : ""],
                  "data-test": "kcl-source-saved",
                  onClick: () => {
                    browseSource.value = "saved"
                  },
                },
                `${tr("inspector.sourceSaved", null)} (${savedSessions.value.length})`,
              ),
            ]),
            h("div", { class: "kcl-field" }, [
              h("span", { class: "kcl-field__label" }, tr("inspector.sessionLabel", null)),
              h("input", {
                type: "search",
                class: "kcl-input",
                "data-test": "kcl-session-search",
                "aria-label": tr("inspector.sessionSearch", null),
                placeholder: tr("inspector.sessionSearch", null),
                value: sessionSearch.value,
                onInput: (event) => {
                  sessionSearch.value = event.target.value
                },
              }),
              h(
                "select",
                {
                  ref: sessionSelectEl,
                  "aria-label": tr("inspector.sessionLabel", null),
                  class: "kcl-select",
                  value: sessionSelectVal,
                  disabled: sessions.length === 0,
                  "data-test": "kcl-session-select",
                  onChange: onSessionSelectChange,
                },
                [
                  h(
                    "option",
                    { value: "", selected: sessionSelectVal === "" },
                    sessions.length === 0
                      ? tr("inspector.noSessions", null)
                      : tr("inspector.noSelection", null),
                  ),
                  ...sessions.map(({ id, label }) =>
                    h("option", { key: id, value: id, selected: sessionSelectVal === id }, label),
                  ),
                ],
              ),
            ]),
            h("label", { class: "kcl-field" }, [
              h("span", { class: "kcl-field__label" }, tr("inspector.creatureLabel", null)),
              h(
                "select",
                {
                  ref: creatureSelectEl,
                  class: "kcl-select",
                  value: selectedCreatureValue.value,
                  disabled: creatureOptions.value.length === 0,
                  "data-test": "kcl-creature-select",
                  onChange: onCreatureSelectChange,
                },
                [
                  creatureOptions.value.length === 0 || selectedCreatureValue.value === ""
                    ? h(
                        "option",
                        { value: "", selected: selectedCreatureValue.value === "" },
                        "--",
                      )
                    : null,
                  ...creatureOptions.value.map((opt) =>
                    h(
                      "option",
                      {
                        key: opt.value,
                        value: opt.value,
                        selected: selectedCreatureValue.value === opt.value,
                      },
                      opt.label,
                    ),
                  ),
                ],
              ),
            ]),
          ]),

          store.state.targetsError
            ? h("div", { class: "kcl-error-box", role: "alert" }, store.state.targetsError)
            : null,
          store.state.analysisError
            ? h("div", { class: "kcl-error-box", role: "alert" }, store.state.analysisError)
            : null,

          !analysis.value && store.state.analysisLoading
            ? h("div", { class: "kcl-empty-state" }, tr("inspector.loading", null))
            : !analysis.value
              ? h("div", { class: "kcl-empty-state" }, tr("inspector.noSelection", null))
              : h("div", { style: { display: "flex", flexDirection: "column", gap: "16px" } }, [
                  renderRiskBanner(),
                  renderKpiCards(),
                  renderCosts(),
                  renderAnatomySection(),
                  renderPromptSections(),
                  renderCacheSection(),
                  renderTopToolsSection(),
                  renderHandoffSection(),
                ]),
        ]),
      ])
    }
  },
})
