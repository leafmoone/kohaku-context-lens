import { computed, defineComponent, h, ref, watch } from "vue"
import { findMaxNumber, formatDurationMs, formatPct, formatTokens, formatTps } from "./utils.js"

const CHART_W = 760
const CHART_H = 220
const CHART_PAD = { left: 54, right: 48, top: 16, bottom: 30 }

function buildLinePaths(points) {
  const paths = []
  let current = []
  for (const pt of points) {
    if (pt === null) {
      if (current.length > 1) paths.push(current.join(" "))
      current = []
    } else {
      current.push(`${current.length === 0 ? "M" : "L"}${pt.x.toFixed(1)},${pt.y.toFixed(1)}`)
    }
  }
  if (current.length > 1) paths.push(current.join(" "))
  return paths
}

export function resolveActiveTurnIndex(turns, hoveredIndex) {
  if (!Array.isArray(turns) || !turns.length) return -1
  if (
    typeof hoveredIndex === "number" &&
    Number.isInteger(hoveredIndex) &&
    hoveredIndex >= 0 &&
    hoveredIndex < turns.length
  ) {
    return hoveredIndex
  }
  return turns.length - 1
}

export const CacheStaticChartLayer = defineComponent({
  name: "CacheStaticChartLayer",
  props: {
    turns: { type: Array, required: true },
    onHoverIndex: { type: Function, required: true },
  },
  setup(props) {
    const staticNodes = computed(() => {
      const turns = props.turns
      if (!turns.length) return []
      const plotW = CHART_W - CHART_PAD.left - CHART_PAD.right
      const plotH = CHART_H - CHART_PAD.top - CHART_PAD.bottom
      const maxPrompt = findMaxNumber(
        turns,
        (turn) => (typeof turn.prompt_tokens === "number" ? turn.prompt_tokens : 0),
        1,
      )
      const step = plotW / turns.length
      const barW = Math.min(28, Math.max(4, step * 0.56))
      const labelStride = Math.max(1, Math.ceil(turns.length / 12))
      const ticks = [0, 0.25, 0.5, 0.75, 1]

      const gridNodes = ticks.flatMap((tick) => {
        const y = CHART_PAD.top + plotH - tick * plotH
        return [
          h("line", {
            x1: String(CHART_PAD.left),
            y1: y.toFixed(1),
            x2: String(CHART_W - CHART_PAD.right),
            y2: y.toFixed(1),
            stroke: "var(--kcl-border)",
            "stroke-dasharray": tick === 0 ? undefined : "3 3",
            "stroke-width": "1",
          }),
          h(
            "text",
            {
              x: String(CHART_PAD.left - 6),
              y: (y + 3).toFixed(1),
              "text-anchor": "end",
              fill: "var(--kcl-text-muted)",
              "font-size": "10",
              "font-family": "var(--font-mono, monospace)",
            },
            formatTokens(Math.round(maxPrompt * tick)),
          ),
          h(
            "text",
            {
              x: String(CHART_W - CHART_PAD.right + 6),
              y: (y + 3).toFixed(1),
              "text-anchor": "start",
              fill: "var(--kcl-text-muted)",
              "font-size": "10",
              "font-family": "var(--font-mono, monospace)",
            },
            `${Math.round(tick * 100)}%`,
          ),
        ]
      })

      const hitPoints = []
      const barNodes = []
      const dotNodes = []
      const hitBandNodes = []
      const xLabels = []

      turns.forEach((turn, idx) => {
        const cx = CHART_PAD.left + step * (idx + 0.5)
        const promptVal = typeof turn.prompt_tokens === "number" ? turn.prompt_tokens : 0
        const cachedVal = typeof turn.cached_tokens === "number" ? turn.cached_tokens : 0
        const barH = Math.max(0, (promptVal / maxPrompt) * plotH)
        const cachedRatio = promptVal > 0 ? Math.min(1, Math.max(0, cachedVal / promptVal)) : 0
        const cachedH = barH * cachedRatio
        const x = cx - barW / 2
        const yPrompt = CHART_PAD.top + plotH - barH
        const yCached = CHART_PAD.top + plotH - cachedH

        barNodes.push(
          h("rect", {
            x: x.toFixed(1),
            y: yPrompt.toFixed(1),
            width: barW.toFixed(1),
            height: barH.toFixed(1),
            rx: "2",
            fill: "var(--kcl-accent)",
            "fill-opacity": "0.24",
          }),
        )

        if (cachedH > 0) {
          barNodes.push(
            h("rect", {
              x: x.toFixed(1),
              y: yCached.toFixed(1),
              width: barW.toFixed(1),
              height: cachedH.toFixed(1),
              rx: "2",
              fill: "var(--kcl-b4)",
              "fill-opacity": "0.45",
            }),
          )
        }

        if (typeof turn.hit_rate === "number" && Number.isFinite(turn.hit_rate)) {
          const clampedRate = Math.min(1, Math.max(0, turn.hit_rate))
          const py = CHART_PAD.top + plotH - clampedRate * plotH
          hitPoints.push({ x: cx, y: py })

          if (turn.drop) {
            dotNodes.push(
              h("circle", {
                cx: cx.toFixed(1),
                cy: py.toFixed(1),
                r: "6",
                fill: "var(--kcl-surface)",
                stroke: "var(--kcl-critical-accent)",
                "stroke-width": "2",
              }),
              h("circle", {
                cx: cx.toFixed(1),
                cy: py.toFixed(1),
                r: "2.6",
                fill: "var(--kcl-critical-accent)",
              }),
            )
          } else {
            dotNodes.push(
              h("circle", {
                cx: cx.toFixed(1),
                cy: py.toFixed(1),
                r: "3",
                fill: "var(--kcl-ok-accent)",
              }),
            )
          }
        } else {
          hitPoints.push(null)
        }

        if (idx % labelStride === 0 || idx === turns.length - 1) {
          xLabels.push(
            h(
              "text",
              {
                x: cx.toFixed(1),
                y: String(CHART_H - 8),
                "text-anchor": "middle",
                fill: "var(--kcl-text-muted)",
                "font-size": "10",
                "font-family": "var(--font-mono, monospace)",
              },
              `#${turn.turn_index}`,
            ),
          )
        }

        hitBandNodes.push(
          h("rect", {
            x: (CHART_PAD.left + step * idx).toFixed(1),
            y: String(CHART_PAD.top),
            width: step.toFixed(1),
            height: String(plotH),
            fill: "transparent",
            tabindex: "0",
            "aria-label": `#${turn.turn_index}`,
            onMouseenter: () => {
              props.onHoverIndex(idx)
            },
            onFocus: () => {
              props.onHoverIndex(idx)
            },
          }),
        )
      })

      const linePaths = buildLinePaths(hitPoints)
      const pathNodes = linePaths.map((d) =>
        h("path", {
          d,
          fill: "none",
          stroke: "var(--kcl-ok-accent)",
          "stroke-width": "2.2",
          "stroke-linejoin": "round",
          "stroke-linecap": "round",
        }),
      )

      return [...gridNodes, ...barNodes, ...pathNodes, ...dotNodes, ...xLabels, ...hitBandNodes]
    })

    return () => h("g", { class: "kcl-chart-static" }, staticNodes.value)
  },
})

export const CacheHoverCrosshair = defineComponent({
  name: "CacheHoverCrosshair",
  props: {
    turns: { type: Array, required: true },
    hoveredIndex: {
      validator: (value) => value === null || typeof value === "number",
      required: true,
    },
  },
  setup(props) {
    return () => {
      const turns = props.turns
      const activeIdx = resolveActiveTurnIndex(turns, props.hoveredIndex)
      if (activeIdx < 0) return null
      const plotW = CHART_W - CHART_PAD.left - CHART_PAD.right
      const plotH = CHART_H - CHART_PAD.top - CHART_PAD.bottom
      const step = plotW / turns.length
      const cx = CHART_PAD.left + step * (activeIdx + 0.5)
      const turn = turns[activeIdx]
      const nodes = [
        h("rect", {
          x: (CHART_PAD.left + step * activeIdx).toFixed(1),
          y: String(CHART_PAD.top),
          width: step.toFixed(1),
          height: String(plotH),
          fill: "var(--kcl-accent)",
          "fill-opacity": "0.10",
          "pointer-events": "none",
        }),
        h("line", {
          x1: cx.toFixed(1),
          y1: String(CHART_PAD.top),
          x2: cx.toFixed(1),
          y2: String(CHART_PAD.top + plotH),
          stroke: "var(--kcl-accent)",
          "stroke-opacity": "0.45",
          "stroke-dasharray": "2 2",
          "stroke-width": "1",
          "pointer-events": "none",
        }),
      ]
      if (turn && typeof turn.hit_rate === "number" && Number.isFinite(turn.hit_rate)) {
        const clampedRate = Math.min(1, Math.max(0, turn.hit_rate))
        const py = CHART_PAD.top + plotH - clampedRate * plotH
        nodes.push(
          h("circle", {
            cx: cx.toFixed(1),
            cy: py.toFixed(1),
            r: turn.drop ? "7.5" : "5.2",
            fill: "none",
            stroke: turn.drop ? "var(--kcl-critical-accent)" : "var(--kcl-ok-accent)",
            "stroke-width": "1.6",
            "pointer-events": "none",
          }),
        )
      }
      return h("g", { class: "kcl-chart-crosshair", "pointer-events": "none" }, nodes)
    }
  },
})

export const CacheHoverTooltip = defineComponent({
  name: "CacheHoverTooltip",
  props: {
    turns: { type: Array, required: true },
    hoveredIndex: {
      validator: (value) => value === null || typeof value === "number",
      required: true,
    },
    tr: { type: Function, required: true },
  },
  setup(props) {
    return () => {
      const activeIdx = resolveActiveTurnIndex(props.turns, props.hoveredIndex)
      if (activeIdx < 0) return null
      const detail = props.turns[activeIdx]
      if (!detail) return null
      const tr = props.tr
      return h("div", { class: "kcl-chart-tooltip kcl-mono" }, [
        h("span", null, `${tr("inspector.table.turn", null)} #${detail.turn_index}`),
        h(
          "span",
          null,
          `${tr("inspector.table.promptTokens", null)}: ${formatTokens(detail.prompt_tokens)}`,
        ),
        h(
          "span",
          null,
          `${tr("inspector.table.cachedTokens", null)}: ${formatTokens(detail.cached_tokens)}`,
        ),
        h(
          "span",
          null,
          `${tr("inspector.table.completionTokens", null)}: ${formatTokens(detail.completion_tokens)}`,
        ),
        h(
          "span",
          null,
          `${tr("inspector.table.hitRate", null)}: ${formatPct(detail.hit_rate)}`,
        ),
        formatDurationMs(detail.ttft_ms) !== "--"
          ? h(
              "span",
              null,
              `${tr("inspector.table.ttft", null)}: ${formatDurationMs(detail.ttft_ms)}`,
            )
          : null,
        formatTps(detail.prefill_tps) !== "--"
          ? h(
              "span",
              null,
              `${tr("inspector.table.ftps", null)}: ${formatTps(detail.prefill_tps)}`,
            )
          : null,
        formatTps(detail.decode_tps) !== "--"
          ? h(
              "span",
              null,
              `${tr("inspector.table.decodeTps", null)}: ${formatTps(detail.decode_tps)}`,
            )
          : null,
        formatTps(detail.e2e_tps) !== "--"
          ? h(
              "span",
              null,
              `${tr("inspector.table.e2eTps", null)}: ${formatTps(detail.e2e_tps)}`,
            )
          : null,
        formatDurationMs(detail.duration_ms) !== "--"
          ? h(
              "span",
              null,
              `${tr("inspector.table.latency", null)}: ${formatDurationMs(detail.duration_ms)}`,
            )
          : null,
        detail.drop
          ? h(
              "span",
              null,
              `${tr("inspector.table.dropReason", null)}: ${tr(`drop.reason.${detail.drop.reason}`, null)} (${tr("inspector.drop.delta", { delta: formatPct(detail.drop.delta) })})`,
            )
          : null,
      ])
    }
  },
})

export const CacheChartSection = defineComponent({
  name: "CacheChartSection",
  props: {
    turns: { type: Array, required: true },
    tr: { type: Function, required: true },
  },
  setup(props) {
    const hoveredArrayIndex = ref(null)

    watch(
      () => props.turns,
      () => {
        hoveredArrayIndex.value = null
      },
    )

    function setHoveredArrayIndex(idx) {
      hoveredArrayIndex.value = idx
    }

    return () => {
      const tr = props.tr
      return h("div", null, [
        h("div", { class: "kcl-chart-legend" }, [
          h("span", { class: "kcl-chart-legend__item" }, [
            h("span", {
              class: "kcl-swatch",
              style: { background: "var(--kcl-accent)", opacity: "0.45" },
            }),
            h("span", null, tr("inspector.chart.promptLegend", null)),
          ]),
          h("span", { class: "kcl-chart-legend__item" }, [
            h("span", { class: "kcl-swatch", style: { background: "var(--kcl-ok-accent)" } }),
            h("span", null, tr("inspector.chart.hitRateLegend", null)),
          ]),
          h("span", { class: "kcl-chart-legend__item" }, [
            h("span", {
              class: "kcl-swatch",
              style: {
                background: "var(--kcl-critical-accent)",
                borderRadius: "9999px",
              },
            }),
            h("span", null, tr("inspector.chart.dropLegend", null)),
          ]),
        ]),
        h("div", { class: "kcl-chart-wrap" }, [
          h(
            "svg",
            {
              class: "kcl-chart-svg",
              viewBox: `0 0 ${CHART_W} ${CHART_H}`,
              role: "img",
              "aria-label": tr("inspector.section.cacheTurns", null),
            },
            [
              h(CacheStaticChartLayer, {
                turns: props.turns,
                onHoverIndex: setHoveredArrayIndex,
              }),
              h(CacheHoverCrosshair, {
                turns: props.turns,
                hoveredIndex: hoveredArrayIndex.value,
              }),
            ],
          ),
        ]),
        h(CacheHoverTooltip, {
          turns: props.turns,
          hoveredIndex: hoveredArrayIndex.value,
          tr,
        }),
      ])
    }
  },
})
