import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NODE_TYPE = "AdaptiveTileCompare";
const UI_KEY = "adaptive_compare";
const PAYLOAD_KEY = "adaptive_compare_payload_v1";
const STATE_KEY = "adaptive_compare_state_v1";
const MODES = ["slide", "side_by_side", "top_bottom"];
const MAX_ZOOM = 16;
const ZOOM_WHEEL_FACTOR = 0.0015;
const MIN_NODE_WIDTH = 460;
const MIN_NODE_HEIGHT = 380;
const DEFAULT_NODE_SIZE = [520, 480];

const MODE_META = {
  slide: {
    label: { zh: "滑动", en: "Slide" },
    title: {
      zh: "移动鼠标或拖动分割线对比（Alt+滚轮缩放图像，放大后左键拖动平移）",
      en: "Move the pointer or drag the divider to compare (Alt+wheel zooms the image; drag with the left button to pan)",
    },
  },
  side_by_side: {
    label: { zh: "左右", en: "Side" },
    title: {
      zh: "左右双拼对比（Alt+滚轮缩放图像，放大后左键拖动平移）",
      en: "Compare side by side (Alt+wheel zooms the image; drag with the left button to pan)",
    },
  },
  top_bottom: {
    label: { zh: "上下", en: "Stack" },
    title: {
      zh: "上下双拼对比（Alt+滚轮缩放图像，放大后左键拖动平移）",
      en: "Compare top and bottom (Alt+wheel zooms the image; drag with the left button to pan)",
    },
  },
};

const STRINGS = {
  zh: {
    notConnected: "未连接",
    connected: "已连接",
    pendingRun: "输入已连接，运行工作流后显示预览。",
    download: (side) => `下载 image-${side}`,
    downloadTitle: (side) => `下载 image-${side} 当前帧（PNG）`,
    downloading: "下载中…",
    downloadFailed: "下载失败",
    empty: "连接 image-a 和 image-b 后运行工作流即可对比；只连接一侧也可以单独查看。",
    loadError: "图像加载失败，请重新运行工作流。",
    batchPrev: "上一帧",
    batchNext: "下一帧",
    batchHint: (current, previewCount, total) => (
      total > previewCount
        ? `第 ${current}/${previewCount} 帧（仅预览前 ${previewCount} 帧，共 ${total} 帧）`
        : `第 ${current}/${previewCount} 帧`
    ),
    reset: "复位",
    resetTitle: "恢复当前模式的初始状态（缩放、平移与分割线）",
    stageLabel: "图像对比区域，移动鼠标或使用左右方向键调整分割线；按住 Alt 滚动滚轮缩放图像，放大后按住左键拖动平移",
  },
  en: {
    notConnected: "Not connected",
    connected: "Connected",
    pendingRun: "Inputs connected. Run the workflow to show the preview.",
    download: (side) => `Download image-${side}`,
    downloadTitle: (side) => `Download the current image-${side} frame as PNG`,
    downloading: "Downloading…",
    downloadFailed: "Download failed",
    empty: "Connect image-a and image-b, then run the workflow to compare. One side can also be viewed alone.",
    loadError: "Image failed to load. Please run the workflow again.",
    batchPrev: "Previous frame",
    batchNext: "Next frame",
    batchHint: (current, previewCount, total) => (
      total > previewCount
        ? `Frame ${current}/${previewCount} (showing the first ${previewCount} of ${total})`
        : `Frame ${current}/${previewCount}`
    ),
    reset: "Reset",
    resetTitle: "Reset the current mode to its initial state (zoom, pan and divider)",
    stageLabel: "Image comparison area. Move the pointer or use the left and right arrow keys to move the divider. Hold Alt and scroll to zoom the image; drag with the left button to pan.",
  },
};

const DOWNLOAD_ICON = `
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
     stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <path d="M12 3v12"></path>
  <path d="m7 10 5 5 5-5"></path>
  <path d="M5 21h14"></path>
</svg>`;

const RESET_ICON = `
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
     stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"></path>
  <path d="M3 3v5h5"></path>
</svg>`;

const EMPTY_ICON = `
<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2"
     stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <rect x="6" y="10" width="26" height="22" rx="3"></rect>
  <path d="m8 27 7-7 6 6 4-4 5 5"></path>
  <rect x="30" y="18" width="12" height="20" rx="3" fill="rgba(17,19,24,.7)"></rect>
  <circle cx="15" cy="17" r="2"></circle>
</svg>`;

const STYLE_ID = "adaptive-tile-compare-style";
const STATES = new Set();
let localeWatcherInstalled = false;

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function createEl(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function getLocale() {
  const usable = (value) => (
    typeof value === "string"
    && value
    && !["auto", "system", "default"].includes(value.toLowerCase())
  );
  try {
    const value = app?.ui?.settings?.getSettingValue?.("Comfy.Locale");
    if (usable(value)) return value;
  } catch (error) {
    // 设置接口不可用时回退到浏览器语言。
  }
  try {
    const value = app?.extensionManager?.setting?.get?.("Comfy.Locale");
    if (usable(value)) return value;
  } catch (error) {
    // 忽略新版/旧版设置接口差异。
  }
  const languages = typeof navigator !== "undefined"
    ? (navigator.languages?.length ? navigator.languages : [navigator.language])
    : [];
  return String(languages.find(Boolean) || "en");
}

function currentLanguage() {
  return getLocale().toLowerCase().startsWith("zh") ? "zh" : "en";
}

function isInputConnected(node, name) {
  const input = (node?.inputs || []).find((item) => item?.name === name);
  if (!input || input.link === null || input.link === undefined) return false;
  const links = node.graph?.links;
  if (links) {
    let link;
    if (typeof links.get === "function") link = links.get(input.link);
    else link = links[input.link];
    if (link === undefined || link === null) return false;
  }
  return true;
}

function getGraphCanvas() {
  const direct = app?.canvas?.canvas || app?.canvas?.canvasEl;
  if (direct && typeof direct.dispatchEvent === "function") return direct;
  return document.querySelector("canvas#graph-canvas, canvas.lgraphcanvas, .graph-canvas canvas");
}

function installStyle() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement("style");
  style.id = STYLE_ID;
  style.textContent = `
    .atc-root {
      --atc-border: var(--border-color, rgba(127, 127, 127, 0.26));
      --atc-hover-bg: rgba(127, 127, 127, 0.14);
      --atc-active-bg: rgba(127, 127, 127, 0.24);
      --atc-focus: rgba(127, 127, 127, 0.72);
      width: 100%;
      height: 100%;
      min-height: 0;
      display: flex;
      flex-direction: column;
      gap: 6px;
      padding: 4px 8px 8px;
      box-sizing: border-box;
      overflow: hidden;
      background: transparent;
      color: var(--input-text, var(--fg-color, #d7dae0));
      font-family: Inter, system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
      font-size: 12px;
      line-height: 1.3;
    }
    /* 节点设置了底色时跟随底色使用浅色文字/半透明高光，与光海节点一致。 */
    .atc-root.is-tinted {
      --atc-border: rgba(255, 255, 255, 0.16);
      --atc-hover-bg: rgba(255, 255, 255, 0.09);
      --atc-active-bg: rgba(255, 255, 255, 0.16);
      --atc-focus: rgba(255, 255, 255, 0.65);
      color: #eee;
    }
    .atc-root *, .atc-root *::before, .atc-root *::after { box-sizing: border-box; }
    .atc-root [hidden] { display: none !important; }

    .atc-toolbar {
      flex: 0 0 auto;
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }
    .atc-modes {
      flex: 1 1 auto;
      min-width: 0;
      display: flex;
      gap: 2px;
      padding: 2px;
      border: 1px solid var(--atc-border);
      border-radius: 8px;
      background: transparent;
    }
    .atc-mode {
      flex: 1 1 0;
      min-width: 0;
      height: 24px;
      padding: 0 6px;
      border: 0;
      border-radius: 6px;
      background: transparent;
      color: inherit;
      font: inherit;
      opacity: 0.68;
      cursor: pointer;
      white-space: nowrap;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }
    .atc-mode:hover { opacity: 1; background: var(--atc-hover-bg); }
    .atc-mode.is-active {
      opacity: 1;
      font-weight: 600;
      color: inherit;
      background: var(--atc-active-bg);
      box-shadow: inset 0 0 0 1px var(--atc-border);
    }
    /* 复位是动作而非模式：移出分段控件，做成与模式按钮等高的独立方形图标按钮。 */
    .atc-reset {
      flex: 0 0 auto;
      width: 24px;
      height: 24px;
      padding: 0;
      border: 1px solid var(--atc-border);
      border-radius: 6px;
      background: transparent;
      color: inherit;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      opacity: 0.82;
    }
    .atc-reset svg { width: 14px; height: 14px; display: block; }
    .atc-reset:hover {
      background: var(--atc-hover-bg);
      border-color: var(--atc-focus);
      opacity: 1;
    }
    .atc-reset.is-idle {
      opacity: 0.34;
      cursor: default;
      background: transparent;
      border-color: var(--atc-border);
    }
    .atc-reset.is-idle:hover {
      opacity: 0.34;
      background: transparent;
      border-color: var(--atc-border);
    }
    .atc-mode:focus-visible,
    .atc-reset:focus-visible,
    .atc-batch-btn:focus-visible,
    .atc-dl:focus-visible {
      outline: 2px solid var(--atc-focus);
      outline-offset: 1px;
    }

    .atc-downloads {
      flex: 0 0 auto;
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      gap: 6px;
    }
    .atc-dl {
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 5px;
      min-width: 0;
      height: 26px;
      padding: 0 8px;
      border: 1px solid var(--atc-border);
      border-radius: 7px;
      background: transparent;
      color: inherit;
      font: inherit;
      cursor: pointer;
      white-space: nowrap;
      overflow: hidden;
    }
    .atc-dl:hover:not(:disabled) {
      background: var(--atc-hover-bg);
      border-color: var(--atc-focus);
    }
    .atc-dl:disabled { opacity: 0.4; cursor: not-allowed; }
    .atc-dl.is-busy { opacity: 0.72; cursor: progress; }
    .atc-dl.is-error { border-color: #b95757; color: #e58a8a; }
    .atc-dl svg { width: 13px; height: 13px; flex: none; }
    .atc-dl-label { min-width: 0; overflow: hidden; text-overflow: ellipsis; }

    .atc-stage {
      position: relative;
      flex: 1 1 0;
      width: 100%;
      min-height: 180px;
      overflow: hidden;
      border-radius: 8px;
      border: 0;
      background: transparent;
      color: inherit;
      touch-action: none;
      user-select: none;
      -webkit-user-select: none;
      outline: none;
    }
    /* 滑动模式：十字光标；放大后：抓取/抓取中。 */
    .atc-stage.is-slide { cursor: crosshair; }
    .atc-stage.is-zoomed { cursor: grab; }
    .atc-stage.is-panning { cursor: grabbing; }
    .atc-stage:focus-visible { box-shadow: 0 0 0 2px var(--atc-focus); }

    .atc-overlay,
    .atc-split,
    .atc-empty,
    .atc-error {
      position: absolute;
      inset: 0;
    }
    .atc-overlay {
      z-index: 1;
      display: flex;
      flex-direction: column;
      min-height: 0;
    }
    .atc-overlay-view {
      position: relative;
      flex: 1 1 0;
      min-height: 0;
      overflow: hidden;
      background: transparent;
    }
    /* 滑动模式的裁剪层：clip-path 始终相对视口，不随缩放平移移动。 */
    .atc-layer {
      position: absolute;
      inset: 0;
      overflow: hidden;
      pointer-events: none;
    }
    .atc-layer-a { z-index: 2; }
    .atc-img {
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      display: block;
      object-fit: contain;
      pointer-events: none;
      user-select: none;
      -webkit-user-drag: none;
      transform-origin: center center;
      will-change: transform;
    }

    /* 分割线参考 rgthree：1px 白色差值混合细线，不带圆形拖柄。 */
    .atc-divider {
      position: absolute;
      top: 0;
      bottom: 0;
      left: 50%;
      width: 1px;
      z-index: 4;
      background: #fff;
      mix-blend-mode: difference;
      pointer-events: none;
      will-change: left;
    }

    .atc-caption-bar {
      flex: 0 0 auto;
      height: 26px;
      padding: 0 10px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      min-width: 0;
    }
    .atc-caption-bar.is-single { justify-content: center; }
    .atc-pane-caption {
      flex: 0 0 auto;
      height: 26px;
      padding: 0 8px;
      display: flex;
      align-items: center;
      justify-content: center;
      min-width: 0;
    }
    .atc-caption {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      min-width: 0;
      font-size: 11px;
      line-height: 1;
      white-space: nowrap;
      color: inherit;
      opacity: 0.85;
      font-variant-numeric: tabular-nums;
    }
    .atc-caption-name {
      flex: none;
      font-weight: 650;
      letter-spacing: 0.01em;
    }
    .atc-caption-meta {
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      opacity: 0.72;
    }
    .atc-caption.is-empty .atc-caption-meta { opacity: 0.45; }

    .atc-batch {
      display: none;
      flex: none;
      align-items: center;
      gap: 1px;
      margin-left: 2px;
    }
    .atc-caption.has-batch .atc-batch { display: inline-flex; }
    .atc-batch-btn {
      width: 18px;
      height: 18px;
      padding: 0;
      border: 0;
      border-radius: 5px;
      background: transparent;
      color: inherit;
      font: inherit;
      font-size: 14px;
      line-height: 1;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      opacity: 0.8;
    }
    .atc-batch-btn:hover:not(:disabled) { background: var(--atc-hover-bg); opacity: 1; }
    .atc-batch-btn:disabled { opacity: 0.3; cursor: default; }
    .atc-batch-count {
      min-width: 26px;
      text-align: center;
      font-size: 11px;
      opacity: 0.82;
      font-variant-numeric: tabular-nums;
    }

    .atc-split {
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      gap: 2px;
      background: rgba(255, 255, 255, 0.20);
    }
    .atc-split.is-vertical {
      grid-template-columns: minmax(0, 1fr);
      grid-template-rows: minmax(0, 1fr) minmax(0, 1fr);
    }
    .atc-pane {
      display: flex;
      flex-direction: column;
      min-width: 0;
      min-height: 0;
      overflow: hidden;
      background: transparent;
    }
    .atc-pane-view {
      position: relative;
      flex: 1 1 0;
      min-height: 0;
      overflow: hidden;
      background: transparent;
    }

    .atc-empty {
      z-index: 2;
      display: flex;
      flex-direction: column;
      min-height: 0;
    }
    .atc-empty-body {
      flex: 1 1 0;
      min-height: 0;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 8px;
      padding: 16px;
      text-align: center;
      color: inherit;
      opacity: 0.62;
      font-size: 12px;
      line-height: 1.55;
      background: transparent;
    }
    .atc-empty-body svg { width: 36px; height: 36px; opacity: 0.65; }
    .atc-error {
      z-index: 8;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 18px;
      text-align: center;
      color: #e8a0a0;
      font-size: 12px;
      background: rgba(17, 19, 24, 0.62);
    }
  `;
  document.head.appendChild(style);
}

function refreshLanguage() {
  for (const state of STATES) {
    try {
      state.renderChrome();
    } catch (error) {
      console.error("[AdaptiveTile] language refresh failed", error);
    }
  }
}

function ensureLocaleWatcher() {
  if (localeWatcherInstalled) return;
  try {
    const entry = app?.ui?.settings?.settingsLookup?.["Comfy.Locale"];
    if (!entry) return;
    const previous = entry.onChange;
    entry.onChange = function (...args) {
      const result = previous?.apply(this, args);
      refreshLanguage();
      return result;
    };
    localeWatcherInstalled = true;
  } catch (error) {
    console.warn("[AdaptiveTile] unable to watch Comfy.Locale changes", error);
  }
}

function emptySide() {
  return { images: [], total: 0, shown: 0 };
}

function normalizeSide(side) {
  if (!side || !Array.isArray(side.images)) return emptySide();
  const images = side.images
    .filter((item) => item && typeof item.filename === "string" && item.filename)
    .map((item, index) => ({
      filename: item.filename,
      subfolder: typeof item.subfolder === "string" ? item.subfolder : "",
      type: typeof item.type === "string" && item.type ? item.type : "temp",
      width: Number(item.width) || 0,
      height: Number(item.height) || 0,
      index: Number.isFinite(Number(item.index)) ? Number(item.index) : index,
    }));
  const total = Math.max(images.length, Number(side.total) || images.length);
  return { images, total, shown: images.length };
}

function normalizePayload(raw) {
  const payload = raw && typeof raw === "object" ? raw : {};
  return { a: normalizeSide(payload.a), b: normalizeSide(payload.b) };
}

function mediaUrl(ref) {
  const query = new URLSearchParams({
    filename: ref.filename,
    type: ref.type || "temp",
    subfolder: ref.subfolder || "",
  }).toString();
  const path = `/view?${query}`;
  try {
    return typeof api?.apiURL === "function" ? api.apiURL(path) : path;
  } catch (error) {
    return path;
  }
}

function buildCaption(side) {
  const el = createEl("div", "atc-caption");
  el.dataset.side = side;
  const name = createEl("span", "atc-caption-name", `image-${side}`);
  const meta = createEl("span", "atc-caption-meta");
  const batch = createEl("span", "atc-batch");
  const prev = createEl("button", "atc-batch-btn", "‹");
  prev.type = "button";
  const count = createEl("span", "atc-batch-count");
  const next = createEl("button", "atc-batch-btn", "›");
  next.type = "button";
  batch.append(prev, count, next);
  el.append(name, meta, batch);
  return { el, meta, batch, prev, count, next };
}

function buildDownloadButton(side) {
  const button = createEl("button", "atc-dl");
  button.type = "button";
  const icon = createEl("span", "atc-dl-icon");
  icon.innerHTML = DOWNLOAD_ICON;
  const label = createEl("span", "atc-dl-label");
  button.append(icon, label);
  return { button, label };
}

function createCompareViewer(node) {
  installStyle();
  ensureLocaleWatcher();

  const savedState = node.properties?.[STATE_KEY] || {};
  const savedSplit = Number(savedState.split);
  const restingSplit = Number.isFinite(savedSplit) ? clamp(savedSplit, 0, 1) : 0.5;

  const root = createEl("div", "atc-root");

  // 第一行：三种对比模式分段控件 + 独立的复位图标按钮。
  const toolbar = createEl("div", "atc-toolbar");
  const modes = createEl("div", "atc-modes");
  const modeButtons = {};
  for (const mode of MODES) {
    const button = createEl("button", "atc-mode");
    button.type = "button";
    button.dataset.mode = mode;
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      setMode(mode);
      button.blur();
    });
    modes.append(button);
    modeButtons[mode] = button;
  }
  const resetButton = createEl("button", "atc-reset is-idle");
  resetButton.type = "button";
  resetButton.innerHTML = RESET_ICON;
  resetButton.addEventListener("click", (event) => {
    event.stopPropagation();
    if (resetButton.getAttribute("aria-disabled") === "true") return;
    resetCurrentView();
    resetButton.blur();
  });
  toolbar.append(modes, resetButton);
  root.append(toolbar);

  // 第二行：两个固定下载按钮。
  const downloads = createEl("div", "atc-downloads");
  const downloadButtons = { a: buildDownloadButton("a"), b: buildDownloadButton("b") };
  downloads.append(downloadButtons.a.button, downloadButtons.b.button);
  root.append(downloads);

  // 预览区。caption 元素只有一份，按模式在不同容器间移动，避免重复显示。
  const stage = createEl("div", "atc-stage");
  stage.tabIndex = -1;

  const overlay = createEl("div", "atc-overlay");
  const overlayView = createEl("div", "atc-overlay-view");
  const overlayImgB = createEl("img", "atc-img");
  const overlayImgA = createEl("img", "atc-img");
  for (const image of [overlayImgA, overlayImgB]) {
    image.draggable = false;
    image.decoding = "async";
    image.alt = "";
  }
  // 裁剪层保持不动，图片在层内缩放/平移，保证分割线不随缩放漂移。
  const layerB = createEl("div", "atc-layer");
  const layerA = createEl("div", "atc-layer atc-layer-a");
  layerB.append(overlayImgB);
  layerA.append(overlayImgA);
  const divider = createEl("div", "atc-divider");
  overlayView.append(layerB, layerA, divider);
  const overlayCaptionBar = createEl("div", "atc-caption-bar");
  overlay.append(overlayView, overlayCaptionBar);

  const split = createEl("div", "atc-split");
  const paneA = createEl("div", "atc-pane");
  const paneB = createEl("div", "atc-pane");
  const paneViewA = createEl("div", "atc-pane-view");
  const paneViewB = createEl("div", "atc-pane-view");
  const splitImgA = createEl("img", "atc-img");
  const splitImgB = createEl("img", "atc-img");
  for (const image of [splitImgA, splitImgB]) {
    image.draggable = false;
    image.decoding = "async";
    image.alt = "";
  }
  const paneCaptionA = createEl("div", "atc-pane-caption");
  const paneCaptionB = createEl("div", "atc-pane-caption");
  paneViewA.append(splitImgA);
  paneViewB.append(splitImgB);
  paneA.append(paneViewA, paneCaptionA);
  paneB.append(paneViewB, paneCaptionB);
  split.append(paneA, paneB);

  const empty = createEl("div", "atc-empty");
  const emptyBody = createEl("div", "atc-empty-body");
  const emptyIcon = createEl("span");
  emptyIcon.innerHTML = EMPTY_ICON;
  const emptyText = createEl("span");
  emptyBody.append(emptyIcon, emptyText);
  const emptyCaptionBar = createEl("div", "atc-caption-bar");
  empty.append(emptyBody, emptyCaptionBar);

  const error = createEl("div", "atc-error");
  stage.append(overlay, split, empty, error);
  root.append(stage);

  const state = {
    node,
    root,
    stage,
    overlay,
    overlayView,
    layerA,
    overlayImgA,
    overlayImgB,
    divider,
    overlayCaptionBar,
    splitView: split,
    splitImgA,
    splitImgB,
    paneViewA,
    paneViewB,
    paneCaptionA,
    paneCaptionB,
    empty,
    emptyText,
    emptyCaptionBar,
    error,
    modeButtons,
    resetButton,
    captions: { a: buildCaption("a"), b: buildCaption("b") },
    downloadButtons,
    mode: MODES.includes(savedState.mode) ? savedState.mode : "slide",
    views: {
      slide: { zoom: 1, panX: 0, panY: 0 },
      side_by_side: { zoom: 1, panX: 0, panY: 0 },
      top_bottom: { zoom: 1, panX: 0, panY: 0 },
    },
    hasAnyImage: false,
    panning: false,
    panStart: null,
    panPointerId: null,
    pointerInsideStage: false,
    restingSplit,
    split: restingSplit,
    dragging: false,
    canCompare: false,
    connected: { a: false, b: false },
    payload: normalizePayload(null),
    indexA: 0,
    indexB: 0,
    downloading: { a: false, b: false },
    downloadError: { a: false, b: false },
    downloadTimers: { a: 0, b: 0 },
    failedImages: new Set(),
  };

  const widget = node.addDOMWidget("adaptive_compare_viewer", "adaptive_compare", root, {
    serialize: false,
    hideOnZoom: false,
    getMinHeight: () => 230,
    getMaxHeight: () => undefined,
    afterResize: () => {
      state.renderImages();
    },
    surfaces: { canvas: "shown", vueNode: "shown", panel: "never" },
  });
  // ComfyUI 0.40+ 通过 visibility.surfaces 判断 DOMWidget 在画布中是否可见。
  if (widget?.visibility?.surfaces) {
    widget.visibility.surfaces.canvas = "shown";
    widget.visibility.surfaces.panel = "never";
    widget.visibility.surfaces.vueNode = "shown";
  }
  if (widget) {
    widget.options ??= {};
    widget.options.minNodeSize = [MIN_NODE_WIDTH, MIN_NODE_HEIGHT];
  }

  const currentRef = (side) => {
    const sideData = state.payload[side];
    const index = side === "a" ? state.indexA : state.indexB;
    return sideData.images[index] || null;
  };

  const persistState = () => {
    node.properties ??= {};
    node.properties[STATE_KEY] = {
      mode: state.mode,
      split: Number(state.restingSplit.toFixed(4)),
    };
  };

  const persistPayload = () => {
    node.properties ??= {};
    node.properties[PAYLOAD_KEY] = state.payload;
  };

  const currentView = () => state.views[state.mode] || state.views.slide;

  // 只有存在可复位的改动（缩放/平移/滑动分割线偏离中点）时才点亮复位按钮。
  const canReset = () => {
    const view = currentView();
    if (view.zoom > 1.0001 || Math.abs(view.panX) > 0.01 || Math.abs(view.panY) > 0.01) return true;
    if (state.mode === "slide") {
      const split = state.dragging ? state.split : state.restingSplit;
      if (Math.abs(split - 0.5) > 0.001) return true;
    }
    return false;
  };

  const updateResetState = () => {
    const active = canReset();
    state.resetButton.classList.toggle("is-idle", !active);
    state.resetButton.setAttribute("aria-disabled", active ? "false" : "true");
  };

  const pointInRect = (event, rect) => {
    if (!rect || rect.width <= 0 || rect.height <= 0) return false;
    const x = Number(event?.clientX);
    const y = Number(event?.clientY);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return false;
    return x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom;
  };

  const pointInStage = (event) => {
    if (!event || !Number.isFinite(event.clientX) || !Number.isFinite(event.clientY)) return false;
    return pointInRect(event, state.stage.getBoundingClientRect());
  };

  // 计算当前模式下的可见图像视口与锚点视口；左右/上下模式取两个分屏的交集约束。
  const getViewGeometry = (event) => {
    const splitMode = state.mode !== "slide" && state.canCompare;
    const sides = [];
    let anchorRect = null;
    if (splitMode) {
      const rects = {
        a: state.paneViewA.getBoundingClientRect(),
        b: state.paneViewB.getBoundingClientRect(),
      };
      for (const side of ["a", "b"]) {
        const ref = currentRef(side);
        const rect = rects[side];
        if (ref && rect.width > 0 && rect.height > 0) sides.push({ rect, ref });
      }
      if (event) {
        if (pointInRect(event, rects.a)) anchorRect = rects.a;
        else if (pointInRect(event, rects.b)) anchorRect = rects.b;
      }
      anchorRect ||= rects.a.width > 0 && rects.a.height > 0 ? rects.a : rects.b;
    } else {
      const rect = state.overlayView.getBoundingClientRect();
      const visibleSides = state.canCompare
        ? ["a", "b"]
        : [currentRef("a") ? "a" : "b"];
      for (const side of visibleSides) {
        const ref = currentRef(side);
        if (ref && rect.width > 0 && rect.height > 0) sides.push({ rect, ref });
      }
      anchorRect = rect;
    }
    return { sides, anchorRect };
  };

  const clampView = () => {
    const view = currentView();
    if (!(view.zoom > 1.0001)) {
      view.zoom = 1;
      view.panX = 0;
      view.panY = 0;
      return;
    }
    const { sides } = getViewGeometry(null);
    if (!sides.length) {
      view.zoom = 1;
      view.panX = 0;
      view.panY = 0;
      return;
    }
    let minX = -Infinity;
    let maxX = Infinity;
    let minY = -Infinity;
    let maxY = Infinity;
    for (const { rect, ref } of sides) {
      if (!(ref.width > 0 && ref.height > 0)) continue;
      const fit = Math.min(rect.width / ref.width, rect.height / ref.height);
      const width = ref.width * fit * view.zoom;
      const height = ref.height * fit * view.zoom;
      const rangeX = Math.max(0, (width - rect.width) / 2);
      const rangeY = Math.max(0, (height - rect.height) / 2);
      minX = Math.max(minX, -rangeX);
      maxX = Math.min(maxX, rangeX);
      minY = Math.max(minY, -rangeY);
      maxY = Math.min(maxY, rangeY);
    }
    if (!Number.isFinite(minX) || minX > maxX) view.panX = 0;
    else view.panX = clamp(view.panX, minX, maxX);
    if (!Number.isFinite(minY) || minY > maxY) view.panY = 0;
    else view.panY = clamp(view.panY, minY, maxY);
  };

  const applyView = () => {
    const view = currentView();
    const transform = `translate3d(${view.panX}px, ${view.panY}px, 0) scale(${view.zoom})`;
    for (const image of [state.overlayImgA, state.overlayImgB, state.splitImgA, state.splitImgB]) {
      image.style.transform = transform;
    }
    const zoomed = view.zoom > 1.0001;
    state.stage.classList.toggle("is-zoomed", zoomed && !state.panning);
    state.stage.classList.toggle("is-panning", state.panning);
    updateResetState();
  };

  // Alt+滚轮：以鼠标位置为锚点缩放图像显示窗口，不改变画布缩放。
  const zoomAt = (event) => {
    const view = currentView();
    const delta = Number(event.deltaY) || 0;
    if (!delta) return;
    const oldZoom = view.zoom;
    const nextZoom = clamp(oldZoom * Math.exp(-delta * ZOOM_WHEEL_FACTOR), 1, MAX_ZOOM);
    if (Math.abs(nextZoom - oldZoom) < 0.0001) return;
    const { anchorRect, sides } = getViewGeometry(event);
    if (sides.length && anchorRect && anchorRect.width > 0 && anchorRect.height > 0) {
      const centerX = event.clientX - anchorRect.left - anchorRect.width / 2;
      const centerY = event.clientY - anchorRect.top - anchorRect.height / 2;
      const ratio = nextZoom / oldZoom;
      view.panX = centerX * (1 - ratio) + view.panX * ratio;
      view.panY = centerY * (1 - ratio) + view.panY * ratio;
    }
    view.zoom = nextZoom;
    clampView();
    applyView();
  };

  const resetCurrentView = () => {
    const view = currentView();
    view.zoom = 1;
    view.panX = 0;
    view.panY = 0;
    if (state.mode === "slide") {
      state.split = 0.5;
      state.restingSplit = 0.5;
    }
    state.panning = false;
    state.dragging = false;
    persistState();
    applySplit();
    applyView();
  };

  const setImage = (image, ref, alt) => {
    if (!ref) {
      image.hidden = true;
      image.removeAttribute("src");
      image.alt = "";
      delete image.dataset.src;
      state.failedImages.delete(image);
      return;
    }
    const url = mediaUrl(ref);
    if (image.dataset.src !== url) {
      image.dataset.src = url;
      state.failedImages.delete(image);
      image.src = url;
    }
    image.alt = alt;
    image.hidden = false;
  };

  const updateErrorOverlay = () => {
    let visibleFailed = false;
    for (const image of state.failedImages) {
      if (!image.hidden) {
        visibleFailed = true;
        break;
      }
    }
    state.error.hidden = !visibleFailed;
    state.error.textContent = STRINGS[currentLanguage()].loadError;
  };

  for (const image of [overlayImgA, overlayImgB, splitImgA, splitImgB]) {
    image.addEventListener("load", () => {
      state.failedImages.delete(image);
      updateErrorOverlay();
    });
    image.addEventListener("error", () => {
      if (!image.hidden) {
        state.failedImages.add(image);
        updateErrorOverlay();
      }
    });
  }

  const applySplit = () => {
    const percent = clamp(state.split, 0, 1) * 100;
    const compareOverlay = state.canCompare && state.mode === "slide";
    if (compareOverlay) {
      state.layerA.style.clipPath = `inset(0 ${100 - percent}% 0 0)`;
      state.layerA.style.webkitClipPath = `inset(0 ${100 - percent}% 0 0)`;
      state.divider.style.left = `${percent}%`;
      state.divider.hidden = false;
      state.stage.setAttribute("aria-valuenow", String(Math.round(percent)));
    } else {
      state.layerA.style.clipPath = "";
      state.layerA.style.webkitClipPath = "";
      state.divider.hidden = true;
    }
    updateResetState();
  };

  const placeCaption = (el, parent) => {
    if (el.parentElement !== parent) parent.appendChild(el);
  };

  const placeCaptions = () => {
    const hasA = Boolean(currentRef("a"));
    const hasB = Boolean(currentRef("b"));
    const captionA = state.captions.a.el;
    const captionB = state.captions.b.el;
    const isSplitMode = state.mode === "side_by_side" || state.mode === "top_bottom";

    if (!hasA && !hasB) {
      placeCaption(captionA, state.emptyCaptionBar);
      placeCaption(captionB, state.emptyCaptionBar);
      captionA.hidden = false;
      captionB.hidden = false;
      state.emptyCaptionBar.classList.remove("is-single");
      return;
    }

    if (isSplitMode && hasA && hasB) {
      placeCaption(captionA, state.paneCaptionA);
      placeCaption(captionB, state.paneCaptionB);
      captionA.hidden = false;
      captionB.hidden = false;
      return;
    }

    // 滑动模式或仅一侧有图：caption 放在预览底部。
    placeCaption(captionA, state.overlayCaptionBar);
    placeCaption(captionB, state.overlayCaptionBar);
    const visibleA = hasA || state.connected.a;
    const visibleB = hasB || state.connected.b;
    captionA.hidden = !visibleA;
    captionB.hidden = !visibleB;
    state.overlayCaptionBar.classList.toggle("is-single", visibleA !== visibleB);
  };

  const renderChrome = () => {
    state.connected.a = isInputConnected(node, "image_a");
    state.connected.b = isInputConnected(node, "image_b");

    const lang = currentLanguage();
    const strings = STRINGS[lang];
    root.lang = lang === "zh" ? "zh-CN" : "en";
    // 节点设置了底色时切换为浅色文字与半透明高光，避免突兀的深色面板。
    root.classList.toggle("is-tinted", Boolean(node.bgcolor || node.color));

    for (const mode of MODES) {
      const button = state.modeButtons[mode];
      const meta = MODE_META[mode];
      button.textContent = meta.label[lang];
      button.title = meta.title[lang];
      button.setAttribute("aria-pressed", mode === state.mode ? "true" : "false");
      button.classList.toggle("is-active", mode === state.mode);
    }
    state.resetButton.title = strings.resetTitle;
    state.resetButton.setAttribute("aria-label", strings.resetTitle);
    updateResetState();

    for (const side of ["a", "b"]) {
      const ref = currentRef(side);
      const sideData = state.payload[side];
      const caption = state.captions[side];
      const download = state.downloadButtons[side];
      const hasImage = Boolean(ref);
      const previewCount = sideData.images.length;
      const index = side === "a" ? state.indexA : state.indexB;
      const showBatch = hasImage && previewCount > 1;

      caption.el.classList.toggle("is-empty", !hasImage);
      caption.el.classList.toggle("has-batch", showBatch);
      caption.meta.textContent = hasImage
        ? (ref.width > 0 && ref.height > 0 ? `${ref.width} × ${ref.height}` : "")
        : (state.connected[side] ? strings.connected : strings.notConnected);
      caption.batch.hidden = !showBatch;
      if (showBatch) {
        caption.count.textContent = `${index + 1}/${previewCount}`;
        caption.prev.disabled = index <= 0;
        caption.next.disabled = index >= previewCount - 1;
        caption.prev.title = strings.batchPrev;
        caption.next.title = strings.batchNext;
        const hint = strings.batchHint(index + 1, previewCount, sideData.total);
        caption.batch.title = hint;
        caption.prev.setAttribute("aria-label", strings.batchPrev);
        caption.next.setAttribute("aria-label", strings.batchNext);
      } else {
        caption.batch.removeAttribute("title");
      }

      const isDownloading = state.downloading[side];
      const hasError = state.downloadError[side];
      download.label.textContent = isDownloading
        ? strings.downloading
        : (hasError ? strings.downloadFailed : strings.download(side));
      download.button.title = strings.downloadTitle(side);
      download.button.disabled = !hasImage || isDownloading;
      download.button.classList.toggle("is-busy", isDownloading);
      download.button.classList.toggle("is-error", hasError && !isDownloading);
    }

    placeCaptions();

    const anyConnected = state.connected.a || state.connected.b;
    state.emptyText.textContent = anyConnected ? strings.pendingRun : strings.empty;
    state.error.textContent = strings.loadError;
    updateErrorOverlay();
    if (state.stage.getAttribute("role") === "slider") {
      state.stage.setAttribute("aria-label", strings.stageLabel);
    }
  };

  const renderImages = () => {
    const refA = currentRef("a");
    const refB = currentRef("b");
    const hasA = Boolean(refA);
    const hasB = Boolean(refB);
    const hasAny = hasA || hasB;
    const canCompare = hasA && hasB;
    state.canCompare = canCompare;
    state.hasAnyImage = hasAny;

    const isSplitMode = state.mode === "side_by_side" || state.mode === "top_bottom";
    const overlayMode = !canCompare || !isSplitMode;

    state.empty.hidden = hasAny;
    state.overlay.hidden = !overlayMode || !hasAny;
    state.splitView.hidden = overlayMode || !canCompare;
    state.stage.classList.toggle("is-slide", canCompare && state.mode === "slide");
    state.stage.tabIndex = canCompare && state.mode === "slide" ? 0 : -1;

    if (!hasAny) {
      state.failedImages.clear();
      state.error.hidden = true;
      state.panning = false;
      applySplit();
      clampView();
      applyView();
      return;
    }

    if (overlayMode) {
      setImage(state.overlayImgA, hasA ? refA : null, "image-a");
      setImage(state.overlayImgB, hasB ? refB : null, "image-b");
      state.splitImgA.hidden = true;
      state.splitImgB.hidden = true;
    } else {
      setImage(state.splitImgA, refA, "image-a");
      setImage(state.splitImgB, refB, "image-b");
      state.splitView.classList.toggle("is-vertical", state.mode === "top_bottom");
      state.overlayImgA.hidden = true;
      state.overlayImgB.hidden = true;
      state.failedImages.delete(state.overlayImgA);
      state.failedImages.delete(state.overlayImgB);
    }

    if (canCompare && state.mode === "slide") {
      state.stage.setAttribute("role", "slider");
      state.stage.setAttribute("aria-label", STRINGS[currentLanguage()].stageLabel);
      state.stage.setAttribute("aria-valuemin", "0");
      state.stage.setAttribute("aria-valuemax", "100");
    } else {
      state.stage.removeAttribute("role");
      state.stage.removeAttribute("aria-label");
      state.stage.removeAttribute("aria-valuemin");
      state.stage.removeAttribute("aria-valuemax");
      state.stage.removeAttribute("aria-valuenow");
    }
    applySplit();
    clampView();
    applyView();
    updateErrorOverlay();
  };

  const setMode = (mode) => {
    if (!MODES.includes(mode) || mode === state.mode) return;
    state.mode = mode;
    if (mode === "slide") {
      state.split = state.restingSplit;
    }
    state.dragging = false;
    state.panning = false;
    persistState();
    renderChrome();
    renderImages();
  };

  const setIndex = (side, delta) => {
    const sideData = state.payload[side];
    if (!sideData.images.length) return;
    const key = side === "a" ? "indexA" : "indexB";
    const next = clamp(state[key] + delta, 0, sideData.images.length - 1);
    if (next === state[key]) return;
    state[key] = next;
    renderChrome();
    renderImages();
  };

  for (const side of ["a", "b"]) {
    const caption = state.captions[side];
    caption.prev.addEventListener("click", (event) => {
      event.stopPropagation();
      setIndex(side, -1);
      caption.prev.blur();
    });
    caption.next.addEventListener("click", (event) => {
      event.stopPropagation();
      setIndex(side, 1);
      caption.next.blur();
    });
  }

  const setPayload = (raw, { persist = true, resetIndex = true } = {}) => {
    state.payload = normalizePayload(raw);
    if (resetIndex) {
      state.indexA = 0;
      state.indexB = 0;
    }
    state.indexA = clamp(state.indexA, 0, Math.max(0, state.payload.a.images.length - 1));
    state.indexB = clamp(state.indexB, 0, Math.max(0, state.payload.b.images.length - 1));
    if (persist) persistPayload();
    renderChrome();
    renderImages();
  };

  const splitFromPointer = (event) => {
    const rect = state.overlayView.getBoundingClientRect();
    if (rect.width <= 0) return;
    state.split = clamp((event.clientX - rect.left) / rect.width, 0, 1);
    applySplit();
  };

  const releaseStagePointer = (event) => {
    if (event && state.stage.hasPointerCapture?.(event.pointerId)) {
      try {
        state.stage.releasePointerCapture(event.pointerId);
      } catch (error) {
        // 指针捕获可能已被浏览器释放。
      }
    }
  };

  const endPan = (event) => {
    if (!state.panning) return;
    state.panning = false;
    state.panStart = null;
    state.panPointerId = null;
    releaseStagePointer(event);
    applyView();
  };

  const finishSlideDrag = (event) => {
    if (!state.dragging) return;
    state.dragging = false;
    state.restingSplit = state.split;
    persistState();
    releaseStagePointer(event);
    updateResetState();
  };

  state.stage.addEventListener("pointerenter", () => {
    state.pointerInsideStage = true;
    root.classList.toggle("is-tinted", Boolean(node.bgcolor || node.color));
  });

  state.stage.addEventListener("pointerdown", (event) => {
    if (event.target?.closest?.("button")) return;
    if (event.button !== undefined && event.button !== 0) return;
    if (!state.hasAnyImage) return;
    const view = currentView();
    // 已放大：按住左键拖动平移图像（同步作用于两侧），不移动画布。
    if (view.zoom > 1.0001) {
      event.preventDefault();
      event.stopPropagation();
      state.panning = true;
      state.panPointerId = event.pointerId ?? null;
      state.panStart = {
        x: event.clientX,
        y: event.clientY,
        panX: view.panX,
        panY: view.panY,
      };
      try {
        state.stage.setPointerCapture?.(event.pointerId);
      } catch (error) {
        // 忽略不支持指针捕获的环境。
      }
      applyView();
      return;
    }
    if (state.mode === "slide" && state.canCompare) {
      event.preventDefault();
      event.stopPropagation();
      state.dragging = true;
      try {
        state.stage.setPointerCapture?.(event.pointerId);
      } catch (error) {
        // 忽略不支持指针捕获的环境。
      }
      splitFromPointer(event);
    }
  });

  state.stage.addEventListener("pointermove", (event) => {
    state.pointerInsideStage = pointInStage(event);
    if (state.panning) {
      if (state.panPointerId !== null && event.pointerId !== undefined && event.pointerId !== state.panPointerId) return;
      if (!state.panStart) return;
      event.preventDefault();
      const view = currentView();
      view.panX = state.panStart.panX + (event.clientX - state.panStart.x);
      view.panY = state.panStart.panY + (event.clientY - state.panStart.y);
      clampView();
      applyView();
      return;
    }
    if (state.mode !== "slide" || !state.canCompare) return;
    if (event.pointerType && event.pointerType !== "mouse" && !state.dragging) return;
    if (!state.dragging && !pointInRect(event, state.overlayView.getBoundingClientRect())) return;
    if (state.dragging) event.preventDefault();
    // rgthree 风格：鼠标在画面上移动时，分割线实时跟随指针。
    splitFromPointer(event);
  });

  const onPointerEnd = (event) => {
    if (state.panning) {
      endPan(event);
      return;
    }
    finishSlideDrag(event);
  };

  state.stage.addEventListener("pointerup", onPointerEnd);
  state.stage.addEventListener("pointercancel", onPointerEnd);
  state.stage.addEventListener("pointerleave", () => {
    state.pointerInsideStage = false;
    if (state.mode === "slide" && state.canCompare && !state.panning) {
      state.restingSplit = state.split;
      persistState();
    }
    updateResetState();
  });

  state.stage.addEventListener("keydown", (event) => {
    if (!state.canCompare || state.mode !== "slide") return;
    let next = null;
    if (event.key === "ArrowLeft") next = state.split - (event.shiftKey ? 0.1 : 0.02);
    else if (event.key === "ArrowRight") next = state.split + (event.shiftKey ? 0.1 : 0.02);
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = 1;
    if (next === null) return;
    event.preventDefault();
    event.stopPropagation();
    state.split = clamp(next, 0, 1);
    state.restingSplit = state.split;
    persistState();
    applySplit();
  });

  // 普通滚轮穿透给画布缩放/平移；Alt+滚轮只缩放节点内的图像显示窗口。
  root.addEventListener("wheel", (event) => {
    if (event.__atcHandled) return;
    if (event.altKey && state.hasAnyImage && pointInStage(event)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      zoomAt(event);
      return;
    }
    const canvas = getGraphCanvas();
    if (!canvas) return;
    event.preventDefault();
    canvas.dispatchEvent(new WheelEvent("wheel", {
      bubbles: true,
      cancelable: true,
      view: window,
      clientX: event.clientX,
      clientY: event.clientY,
      screenX: event.screenX,
      screenY: event.screenY,
      deltaX: event.deltaX,
      deltaY: event.deltaY,
      deltaZ: event.deltaZ,
      deltaMode: event.deltaMode,
      ctrlKey: event.ctrlKey,
      shiftKey: event.shiftKey,
      altKey: event.altKey,
      metaKey: event.metaKey,
    }));
  }, { passive: false });

  // Nodes 2.0 可能在 DOM widget 之前拦截画布滚轮，在捕获阶段先处理 Alt+滚轮。
  const captureAltWheel = (event) => {
    if (!event.altKey || !state.hasAnyImage || !pointInStage(event)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    event.__atcHandled = true;
    zoomAt(event);
  };

  // 阻止浏览器把 Alt 键解释为菜单焦点，避免 Alt+滚轮手势被系统打断。
  const captureAltKey = (event) => {
    if (event.key === "Alt" && state.pointerInsideStage) {
      event.preventDefault();
    }
  };

  window.addEventListener("wheel", captureAltWheel, { capture: true, passive: false });
  window.addEventListener("keydown", captureAltKey, true);

  const downloadCurrentFrame = async (side) => {
    if (state.downloading[side]) return;
    const ref = currentRef(side);
    if (!ref) return;

    state.downloading[side] = true;
    state.downloadError[side] = false;
    if (state.downloadTimers[side]) {
      clearTimeout(state.downloadTimers[side]);
      state.downloadTimers[side] = 0;
    }
    renderChrome();

    try {
      const response = await fetch(mediaUrl(ref), { cache: "no-store" });
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
      const blob = await response.blob();
      const sideData = state.payload[side];
      const index = side === "a" ? state.indexA : state.indexB;
      const multiple = sideData.images.length > 1 || sideData.total > 1;
      const filename = multiple
        ? `image-${side}_${String(index + 1).padStart(2, "0")}.png`
        : `image-${side}.png`;
      const url = URL.createObjectURL(blob);
      try {
        const link = document.createElement("a");
        link.href = url;
        link.download = filename;
        link.style.display = "none";
        document.body.appendChild(link);
        link.click();
        link.remove();
      } finally {
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch (error) {
      console.error("[AdaptiveTile] download failed", error);
      state.downloadError[side] = true;
      state.downloadTimers[side] = window.setTimeout(() => {
        state.downloadError[side] = false;
        state.downloadTimers[side] = 0;
        renderChrome();
      }, 1800);
    } finally {
      state.downloading[side] = false;
      renderChrome();
    }
  };

  for (const side of ["a", "b"]) {
    const button = state.downloadButtons[side].button;
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      downloadCurrentFrame(side);
      button.blur();
    });
  }

  const restoreFromProperties = () => {
    const saved = node.properties?.[STATE_KEY] || {};
    if (MODES.includes(saved.mode)) state.mode = saved.mode;
    const savedSplit = Number(saved.split);
    if (Number.isFinite(savedSplit)) state.restingSplit = clamp(savedSplit, 0, 1);
    state.split = state.restingSplit;
    state.dragging = false;
    state.indexA = 0;
    state.indexB = 0;
    state.payload = normalizePayload(node.properties?.[PAYLOAD_KEY] || null);
    renderChrome();
    renderImages();
  };

  Object.assign(state, {
    setPayload,
    setMode,
    restoreFromProperties,
    renderChrome,
    renderImages,
    refreshConnections: () => {
      state.renderChrome();
    },
    dispose: () => {
      window.removeEventListener("wheel", captureAltWheel, true);
      window.removeEventListener("keydown", captureAltKey, true);
      for (const side of ["a", "b"]) {
        if (state.downloadTimers[side]) clearTimeout(state.downloadTimers[side]);
      }
      state.failedImages.clear();
    },
  });

  // 载入工作流时恢复上次运行留下的预览元数据与显示状态。
  restoreFromProperties();

  if (widget?.element) {
    widget.element.lang = currentLanguage() === "zh" ? "zh-CN" : "en";
  }

  STATES.add(state);
  return state;
}

function ensureViewer(node) {
  if (node.__adaptiveCompare) return node.__adaptiveCompare;
  try {
    node.__adaptiveCompare = createCompareViewer(node);
  } catch (error) {
    console.error("[AdaptiveTile] image compare viewer init failed", error);
  }
  return node.__adaptiveCompare;
}

function applySocketLabels(node) {
  for (const input of node.inputs || []) {
    if (input.name === "image_a") input.label = "image-a";
    else if (input.name === "image_b") input.label = "image-b";
  }
  for (const output of node.outputs || []) {
    if (output.name === "image_a") output.label = "image-a";
    else if (output.name === "image_b") output.label = "image-b";
  }
}

app.registerExtension({
  name: "AdaptiveTile.ImageCompare",

  setup() {
    ensureLocaleWatcher();
  },

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData?.name !== NODE_TYPE) return;

    const computeSize = nodeType.prototype.computeSize;
    nodeType.prototype.computeSize = function (...args) {
      const size = computeSize?.apply(this, args) ?? [DEFAULT_NODE_SIZE[0], DEFAULT_NODE_SIZE[1]];
      size[0] = Math.max(size[0], MIN_NODE_WIDTH);
      size[1] = Math.max(size[1], MIN_NODE_HEIGHT);
      return size;
    };

    const created = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function (...args) {
      const result = created?.apply(this, args);
      applySocketLabels(this);
      const width = Math.max(this.size?.[0] ?? DEFAULT_NODE_SIZE[0], MIN_NODE_WIDTH, DEFAULT_NODE_SIZE[0]);
      const height = Math.max(this.size?.[1] ?? DEFAULT_NODE_SIZE[1], MIN_NODE_HEIGHT, DEFAULT_NODE_SIZE[1]);
      this.setSize?.([width, height]);
      window.setTimeout(() => ensureViewer(this), 0);
      return result;
    };

    const configured = nodeType.prototype.onConfigure;
    nodeType.prototype.onConfigure = function (...args) {
      const result = configured?.apply(this, args);
      applySocketLabels(this);
      window.setTimeout(() => {
        const viewer = ensureViewer(this);
        viewer?.restoreFromProperties?.();
      }, 0);
      return result;
    };

    const connectionsChanged = nodeType.prototype.onConnectionsChange;
    nodeType.prototype.onConnectionsChange = function (...args) {
      const result = connectionsChanged?.apply(this, args);
      applySocketLabels(this);
      // 接线/断线后立即刷新“已连接/未连接”，无需先运行工作流。
      this.__adaptiveCompare?.refreshConnections?.();
      return result;
    };

    const resized = nodeType.prototype.onResize;
    nodeType.prototype.onResize = function (...args) {
      this.size[0] = Math.max(this.size[0], MIN_NODE_WIDTH);
      this.size[1] = Math.max(this.size[1], MIN_NODE_HEIGHT);
      const result = resized?.apply(this, args);
      this.__adaptiveCompare?.renderImages?.();
      return result;
    };

    const executed = nodeType.prototype.onExecuted;
    nodeType.prototype.onExecuted = function (message) {
      const result = executed?.apply(this, arguments);
      const raw = Array.isArray(message?.[UI_KEY]) ? message[UI_KEY][0] : message?.[UI_KEY];
      if (raw && typeof raw === "object" && !raw.preserve) {
        const viewer = ensureViewer(this);
        viewer?.setPayload?.(raw, { persist: true, resetIndex: true });
      }
      return result;
    };

    const removed = nodeType.prototype.onRemoved;
    nodeType.prototype.onRemoved = function (...args) {
      const viewer = this.__adaptiveCompare;
      if (viewer) {
        STATES.delete(viewer);
        viewer.dispose?.();
        delete this.__adaptiveCompare;
      }
      return removed?.apply(this, args);
    };
  },
});
