import { computed, defineComponent, h, ref } from "vue"
import { formatCost, formatCostTokens, formatDurationMs, formatPct, formatTokens, formatTps } from "./utils.js"

const TURNS_PAGE_SIZE = 50

export const TurnsHistorySection = defineComponent({
  name: "TurnsHistorySection",
  props: {
    turns: { type: Array, required: true },
    tr: { type: Function, required: true },
  },
  setup(props) {
    const visibleLimit = ref(TURNS_PAGE_SIZE)

    const visibleTurns = computed(() => props.turns.slice(0, visibleLimit.value))

    function showMore() {
      visibleLimit.value += TURNS_PAGE_SIZE
    }

    function showAll() {
      visibleLimit.value = props.turns.length
    }

    return () => {
      const tr = props.tr
      const rows = visibleTurns.value
      if (rows.length === 0) return null
      const total = props.turns.length
      const hasMore = rows.length < total
      const nextStep = Math.min(TURNS_PAGE_SIZE, total - rows.length)
      return h("div", null, [
        h("div", { class: "kcl-table-wrap" }, [
          h("table", { class: "kcl-table" }, [
            h("thead", null, [
              h("tr", null, [
                h("th", null, tr("inspector.table.turn", null)),
                h("th", { class: "is-num" }, tr("inspector.table.promptTokens", null)),
                h("th", { class: "is-num" }, tr("inspector.table.cachedTokens", null)),
                h("th", { class: "is-num" }, tr("inspector.table.completionTokens", null)),
                h("th", { class: "is-num" }, tr("inspector.cost.estimate", null)),
                h("th", { class: "is-num" }, tr("inspector.table.hitRate", null)),
                h("th", { class: "is-num" }, tr("inspector.table.ttft", null)),
                h("th", { class: "is-num" }, tr("inspector.table.ftps", null)),
                h("th", { class: "is-num" }, tr("inspector.table.decodeTps", null)),
                h("th", { class: "is-num" }, tr("inspector.table.e2eTps", null)),
                h("th", { class: "is-num" }, tr("inspector.table.latency", null)),
                h("th", null, tr("inspector.table.dropReason", null)),
              ]),
            ]),
            h(
              "tbody",
              null,
              rows.map((turn) =>
                h("tr", { key: `turn-${turn.turn_index}` }, [
                  h("td", { class: "kcl-mono" }, `#${turn.turn_index}`),
                  h("td", { class: "is-num kcl-mono" }, formatTokens(turn.prompt_tokens)),
                  h("td", { class: "is-num kcl-mono" }, formatTokens(turn.cached_tokens)),
                  h(
                    "td",
                    { class: "is-num kcl-mono" },
                    formatTokens(turn.completion_tokens),
                  ),
                  h("td", {
                    class: "is-num kcl-mono",
                    title: [
                      `${tr("inspector.cost.covered", null)}: ${formatCost(turn.covered_usd)}`,
                      `${tr("inspector.cost.unpriced", null)}: ${formatCostTokens(turn.unpriced_tokens)}`,
                    ].join(" · "),
                  }, formatCost(turn.cost_usd)),
                  h("td", { class: "is-num kcl-mono" }, formatPct(turn.hit_rate)),
                  h("td", { class: "is-num kcl-mono" }, formatDurationMs(turn.ttft_ms)),
                  h("td", { class: "is-num kcl-mono" }, formatTps(turn.prefill_tps)),
                  h("td", { class: "is-num kcl-mono" }, formatTps(turn.decode_tps)),
                  h("td", { class: "is-num kcl-mono" }, formatTps(turn.e2e_tps)),
                  h("td", { class: "is-num kcl-mono" }, formatDurationMs(turn.duration_ms)),
                  h(
                    "td",
                    null,
                    turn.drop
                      ? `${tr(`drop.reason.${turn.drop.reason}`, null)} (${tr("inspector.drop.delta", { delta: formatPct(turn.drop.delta) })})`
                      : "--",
                  ),
                ]),
              ),
            ),
          ]),
        ]),
        hasMore
          ? h("div", { class: "kcl-table-pager" }, [
              h(
                "span",
                { class: "kcl-card__hint" },
                tr("inspector.turns.showing", { shown: rows.length, total }),
              ),
              h("div", { class: "kcl-table-pager__actions" }, [
                h(
                  "button",
                  {
                    type: "button",
                    class: "kcl-btn",
                    onClick: showMore,
                  },
                  tr("inspector.turns.showMore", { step: nextStep }),
                ),
                h(
                  "button",
                  {
                    type: "button",
                    class: "kcl-btn",
                    onClick: showAll,
                  },
                  tr("inspector.turns.showAll", { total }),
                ),
              ]),
            ])
          : null,
      ])
    }
  },
})
