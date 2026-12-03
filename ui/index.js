/**
 * Kohaku Context Lens UI extension entry module.
 *
 * Registers the shared reactive store, v2-dock stage overlay, Graph creature
 * watermark badge, full-page Context Lens inspector tab, preferences view,
 * and Ctrl+Alt+C toggle command with clean disposal on unload/host switch.
 */

import { defineAsyncComponent } from "vue"
import { defineExtension } from "@kohakuterrarium/ui-sdk"

import { CreatureGraphBadge } from "./src/CreatureGraphBadge.js"
import { DockLensOverlay } from "./src/DockLensOverlay.js"
import { disposeLensStore, initLensStore } from "./src/store.js"

const LazyInspectorTab = defineAsyncComponent(() =>
  import("./src/InspectorTab.js").then((mod) => mod.InspectorTab),
)

const LazySettingsView = defineAsyncComponent(() =>
  import("./src/SettingsView.js").then((mod) => mod.SettingsView),
)

export default defineExtension((kt) => {
  const store = initLensStore(kt)

  kt.registerOverlay("stage", DockLensOverlay)
  kt.registerTab("inspector", LazyInspectorTab)
  kt.registerGraphBadge("watermark", CreatureGraphBadge)
  kt.registerSettingsSection("preferences", LazySettingsView)

  kt.registerCommand("toggle-lens", () => {
    if (!kt.isOverlayVisible("stage")) {
      kt.showOverlay("stage")
    }
    store.togglePopover()
  })

  kt.onDispose(() => {
    disposeLensStore(kt)
  })
})
