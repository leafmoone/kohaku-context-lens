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

async function importUiModule(kt, relPath, relativeFallback) {
  let url = ""
  if (kt && typeof kt.assetUrl === "function") {
    try {
      url = kt.assetUrl(relPath)
    } catch (_noToken) {
      url = ""
    }
  }
  if (!url) {
    return relativeFallback()
  }
  try {
    return await import(/* @vite-ignore */ url)
  } catch (_first) {
    if (typeof kt.freshAssetUrl !== "function") {
      throw _first
    }
    const freshUrl = await kt.freshAssetUrl(relPath)
    return import(/* @vite-ignore */ freshUrl)
  }
}

export default defineExtension((kt) => {
  const store = initLensStore(kt)

  const LazyInspectorTab = defineAsyncComponent(() =>
    importUiModule(kt, "src/InspectorTab.js", () => import("./src/InspectorTab.js")).then(
      (mod) => mod.InspectorTab,
    ),
  )

  const LazySettingsView = defineAsyncComponent(() =>
    importUiModule(kt, "src/SettingsView.js", () => import("./src/SettingsView.js")).then(
      (mod) => mod.SettingsView,
    ),
  )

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
