import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NODE_TYPE = "AdaptiveTileCompare";
const UI_KEY = "adaptive_compare";
const PAYLOAD_KEY = "adaptive_compare_payload_v1";
const STATE_KEY = "adaptive_compare_state_v1";
const MODES = ["slide", "side_by_side", "top_bottom"];
const PLAYBACK_SPEEDS = [0.5, 1, 2];
const SYNC_CHECK_INTERVAL_MS = 150;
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
    pendingRun: "已接线，运行工作流后显示预览。",
    stale: "预览已失效，请重新运行工作流。",
    runFailed: "上次运行未生成预览，请检查上游节点（如 Load Image）。",
    download: (side) => `下载 image-${side}`,
    downloadTitle: (side) => `下载 image-${side} 当前帧（PNG）`,
    downloading: "下载中…",
    downloadFailed: "下载失败",
    empty: "连接 image-a 和 image-b 后运行工作流即可对比；只连接一侧也可以单独查看。",
    batchPrev: "上一帧",
    batchNext: "下一帧",
    batchHint: (current, previewCount, total) => (
      total > previewCount
        ? `第 ${current}/${previewCount} 帧（仅预览前 ${previewCount} 帧，共 ${total} 帧）`
        : `第 ${current}/${previewCount} 帧`
    ),
    reset: "复位",
    resetTitle: "恢复当前模式的初始状态（缩放、平移与分割线）",
    fpsTitle: "多帧预览帧率（1–60），仅影响预览视频的播放速度；修改后需重新运行工作流",
    linkOn: "联动",
    linkOff: "独立",
    linkTitleOn: "两侧帧已联动：点击任一帧按钮会同步切换两侧（点击改为独立切换）",
    linkTitleOff: "两侧帧独立切换（点击改为联动）",
    stageLabel: "图像对比区域，移动鼠标或使用左右方向键调整分割线；点击暂停或播放视频；按住 Alt 滚动滚轮缩放图像，放大后按住左键拖动平移",
    play: "播放",
    pause: "暂停",
    timelineTitle: "拖动以同步定位两侧时间",
    speedTitle: "播放速度（0.5× / 1× / 2×）",
    loopOnTitle: "循环播放：开启（点击关闭）",
    loopOffTitle: "循环播放：关闭（点击开启）",
    downloadVideoTitle: (side) => `下载 image-${side} 当前预览帧（PNG，来自视频预览）`,
    videoUnavailable: (total) => `视频预览不可用，已显示首帧（共 ${total} 帧）`,
    mediaError: "视频预览无法解码或播放，请重新运行工作流。",
    mediaErrorShort: "视频无法播放",
    downscaled: (side, sourceW, sourceH, width, height) => (
      `image-${side} 视频预览已缩小：${sourceW} × ${sourceH} → ${width} × ${height}`
    ),
    mixedSizes: (side) => `image-${side} 含不同尺寸帧，已按黑底居中`,
    truncated: (side, count, total) => `image-${side} 仅预览前 ${count}/${total} 帧`,
    durationMismatch: "两侧时长不一致，时间轴以较长一侧为准",
    framesTitle: (count) => `共 ${count} 帧`,
    truncatedTitle: (count, total) => `仅预览前 ${count}/${total} 帧`,
    downscaledTitle: (width, height) => `原始画布 ${width} × ${height}`,
    mixedTitle: "含不同尺寸帧（黑底居中）",
  },
  en: {
    notConnected: "Not connected",
    connected: "Connected",
    pendingRun: "Inputs wired. Run the workflow to show the preview.",
    stale: "Preview expired. Please run the workflow again.",
    runFailed: "The last run produced no preview. Check the upstream nodes (for example, Load Image).",
    download: (side) => `Download image-${side}`,
    downloadTitle: (side) => `Download the current image-${side} frame as PNG`,
    downloading: "Downloading…",
    downloadFailed: "Download failed",
    empty: "Connect image-a and image-b, then run the workflow to compare. One side can also be viewed alone.",
    batchPrev: "Previous frame",
    batchNext: "Next frame",
    batchHint: (current, previewCount, total) => (
      total > previewCount
        ? `Frame ${current}/${previewCount} (showing the first ${previewCount} of ${total})`
        : `Frame ${current}/${previewCount}`
    ),
    reset: "Reset",
    resetTitle: "Reset the current mode to its initial state (zoom, pan and divider)",
    fpsTitle: "Preview frame rate for multi-frame videos (1–60); affects preview playback speed only. Re-run the workflow after changing it.",
    linkOn: "Linked",
    linkOff: "Free",
    linkTitleOn: "Both sides are linked: stepping either side changes both (click to switch to independent stepping)",
    linkTitleOff: "Both sides step independently (click to link them)",
    stageLabel: "Image comparison area. Move the pointer or use the left and right arrow keys to move the divider. Click to pause or play the video. Hold Alt and scroll to zoom the image; drag with the left button to pan.",
    play: "Play",
    pause: "Pause",
    timelineTitle: "Drag to seek both sides together",
    speedTitle: "Playback speed (0.5× / 1× / 2×)",
    loopOnTitle: "Loop playback: on (click to turn off)",
    loopOffTitle: "Loop playback: off (click to turn on)",
    downloadVideoTitle: (side) => `Download the current image-${side} preview frame as PNG (from the video preview)`,
    videoUnavailable: (total) => `Video preview unavailable — showing the first frame (${total} total)`,
    mediaError: "The video preview could not be decoded or played. Please run the workflow again.",
    mediaErrorShort: "Video unavailable",
    downscaled: (side, sourceW, sourceH, width, height) => (
      `image-${side} video preview downscaled: ${sourceW} × ${sourceH} → ${width} × ${height}`
    ),
    mixedSizes: (side) => `image-${side} contains mixed frame sizes (centered on black)`,
    truncated: (side, count, total) => `image-${side} shows the first ${count}/${total} frames`,
    durationMismatch: "Durations differ; the timeline follows the longer side",
    framesTitle: (count) => `${count} frames`,
    truncatedTitle: (count, total) => `First ${count} of ${total} frames`,
    downscaledTitle: (width, height) => `Source canvas ${width} × ${height}`,
    mixedTitle: "Mixed frame sizes (centered on black)",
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

const LINK_ICON = `
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
     stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path>
  <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path>
</svg>`;

const EMPTY_ICON = `
<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2"
     stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <rect x="6" y="10" width="26" height="22" rx="3"></rect>
  <path d="m8 27 7-7 6 6 4-4 5 5"></path>
  <rect x="30" y="18" width="12" height="20" rx="3" fill="rgba(17,19,24,.7)"></rect>
  <circle cx="15" cy="17" r="2"></circle>
</svg>`;

const PLAY_ICON = `
<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
  <path d="M8 5v14l11-7z"></path>
</svg>`;

const PAUSE_ICON = `
<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
  <path d="M7 5h4v14H7zM13 5h4v14h-4z"></path>
</svg>`;

const LOOP_ICON = `
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
     stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <path d="m17 2 4 4-4 4"></path>
  <path d="M3 11v-1a4 4 0 0 1 4-4h14"></path>
  <path d="m7 22-4-4 4-4"></path>
  <path d="M21 13v1a4 4 0 0 1-4 4H3"></path>
</svg>`;

const STYLE_ID = "adaptive-tile-compare-style";
const STATES = new Set();
let localeWatcherInstalled = false;
let executionWatcherInstalled = false;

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
    /* 联动开关：图标 + 短文字，仅在两侧都有多帧时出现；开启时用与激活模式一致的底色。 */
    .atc-link {
      flex: 0 0 auto;
      height: 24px;
      padding: 0 8px;
      border: 1px solid var(--atc-border);
      border-radius: 6px;
      background: transparent;
      color: inherit;
      font: inherit;
      font-size: 11px;
      line-height: 1;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 4px;
      white-space: nowrap;
      opacity: 0.78;
    }
    .atc-link svg { width: 13px; height: 13px; display: block; flex: none; }
    .atc-link:hover {
      background: var(--atc-hover-bg);
      border-color: var(--atc-focus);
      opacity: 1;
    }
    .atc-link.is-on {
      opacity: 1;
      font-weight: 600;
      background: var(--atc-active-bg);
      border-color: var(--atc-focus);
    }
    .atc-mode:focus-visible,
    .atc-reset:focus-visible,
    .atc-link:focus-visible,
    .atc-batch-btn:focus-visible,
    .atc-dl:focus-visible {
      outline: 2px solid var(--atc-focus);
      outline-offset: 1px;
    }
    /* 紧凑帧率控件：替代原生 fps 参数行，嵌在工具栏右侧。 */
    .atc-fps {
      flex: 0 0 auto;
      display: inline-flex;
      align-items: center;
      gap: 3px;
      height: 24px;
      padding: 0 4px 0 7px;
      border: 1px solid var(--atc-border);
      border-radius: 6px;
      color: inherit;
      font-size: 11px;
      line-height: 1;
      white-space: nowrap;
      opacity: 0.82;
    }
    .atc-fps:focus-within {
      opacity: 1;
      background: var(--atc-hover-bg);
      border-color: var(--atc-focus);
      box-shadow: 0 0 0 1px var(--atc-focus);
    }
    .atc-fps-label { opacity: 0.72; }
    .atc-fps-input {
      width: 2ch;
      min-width: 18px;
      padding: 0;
      border: 0;
      outline: none;
      background: transparent;
      color: inherit;
      font: inherit;
      font-size: 11px;
      line-height: 1;
      text-align: right;
      font-variant-numeric: tabular-nums;
    }

    /* 下载按钮为图标按钮，内联在各自角标末尾（滑动/分屏）或底部 caption 末尾（仅单侧）。 */
    .atc-dl {      flex: none;
      width: 20px;
      height: 20px;
      padding: 0;
      border: 0;
      border-radius: 999px;
      background: transparent;
      color: inherit;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      opacity: 0.8;
    }
    .atc-dl:hover:not(:disabled) {
      background: var(--atc-hover-bg);
      opacity: 1;
    }
    .atc-dl:disabled { opacity: 0.32; cursor: not-allowed; }
    .atc-dl.is-busy { opacity: 0.6; cursor: progress; }
    .atc-dl.is-error { color: #e58a8a; opacity: 1; }
    .atc-dl svg { width: 13px; height: 13px; flex: none; }
    .atc-dl-label { display: none; }

    .atc-stage {
      position: relative;
      flex: 1 1 0;
      width: 100%;
      min-height: 180px;
      overflow: hidden;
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
    .atc-empty {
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

    .atc-video {
      object-fit: contain;
      background: transparent;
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
    .atc-capgroup {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      min-width: 0;
    }
    /* 标识角标：紧凑毛玻璃胶囊，半透明深底 + 轻模糊保证任意图片内容上的对比度。
       分屏模式下不随图片缩放/平移移动。 */
    .atc-chip {
      position: absolute;
      top: 8px;
      left: 8px;
      z-index: 3;
      display: inline-flex;
      align-items: center;
      gap: 4px;
      height: 22px;
      max-width: calc(100% - 16px);
      padding: 0 8px;
      border-radius: 999px;
      border: 1px solid rgba(255, 255, 255, 0.16);
      background: rgba(17, 19, 24, 0.72);
      -webkit-backdrop-filter: blur(8px) saturate(1.2);
      backdrop-filter: blur(8px) saturate(1.2);
      box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35);
      color: #f5f6f8;
      overflow: hidden;
      pointer-events: none;
    }
    .atc-chip .atc-caption { opacity: 1; color: #f5f6f8; }
    .atc-chip .atc-caption-meta { opacity: 0.78; }
    .atc-chip .atc-batch { margin-left: 0; }
    .atc-chip .atc-batch-btn { pointer-events: auto; }
    .atc-chip .atc-batch-btn:hover:not(:disabled) { background: rgba(255, 255, 255, 0.14); }
    .atc-chip .atc-batch-btn:focus-visible { outline-color: rgba(255, 255, 255, 0.65); }
    .atc-chip .atc-dl {
      width: 18px;
      height: 18px;
      margin-right: -4px;
      opacity: 0.86;
      pointer-events: auto;
    }
    .atc-chip .atc-dl:hover:not(:disabled) { background: rgba(255, 255, 255, 0.14); opacity: 1; }
    .atc-chip .atc-dl:focus-visible { outline-color: rgba(255, 255, 255, 0.65); }
    /* 滑动模式专用角标：与分屏角标相互独立，A 固定在视口左上、B 固定在视口右上。 */
    .atc-overlay-chip {
      z-index: 5;
      max-width: calc(50% - 12px);
    }
    .atc-overlay-chip-b { left: auto; right: 8px; }
    /* 左右模式：A 角标在各自 pane 左上、B 角标在各自 pane 右上，与滑动模式方位一致。 */
    .atc-split:not(.is-vertical) .atc-chip-b { left: auto; right: 8px; }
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
    /* 联动与独立两态翻页器保持完全一致的几何样式，仅用轻微明度差提示，切换时不产生位移。 */
    .atc-batch.is-dim { opacity: 0.72; }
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
      background: transparent;
    }
    /* 分隔线用 1px 细线绘制，避免整条 split 底色在留白区露出灰色圆角矩形。 */
    .atc-split::after {
      content: "";
      position: absolute;
      top: 0;
      bottom: 0;
      left: 50%;
      width: 1px;
      transform: translateX(-0.5px);
      background: rgba(255, 255, 255, 0.22);
      pointer-events: none;
      z-index: 2;
    }
    .atc-split.is-vertical {
      grid-template-columns: minmax(0, 1fr);
      grid-template-rows: minmax(0, 1fr) minmax(0, 1fr);
    }
    .atc-split.is-vertical::after {
      top: 50%;
      bottom: auto;
      left: 0;
      right: 0;
      width: auto;
      height: 1px;
      transform: translateY(-0.5px);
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

    /* 视频播放控制条：仅在存在视频预览时显示，贴在预览区下方。 */
    .atc-playback {
      flex: 0 0 auto;
      display: flex;
      align-items: center;
      gap: 6px;
      min-width: 0;
      min-height: 26px;
      color: inherit;
    }
    .atc-pb-btn {
      flex: none;
      width: 24px;
      height: 24px;
      padding: 0;
      border: 1px solid var(--atc-border);
      border-radius: 6px;
      background: transparent;
      color: inherit;
      font: inherit;
      font-size: 14px;
      line-height: 1;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      opacity: 0.82;
    }
    .atc-pb-btn svg { width: 13px; height: 13px; display: block; }
    .atc-pb-btn:hover:not(:disabled) {
      background: var(--atc-hover-bg);
      border-color: var(--atc-focus);
      opacity: 1;
    }
    .atc-pb-btn:disabled { opacity: 0.3; cursor: default; }
    .atc-pb-btn.is-on {
      opacity: 1;
      background: var(--atc-active-bg);
      border-color: var(--atc-focus);
    }
    .atc-pb-btn.atc-pb-step {
      width: 20px;
      height: 24px;
      border-color: transparent;
      font-size: 15px;
    }
    .atc-pb-btn.atc-pb-speed {
      width: auto;
      min-width: 34px;
      padding: 0 5px;
      font-size: 11px;
      font-variant-numeric: tabular-nums;
    }
    .atc-pb-btn.atc-pb-speed.is-on { font-weight: 600; }
    .atc-pb-play.is-on { font-weight: 400; }
    .atc-pb-range {
      flex: 1 1 auto;
      min-width: 60px;
      height: 20px;
      margin: 0;
      padding: 0;
      accent-color: var(--atc-focus);
      cursor: pointer;
    }
    .atc-pb-range:disabled { cursor: default; opacity: 0.4; }
    .atc-pb-time,
    .atc-pb-frame {
      flex: none;
      font-size: 11px;
      line-height: 1;
      white-space: nowrap;
      opacity: 0.82;
      font-variant-numeric: tabular-nums;
      font-feature-settings: "tnum" 1;
    }
    /* 固定最小宽度，避免时间 / 帧号位数变化时时间轴与按钮左右跳动。 */
    .atc-pb-time { min-width: 15ch; }
    .atc-pb-frame { min-width: 7.5ch; }
    .atc-notice {
      flex: 0 0 auto;
      padding: 0 2px;
      font-size: 11px;
      line-height: 1.45;
      opacity: 0.78;
      overflow-wrap: anywhere;
    }
    .atc-pb-btn:focus-visible,
    .atc-pb-range:focus-visible {
      outline: 2px solid var(--atc-focus);
      outline-offset: 1px;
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

function applyRunOutcome(failed) {
  for (const state of STATES) {
    const stale = state.stale?.a || state.stale?.b;
    if (state.runFailed === failed && (failed || !stale)) continue;
    state.runFailed = failed;
    if (!failed) state.stale = { a: false, b: false };
    try {
      state.renderChrome();
    } catch (error) {
      console.error("[AdaptiveTile] run outcome refresh failed", error);
    }
  }
}

// 运行结果只用于空态提示：失败时提示检查上游节点，下一次运行开始或成功时清除。
function ensureExecutionWatcher() {
  if (executionWatcherInstalled) return;
  if (typeof api?.addEventListener !== "function") return;
  try {
    api.addEventListener("execution_start", () => applyRunOutcome(false));
    api.addEventListener("execution_success", () => applyRunOutcome(false));
    api.addEventListener("execution_error", () => applyRunOutcome(true));
    api.addEventListener("execution_interrupted", () => applyRunOutcome(true));
    executionWatcherInstalled = true;
  } catch (error) {
    console.warn("[AdaptiveTile] unable to watch execution events", error);
  }
}

function emptySide() {
  return {
    kind: "empty",
    ref: null,
    images: [],
    total: 0,
    shown: 0,
    fallback: null,
  };
}

function normalizeImageRef(item, index) {
  return {
    filename: item.filename,
    subfolder: typeof item.subfolder === "string" ? item.subfolder : "",
    type: typeof item.type === "string" && item.type ? item.type : "temp",
    width: Number(item.width) || 0,
    height: Number(item.height) || 0,
    index: Number.isFinite(Number(item.index)) ? Number(item.index) : index,
  };
}

// payload v2 单侧结构：empty / image（PNG，可带 fallback）/ video（MP4）/ error。
// 同时向后兼容 v1（只有 images 数组的多帧 PNG 序列）。
function normalizeSide(side) {
  if (!side || typeof side !== "object") return emptySide();
  const rawKind = typeof side.kind === "string"
    ? side.kind
    : (Array.isArray(side.images) ? "image" : "empty");
  if (rawKind === "error") {
    return {
      ...emptySide(),
      kind: "error",
      code: typeof side.code === "string" ? side.code : "error",
    };
  }
  if (rawKind === "video") {
    if (typeof side.filename !== "string" || !side.filename) return emptySide();
    const width = Math.max(0, Number(side.width) || 0);
    const height = Math.max(0, Number(side.height) || 0);
    const fpsRaw = Number(side.fps);
    const fps = Number.isFinite(fpsRaw) && fpsRaw > 0 ? fpsRaw : 24;
    const frameCount = Math.max(0, Number(side.frame_count) || 0);
    const durationRaw = Number(side.duration);
    const duration = Number.isFinite(durationRaw) && durationRaw > 0
      ? durationRaw
      : (frameCount > 0 ? frameCount / fps : 0);
    const total = Math.max(frameCount, Number(side.total) || frameCount);
    const subfolder = typeof side.subfolder === "string" ? side.subfolder : "";
    const type = typeof side.type === "string" && side.type ? side.type : "temp";
    return {
      kind: "video",
      ref: { filename: side.filename, subfolder, type, width, height, index: 0 },
      images: [],
      filename: side.filename,
      subfolder,
      type,
      width,
      height,
      source_width: Math.max(width, Number(side.source_width) || width),
      source_height: Math.max(height, Number(side.source_height) || height),
      downscaled: Boolean(side.downscaled),
      fps,
      frame_count: frameCount,
      duration,
      total,
      truncated: Boolean(side.truncated),
      mixed_sizes: Boolean(side.mixed_sizes),
      fallback: null,
      shown: 0,
    };
  }
  if (rawKind !== "image") return emptySide();
  const list = Array.isArray(side.images) ? side.images : [];
  const images = list
    .filter((item) => item && typeof item.filename === "string" && item.filename)
    .map((item, index) => normalizeImageRef(item, index));
  // 兼容只提供平铺字段（filename/width/height）的 image payload。
  if (!images.length && typeof side.filename === "string" && side.filename) {
    images.push({
      filename: side.filename,
      subfolder: typeof side.subfolder === "string" ? side.subfolder : "",
      type: typeof side.type === "string" && side.type ? side.type : "temp",
      width: Number(side.width) || 0,
      height: Number(side.height) || 0,
      index: 0,
    });
  }
  if (!images.length) return emptySide();
  const total = Math.max(images.length, Number(side.total) || images.length);
  const fallback = side.fallback && typeof side.fallback === "object"
    ? {
      code: String(side.fallback.code || "encode_failed"),
      message: String(side.fallback.message || ""),
    }
    : null;
  return {
    kind: "image",
    ref: images[0],
    images,
    total,
    shown: images.length,
    width: images[0].width,
    height: images[0].height,
    fallback,
  };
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
  ensureExecutionWatcher();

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
  const linkButton = createEl("button", "atc-link is-on");
  linkButton.type = "button";
  linkButton.hidden = true;
  const linkIcon = createEl("span", "atc-link-icon");
  linkIcon.innerHTML = LINK_ICON;
  const linkLabel = createEl("span", "atc-link-label");
  linkButton.append(linkIcon, linkLabel);
  linkButton.addEventListener("click", (event) => {
    event.stopPropagation();
    state.linked = !state.linked;
    if (state.linked && canLinkFrames()) {
      // 重新联动时以 A 侧当前帧为基准，让 B 侧对齐（越界则停在末尾）。
      state.indexB = clamp(state.indexA, 0, Math.max(0, state.payload.b.images.length - 1));
    }
    persistState();
    renderChrome();
    renderImages();
    linkButton.blur();
  });
  const fpsControl = createEl("label", "atc-fps");
  const fpsLabel = createEl("span", "atc-fps-label", "fps");
  const fpsInput = createEl("input", "atc-fps-input");
  fpsInput.type = "text";
  fpsInput.inputMode = "numeric";
  fpsInput.maxLength = 2;
  fpsInput.autocomplete = "off";
  fpsInput.spellcheck = false;
  fpsControl.append(fpsLabel, fpsInput);
  toolbar.append(modes, linkButton, fpsControl, resetButton);
  root.append(toolbar);

  // 下载按钮不再独占一行：滑动/分屏模式内联在各自角标末尾，仅单侧模式内联在底部 caption 末尾。
  const downloadButtons = { a: buildDownloadButton("a"), b: buildDownloadButton("b") };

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
  // 滑动模式专用角标，与分屏角标完全独立，避免切换模式时搬动分屏 DOM。
  const overlayChipA = createEl("div", "atc-chip atc-overlay-chip");
  const overlayChipB = createEl("div", "atc-chip atc-overlay-chip atc-overlay-chip-b");
  overlayChipA.hidden = true;
  overlayChipB.hidden = true;
  overlayView.append(layerB, layerA, divider, overlayChipA, overlayChipB);
  const overlayCaptionBar = createEl("div", "atc-caption-bar");
  // 仅单侧时每个分组负责一侧的 caption + 内联下载按钮。
  const captionGroups = {
    a: createEl("div", "atc-capgroup"),
    b: createEl("div", "atc-capgroup"),
  };
  overlayCaptionBar.append(captionGroups.a, captionGroups.b);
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
  // 分屏模式的 caption 角标：叠在各自图片左上角，缩放/平移时保持不动。
  const chipA = createEl("div", "atc-chip atc-chip-a");
  const chipB = createEl("div", "atc-chip atc-chip-b");
  chipA.hidden = true;
  chipB.hidden = true;
  paneViewA.append(splitImgA, chipA);
  paneViewB.append(splitImgB, chipB);
  paneA.append(paneViewA);
  paneB.append(paneViewB);
  split.append(paneA, paneB);

  const empty = createEl("div", "atc-empty");
  const emptyBody = createEl("div", "atc-empty-body");
  const emptyIcon = createEl("span");
  emptyIcon.innerHTML = EMPTY_ICON;
  const emptyText = createEl("span");
  emptyBody.append(emptyIcon, emptyText);
  const emptyCaptionBar = createEl("div", "atc-caption-bar");
  empty.append(emptyBody, emptyCaptionBar);

  // 视频媒体层：每侧只有一个 <video>，在滑动层 / 分屏 pane 之间复用（避免双份解码）。
  const createVideoEl = () => {
    const video = document.createElement("video");
    video.className = "atc-img atc-video";
    video.muted = true;
    video.defaultMuted = true;
    video.playsInline = true;
    video.preload = "auto";
    video.controls = false;
    video.loop = false;
    video.setAttribute("muted", "");
    video.setAttribute("playsinline", "");
    video.setAttribute("aria-hidden", "true");
    video.tabIndex = -1;
    video.disablePictureInPicture = true;
    video.hidden = true;
    return video;
  };
  const videos = { a: createVideoEl(), b: createVideoEl() };

  stage.append(overlay, split, empty);

  const notice = createEl("div", "atc-notice");
  notice.hidden = true;

  const playbackBar = createEl("div", "atc-playback");
  playbackBar.hidden = true;
  const playButton = createEl("button", "atc-pb-btn atc-pb-play");
  playButton.type = "button";
  const playIcon = createEl("span", "atc-pb-icon");
  playButton.append(playIcon);
  const stepPrevBtn = createEl("button", "atc-pb-btn atc-pb-step", "‹");
  stepPrevBtn.type = "button";
  const stepNextBtn = createEl("button", "atc-pb-btn atc-pb-step", "›");
  stepNextBtn.type = "button";
  const timeline = document.createElement("input");
  timeline.type = "range";
  timeline.className = "atc-pb-range";
  timeline.min = "0";
  timeline.max = "1";
  timeline.step = "any";
  timeline.value = "0";
  const timeLabel = createEl("span", "atc-pb-time");
  const frameLabel = createEl("span", "atc-pb-frame");
  const speedButton = createEl("button", "atc-pb-btn atc-pb-speed", "1×");
  speedButton.type = "button";
  const loopButton = createEl("button", "atc-pb-btn atc-pb-loop");
  loopButton.type = "button";
  loopButton.innerHTML = LOOP_ICON;
  playbackBar.append(
    playButton, stepPrevBtn, stepNextBtn, timeline, timeLabel, frameLabel, speedButton, loopButton,
  );

  root.append(stage, notice, playbackBar);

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
    chipA,
    chipB,
    overlayChipA,
    overlayChipB,
    captionGroups,
    empty,
    emptyText,
    emptyCaptionBar,
    modeButtons,
    resetButton,
    linkButton,
    linkLabel,
    fpsControl,
    fpsInput,
    captions: { a: buildCaption("a"), b: buildCaption("b") },
    downloadButtons,
    videos,
    notice,
    playbackBar,
    playButton,
    playIcon,
    stepPrevBtn,
    stepNextBtn,
    timeline,
    timeLabel,
    frameLabel,
    speedButton,
    loopButton,
    playback: {
      playing: false,
      speed: 1,
      loop: true,
      raf: 0,
      lastSyncAt: 0,
      wasPlaying: false,
    },
    scrubbing: false,
    mode: MODES.includes(savedState.mode) ? savedState.mode : "slide",
    linked: savedState.linked !== false,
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
    stale: { a: false, b: false },
    mediaError: { a: false, b: false },
    runFailed: false,
  };

  // ---- 帧率控件（替代原生 fps 参数行） ----
  const findFpsWidget = () => (node.widgets || []).find((item) => item?.name === "fps");

  const readFpsValue = () => {
    const value = Number(findFpsWidget()?.value);
    return Number.isFinite(value) ? clamp(Math.round(value), 1, 60) : 24;
  };

  const syncFpsControl = () => {
    const value = readFpsValue();
    if (document.activeElement !== fpsInput) fpsInput.value = String(value);
    return value;
  };

  const applyFpsValue = (value) => {
    const widget = findFpsWidget();
    if (widget && widget.value !== value) {
      widget.value = value;
      try {
        widget.callback?.(value);
      } catch (error) {
        console.warn("[AdaptiveTile] fps widget callback failed", error);
      }
    }
    fpsInput.value = String(value);
    try {
      node.setDirtyCanvas?.(true, true);
      node.graph?.change?.();
    } catch (error) {
      // 忽略画布刷新失败
    }
  };

  const hideNativeFpsWidget = () => {
    const widget = findFpsWidget();
    if (!widget) return;
    try {
      if ("hidden" in widget) {
        widget.hidden = true;
      } else {
        // 旧版 LiteGraph 不支持 hidden 标记：压缩行高并跳过绘制，widget 值仍会被序列化。
        widget.computeSize = () => [0, -4];
        widget.draw = () => {};
      }
    } catch (error) {
      console.warn("[AdaptiveTile] failed to hide native fps widget", error);
    }
    try {
      if (!widget.options) widget.options = {};
      widget.options.hidden = true;
    } catch (error) {
      // options 可能为只读代理，widget.hidden 已足够隐藏参数行。
    }
  };

  hideNativeFpsWidget();
  syncFpsControl();
  try {
    node.setDirtyCanvas?.(true, true);
  } catch (error) {
    // 忽略画布刷新失败
  }

  fpsControl.addEventListener("pointerdown", (event) => event.stopPropagation());
  fpsControl.addEventListener("click", (event) => event.stopPropagation());
  fpsInput.addEventListener("keydown", (event) => {
    event.stopPropagation();
    if (event.key === "Enter") {
      event.preventDefault();
      fpsInput.blur();
    } else if (event.key === "Escape") {
      event.preventDefault();
      syncFpsControl();
      fpsInput.blur();
    }
  });
  fpsInput.addEventListener("change", () => {
    const raw = fpsInput.value.trim();
    if (/^\d{1,2}$/.test(raw)) {
      const value = Number(raw);
      if (value >= 1 && value <= 60) {
        applyFpsValue(value);
        return;
      }
    }
    syncFpsControl();
  });
  fpsInput.addEventListener("blur", () => {
    syncFpsControl();
  });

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
    if (sideData.kind === "video") return sideData.ref || null;
    if (sideData.kind !== "image") return null;
    const index = side === "a" ? state.indexA : state.indexB;
    return sideData.images[index] || null;
  };

  const formatTime = (seconds) => {
    const value = Math.max(0, Number(seconds) || 0);
    const totalCentis = Math.round(value * 100);
    const minutes = Math.floor(totalCentis / 6000);
    const secs = Math.floor((totalCentis % 6000) / 100);
    const centis = totalCentis % 100;
    return `${minutes}:${String(secs).padStart(2, "0")}.${String(centis).padStart(2, "0")}`;
  };

  const persistState = () => {
    node.properties ??= {};
    node.properties[STATE_KEY] = {
      mode: state.mode,
      split: Number(state.restingSplit.toFixed(4)),
      linked: state.linked,
    };
  };

  // 两侧都至少有 2 个预览帧时，联动开关才有意义。
  const canLinkFrames = () => (
    state.payload.a.images.length > 1 && state.payload.b.images.length > 1
  );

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
    for (const element of [
      state.overlayImgA, state.overlayImgB, state.splitImgA, state.splitImgB,
      state.videos.a, state.videos.b,
    ]) {
      element.style.transform = transform;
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
      return;
    }
    const url = mediaUrl(ref);
    if (image.dataset.src !== url) {
      image.dataset.src = url;
      image.src = url;
    }
    image.alt = alt;
    image.hidden = false;
  };

  const resetSideDownload = (side) => {
    state.downloading[side] = false;
    state.downloadError[side] = false;
    if (state.downloadTimers[side]) {
      clearTimeout(state.downloadTimers[side]);
      state.downloadTimers[side] = 0;
    }
  };

  // ---- 视频媒体层与播放同步 ----
  const sideKind = (side) => state.payload[side].kind;
  const hasPlayableVideo = (side) => {
    const sideData = state.payload[side];
    return sideData.kind === "video"
      && Boolean(sideData.ref)
      && !state.stale[side]
      && !state.mediaError[side];
  };
  const videoSides = () => ["a", "b"].filter(hasPlayableVideo);

  const sideFps = (side) => {
    const fps = Number(state.payload[side].fps);
    return Number.isFinite(fps) && fps > 0 ? fps : 24;
  };

  const sideDuration = (side) => {
    const sideData = state.payload[side];
    const duration = Number(sideData.duration);
    if (Number.isFinite(duration) && duration > 0) return duration;
    const video = state.videos[side];
    const mediaDuration = Number(video?.duration);
    return Number.isFinite(mediaDuration) && mediaDuration > 0 ? mediaDuration : 0;
  };

  const playbackDuration = () => {
    const sides = videoSides();
    if (!sides.length) return 0;
    return Math.max(...sides.map((side) => sideDuration(side)));
  };

  const resetVideo = (side) => {
    const video = state.videos[side];
    if (!video) return;
    try {
      video.pause();
    } catch (error) {
      // 忽略暂停失败
    }
    if (video.dataset.src || video.getAttribute("src")) {
      delete video.dataset.src;
      video.removeAttribute("src");
      try {
        video.load();
      } catch (error) {
        // 忽略重置失败
      }
    }
    video.hidden = true;
    try {
      video.currentTime = 0;
    } catch (error) {
      // 无媒体源时设置 currentTime 可能抛错
    }
  };

  const stopTicking = () => {
    if (state.playback.raf && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(state.playback.raf);
    }
    state.playback.raf = 0;
  };

  const masterTime = () => {
    const sides = videoSides();
    if (!sides.length) return 0;
    if (sides.length === 1) {
      const video = state.videos[sides[0]];
      return Number.isFinite(video?.currentTime) ? video.currentTime : 0;
    }
    const videoA = state.videos.a;
    const videoB = state.videos.b;
    const durationA = sideDuration("a");
    const durationB = sideDuration("b");
    const aDone = durationA > 0 && (videoA.ended || videoA.currentTime >= durationA - 1 / sideFps("a"));
    const bDone = durationB > 0 && (videoB.ended || videoB.currentTime >= durationB - 1 / sideFps("b"));
    // A 为主时钟；A 较短并已到末尾后改以 B 为主时钟，保证较长一侧继续推进。
    if (aDone && !bDone) return videoB.currentTime;
    if (bDone && !aDone) return videoA.currentTime;
    if (aDone && bDone) return Math.max(durationA, durationB);
    return videoA.currentTime;
  };

  const seekAll = (time) => {
    for (const side of videoSides()) {
      const video = state.videos[side];
      const duration = sideDuration(side);
      const target = duration > 0
        ? clamp(time, 0, Math.max(0, duration - 0.0005))
        : Math.max(0, Number(time) || 0);
      try {
        video.currentTime = target;
      } catch (error) {
        // 忽略定位错误
      }
    }
    return time;
  };

  const syncTolerance = () => {
    const sides = videoSides();
    let fps = Infinity;
    for (const side of sides) fps = Math.min(fps, sideFps(side));
    return 0.5 / (Number.isFinite(fps) ? fps : 24);
  };

  // 播放中以 A 为主时钟按时间同步 B；只有偏差超过半帧阈值才 seek，避免高频抖动。
  const syncVideos = () => {
    const sides = videoSides();
    if (sides.length < 2 || state.scrubbing) return;
    const time = masterTime();
    if (!Number.isFinite(time)) return;
    const threshold = syncTolerance();
    for (const side of sides) {
      const video = state.videos[side];
      const duration = sideDuration(side);
      const fps = sideFps(side);
      if (duration > 0 && time >= duration - 0.5 / fps) {
        // 较短一侧已到末尾：停在末帧并暂停，避免被反复 seek 到超出时长的位置。
        if (!video.paused) {
          try {
            video.pause();
          } catch (error) {
            // 忽略
          }
        }
        const lastFrameTime = Math.max(0, duration - 1 / fps);
        if (!video.seeking && Math.abs(video.currentTime - lastFrameTime) > threshold) {
          try {
            video.currentTime = lastFrameTime;
          } catch (error) {
            // 忽略
          }
        }
        continue;
      }
      if (video.seeking) continue;
      if (Math.abs(video.currentTime - time) > threshold) {
        try {
          video.currentTime = clamp(time, 0, Math.max(0, duration - 0.0005));
        } catch (error) {
          // 忽略
        }
      }
    }
  };

  const updateNotice = () => {
    const lang = currentLanguage();
    const strings = STRINGS[lang];
    const prefix = (side) => (lang === "zh" ? `image-${side}：` : `image-${side}: `);
    const parts = [];
    const anyMedia = Boolean(currentRef("a") || currentRef("b"));
    for (const side of ["a", "b"]) {
      const sideData = state.payload[side];
      if (sideData.kind === "image" && sideData.fallback) {
        parts.push(`${prefix(side)}${strings.videoUnavailable(sideData.total)}`);
      }
      // 两侧都没有可用媒体时由空态正文显示错误，避免重复提示。
      if (state.mediaError[side] && anyMedia) {
        parts.push(`${prefix(side)}${strings.mediaError}`);
      }
      if (sideData.kind === "video") {
        if (sideData.downscaled) {
          parts.push(strings.downscaled(
            side, sideData.source_width, sideData.source_height, sideData.width, sideData.height,
          ));
        }
        if (sideData.mixed_sizes) parts.push(strings.mixedSizes(side));
        if (sideData.truncated) parts.push(strings.truncated(side, sideData.frame_count, sideData.total));
      }
    }
    const sideA = state.payload.a;
    const sideB = state.payload.b;
    if (sideA.kind === "video" && sideB.kind === "video"
      && !state.mediaError.a && !state.mediaError.b) {
      const tolerance = 0.5 / Math.min(sideFps("a"), sideFps("b"));
      if (Math.abs(sideDuration("a") - sideDuration("b")) > tolerance) {
        parts.push(strings.durationMismatch);
      }
    }
    state.notice.textContent = parts.join(lang === "zh" ? "；" : "; ");
    state.notice.hidden = parts.length === 0;
  };

  const playbackFrameCount = (sides) => Math.max(1, ...sides.map((side) => {
    const count = Number(state.payload[side].frame_count);
    if (count > 0) return count;
    return Math.round(sideDuration(side) * sideFps(side)) || 1;
  }));

  const updatePlaybackUI = (forcedTime) => {
    const sides = videoSides();
    const showBar = sides.length > 0;
    state.playbackBar.hidden = !showBar;
    if (!showBar) {
      if (state.playback.playing) {
        state.playback.playing = false;
        stopTicking();
      }
      state.playback.wasPlaying = false;
      state.scrubbing = false;
      return;
    }
    const strings = STRINGS[currentLanguage()];
    const duration = playbackDuration();
    const time = Number.isFinite(forcedTime)
      ? forcedTime
      : (state.scrubbing ? Number(state.timeline.value) : masterTime());
    const shownTime = clamp(Number.isFinite(time) ? time : 0, 0, Math.max(duration, 0));
    state.timeline.max = String(Math.max(duration, 0.001));
    if (!state.scrubbing) state.timeline.value = String(shownTime);
    state.timeline.disabled = !(duration > 0);
    state.timeLabel.textContent = `${formatTime(shownTime)} / ${formatTime(duration)}`;

    const master = sides.includes("a") ? "a" : "b";
    const fps = sideFps(master);
    const frameCount = playbackFrameCount(sides);
    const frame = clamp(Math.floor(shownTime * fps + 1e-3), 0, frameCount - 1);
    state.frameLabel.textContent = `${frame + 1}/${frameCount}`;

    const playing = state.playback.playing;
    state.playIcon.innerHTML = playing ? PAUSE_ICON : PLAY_ICON;
    const playTitle = playing ? strings.pause : strings.play;
    state.playButton.title = playTitle;
    state.playButton.setAttribute("aria-label", playTitle);
    state.playButton.setAttribute("aria-pressed", playing ? "true" : "false");
    state.playButton.classList.toggle("is-on", playing);
    state.stepPrevBtn.title = strings.batchPrev;
    state.stepPrevBtn.setAttribute("aria-label", strings.batchPrev);
    state.stepNextBtn.title = strings.batchNext;
    state.stepNextBtn.setAttribute("aria-label", strings.batchNext);
    state.stepPrevBtn.disabled = frame <= 0;
    state.stepNextBtn.disabled = frame >= frameCount - 1;
    state.timeline.title = strings.timelineTitle;
    state.timeline.setAttribute("aria-label", strings.timelineTitle);
    state.speedButton.textContent = `${state.playback.speed}×`;
    state.speedButton.title = strings.speedTitle;
    state.speedButton.setAttribute("aria-label", strings.speedTitle);
    state.speedButton.classList.toggle("is-on", state.playback.speed !== 1);
    state.loopButton.classList.toggle("is-on", state.playback.loop);
    state.loopButton.setAttribute("aria-pressed", state.playback.loop ? "true" : "false");
    const loopTitle = state.playback.loop ? strings.loopOnTitle : strings.loopOffTitle;
    state.loopButton.title = loopTitle;
    state.loopButton.setAttribute("aria-label", loopTitle);
  };

  const playAll = () => {
    const sides = videoSides();
    if (!sides.length) return;
    const duration = playbackDuration();
    const time = masterTime();
    const allAtEnd = duration > 0 && sides.every((side) => {
      const video = state.videos[side];
      const sideEnd = sideDuration(side);
      return video.ended || (sideEnd > 0 && video.currentTime >= sideEnd - 0.02);
    });
    const restart = allAtEnd || (duration > 0 && time >= duration - 0.02);
    if (restart) seekAll(0);
    const startTime = restart ? 0 : time;
    state.playback.playing = true;
    const attempts = [];
    for (const side of sides) {
      const video = state.videos[side];
      const sideEnd = sideDuration(side);
      video.playbackRate = state.playback.speed;
      if (sideEnd > 0 && startTime >= sideEnd - 0.001 && duration > sideEnd + 0.001) {
        // 较短一侧停在末帧：不调用 play()（会从头重启），等待循环或重新定位。
        try {
          video.pause();
        } catch (error) {
          // 忽略
        }
        continue;
      }
      try {
        const promise = video.play();
        if (promise && typeof promise.then === "function") {
          attempts.push(promise.then(() => true).catch(() => false));
        } else {
          attempts.push(Promise.resolve(true));
        }
      } catch (error) {
        attempts.push(Promise.resolve(false));
      }
    }
    if (attempts.length) {
      Promise.all(attempts).then((results) => {
        // 所有 play() 都被浏览器拒绝（例如不支持自动播放）时回到暂停态。
        if (state.playback.playing && results.length && results.every((ok) => !ok)) {
          pauseAll();
        }
      });
    }
    startTicking();
    updatePlaybackUI();
  };

  const pauseAll = ({ quiet = false } = {}) => {
    state.playback.playing = false;
    for (const side of videoSides()) {
      try {
        state.videos[side].pause();
      } catch (error) {
        // 忽略
      }
    }
    stopTicking();
    if (!quiet) updatePlaybackUI();
  };

  const tick = () => {
    if (!state.playback.playing) {
      state.playback.raf = 0;
      return;
    }
    if (state.scrubbing) {
      state.playback.raf = requestAnimationFrame(tick);
      return;
    }
    const sides = videoSides();
    if (!sides.length) {
      state.playback.playing = false;
      state.playback.raf = 0;
      updatePlaybackUI();
      return;
    }
    const now = typeof performance !== "undefined" && performance.now
      ? performance.now()
      : Date.now();
    if (now - state.playback.lastSyncAt >= SYNC_CHECK_INTERVAL_MS) {
      state.playback.lastSyncAt = now;
      syncVideos();
    }
    const duration = playbackDuration();
    const endedAll = duration > 0 && sides.every((side) => {
      const video = state.videos[side];
      const sideEnd = sideDuration(side);
      return video.ended || (sideEnd > 0 && video.currentTime >= sideEnd - 0.02);
    });
    if (endedAll) {
      if (state.playback.loop) {
        seekAll(0);
        playAll();
      } else {
        state.playback.playing = false;
        for (const side of sides) {
          try {
            state.videos[side].pause();
          } catch (error) {
            // 忽略
          }
        }
        state.playback.raf = 0;
        updatePlaybackUI(duration);
        renderChrome();
        return;
      }
    } else {
      updatePlaybackUI();
    }
    state.playback.raf = requestAnimationFrame(tick);
  };

  const startTicking = () => {
    if (state.playback.raf || typeof requestAnimationFrame !== "function") return;
    state.playback.lastSyncAt = 0;
    state.playback.raf = requestAnimationFrame(tick);
  };

  const stepFrame = (delta) => {
    const sides = videoSides();
    if (!sides.length) return;
    if (state.playback.playing) pauseAll({ quiet: true });
    const master = sides.includes("a") ? "a" : "b";
    const fps = sideFps(master);
    const frameCount = playbackFrameCount(sides);
    const currentFrame = clamp(Math.floor(masterTime() * fps + 1e-3), 0, frameCount - 1);
    const nextFrame = clamp(currentFrame + delta, 0, frameCount - 1);
    seekAll(nextFrame / fps);
    updatePlaybackUI(nextFrame / fps);
  };

  // 清空一侧预览（断线或加载失败）；stale 表示预览文件失效，mediaError 表示文件存在但无法解码/播放。
  const clearSide = (side, { stale = false, mediaError = false, render = true } = {}) => {
    const sideData = state.payload[side];
    const hadContent = sideData.kind !== "empty"
      || state.stale[side]
      || state.mediaError[side]
      || state.downloading[side]
      || state.downloadError[side];
    resetVideo(side);
    state.payload[side] = emptySide();
    if (side === "a") state.indexA = 0;
    else state.indexB = 0;
    state.stale[side] = stale;
    state.mediaError[side] = mediaError;
    resetSideDownload(side);
    if (state.playback.playing && !videoSides().length) {
      state.playback.playing = false;
      stopTicking();
    }
    if (render && hadContent) {
      renderChrome();
      renderImages();
    }
    return hadContent;
  };

  // 视频元素复用：按当前布局放进滑动裁剪层（layerA/B）或分屏 pane（paneViewA/B）。
  const placeVideo = (side, overlayMode) => {
    const video = state.videos[side];
    if (!hasPlayableVideo(side)) {
      resetVideo(side);
      return;
    }
    const slot = overlayMode
      ? (side === "a" ? layerA : layerB)
      : (side === "a" ? paneViewA : paneViewB);
    if (video.parentElement !== slot) {
      const wasPlaying = state.playback.playing && !video.paused;
      slot.insertBefore(video, slot.firstChild);
      if (wasPlaying) {
        try {
          const promise = video.play();
          if (promise?.catch) promise.catch(() => {});
        } catch (error) {
          // 忽略重新挂载后的播放失败
        }
      }
    }
    const url = mediaUrl(state.payload[side].ref);
    if (video.dataset.src !== url) {
      video.dataset.src = url;
      video.src = url;
      try {
        video.load();
      } catch (error) {
        // 忽略加载调用失败
      }
    }
    video.hidden = false;
    video.muted = true;
    video.loop = false;
    try {
      video.playbackRate = state.playback.speed;
    } catch (error) {
      // 忽略播放速率设置失败
    }
  };

  // 视频加载/解码失败：文件仍在 → mediaError（无法解码/播放）；文件不存在 → stale（预览失效）。
  const handleVideoError = async (side) => {
    const video = state.videos[side];
    if (!video || !video.dataset.src) return;
    // 已被新的 src 替换后迟到的旧 error 事件：error 属性会被重置为 null。
    if (!video.error) return;
    const sideData = state.payload[side];
    if (sideData.kind !== "video" || !sideData.ref) return;
    const expectedUrl = mediaUrl(sideData.ref);
    if (video.dataset.src !== expectedUrl) return;
    let fileExists = false;
    try {
      const response = await fetch(expectedUrl, {
        headers: { Range: "bytes=0-0" },
        cache: "no-store",
      });
      fileExists = Boolean(
        response && (response.ok || response.status === 206 || response.status === 416),
      );
    } catch (error) {
      fileExists = false;
    }
    const current = state.payload[side];
    if (current.kind !== "video" || !current.ref || mediaUrl(current.ref) !== expectedUrl) return;
    if (video.dataset.src !== expectedUrl) return;
    if (fileExists) clearSide(side, { mediaError: true });
    else clearSide(side, { stale: true });
  };

  const imageSides = new Map([
    [overlayImgA, "a"],
    [splitImgA, "a"],
    [overlayImgB, "b"],
    [splitImgB, "b"],
  ]);
  for (const [image, side] of imageSides) {
    image.addEventListener("load", () => {
      if (image.hidden) return;
      if (state.stale[side]) {
        state.stale[side] = false;
        renderChrome();
      }
    });
    image.addEventListener("error", () => {
      if (image.hidden) return;
      if (sideKind(side) !== "image") return;
      if (!state.payload[side].images.length) return;
      // 预览临时文件失效：丢弃该侧元数据，避免继续显示假帧数/可点下载，也不遮挡另一侧。
      clearSide(side, { stale: true });
    });
  }

  for (const side of ["a", "b"]) {
    const video = state.videos[side];
    video.addEventListener("loadedmetadata", () => updatePlaybackUI());
    video.addEventListener("loadeddata", () => updatePlaybackUI());
    video.addEventListener("ended", () => updatePlaybackUI());
    video.addEventListener("error", () => {
      handleVideoError(side);
    });
  }

  const applySplit = () => {
    const ratio = clamp(state.split, 0, 1);
    const percent = ratio * 100;
    const compareOverlay = state.canCompare && state.mode === "slide";
    if (compareOverlay) {
      state.layerA.style.clipPath = `inset(0 ${100 - percent}% 0 0)`;
      state.layerA.style.webkitClipPath = `inset(0 ${100 - percent}% 0 0)`;
      state.divider.style.left = `${percent}%`;
      state.divider.hidden = false;
      state.stage.setAttribute("aria-valuenow", String(Math.round(percent)));
      // 滑动模式：被遮住的一侧 overlay 角标随露出面积渐隐，完全遮住时保持 65% 明度且仍可操作。
      const fadeChip = (chip, visible) => {
        const opacity = 0.65 + 0.35 * Math.min(1, visible / 0.2);
        chip.style.opacity = opacity.toFixed(2);
      };
      fadeChip(state.overlayChipA, ratio);
      fadeChip(state.overlayChipB, 1 - ratio);
    } else {
      state.layerA.style.clipPath = "";
      state.layerA.style.webkitClipPath = "";
      state.divider.hidden = true;
      state.overlayChipA.style.opacity = "";
      state.overlayChipB.style.opacity = "";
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
    const splitBoth = isSplitMode && hasA && hasB;
    const slideBoth = state.mode === "slide" && hasA && hasB;
    const hideAllChips = () => {
      state.chipA.hidden = true;
      state.chipB.hidden = true;
      state.overlayChipA.hidden = true;
      state.overlayChipB.hidden = true;
    };

    if (!hasA && !hasB) {
      placeCaption(captionA, state.emptyCaptionBar);
      placeCaption(captionB, state.emptyCaptionBar);
      captionA.hidden = false;
      captionB.hidden = false;
      hideAllChips();
      state.overlayCaptionBar.hidden = false;
      state.emptyCaptionBar.classList.remove("is-single");
      return;
    }

    if (splitBoth) {
      // 分屏：caption 放进各自 pane 左上角角标，角标始终留在 pane 内不搬动。
      placeCaption(captionA, state.chipA);
      placeCaption(captionB, state.chipB);
      hideAllChips();
      state.chipA.hidden = false;
      state.chipB.hidden = false;
      captionA.hidden = false;
      captionB.hidden = false;
      state.overlayCaptionBar.hidden = false;
      return;
    }

    if (slideBoth) {
      // 滑动：使用 overlay 专用角标，A 固定在视口左上、B 固定在右上，不触碰分屏角标。
      placeCaption(captionA, state.overlayChipA);
      placeCaption(captionB, state.overlayChipB);
      hideAllChips();
      state.overlayChipA.hidden = false;
      state.overlayChipB.hidden = false;
      captionA.hidden = false;
      captionB.hidden = false;
      state.overlayCaptionBar.hidden = true;
      return;
    }

    // 仅一侧有图：延续底部 caption 栏，显示该侧与被连接侧的状态。
    hideAllChips();
    placeCaption(captionA, state.captionGroups.a);
    placeCaption(captionB, state.captionGroups.b);
    const visibleA = hasA || state.connected.a;
    const visibleB = hasB || state.connected.b;
    state.captionGroups.a.hidden = !visibleA;
    state.captionGroups.b.hidden = !visibleB;
    captionA.hidden = false;
    captionB.hidden = false;
    state.overlayCaptionBar.hidden = false;
    state.overlayCaptionBar.classList.toggle("is-single", visibleA !== visibleB);
  };

  const placeDownloads = () => {
    const hasA = Boolean(currentRef("a"));
    const hasB = Boolean(currentRef("b"));
    const isSplitMode = state.mode === "side_by_side" || state.mode === "top_bottom";
    const splitBoth = isSplitMode && hasA && hasB;
    const slideBoth = state.mode === "slide" && hasA && hasB;
    for (const side of ["a", "b"]) {
      const button = state.downloadButtons[side].button;
      const has = side === "a" ? hasA : hasB;
      if (splitBoth) {
        // 分屏：下载图标内联在各自角标末尾，与文字标识形成一个整体。
        placeCaption(button, side === "a" ? state.chipA : state.chipB);
        button.hidden = false;
      } else if (slideBoth) {
        // 滑动：内联在各自 overlay 角标末尾，被遮住的一侧仍可下载。
        placeCaption(button, side === "a" ? state.overlayChipA : state.overlayChipB);
        button.hidden = false;
      } else {
        // 仅单侧：跟在对应 caption 末尾，顺序固定为 caption → 下载图标。
        state.captionGroups[side].appendChild(button);
        button.hidden = !has;
      }
    }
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
    state.fpsControl.title = strings.fpsTitle;
    state.fpsInput.setAttribute("aria-label", strings.fpsTitle);
    syncFpsControl();
    updateResetState();

    const canLink = canLinkFrames();
    const linkedActive = state.linked && canLink;
    state.linkButton.hidden = !canLink;
    state.linkButton.classList.toggle("is-on", linkedActive);
    state.linkButton.setAttribute("aria-pressed", linkedActive ? "true" : "false");
    state.linkLabel.textContent = state.linked ? strings.linkOn : strings.linkOff;
    const linkTitle = state.linked ? strings.linkTitleOn : strings.linkTitleOff;
    state.linkButton.title = linkTitle;
    state.linkButton.setAttribute("aria-label", linkTitle);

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
      caption.el.classList.toggle("is-linked", linkedActive && showBatch);
      // 独立态翻页器略降明度作为弱提示，几何样式与联动态完全一致。
      caption.batch.classList.toggle("is-dim", showBatch && !linkedActive);
      if (sideData.kind === "video" && ref) {
        const parts = [];
        if (ref.width > 0 && ref.height > 0) parts.push(`${ref.width} × ${ref.height}`);
        if (sideData.truncated) parts.push(`${sideData.frame_count}/${sideData.total}`);
        caption.meta.textContent = parts.join(" · ");
        const details = [];
        if (ref.width > 0 && ref.height > 0) details.push(`${ref.width} × ${ref.height}`);
        details.push(strings.framesTitle(sideData.frame_count));
        if (sideData.truncated) {
          details.push(strings.truncatedTitle(sideData.frame_count, sideData.total));
        }
        if (sideData.downscaled) {
          details.push(strings.downscaledTitle(sideData.source_width, sideData.source_height));
        }
        if (sideData.mixed_sizes) details.push(strings.mixedTitle);
        caption.el.title = details.join(" · ");
      } else {
        caption.meta.textContent = hasImage
          ? (ref.width > 0 && ref.height > 0 ? `${ref.width} × ${ref.height}` : "")
          : (state.mediaError[side]
            ? strings.mediaErrorShort
            : (state.stale[side]
              ? strings.stale
              : (state.connected[side] ? strings.connected : strings.notConnected)));
        caption.el.removeAttribute("title");
      }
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
      const downloadHint = isDownloading
        ? strings.downloading
        : (hasError
          ? strings.downloadFailed
          : (sideData.kind === "video"
            ? strings.downloadVideoTitle(side)
            : strings.downloadTitle(side)));
      download.button.title = downloadHint;
      download.button.setAttribute("aria-label", downloadHint);
      download.button.disabled = !hasImage || isDownloading;
      download.button.classList.toggle("is-busy", isDownloading);
      download.button.classList.toggle("is-error", hasError && !isDownloading);
    }

    placeCaptions();
    placeDownloads();

    const anyConnected = state.connected.a || state.connected.b;
    const hasAnyImage = Boolean(currentRef("a") || currentRef("b"));
    let emptyLabel = strings.empty;
    if (state.stale.a || state.stale.b) emptyLabel = strings.stale;
    else if (state.mediaError.a || state.mediaError.b) emptyLabel = strings.mediaError;
    else if (state.runFailed && anyConnected && !hasAnyImage) emptyLabel = strings.runFailed;
    else if (anyConnected) emptyLabel = strings.pendingRun;
    state.emptyText.textContent = emptyLabel;
    if (state.stage.getAttribute("role") === "slider") {
      state.stage.setAttribute("aria-label", strings.stageLabel);
    }
    updateNotice();
    updatePlaybackUI();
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
      for (const image of [state.overlayImgA, state.overlayImgB, state.splitImgA, state.splitImgB]) {
        setImage(image, null, "");
      }
      for (const side of ["a", "b"]) resetVideo(side);
      state.panning = false;
      applySplit();
      clampView();
      applyView();
      updatePlaybackUI();
      return;
    }

    // 图像与视频共用同一舞台：图像用 <img>，视频用复用的 <video>；截图/视频不混在同一侧。
    const imgRefA = sideKind("a") === "image" ? refA : null;
    const imgRefB = sideKind("b") === "image" ? refB : null;
    if (overlayMode) {
      setImage(state.overlayImgA, imgRefA, "image-a");
      setImage(state.overlayImgB, imgRefB, "image-b");
      state.splitImgA.hidden = true;
      state.splitImgB.hidden = true;
    } else {
      setImage(state.splitImgA, imgRefA, "image-a");
      setImage(state.splitImgB, imgRefB, "image-b");
      state.splitView.classList.toggle("is-vertical", state.mode === "top_bottom");
      state.overlayImgA.hidden = true;
      state.overlayImgB.hidden = true;
    }
    placeVideo("a", overlayMode);
    placeVideo("b", overlayMode);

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
    updatePlaybackUI();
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
    if (state.linked && canLinkFrames()) {
      // 联动：两侧共享一个逻辑游标，进度以较长一侧为准（游标 = max(indexA, indexB)）。
      // 短边进度越界时停在末尾，回翻时只有当游标回到短边范围内，短边才会跟着后退。
      const maxA = state.payload.a.images.length - 1;
      const maxB = state.payload.b.images.length - 1;
      const cursor = clamp(Math.max(state.indexA, state.indexB) + delta, 0, Math.max(maxA, maxB));
      const nextA = Math.min(cursor, maxA);
      const nextB = Math.min(cursor, maxB);
      if (nextA === state.indexA && nextB === state.indexB) return;
      state.indexA = nextA;
      state.indexB = nextB;
    } else {
      const key = side === "a" ? "indexA" : "indexB";
      const next = clamp(state[key] + delta, 0, sideData.images.length - 1);
      if (next === state[key]) return;
      state[key] = next;
    }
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

  const setPayload = (raw, { resetIndex = false } = {}) => {
    const nextPayload = normalizePayload(raw);
    const previous = state.payload;
    const videoReplaced = ["a", "b"].some((side) => {
      const before = previous[side];
      const after = nextPayload[side];
      if (before.kind !== "video" && after.kind !== "video") return false;
      if (before.kind !== after.kind) return true;
      return before.kind === "video" && before.ref?.filename !== after.ref?.filename;
    });
    if (resetIndex) {
      state.indexA = 0;
      state.indexB = 0;
    } else {
      // 重新执行且两侧预览帧数都未变时保留当前帧，调参重跑不会跳回 1/N。
      const aChanged = nextPayload.a.images.length !== state.payload.a.images.length;
      const bChanged = nextPayload.b.images.length !== state.payload.b.images.length;
      if (state.linked && (aChanged || bChanged)) {
        // 联动中任一帧数变化时两侧一起回到第 1 帧，保证两个游标位置仍然对齐。
        state.indexA = 0;
        state.indexB = 0;
      } else {
        if (aChanged) state.indexA = 0;
        if (bChanged) state.indexB = 0;
      }
    }
    if (videoReplaced) {
      // 新生成的预览视频替换旧视频：停止播放并从起点重新开始（不延续上一次播放位置）。
      state.playback.playing = false;
      state.scrubbing = false;
      state.playback.wasPlaying = false;
      stopTicking();
      for (const side of ["a", "b"]) resetVideo(side);
    }
    state.payload = nextPayload;
    state.stale = { a: false, b: false };
    state.mediaError = { a: false, b: false };
    state.runFailed = false;
    state.indexA = clamp(state.indexA, 0, Math.max(0, state.payload.a.images.length - 1));
    state.indexB = clamp(state.indexB, 0, Math.max(0, state.payload.b.images.length - 1));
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

  // 点击预览区（有可播放视频时）切换播放 / 暂停：按下与抬起之间位移不超过 4px 才算点击，
  // 避免与放大后的拖动平移、滑动分割线拖动冲突。
  const STAGE_CLICK_SLOP = 4;
  let stageClickCandidate = null;
  const isStageControlTarget = (target) => Boolean(
    target?.closest?.("button, input, select, textarea, a, .atc-chip, .atc-caption-bar")
  );
  const togglePlayback = () => {
    if (!videoSides().length) return;
    if (state.playback.playing) pauseAll();
    else playAll();
  };

  state.stage.addEventListener("pointerdown", (event) => {
    if (isStageControlTarget(event.target)) return;
    if (event.button !== undefined && event.button !== 0) return;
    if (!state.hasAnyImage) return;
    stageClickCandidate = videoSides().length
      ? {
        pointerId: event.pointerId ?? null,
        x: event.clientX,
        y: event.clientY,
        moved: false,
      }
      : null;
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
    if (stageClickCandidate) {
      const samePointer = stageClickCandidate.pointerId === null
        || event.pointerId === undefined
        || event.pointerId === stageClickCandidate.pointerId;
      if (!samePointer) {
        stageClickCandidate = null;
      } else if (!stageClickCandidate.moved) {
        const dx = event.clientX - stageClickCandidate.x;
        const dy = event.clientY - stageClickCandidate.y;
        if (Math.hypot(dx, dy) > STAGE_CLICK_SLOP) stageClickCandidate.moved = true;
      }
    }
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

  const onPointerEnd = (event, cancelled = false) => {
    const candidate = stageClickCandidate;
    stageClickCandidate = null;
    const isClick = !cancelled
      && candidate
      && (candidate.pointerId === null
        || event.pointerId === undefined
        || candidate.pointerId === event.pointerId)
      && !candidate.moved
      && (event.button === undefined || event.button === 0);
    if (state.panning) {
      endPan(event);
    } else {
      finishSlideDrag(event);
    }
    if (isClick) togglePlayback();
  };

  state.stage.addEventListener("pointerup", (event) => onPointerEnd(event, false));
  state.stage.addEventListener("pointercancel", (event) => onPointerEnd(event, true));
  state.stage.addEventListener("pointerleave", () => {
    state.pointerInsideStage = false;
    stageClickCandidate = null;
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
      const sideData = state.payload[side];
      let blob;
      let filename;
      if (sideData.kind === "video") {
        // 当前帧下载：从 <video> 当前画面导出 PNG（来自视频预览，非无损原始帧）。
        const video = state.videos[side];
        if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
          throw new Error("video frame is not ready");
        }
        const canvas = document.createElement("canvas");
        canvas.width = video.videoWidth;
        canvas.height = video.videoHeight;
        const context = canvas.getContext("2d");
        if (!context) throw new Error("2d context unavailable");
        context.drawImage(video, 0, 0, canvas.width, canvas.height);
        blob = await new Promise((resolve, reject) => {
          try {
            canvas.toBlob((result) => {
              if (result) resolve(result);
              else reject(new Error("toBlob failed"));
            }, "image/png");
          } catch (error) {
            reject(error);
          }
        });
        const fps = sideFps(side);
        const frameCount = Math.max(1, Number(sideData.frame_count) || 1);
        const frameIndex = clamp(
          Math.floor((video.currentTime || 0) * fps + 1e-3), 0, frameCount - 1,
        );
        filename = `image-${side}_frame_${String(frameIndex + 1).padStart(4, "0")}.png`;
      } else {
        const response = await fetch(mediaUrl(ref), { cache: "no-store" });
        if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
        blob = await response.blob();
        const index = side === "a" ? state.indexA : state.indexB;
        const multiple = sideData.images.length > 1 || sideData.total > 1;
        filename = multiple
          ? `image-${side}_${String(index + 1).padStart(2, "0")}.png`
          : `image-${side}.png`;
      }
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

  // ---- 播放控制条交互 ----
  const beginScrub = () => {
    if (state.scrubbing) return;
    state.scrubbing = true;
    state.playback.wasPlaying = state.playback.playing;
    for (const side of videoSides()) {
      try {
        state.videos[side].pause();
      } catch (error) {
        // 忽略
      }
    }
  };

  const finishScrub = () => {
    if (!state.scrubbing) return;
    state.scrubbing = false;
    const time = Number(state.timeline.value);
    seekAll(time);
    const resume = state.playback.wasPlaying;
    state.playback.wasPlaying = false;
    if (resume) {
      playAll();
    } else {
      state.playback.playing = false;
      updatePlaybackUI(time);
    }
  };

  state.playButton.addEventListener("click", (event) => {
    event.stopPropagation();
    if (state.playback.playing) pauseAll();
    else playAll();
    state.playButton.blur();
  });
  state.stepPrevBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    stepFrame(-1);
    state.stepPrevBtn.blur();
  });
  state.stepNextBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    stepFrame(1);
    state.stepNextBtn.blur();
  });
  state.timeline.addEventListener("pointerdown", (event) => {
    event.stopPropagation();
    beginScrub();
  });
  state.timeline.addEventListener("input", () => {
    if (!state.scrubbing) beginScrub();
    const time = Number(state.timeline.value);
    seekAll(time);
    updatePlaybackUI(time);
  });
  state.timeline.addEventListener("change", finishScrub);
  state.timeline.addEventListener("pointerup", finishScrub);
  state.timeline.addEventListener("pointercancel", finishScrub);
  state.speedButton.addEventListener("click", (event) => {
    event.stopPropagation();
    const index = PLAYBACK_SPEEDS.indexOf(state.playback.speed);
    const next = PLAYBACK_SPEEDS[(index + 1) % PLAYBACK_SPEEDS.length];
    state.playback.speed = next;
    for (const side of videoSides()) {
      try {
        state.videos[side].playbackRate = next;
      } catch (error) {
        // 忽略
      }
    }
    updatePlaybackUI();
    state.speedButton.blur();
  });
  state.loopButton.addEventListener("click", (event) => {
    event.stopPropagation();
    state.playback.loop = !state.playback.loop;
    updatePlaybackUI();
    state.loopButton.blur();
  });

  const restoreFromProperties = () => {
    const saved = node.properties?.[STATE_KEY] || {};
    if (MODES.includes(saved.mode)) state.mode = saved.mode;
    const savedSplit = Number(saved.split);
    if (Number.isFinite(savedSplit)) state.restingSplit = clamp(savedSplit, 0, 1);
    state.split = state.restingSplit;
    state.dragging = false;
    state.linked = saved.linked !== false;
    state.indexA = 0;
    state.indexB = 0;
    // 预览媒体（PNG / MP4）存放在 ComfyUI temp 目录，重启/清理后不可访问；因此预览只在当前会话有效，
    // 不随工作流持久化，打开旧工作流时清掉历史遗留的 payload 元数据。
    state.playback.playing = false;
    state.playback.loop = true;
    state.scrubbing = false;
    state.playback.wasPlaying = false;
    stopTicking();
    for (const side of ["a", "b"]) resetVideo(side);
    state.payload = normalizePayload(null);
    state.stale = { a: false, b: false };
    state.mediaError = { a: false, b: false };
    state.runFailed = false;
    if (node.properties && Object.prototype.hasOwnProperty.call(node.properties, PAYLOAD_KEY)) {
      delete node.properties[PAYLOAD_KEY];
    }
    hideNativeFpsWidget();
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
      let changed = false;
      for (const side of ["a", "b"]) {
        const name = side === "a" ? "image_a" : "image_b";
        const nowConnected = isInputConnected(node, name);
        if (nowConnected !== state.connected[side]) {
          state.connected[side] = nowConnected;
          // 接线/断线都清理该侧旧预览，避免断线后仍显示旧图/旧帧数。
          clearSide(side, { stale: false, render: false });
          changed = true;
        }
      }
      if (changed) {
        renderChrome();
        renderImages();
      }
    },
    dispose: () => {
      window.removeEventListener("wheel", captureAltWheel, true);
      window.removeEventListener("keydown", captureAltKey, true);
      state.playback.playing = false;
      state.scrubbing = false;
      stopTicking();
      for (const side of ["a", "b"]) {
        if (state.downloadTimers[side]) clearTimeout(state.downloadTimers[side]);
        resetVideo(side);
      }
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
    ensureExecutionWatcher();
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
        viewer?.setPayload?.(raw, { resetIndex: false });
        if (viewer) viewer.runFailed = false;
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
