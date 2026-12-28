import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

// 图像与视频对比节点共享同一套查看器 / 播放器实现，通过节点配置表区分节点接口与时间语义：
// - IMAGE：使用节点 fps 控件，时间轴沿用两侧较长一侧（longest）；
// - VIDEO：无 fps 控件，预览按各自源帧率，时间轴 / 时长只跟随主控侧
//   （联动态 A 为主控，独立态 masterSide），不取两侧最大帧数。
const COMPARE_NODE_CONFIGS = {
  AdaptiveTileCompare: {
    nodeType: "AdaptiveTileCompare",
    uiKey: "adaptive_compare",
    payloadKey: "adaptive_compare_payload_v1",
    stateKey: "adaptive_compare_state_v1",
    viewerKey: "__adaptiveCompare",
    domWidgetName: "adaptive_compare_viewer",
    domWidgetType: "adaptive_compare",
    inputNames: { a: "image_a", b: "image_b" },
    hasFpsWidget: true,
    timelineMode: "longest",
    stringOverrides: null,
  },
  AdaptiveTileVideoCompare: {
    nodeType: "AdaptiveTileVideoCompare",
    uiKey: "adaptive_video_compare",
    payloadKey: "adaptive_video_compare_payload_v1",
    stateKey: "adaptive_video_compare_state_v1",
    viewerKey: "__adaptiveVideoCompare",
    domWidgetName: "adaptive_video_compare_viewer",
    domWidgetType: "adaptive_video_compare",
    inputNames: { a: "video_a", b: "video_b" },
    hasFpsWidget: false,
    timelineMode: "master",
    stringOverrides: {
      zh: {
        runFailed: "上次运行未生成预览，请检查上游节点（如 Load Video）。",
      },
      en: {
        runFailed: "The last run produced no preview. Check the upstream nodes (for example, Load Video).",
      },
    },
  },
};
const MODES = ["slide", "side_by_side", "top_bottom"];
const PLAYBACK_SPEEDS = [0.25, 0.5, 1, 2, 4];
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
    download: (side) => `下载 ${side.toUpperCase()}`,
    downloadTitle: (side) => `下载 ${side.toUpperCase()} 当前帧（PNG）`,
    downloading: "下载中…",
    downloadFailed: "下载失败",
    empty: "连接 A 和 B 后运行工作流即可对比；只连接一侧也可以单独查看。",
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
    startLabel: "起点",
    startTitle: "预览起始帧（从 1 开始），仅影响预览窗口；修改后需重新运行工作流",
    linkTitleOn: "当前联动：点击任一侧帧翻页按钮会同步切换两侧（点击改为独立切换）",
    linkTitleOff: (side) => (
      side
        ? `当前独立：播放条（逐帧 / 时间轴 / 帧号）只控制 ${side.toUpperCase()} 侧，角标翻页各自操作本侧（点击改为联动切换）`
        : "当前独立：两侧帧翻页互不影响（点击改为联动切换）"
    ),
    stageLabel: "图像对比区域，移动鼠标或使用左右方向键调整分割线；点击或按空格暂停/播放视频；非滑动模式下 ←/→ 逐帧、Shift+←/→ 步进 10 帧、Home/End 首末帧；按住 Alt 滚动滚轮缩放图像，放大后按住左键拖动平移",
    play: "播放",
    pause: "暂停",
    timelineTitle: "拖动定位当前帧（按帧吸附；联动时同步两侧）",
    speedTitle: "播放速度（0.25× / 0.5× / 1× / 2× / 4×），点击切换",
    playbackKeysTitle: "快捷键：空格 播放/暂停 · ←/→ 逐帧 · Shift+←/→ 步进 10 帧 · Home/End 首末帧",
    frameJumpTitle: (max) => `点击输入帧号跳转（1–${max}），回车确认、Esc 取消`,
    frameJumpRangeTitle: (first, last, total) => (
      `点击输入帧号跳转（可预览${last > first ? `第 ${first}–${last} 帧` : `第 ${first} 帧`}，共 ${total} 帧），回车确认、Esc 取消`
    ),
    frameJumpLabel: (current, total) => `第 ${current}/${total} 帧（点击输入帧号跳转）`,
    frameInputTitle: "输入全局帧号后回车跳转；超出当前预览窗口时回车会切换起点并重新运行，Esc 取消",
    frameOutOfWindow: (target, first, last) => (
      last > first
        ? `第 ${target} 帧不在当前预览窗口（第 ${first}–${last} 帧），回车将起点设为 ${target} 并重新运行`
        : `第 ${target} 帧不在当前预览窗口（第 ${first} 帧），回车将起点设为 ${target} 并重新运行`
    ),
    startApplying: (target) => `已将起点设为第 ${target} 帧，正在重新运行工作流…`,
    startApplyFailed: (target) => `已将起点设为第 ${target} 帧，请手动重新运行工作流`,
    controlSideTitle: (side, other) => `播放条当前控制 ${side} 侧（点击切换为 ${other} 侧）`,
    frameHover: (frame, total) => `帧 ${frame} / ${total}`,
    framesMeta: (count) => `${count} 帧`,
    framesMetaTruncated: (count, total) => `${count} 帧（共 ${total}）`,
    framesMetaRange: (first, last, total) => (
      last > first ? `第 ${first}–${last} 帧（共 ${total} 帧）` : `第 ${first} 帧（共 ${total} 帧）`
    ),
    noticeMore: (count) => `（另有 ${count} 条，点击展开）`,
    loopOnTitle: "循环播放：开启（点击关闭）",
    loopOffTitle: "循环播放：关闭（点击开启）",
    downloadVideoTitle: (side) => `下载 ${side.toUpperCase()} 当前预览帧（PNG，来自视频预览）`,
    videoUnavailable: (total, start = 0) => (
      start > 0
        ? `视频预览不可用，已显示第 ${start + 1} 帧（共 ${total} 帧）`
        : `视频预览不可用，已显示首帧（共 ${total} 帧）`
    ),
    mediaError: "视频预览无法解码或播放，请重新运行工作流。",
    mediaErrorShort: "视频无法播放",
    downscaled: (side, sourceW, sourceH, width, height) => (
      `${side.toUpperCase()} 侧视频预览已缩小：${sourceW} × ${sourceH} → ${width} × ${height}`
    ),
    mixedSizes: (side) => `${side.toUpperCase()} 侧含不同尺寸帧，已按黑底居中`,
    truncated: (side, count, total) => `${side.toUpperCase()} 侧仅预览前 ${count}/${total} 帧`,
    truncatedRange: (side, first, last, total) => (
      `${side.toUpperCase()} 侧仅预览${last > first ? `第 ${first}–${last} 帧` : `第 ${first} 帧`}（共 ${total} 帧）`
    ),
    durationMismatch: "两侧时长不一致，时间轴以较长一侧为准",
    framesTitle: (count) => `共 ${count} 帧`,
    truncatedTitle: (count, total) => `仅预览前 ${count}/${total} 帧`,
    previewRangeTitle: (first, last, total) => (
      last > first ? `预览第 ${first}–${last} 帧（共 ${total} 帧）` : `预览第 ${first} 帧（共 ${total} 帧）`
    ),
    downscaledTitle: (width, height) => `原始画布 ${width} × ${height}`,
    mixedTitle: "含不同尺寸帧（黑底居中）",
    sideErrorShort: "预览失败",
    sideError: (message) => (message ? `预览失败：${message}` : "预览失败"),
    durationMismatchMaster: "两侧时长不一致，时间轴以主控侧为准",
  },
  en: {
    notConnected: "Not connected",
    connected: "Connected",
    pendingRun: "Inputs wired. Run the workflow to show the preview.",
    stale: "Preview expired. Please run the workflow again.",
    runFailed: "The last run produced no preview. Check the upstream nodes (for example, Load Image).",
    download: (side) => `Download ${side.toUpperCase()}`,
    downloadTitle: (side) => `Download the current ${side.toUpperCase()} frame as PNG`,
    downloading: "Downloading…",
    downloadFailed: "Download failed",
    empty: "Connect A and B, then run the workflow to compare. One side can also be viewed alone.",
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
    startLabel: "start",
    startTitle: "Preview start frame (1-based). Affects the preview window only; re-run the workflow after changing it.",
    linkTitleOn: "Linked: stepping either side changes both (click to switch to independent stepping)",
    linkTitleOff: (side) => (
      side
        ? `Independent: playback bar (frame step / timeline / frame input) controls side ${side.toUpperCase()} only; corner pagers step each side separately (click to link)`
        : "Independent: each side steps on its own (click to link them)"
    ),
    stageLabel: "Image comparison area. Move the pointer or use the left and right arrow keys to move the divider. Click or press Space to pause or play the video. Outside slide compare mode, use the left and right arrows to step frames, Shift plus arrows for 10 frames, and Home or End for the first or last frame. Hold Alt and scroll to zoom the image; drag with the left button to pan.",
    play: "Play",
    pause: "Pause",
    timelineTitle: "Drag to seek the current frame (snaps to frames; linked mode seeks both sides)",
    speedTitle: "Playback speed (0.25× / 0.5× / 1× / 2× / 4×), click to cycle",
    playbackKeysTitle: "Shortcuts: Space play/pause · arrow keys step 1 frame · Shift+arrow keys step 10 frames · Home/End first/last frame",
    frameJumpTitle: (max) => `Click to type a frame number (1–${max}); Enter to jump, Esc to cancel`,
    frameJumpRangeTitle: (first, last, total) => (
      `Click to type a frame number (preview ${last > first ? `frames ${first}–${last}` : `frame ${first}`} of ${total}); Enter to jump, Esc to cancel`
    ),
    frameJumpLabel: (current, total) => `Frame ${current}/${total} (click to type a frame number)`,
    frameInputTitle: "Type a global frame number and press Enter to jump; outside the current preview window Enter sets the start frame and re-runs; Esc cancels",
    frameOutOfWindow: (target, first, last) => (
      last > first
        ? `Frame ${target} is outside the current preview window (${first}–${last}); press Enter to set the start to ${target} and re-run`
        : `Frame ${target} is outside the current preview window (frame ${first}); press Enter to set the start to ${target} and re-run`
    ),
    startApplying: (target) => `Start set to frame ${target}; re-running the workflow…`,
    startApplyFailed: (target) => `Start set to frame ${target}; please re-run the workflow manually`,
    controlSideTitle: (side, other) => `Playback bar controls side ${side} (click to switch to side ${other})`,
    frameHover: (frame, total) => `Frame ${frame} / ${total}`,
    framesMeta: (count) => `${count} frame${count === 1 ? "" : "s"}`,
    framesMetaTruncated: (count, total) => `${count} of ${total} frames`,
    framesMetaRange: (first, last, total) => (
      last > first ? `frames ${first}–${last} of ${total}` : `frame ${first} of ${total}`
    ),
    noticeMore: (count) => ` (+${count} more, click to expand)`,
    loopOnTitle: "Loop playback: on (click to turn off)",
    loopOffTitle: "Loop playback: off (click to turn on)",
    downloadVideoTitle: (side) => `Download the current ${side.toUpperCase()} preview frame as PNG (from the video preview)`,
    videoUnavailable: (total, start = 0) => (
      start > 0
        ? `Video preview unavailable — showing frame ${start + 1} (${total} total)`
        : `Video preview unavailable — showing the first frame (${total} total)`
    ),
    mediaError: "The video preview could not be decoded or played. Please run the workflow again.",
    mediaErrorShort: "Video unavailable",
    downscaled: (side, sourceW, sourceH, width, height) => (
      `${side.toUpperCase()} preview downscaled: ${sourceW} × ${sourceH} → ${width} × ${height}`
    ),
    mixedSizes: (side) => `${side.toUpperCase()} contains mixed frame sizes (centered on black)`,
    truncated: (side, count, total) => `${side.toUpperCase()} shows the first ${count}/${total} frames`,
    truncatedRange: (side, first, last, total) => (
      `${side.toUpperCase()} shows ${last > first ? `frames ${first}–${last}` : `frame ${first}`} of ${total}`
    ),
    durationMismatch: "Durations differ; the timeline follows the longer side",
    framesTitle: (count) => `${count} frames`,
    truncatedTitle: (count, total) => `First ${count} of ${total} frames`,
    previewRangeTitle: (first, last, total) => (
      last > first ? `Preview frames ${first}–${last} of ${total}` : `Preview frame ${first} of ${total}`
    ),
    downscaledTitle: (width, height) => `Source canvas ${width} × ${height}`,
    mixedTitle: "Mixed frame sizes (centered on black)",
    sideErrorShort: "Preview failed",
    sideError: (message) => (message ? `Preview failed: ${message}` : "Preview failed"),
    durationMismatchMaster: "Durations differ; the timeline follows the master side",
  },
};

function stringsFor(lang, config) {
  const base = STRINGS[lang];
  const extra = config?.stringOverrides?.[lang];
  return extra ? { ...base, ...extra } : base;
}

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
    /* 联动开关：仅图标，仅在两侧都有多帧时出现；开启时用与激活模式一致的底色。 */
    .atc-link {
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
    .atc-start .atc-fps-input {
      width: 4ch;
      min-width: 26px;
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
      position: relative;
      flex: 0 0 auto;
      display: flex;
      align-items: center;
      gap: 6px;
      min-width: 0;
      min-height: 26px;
      color: inherit;
    }
    .atc-playback:focus-visible {
      outline: 2px solid var(--atc-focus);
      outline-offset: 1px;
      border-radius: 6px;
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
    /* 时间轴轨道：range 按帧吸附，悬停显示将要跳到的帧号。 */
    .atc-pb-track {
      position: relative;
      flex: 1 1 auto;
      min-width: 60px;
      height: 24px;
      display: flex;
      align-items: center;
    }
    .atc-pb-range {
      position: relative;
      z-index: 2;
      flex: 1 1 auto;
      width: 100%;
      min-width: 0;
      height: 20px;
      margin: 0;
      padding: 0;
      accent-color: var(--atc-focus);
      cursor: pointer;
    }
    .atc-pb-range:disabled { cursor: default; opacity: 0.4; }
    .atc-pb-tip {
      position: absolute;
      bottom: calc(100% + 2px);
      left: 0;
      z-index: 12;
      transform: translateX(-50%);
      padding: 2px 6px;
      border: 1px solid rgba(255, 255, 255, 0.16);
      border-radius: 4px;
      background: rgba(17, 19, 24, 0.86);
      color: #f5f6f8;
      font-size: 10px;
      line-height: 1.2;
      white-space: nowrap;
      pointer-events: none;
      font-variant-numeric: tabular-nums;
    }
    .atc-pb-hint {
      position: absolute;
      right: 62px;
      bottom: calc(100% + 6px);
      z-index: 14;
      width: max-content;
      max-width: min(280px, 82%);
      padding: 3px 7px;
      border: 1px solid rgba(255, 255, 255, 0.16);
      border-radius: 4px;
      background: rgba(17, 19, 24, 0.9);
      color: #f5f6f8;
      font-size: 10px;
      line-height: 1.4;
      text-align: right;
      white-space: normal;
      pointer-events: none;
      font-variant-numeric: tabular-nums;
    }
    .atc-pb-side {
      flex: none;
      min-width: 20px;
      height: 20px;
      padding: 0 4px;
      border: 1px solid var(--atc-focus);
      border-radius: 4px;
      background: var(--atc-active-bg);
      color: inherit;
      font: inherit;
      font-size: 10px;
      font-weight: 600;
      line-height: 1;
      cursor: pointer;
      opacity: 0.95;
    }
    .atc-pb-side:hover {
      background: var(--atc-hover-bg);
      opacity: 1;
    }
    .atc-pb-side:focus-visible {
      outline: 2px solid var(--atc-focus);
      outline-offset: 1px;
    }
    .atc-pb-frame {
      flex: none;
      font-size: 12px;
      line-height: 1;
      white-space: nowrap;
      opacity: 0.9;
      font-variant-numeric: tabular-nums;
      font-feature-settings: "tnum" 1;
    }
    /* 固定最小宽度，避免帧号位数变化时时间轴与按钮左右跳动。 */
    .atc-pb-frame { min-width: 7.5ch; }
    /* 帧号可点击：变输入框跳转，宽度与普通标签一致，不引起播放条位移。 */
    .atc-pb-frame-btn {
      padding: 2px 3px;
      margin: 0 -3px;
      border: 0;
      border-radius: 4px;
      background: transparent;
      color: inherit;
      font-family: inherit;
      cursor: pointer;
      text-align: center;
    }
    .atc-pb-frame-btn:hover:not(:disabled) {
      background: var(--atc-hover-bg);
      opacity: 1;
    }
    .atc-pb-frame-btn:disabled { opacity: 0.4; cursor: default; }
    .atc-pb-frame-input {
      width: 7.5ch;
      min-width: 7.5ch;
      height: 20px;
      padding: 0 2px;
      margin: 0 -3px;
      border: 1px solid var(--atc-focus);
      border-radius: 4px;
      background: transparent;
      color: inherit;
      font: inherit;
      font-size: 11px;
      line-height: 1;
      text-align: center;
      outline: none;
    }
    .atc-notice {
      flex: 0 0 auto;
      padding: 0 2px;
      font-size: 11px;
      line-height: 1.45;
      opacity: 0.78;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .atc-notice.is-expandable { cursor: pointer; }
    .atc-notice.is-expandable:hover { opacity: 1; }
    .atc-notice.is-expanded {
      white-space: normal;
      overflow: visible;
      overflow-wrap: anywhere;
      text-overflow: clip;
    }
    .atc-pb-btn:focus-visible,
    .atc-pb-range:focus-visible,
    .atc-pb-frame-btn:focus-visible,
    .atc-notice:focus-visible {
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
    start: 0,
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
    const start = Math.max(0, Math.floor(Number(side.start) || 0));
    return {
      ...emptySide(),
      kind: "error",
      code: typeof side.code === "string" ? side.code : "error",
      message: typeof side.message === "string" ? side.message : "",
      start,
      total: Math.max(start, Math.floor(Number(side.total) || 0)),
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
    // start 为 0 起全局起始偏移（旧 payload 无此字段时为 0）。
    const start = Math.max(0, Math.floor(Number(side.start) || 0));
    const total = Math.max(start + frameCount, Number(side.total) || frameCount);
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
      start,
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
  const start = Math.max(0, Math.floor(Number(side.start) || 0));
  const total = Math.max(start + images.length, Number(side.total) || images.length);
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
    start,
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
  const name = createEl("span", "atc-caption-name", side.toUpperCase());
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

function createCompareViewer(node, config = COMPARE_NODE_CONFIGS.AdaptiveTileCompare) {
  installStyle();
  ensureLocaleWatcher();
  ensureExecutionWatcher();

  const PAYLOAD_KEY = config.payloadKey;
  const STATE_KEY = config.stateKey;
  const followsMasterTimeline = config.timelineMode === "master";
  const getStrings = (lang = currentLanguage()) => stringsFor(lang, config);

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
  linkButton.append(linkIcon);
  linkButton.addEventListener("click", (event) => {
    event.stopPropagation();
    state.linked = !state.linked;
    if (state.linked && canLinkFrames()) {
      // 重新联动时两侧对齐：视频以当前主帧为准重新定位，PNG 序列以 A 侧帧号对齐 B 侧。
      if (videoSides().length) {
        if (!state.playback.playing) seekToFrame(currentPlaybackFrame());
      } else {
        state.indexB = clamp(state.indexA, 0, Math.max(0, state.payload.b.images.length - 1));
      }
    }
    persistState();
    renderChrome();
    renderImages();
    // 联动切换会改变播放条作用范围（整段 / 仅主控侧）与侧别徽标显隐，立即刷新。
    updatePlaybackUI();
    linkButton.blur();
  });
  const fpsControl = createEl("label", "atc-fps");
  fpsControl.hidden = true;
  const fpsLabel = createEl("span", "atc-fps-label", "fps");
  const fpsInput = createEl("input", "atc-fps-input");
  fpsInput.type = "text";
  fpsInput.inputMode = "numeric";
  fpsInput.maxLength = 2;
  fpsInput.autocomplete = "off";
  fpsInput.spellcheck = false;
  fpsControl.append(fpsLabel, fpsInput);
  // 预览起点：默认隐藏，仅在预览被截断（序列超过编码上限）或起点非 1 时以紧凑输入框出现。
  const startControl = createEl("label", "atc-fps atc-start");
  startControl.hidden = true;
  const startLabel = createEl("span", "atc-fps-label");
  const startInput = createEl("input", "atc-fps-input");
  startInput.type = "text";
  startInput.inputMode = "numeric";
  startInput.maxLength = 7;
  startInput.autocomplete = "off";
  startInput.spellcheck = false;
  startControl.append(startLabel, startInput);
  toolbar.append(modes, linkButton, fpsControl, startControl, resetButton);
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
  playbackBar.tabIndex = 0;
  const playButton = createEl("button", "atc-pb-btn atc-pb-play");
  playButton.type = "button";
  const playIcon = createEl("span", "atc-pb-icon");
  playButton.append(playIcon);
  const stepPrevBtn = createEl("button", "atc-pb-btn atc-pb-step", "‹");
  stepPrevBtn.type = "button";
  const stepNextBtn = createEl("button", "atc-pb-btn atc-pb-step", "›");
  stepNextBtn.type = "button";
  const timelineWrap = createEl("div", "atc-pb-track");
  const timeline = document.createElement("input");
  timeline.type = "range";
  timeline.className = "atc-pb-range";
  timeline.min = "0";
  timeline.max = "1";
  timeline.step = "1";
  timeline.value = "0";
  const hoverTip = createEl("div", "atc-pb-tip");
  hoverTip.hidden = true;
  timelineWrap.append(timeline, hoverTip);
  const controlSideButton = createEl("button", "atc-pb-side");
  controlSideButton.type = "button";
  controlSideButton.hidden = true;
  const frameButton = createEl("button", "atc-pb-frame atc-pb-frame-btn");
  frameButton.type = "button";
  const frameInput = createEl("input", "atc-pb-frame atc-pb-frame-input");
  frameInput.type = "text";
  frameInput.inputMode = "numeric";
  frameInput.maxLength = 9;
  frameInput.autocomplete = "off";
  frameInput.spellcheck = false;
  frameInput.hidden = true;
  const speedButton = createEl("button", "atc-pb-btn atc-pb-speed", "1×");
  speedButton.type = "button";
  const loopButton = createEl("button", "atc-pb-btn atc-pb-loop");
  loopButton.type = "button";
  loopButton.innerHTML = LOOP_ICON;
  const frameHint = createEl("div", "atc-pb-hint");
  frameHint.hidden = true;
  frameHint.setAttribute("role", "status");
  frameHint.setAttribute("aria-live", "polite");
  playbackBar.append(
    playButton, stepPrevBtn, stepNextBtn, timelineWrap, controlSideButton, frameButton, frameInput,
    speedButton, loopButton, frameHint,
  );

  root.append(stage, notice, playbackBar);

  const state = {
    node,
    config,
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
    fpsControl,
    fpsInput,
    startControl,
    startLabel,
    startInput,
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
    timelineWrap,
    hoverTip,
    controlSideButton,
    frameButton,
    frameInput,
    frameHint,
    speedButton,
    loopButton,
    hintTimer: 0,
    playback: {
      playing: false,
      speed: 1,
      loop: true,
      raf: 0,
      lastSyncAt: 0,
      wasPlaying: false,
      masterSide: (savedState.masterSide === "a" || savedState.masterSide === "b")
        ? savedState.masterSide
        : null,
    },
    scrubbing: false,
    editingFrame: false,
    hoverClientX: null,
    noticeParts: [],
    noticeExpanded: false,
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

  // ---- 原生参数行隐藏与工具栏紧凑控件（fps / preview_start） ----
  const findNativeWidget = (name) => (node.widgets || []).find((item) => item?.name === name);

  const hideNativeWidget = (name) => {
    const widget = findNativeWidget(name);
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
      console.warn(`[AdaptiveTile] failed to hide native ${name} widget`, error);
    }
    try {
      if (!widget.options) widget.options = {};
      widget.options.hidden = true;
    } catch (error) {
      // options 可能为只读代理，widget.hidden 已足够隐藏参数行。
    }
  };

  // fps 与 preview_start 的原生行都隐藏，由工具栏紧凑控件编辑并写回 widget 值。
  const hideNativeParamWidgets = () => {
    hideNativeWidget("fps");
    hideNativeWidget("preview_start");
  };

  const readFpsValue = () => {
    const value = Number(findNativeWidget("fps")?.value);
    return Number.isFinite(value) ? clamp(Math.round(value), 1, 60) : 24;
  };

  const syncFpsControl = () => {
    const value = readFpsValue();
    if (document.activeElement !== fpsInput) fpsInput.value = String(value);
    return value;
  };

  const applyFpsValue = (value) => {
    const widget = findNativeWidget("fps");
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

  const readStartValue = () => {
    const value = Number(findNativeWidget("preview_start")?.value);
    return Number.isFinite(value) ? clamp(Math.round(value), 1, 1000000) : 1;
  };

  const syncStartControl = () => {
    const value = readStartValue();
    if (document.activeElement !== startInput) startInput.value = String(value);
    return value;
  };

  const applyStartValue = (value) => {
    const widget = findNativeWidget("preview_start");
    if (widget && widget.value !== value) {
      widget.value = value;
      try {
        widget.callback?.(value);
      } catch (error) {
        console.warn("[AdaptiveTile] preview_start widget callback failed", error);
      }
    }
    startInput.value = String(value);
    try {
      node.setDirtyCanvas?.(true, true);
      node.graph?.change?.();
    } catch (error) {
      // 忽略画布刷新失败
    }
    renderChrome();
  };

  hideNativeParamWidgets();
  syncFpsControl();
  syncStartControl();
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
  startControl.addEventListener("pointerdown", (event) => event.stopPropagation());
  startControl.addEventListener("click", (event) => event.stopPropagation());
  startInput.addEventListener("keydown", (event) => {
    event.stopPropagation();
    if (event.key === "Enter") {
      event.preventDefault();
      startInput.blur();
    } else if (event.key === "Escape") {
      event.preventDefault();
      syncStartControl();
      startInput.blur();
    }
  });
  startInput.addEventListener("change", () => {
    const raw = startInput.value.trim();
    if (/^\d{1,7}$/.test(raw)) {
      const value = Number(raw);
      if (value >= 1 && value <= 1000000) {
        applyStartValue(value);
        return;
      }
    }
    syncStartControl();
  });
  startInput.addEventListener("blur", () => {
    syncStartControl();
  });

  const widget = node.addDOMWidget(config.domWidgetName, config.domWidgetType, root, {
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

  const persistState = () => {
    node.properties ??= {};
    node.properties[STATE_KEY] = {
      mode: state.mode,
      split: Number(state.restingSplit.toFixed(4)),
      linked: state.linked,
      masterSide: state.playback.masterSide,
    };
  };

  // 单侧可切换的帧数：视频取编码帧数，PNG 序列取图片数。
  // 两侧都至少有 2 帧时，联动开关才有意义（视频与 PNG 序列都适用）。
  const sidePreviewFrameCount = (side) => {
    const sideData = state.payload[side];
    if (sideData.kind === "video") return Math.max(0, Number(sideData.frame_count) || 0);
    if (sideData.kind === "image") return sideData.images.length;
    return 0;
  };

  const canLinkFrames = () => (
    sidePreviewFrameCount("a") > 1 && sidePreviewFrameCount("b") > 1
  );

  // 独立模式（两侧多帧且联动关闭）：播放条（逐帧 / 时间轴 / 帧号 / 快捷键）只作用于
  // 主时钟侧（A 优先），不触碰另一侧当前帧；角标翻页器各自操作自己一侧。
  const independentPlayback = () => !state.linked && canLinkFrames();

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
    // VIDEO 节点：时间轴与播放时长只跟随主控侧（联动态 A 为主控 / 独立态 masterSide），
    // 不取两侧最大时长；IMAGE 节点保留原有「较长一侧」语义。
    if (followsMasterTimeline) return sideDuration(barMaster(sides));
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
    // 独立态播放条只反映当前主控侧（默认 A，可用播放条侧别按钮切换），不因先播完而切换，避免帧号跳变。
    if (independentPlayback()) {
      const video = state.videos[preferredMasterSide(sides)];
      return Number.isFinite(video?.currentTime) ? video.currentTime : 0;
    }
    // VIDEO 联动态固定由主控侧（A 优先）驱动时间轴，不让较晚结束的另一侧接管。
    if (followsMasterTimeline) {
      const video = state.videos[preferredMasterSide(sides)];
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

  // 帧时间取帧中点（frame + 0.5）/ fps：Chromium 对精确落在帧边界上的 seek 有时会吸附到
  // 上一帧（6 帧 / 24fps 实测 frame 2/3/5 会停在上一帧），落在帧中点可稳定定位目标帧。
  const frameSeekTime = (frameIndex, fps) => (
    (Math.max(0, Math.round(Number(frameIndex) || 0)) + 0.5) / fps
  );

  const seekSideTime = (side, time) => {
    const video = state.videos[side];
    if (!video) return;
    const duration = sideDuration(side);
    const target = duration > 0
      ? clamp(time, 0, Math.max(0, duration - 0.0005))
      : Math.max(0, Number(time) || 0);
    try {
      video.currentTime = target;
    } catch (error) {
      // 忽略定位错误
    }
  };

  const seekAll = (time) => {
    for (const side of videoSides()) seekSideTime(side, time);
    return time;
  };

  const syncTolerance = () => {
    const sides = videoSides();
    let fps = Infinity;
    for (const side of sides) fps = Math.min(fps, sideFps(side));
    return 0.5 / (Number.isFinite(fps) ? fps : 24);
  };

  // 播放中以 A 为主时钟按时间同步 B；只有偏差超过半帧阈值才 seek，避免高频抖动。
  // 独立模式（两侧多帧且联动关闭）不做强制同步，保留两侧各自的帧偏移。
  const syncVideos = () => {
    const sides = videoSides();
    if (sides.length < 2 || state.scrubbing) return;
    if (!state.linked && canLinkFrames()) return;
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
        const frameCount = Math.max(
          1,
          Number(state.payload[side].frame_count) || Math.round(duration * fps),
        );
        const lastFrameTime = frameSeekTime(frameCount - 1, fps);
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
        const targetFrame = Math.floor(time * fps + 1e-3);
        try {
          video.currentTime = clamp(
            frameSeekTime(targetFrame, fps),
            0,
            Math.max(0, duration - 0.0005),
          );
        } catch (error) {
          // 忽略
        }
      }
    }
  };

  // 提示条默认单行摘要（多条时折叠，title 保留全文，点击展开 / 收起），避免挤占舞台高度。
  const renderNoticeText = () => {
    const lang = currentLanguage();
    const strings = getStrings(lang);
    const parts = state.noticeParts;
    const multi = parts.length > 1;
    if (!parts.length) {
      state.notice.hidden = true;
      state.notice.textContent = "";
      state.notice.removeAttribute("title");
      state.notice.removeAttribute("role");
      state.notice.removeAttribute("tabindex");
      state.notice.removeAttribute("aria-expanded");
      state.notice.classList.remove("is-expandable", "is-expanded");
      state.noticeExpanded = false;
      return;
    }
    state.notice.hidden = false;
    state.notice.classList.toggle("is-expandable", multi);
    state.notice.classList.toggle("is-expanded", multi && state.noticeExpanded);
    if (multi && !state.noticeExpanded) {
      state.notice.textContent = `${parts[0]} ${strings.noticeMore(parts.length - 1)}`;
    } else {
      state.notice.textContent = parts.join(lang === "zh" ? "；" : "; ");
    }
    state.notice.title = parts.join(lang === "zh" ? "；" : "; ");
    if (multi) {
      state.notice.setAttribute("role", "button");
      state.notice.tabIndex = 0;
      state.notice.setAttribute("aria-expanded", state.noticeExpanded ? "true" : "false");
    } else {
      state.notice.removeAttribute("role");
      state.notice.removeAttribute("tabindex");
      state.notice.removeAttribute("aria-expanded");
    }
  };

  const updateNotice = () => {
    const lang = currentLanguage();
    const strings = getStrings(lang);
    const prefix = (side) => (lang === "zh" ? `${side.toUpperCase()} 侧：` : `${side.toUpperCase()}: `);
    const parts = [];
    const anyMedia = Boolean(currentRef("a") || currentRef("b"));
    for (const side of ["a", "b"]) {
      const sideData = state.payload[side];
      if (sideData.kind === "error") {
        // 单侧预览失败：只在另一侧有可用媒体时进入提示条；两侧都没有可用媒体时
        // 由空态正文显示错误，避免重复。
        if (anyMedia) parts.push(`${prefix(side)}${strings.sideError(sideData.message)}`);
        continue;
      }
      if (sideData.kind === "image" && sideData.fallback) {
        parts.push(`${prefix(side)}${strings.videoUnavailable(sideData.total, sideData.start || 0)}`);
      }
      // 起点落在末尾等场景下预览窗口只剩 1 帧，按 PNG 展示，仍提示全局区间。
      if (sideData.kind === "image" && !sideData.fallback && (sideData.start || 0) > 0) {
        parts.push(strings.truncatedRange(
          side,
          sideData.start + 1,
          sideData.start + Math.max(1, sideData.images.length),
          sideData.total,
        ));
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
        if (sideData.truncated) {
          const startOffset = Math.max(0, Math.floor(Number(sideData.start) || 0));
          parts.push(startOffset > 0
            ? strings.truncatedRange(
              side,
              startOffset + 1,
              startOffset + sideData.frame_count,
              sideData.total,
            )
            : strings.truncated(side, sideData.frame_count, sideData.total));
        }
      }
    }
    const sideA = state.payload.a;
    const sideB = state.payload.b;
    if (sideA.kind === "video" && sideB.kind === "video"
      && !state.mediaError.a && !state.mediaError.b) {
      const tolerance = 0.5 / Math.min(sideFps("a"), sideFps("b"));
      if (Math.abs(sideDuration("a") - sideDuration("b")) > tolerance) {
        parts.push(followsMasterTimeline ? strings.durationMismatchMaster : strings.durationMismatch);
      }
    }
    state.noticeParts = parts;
    if (parts.length <= 1) state.noticeExpanded = false;
    renderNoticeText();
  };

  const playbackMaster = (sides = videoSides()) => (sides.includes("a") ? "a" : "b");

  // 独立态播放条的主控侧：默认 A 优先，可由播放条侧别徽标在 A / B 间切换；联动态始终 A 优先。
  const preferredMasterSide = (sides = videoSides()) => {
    if (independentPlayback()) {
      const chosen = state.playback.masterSide;
      if ((chosen === "a" || chosen === "b") && sides.includes(chosen)) return chosen;
    }
    return playbackMaster(sides);
  };

  // 单侧预览帧数：优先用后端编码帧数，缺失时按 时长 × fps 估算。
  const sideFrameCount = (side) => {
    const count = Number(state.payload[side].frame_count);
    if (count > 0) return count;
    return Math.max(1, Math.round(sideDuration(side) * sideFps(side)) || 1);
  };

  const playbackFrameCount = (sides) => {
    // VIDEO 节点按主控侧实际预览帧数计算时间轴，不取两侧最大帧数。
    if (followsMasterTimeline) return sideFrameCount(barMaster(sides));
    return Math.max(1, ...sides.map((side) => sideFrameCount(side)));
  };

  // 播放条作用范围：联动开启时覆盖全部视频侧（游标 / 范围取两侧最大帧数）；
  // 独立模式只覆盖主控侧（A 优先，可切换），帧数上限按该侧自己的 frame_count 计算。
  const barMaster = (sides = videoSides()) => preferredMasterSide(sides);
  const barFrameCount = (sides = videoSides()) => {
    if (!sides.length) return 1;
    if (independentPlayback()) return sideFrameCount(barMaster(sides));
    return playbackFrameCount(sides);
  };

  // 播放帧号的“全局”语义：联动态以预览帧数最多的一侧为准（并列取主时钟侧）；
  // 独立态播放条只控制主时钟侧，帧号与分母也按主时钟侧自己的 start / total 计算。
  // 显示帧号 = 起始偏移 + 当前预览帧索引 + 1；
  // 旧 payload / 起点为 0 且未截断时与原先的“本地帧号 / 预览帧数”完全一致。
  const playbackFrameMeta = (sides = videoSides()) => {
    const active = sides.length ? sides : videoSides();
    if (!active.length) return { start: 0, count: 1, total: 1 };
    // 独立态播放条只反映当前主控侧（可切换）；联动态取预览帧数更多的一侧（并列取 A）。
    let primary = independentPlayback() ? barMaster(active) : playbackMaster(active);
    if (!independentPlayback()) {
      // IMAGE 节点联动态取预览帧数最多的一侧；VIDEO（master 时间语义）固定主控侧。
      if (!followsMasterTimeline) {
        for (const side of active) {
          const count = Number(state.payload[side].frame_count) || 0;
          if (count > (Number(state.payload[primary].frame_count) || 0)) primary = side;
        }
      }
    }
    const sideData = state.payload[primary];
    const start = Math.max(0, Math.floor(Number(sideData.start) || 0));
    const count = independentPlayback() ? sideFrameCount(primary) : playbackFrameCount(active);
    const total = Math.max(start + count, Math.floor(Number(sideData.total) || 0));
    return { start, count, total };
  };

  // 单侧当前本地帧索引（视频由 currentTime 换算，PNG 序列取翻页索引）。
  const sideLocalFrame = (side) => {
    const sideData = state.payload[side];
    if (sideData.kind === "video") {
      const count = Math.max(1, Number(sideData.frame_count) || 1);
      const video = state.videos[side];
      const time = Number.isFinite(video?.currentTime) ? video.currentTime : 0;
      return clamp(Math.floor(time * sideFps(side) + 1e-3), 0, count - 1);
    }
    if (sideData.kind === "image") {
      const index = side === "a" ? state.indexA : state.indexB;
      return clamp(index, 0, Math.max(0, sideData.images.length - 1));
    }
    return 0;
  };

  // 角标翻页器信息：视频按全局帧号显示（start + 本地帧 + 1 / 全局总数），PNG 序列沿用原序号。
  const sidePagerInfo = (side) => {
    const sideData = state.payload[side];
    const count = sidePreviewFrameCount(side);
    const local = sideLocalFrame(side);
    if (sideData.kind === "video") {
      const start = Math.max(0, Math.floor(Number(sideData.start) || 0));
      const total = Math.max(start + count, Math.floor(Number(sideData.total) || count));
      return {
        show: count > 1,
        local,
        count,
        current: start + local + 1,
        total,
        previewCount: total,
        hintedTotal: total,
      };
    }
    const total = Math.floor(Number(sideData.total) || count);
    return {
      show: count > 1,
      local,
      count,
      current: local + 1,
      total: count,
      previewCount: count,
      hintedTotal: total,
    };
  };

  const updatePagers = () => {
    const strings = getStrings();
    for (const side of ["a", "b"]) {
      const caption = state.captions[side];
      const info = sidePagerInfo(side);
      caption.batch.hidden = !info.show;
      if (!info.show) {
        caption.batch.removeAttribute("title");
        continue;
      }
      caption.count.textContent = `${info.current}/${info.total}`;
      caption.prev.disabled = info.local <= 0;
      caption.next.disabled = info.local >= info.count - 1;
      caption.prev.title = strings.batchPrev;
      caption.next.title = strings.batchNext;
      caption.prev.setAttribute("aria-label", strings.batchPrev);
      caption.next.setAttribute("aria-label", strings.batchNext);
      caption.batch.title = strings.batchHint(info.current, info.previewCount, info.hintedTotal);
    }
  };

  const currentPlaybackFrame = () => {
    const sides = videoSides();
    if (!sides.length) return 0;
    const master = barMaster(sides);
    const fps = sideFps(master);
    const frameCount = barFrameCount(sides);
    const time = masterTime();
    return clamp(Math.floor(time * fps + 1e-3), 0, frameCount - 1);
  };

  // 播放条按帧定位（帧中点）：联动开启时定位全部视频侧；独立态只定位主时钟侧，
  // 不触碰另一侧当前帧。所有逐帧 / 跳转 / 时间轴拖动都落到整帧。
  const seekBarFrame = (frameIndex) => {
    const sides = videoSides();
    if (!sides.length) return { frame: 0, time: 0 };
    const master = barMaster(sides);
    const fps = sideFps(master);
    const frameCount = barFrameCount(sides);
    const frame = clamp(Math.round(Number(frameIndex) || 0), 0, Math.max(0, frameCount - 1));
    const time = frameSeekTime(frame, fps);
    if (independentPlayback()) {
      seekSideTime(master, time);
    } else {
      seekAll(time);
    }
    return { frame, time };
  };

  // 单侧按帧定位（帧中点）：独立态角标翻页只移动该侧，与播放条共用同一套逐帧定位。
  const seekSideFrame = (side, frameIndex) => {
    const count = sideFrameCount(side);
    const target = clamp(Math.round(Number(frameIndex) || 0), 0, Math.max(0, count - 1));
    const time = frameSeekTime(target, sideFps(side));
    seekSideTime(side, time);
    return target;
  };

  // 按帧定位：所有逐帧 / 跳转 / 时间轴拖动都落到整帧，时间取帧中点 = (frame + 0.5) / fps。
  const seekToFrame = (frameIndex) => {
    const sides = videoSides();
    if (!sides.length) return 0;
    if (state.playback.playing) pauseAll({ quiet: true });
    const { frame, time } = seekBarFrame(frameIndex);
    updatePlaybackUI(time);
    return frame;
  };

  const updateHoverTip = (event) => {
    const sides = videoSides();
    if (!sides.length || !event || !Number.isFinite(event.clientX)) {
      state.hoverTip.hidden = true;
      return;
    }
    const rect = state.timeline.getBoundingClientRect();
    if (!(rect.width > 0)) {
      state.hoverTip.hidden = true;
      return;
    }
    const meta = playbackFrameMeta(sides);
    const last = Math.max(0, meta.count - 1);
    const ratio = clamp((event.clientX - rect.left) / rect.width, 0, 1);
    const frame = clamp(Math.round(ratio * last), 0, last);
    const targetRatio = last > 0 ? frame / last : 0;
    const strings = getStrings();
    state.hoverClientX = event.clientX;
    state.hoverTip.textContent = strings.frameHover(meta.start + frame + 1, meta.total);
    state.hoverTip.style.left = `${clamp(targetRatio * 100, 6, 94)}%`;
    state.hoverTip.hidden = false;
  };

  const showFrameHint = (text, autoHideMs = 0) => {
    if (state.hintTimer) {
      clearTimeout(state.hintTimer);
      state.hintTimer = 0;
    }
    state.frameHint.textContent = text || "";
    state.frameHint.hidden = !text;
    if (text && autoHideMs > 0) {
      state.hintTimer = setTimeout(() => {
        state.hintTimer = 0;
        state.frameHint.hidden = true;
      }, autoHideMs);
    }
  };

  const queueWorkflow = () => {
    // 仅用于「帧号越界 -> 切换起点」后的自动重跑；前端没有该接口时提示用户手动运行。
    try {
      if (typeof app?.queuePrompt !== "function") return false;
      const result = app.queuePrompt(0, 1);
      if (result && typeof result.catch === "function") result.catch(() => {});
      return true;
    } catch (error) {
      console.warn("[AdaptiveTile] queue prompt failed", error);
      return false;
    }
  };

  const updatePlaybackUI = (forcedTime) => {
    const sides = videoSides();
    const showBar = sides.length > 0;
    state.playbackBar.hidden = !showBar;
    // fps 仅对多帧视频预览有意义：单张 / 无视频时隐藏工具栏 fps 控件，避免无效占位。
    state.fpsControl.hidden = !showBar;
    // VIDEO 节点没有 fps 参数控件：工具栏 fps 控件始终隐藏（预览使用各自源帧率）。
    if (!config.hasFpsWidget) state.fpsControl.hidden = true;
    if (!showBar) {
      if (state.playback.playing) {
        state.playback.playing = false;
        stopTicking();
      }
      state.playback.wasPlaying = false;
      state.scrubbing = false;
      state.editingFrame = false;
      state.frameInput.hidden = true;
      state.frameButton.hidden = false;
      state.hoverTip.hidden = true;
      state.hoverClientX = null;
      state.controlSideButton.hidden = true;
      showFrameHint("", 0);
      return;
    }
    const strings = getStrings();
    const master = barMaster(sides);
    const fps = sideFps(master);
    const frameCount = barFrameCount(sides);
    const meta = playbackFrameMeta(sides);
    // 独立态播放条只反映主控侧，时长也取主控侧；联动态取较长一侧。
    const duration = independentPlayback() ? sideDuration(master) : playbackDuration();
    const lastFrame = Math.max(0, frameCount - 1);
    let time;
    if (Number.isFinite(forcedTime)) time = forcedTime;
    else if (state.scrubbing) time = Number(state.timeline.value) / fps;
    else time = masterTime();
    const shownTime = clamp(Number.isFinite(time) ? time : 0, 0, Math.max(duration, 0));
    const frame = clamp(Math.floor(shownTime * fps + 1e-3), 0, lastFrame);
    state.timeline.min = "0";
    state.timeline.max = String(lastFrame);
    state.timeline.step = "1";
    if (!state.scrubbing) state.timeline.value = String(frame);
    state.timeline.disabled = !(duration > 0 && frameCount > 1);

    state.playbackBar.title = strings.playbackKeysTitle;
    state.playbackBar.setAttribute("aria-label", strings.playbackKeysTitle);
    state.frameButton.hidden = state.editingFrame;
    state.frameInput.hidden = !state.editingFrame;
    const globalFrame = meta.start + frame + 1;
    state.frameButton.textContent = `${globalFrame}/${meta.total}`;
    state.frameButton.disabled = frameCount <= 1;
    const fullRange = meta.start === 0 && frameCount >= meta.total;
    state.frameButton.title = fullRange
      ? strings.frameJumpTitle(meta.total)
      : strings.frameJumpRangeTitle(meta.start + 1, meta.start + frameCount, meta.total);
    state.frameButton.setAttribute(
      "aria-label",
      strings.frameJumpLabel(globalFrame, meta.total),
    );
    state.frameInput.title = strings.frameInputTitle;
    state.frameInput.setAttribute("aria-label", strings.frameInputTitle);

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
    // 独立态且两侧都是视频时，播放条只控制当前主控侧：用 A / B 徽标标明并可点击切换。
    const canSwitchMaster = independentPlayback() && sides.length > 1;
    state.controlSideButton.hidden = !canSwitchMaster;
    if (canSwitchMaster) {
      const sideLabel = master.toUpperCase();
      const otherLabel = (master === "a" ? "b" : "a").toUpperCase();
      const sideTitle = strings.controlSideTitle(sideLabel, otherLabel);
      state.controlSideButton.textContent = sideLabel;
      state.controlSideButton.title = sideTitle;
      state.controlSideButton.setAttribute("aria-label", sideTitle);
    } else {
      state.controlSideButton.textContent = "";
      state.controlSideButton.removeAttribute("title");
      state.controlSideButton.removeAttribute("aria-label");
    }
    state.speedButton.textContent = `${state.playback.speed}×`;
    state.speedButton.title = strings.speedTitle;
    state.speedButton.setAttribute("aria-label", strings.speedTitle);
    state.speedButton.classList.toggle("is-on", state.playback.speed !== 1);
    state.loopButton.classList.toggle("is-on", state.playback.loop);
    state.loopButton.setAttribute("aria-pressed", state.playback.loop ? "true" : "false");
    const loopTitle = state.playback.loop ? strings.loopOnTitle : strings.loopOffTitle;
    state.loopButton.title = loopTitle;
    state.loopButton.setAttribute("aria-label", loopTitle);
    if (!state.hoverTip.hidden && state.hoverClientX !== null) {
      updateHoverTip({ clientX: state.hoverClientX });
    }
    updatePagers();
  };

  const playAll = () => {
    const sides = videoSides();
    if (!sides.length) return;
    const independent = independentPlayback();
    const duration = playbackDuration();
    const time = masterTime();
    let restart = false;
    if (!independent) {
      const allAtEnd = duration > 0 && sides.every((side) => {
        const video = state.videos[side];
        const sideEnd = sideDuration(side);
        return video.ended || (sideEnd > 0 && video.currentTime >= sideEnd - 0.02);
      });
      restart = allAtEnd || (duration > 0 && time >= duration - 0.02);
      if (restart) seekAll(0);
    }
    const startTime = restart ? 0 : time;
    state.playback.playing = true;
    const attempts = [];
    for (const side of sides) {
      const video = state.videos[side];
      const sideEnd = sideDuration(side);
      video.playbackRate = state.playback.speed;
      // 独立模式下两侧起点可能不同：各自已到末帧的一侧从 0 重播，其余保持当前位置继续。
      if (independent) {
        const sideStart = Number.isFinite(video.currentTime) ? video.currentTime : 0;
        if (video.ended || (sideEnd > 0 && sideStart >= sideEnd - 0.001)) seekSideTime(side, 0);
      } else {
        const sideStart = Number.isFinite(video.currentTime) ? video.currentTime : startTime;
        if (sideEnd > 0 && sideStart >= sideEnd - 0.001 && duration > sideEnd + 0.001) {
          // 较短一侧停在末帧：不调用 play()（会从头重启），等待循环或重新定位。
          try {
            video.pause();
          } catch (error) {
            // 忽略
          }
          continue;
        }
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
    const endedAll = duration > 0 && (followsMasterTimeline
      ? (() => {
        const master = barMaster(sides);
        const video = state.videos[master];
        const sideEnd = sideDuration(master);
        return Boolean(video?.ended || (sideEnd > 0 && video.currentTime >= sideEnd - 0.02));
      })()
      : sides.every((side) => {
        const video = state.videos[side];
        const sideEnd = sideDuration(side);
        return video.ended || (sideEnd > 0 && video.currentTime >= sideEnd - 0.02);
      }));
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
    const currentFrame = currentPlaybackFrame();
    seekToFrame(currentFrame + delta);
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
    video.addEventListener("seeked", () => updatePlaybackUI());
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
    state.connected.a = isInputConnected(node, config.inputNames.a);
    state.connected.b = isInputConnected(node, config.inputNames.b);

    const lang = currentLanguage();
    const strings = getStrings(lang);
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
    state.startLabel.textContent = strings.startLabel;
    state.startControl.title = strings.startTitle;
    state.startInput.setAttribute("aria-label", strings.startTitle);
    syncStartControl();
    // 仅当预览窗口被截断（序列超过编码上限）或起点非 1 时显示“起点”输入框，短序列保持工具栏干净。
    const previewWindowTrimmed = ["a", "b"].some((side) => {
      const sideData = state.payload[side];
      return sideData.kind === "video"
        ? (Boolean(sideData.truncated) || (Number(sideData.start) || 0) > 0)
        : (Number(sideData.start) || 0) > 0;
    });
    state.startControl.hidden = !(previewWindowTrimmed || readStartValue() !== 1);
    updateResetState();

    const canLink = canLinkFrames();
    const linkedActive = state.linked && canLink;
    state.linkButton.hidden = !canLink;
    state.linkButton.classList.toggle("is-on", linkedActive);
    state.linkButton.setAttribute("aria-pressed", linkedActive ? "true" : "false");
    const linkTitle = state.linked
      ? strings.linkTitleOn
      : strings.linkTitleOff(videoSides().length ? barMaster() : null);
    state.linkButton.title = linkTitle;
    state.linkButton.setAttribute("aria-label", linkTitle);

    for (const side of ["a", "b"]) {
      const ref = currentRef(side);
      const sideData = state.payload[side];
      const caption = state.captions[side];
      const download = state.downloadButtons[side];
      const hasImage = Boolean(ref);
      const showBatch = hasImage && sidePreviewFrameCount(side) > 1;

      caption.el.classList.toggle("is-empty", !hasImage);
      caption.el.classList.toggle("has-batch", showBatch);
      caption.el.classList.toggle("is-linked", linkedActive && showBatch);
      // 独立态翻页器略降明度作为弱提示，几何样式与联动态完全一致。
      caption.batch.classList.toggle("is-dim", showBatch && !linkedActive);
      const startOffset = Math.max(0, Math.floor(Number(sideData.start) || 0));
      if (sideData.kind === "video" && ref) {
        const parts = [];
        if (ref.width > 0 && ref.height > 0) parts.push(`${ref.width} × ${ref.height}`);
        if (sideData.frame_count > 0) {
          if (startOffset > 0) {
            parts.push(strings.framesMetaRange(
              startOffset + 1, startOffset + sideData.frame_count, sideData.total,
            ));
          } else {
            parts.push(sideData.truncated
              ? strings.framesMetaTruncated(sideData.frame_count, sideData.total)
              : strings.framesMeta(sideData.frame_count));
          }
        }
        caption.meta.textContent = parts.join(" · ");
        const details = [];
        if (ref.width > 0 && ref.height > 0) details.push(`${ref.width} × ${ref.height}`);
        details.push(strings.framesTitle(sideData.frame_count));
        if (sideData.truncated) {
          details.push(startOffset > 0
            ? strings.previewRangeTitle(
              startOffset + 1, startOffset + sideData.frame_count, sideData.total,
            )
            : strings.truncatedTitle(sideData.frame_count, sideData.total));
        }
        if (sideData.downscaled) {
          details.push(strings.downscaledTitle(sideData.source_width, sideData.source_height));
        }
        if (sideData.mixed_sizes) details.push(strings.mixedTitle);
        caption.el.title = details.join(" · ");
      } else {
        const imageStart = hasImage && sideData.kind === "image" ? startOffset : 0;
        const imageCount = hasImage && sideData.kind === "image" ? Math.max(1, sideData.images.length) : 0;
        const imageParts = [];
        if (hasImage && ref.width > 0 && ref.height > 0) imageParts.push(`${ref.width} × ${ref.height}`);
        if (imageStart > 0) {
          imageParts.push(strings.framesMetaRange(imageStart + 1, imageStart + imageCount, sideData.total));
        }
        const sideFailed = sideData.kind === "error";
        caption.meta.textContent = hasImage
          ? imageParts.join(" · ")
          : (sideFailed
            ? strings.sideErrorShort
            : (state.mediaError[side]
              ? strings.mediaErrorShort
              : (state.stale[side]
                ? strings.stale
                : (state.connected[side] ? strings.connected : strings.notConnected))));
        if (sideFailed) {
          caption.el.title = sideData.message || strings.sideErrorShort;
        } else if (imageStart > 0) {
          caption.el.title = strings.previewRangeTitle(imageStart + 1, imageStart + imageCount, sideData.total);
        } else {
          caption.el.removeAttribute("title");
        }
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

    updatePagers();
    placeCaptions();
    placeDownloads();

    const anyConnected = state.connected.a || state.connected.b;
    const hasAnyImage = Boolean(currentRef("a") || currentRef("b"));
    let emptyLabel = strings.empty;
    if (state.stale.a || state.stale.b) emptyLabel = strings.stale;
    else if (state.mediaError.a || state.mediaError.b) emptyLabel = strings.mediaError;
    else if (state.payload.a.kind === "error" || state.payload.b.kind === "error") {
      const failed = state.payload.a.kind === "error" ? state.payload.a : state.payload.b;
      emptyLabel = strings.sideError(failed.message);
    }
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
    // 有预览内容时舞台可聚焦，便于键盘操作播放（滑动对比时方向键仍优先调整分割线）。
    state.stage.tabIndex = hasAny ? 0 : -1;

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
      setImage(state.overlayImgA, imgRefA, "A");
      setImage(state.overlayImgB, imgRefB, "B");
      state.splitImgA.hidden = true;
      state.splitImgB.hidden = true;
    } else {
      setImage(state.splitImgA, imgRefA, "A");
      setImage(state.splitImgB, imgRefB, "B");
      state.splitView.classList.toggle("is-vertical", state.mode === "top_bottom");
      state.overlayImgA.hidden = true;
      state.overlayImgB.hidden = true;
    }
    placeVideo("a", overlayMode);
    placeVideo("b", overlayMode);

    if (canCompare && state.mode === "slide") {
      state.stage.setAttribute("role", "slider");
      state.stage.setAttribute("aria-label", getStrings().stageLabel);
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

  // 角标翻页按钮：视频侧在联动时共享逐帧定位（与底部播放条一致），独立时只定位该侧视频；
  // PNG 序列沿用 setIndex（联动共享游标 / 独立各走各的）。
  const stepSide = (side, delta) => {
    const sideData = state.payload[side];
    const count = sidePreviewFrameCount(side);
    if (count <= 1) return;
    if (sideData.kind === "video") {
      if (state.linked && canLinkFrames() && videoSides().length) {
        stepFrame(delta);
        return;
      }
      if (state.playback.playing) pauseAll({ quiet: true });
      seekSideFrame(side, sideLocalFrame(side) + delta);
      updatePlaybackUI();
      updatePagers();
      return;
    }
    setIndex(side, delta);
  };

  for (const side of ["a", "b"]) {
    const caption = state.captions[side];
    caption.prev.addEventListener("click", (event) => {
      event.stopPropagation();
      stepSide(side, -1);
      caption.prev.blur();
    });
    caption.next.addEventListener("click", (event) => {
      event.stopPropagation();
      stepSide(side, 1);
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

  // 播放快捷键：空格播放/暂停，←/→ 逐帧，Shift+←/→ 步进 10 帧，Home/End 首末帧。
  // 滑动对比模式下舞台焦点时方向键 / Home / End 已由舞台 keydown 优先用于分割线；
  // 播放条聚焦时方向键仍用于逐帧。
  const handlePlaybackKey = (event) => {
    const sides = videoSides();
    if (!sides.length) return false;
    if (event.key === " " || event.key === "Spacebar") {
      event.preventDefault();
      event.stopPropagation();
      togglePlayback();
      return true;
    }
    let targetFrame = null;
    if (event.key === "ArrowLeft") targetFrame = currentPlaybackFrame() - (event.shiftKey ? 10 : 1);
    else if (event.key === "ArrowRight") targetFrame = currentPlaybackFrame() + (event.shiftKey ? 10 : 1);
    else if (event.key === "Home") targetFrame = 0;
    else if (event.key === "End") targetFrame = barFrameCount(sides) - 1;
    if (targetFrame === null) return false;
    event.preventDefault();
    event.stopPropagation();
    seekToFrame(targetFrame);
    return true;
  };

  state.stage.addEventListener("keydown", (event) => {
    if (event.target !== state.stage) return;
    if (state.canCompare && state.mode === "slide") {
      let next = null;
      if (event.key === "ArrowLeft") next = state.split - (event.shiftKey ? 0.1 : 0.02);
      else if (event.key === "ArrowRight") next = state.split + (event.shiftKey ? 0.1 : 0.02);
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = 1;
      if (next !== null) {
        event.preventDefault();
        event.stopPropagation();
        state.split = clamp(next, 0, 1);
        state.restingSplit = state.split;
        persistState();
        applySplit();
        return;
      }
    }
    handlePlaybackKey(event);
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
        const startOffset = Math.max(0, Math.floor(Number(sideData.start) || 0));
        const frameIndex = clamp(
          Math.floor((video.currentTime || 0) * fps + 1e-3), 0, frameCount - 1,
        );
        // 帧号使用全局序号（起始偏移 + 本地帧索引 + 1）。
        filename = `image-${side}_frame_${String(startOffset + frameIndex + 1).padStart(4, "0")}.png`;
      } else {
        const response = await fetch(mediaUrl(ref), { cache: "no-store" });
        if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
        blob = await response.blob();
        const index = side === "a" ? state.indexA : state.indexB;
        const startOffset = Math.max(0, Math.floor(Number(sideData.start) || 0));
        const multiple = sideData.images.length > 1 || sideData.total > 1;
        filename = multiple
          ? `image-${side}_${String(startOffset + index + 1).padStart(2, "0")}.png`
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
    const sides = videoSides();
    if (!sides.length) {
      state.playback.wasPlaying = false;
      updatePlaybackUI();
      return;
    }
    const frame = clamp(
      Number(state.timeline.value) || 0, 0, Math.max(0, barFrameCount(sides) - 1),
    );
    const { time } = seekBarFrame(frame);
    const resume = state.playback.wasPlaying;
    state.playback.wasPlaying = false;
    if (resume) {
      playAll();
    } else {
      state.playback.playing = false;
      updatePlaybackUI(time);
    }
  };

  // 解析帧号输入（全局帧号 1 起，或从标签复制的“全局帧号/总帧数”），返回目标全局帧号与当前预览窗口。
  const parseFrameInputTarget = (raw, meta) => {
    const match = String(raw || "").trim().match(/^(\d+)(?:\s*\/\s*\d+)?$/);
    if (!match) return null;
    const requested = Number(match[1]);
    if (!Number.isFinite(requested) || requested < 1) return null;
    const total = Math.max(1, Math.round(Number(meta.total) || meta.count || 1));
    const target = clamp(Math.round(requested), 1, total);
    return {
      target,
      first: meta.start + 1,
      last: meta.start + Math.max(1, meta.count),
      total,
    };
  };

  const outOfWindowTarget = (raw) => {
    const sides = videoSides();
    if (!sides.length) return null;
    const meta = playbackFrameMeta(sides);
    const parsed = parseFrameInputTarget(raw, meta);
    if (!parsed) return null;
    if (parsed.target < parsed.first || parsed.target > parsed.last) return parsed;
    return null;
  };

  const beginFrameEdit = () => {
    const sides = videoSides();
    if (!sides.length) return;
    const frameCount = barFrameCount(sides);
    if (frameCount <= 1) return;
    const meta = playbackFrameMeta(sides);
    const frame = currentPlaybackFrame();
    showFrameHint("", 0);
    state.editingFrame = true;
    state.frameButton.hidden = true;
    state.frameInput.hidden = false;
    state.frameInput.value = String(meta.start + frame + 1);
    state.frameInput.focus();
    try {
      state.frameInput.select?.();
    } catch (error) {
      // 忽略选择失败
    }
  };

  const finishFrameEdit = (commit, explicit = false) => {
    if (!state.editingFrame) return;
    state.editingFrame = false;
    const raw = state.frameInput.value.trim();
    state.frameInput.hidden = true;
    state.frameButton.hidden = false;
    const sides = videoSides();
    if (!commit || !sides.length) {
      showFrameHint("", 0);
      updatePlaybackUI();
      return;
    }
    const strings = getStrings();
    const meta = playbackFrameMeta(sides);
    const parsed = parseFrameInputTarget(raw, meta);
    if (!parsed) {
      showFrameHint("", 0);
      updatePlaybackUI();
      return;
    }
    const { target, first, last } = parsed;
    if (target < first || target > last) {
      // 目标帧在当前预览窗口之外：按 Enter 时把起点切到该帧并重新运行工作流；
      // 仅失焦（非 Enter）不自动改起点 / 重跑，避免误触。
      if (!explicit) {
        showFrameHint("", 0);
        updatePlaybackUI();
        return;
      }
      if (state.playback.playing) pauseAll({ quiet: true });
      applyStartValue(target);
      updatePlaybackUI();
      const queued = queueWorkflow();
      showFrameHint(
        queued ? strings.startApplying(target) : strings.startApplyFailed(target),
        queued ? 3500 : 5000,
      );
      return;
    }
    showFrameHint("", 0);
    const targetFrame = clamp(target - meta.start - 1, 0, Math.max(0, meta.count - 1));
    seekToFrame(targetFrame);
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
  state.controlSideButton.addEventListener("click", (event) => {
    event.stopPropagation();
    const sides = videoSides();
    if (sides.length < 2) return;
    const current = barMaster(sides);
    const next = sides.find((side) => side !== current) || current;
    state.playback.masterSide = next;
    persistState();
    updatePlaybackUI();
    state.controlSideButton.blur();
  });
  state.frameButton.addEventListener("click", (event) => {
    event.stopPropagation();
    beginFrameEdit();
  });
  state.frameInput.addEventListener("input", () => {
    if (!state.editingFrame) return;
    const target = outOfWindowTarget(state.frameInput.value);
    if (!target) {
      showFrameHint("", 0);
      return;
    }
    const strings = getStrings();
    showFrameHint(strings.frameOutOfWindow(target.target, target.first, target.last), 0);
  });
  state.frameInput.addEventListener("keydown", (event) => {
    event.stopPropagation();
    if (event.key === "Enter") {
      event.preventDefault();
      finishFrameEdit(true, true);
      state.frameInput.blur();
    } else if (event.key === "Escape") {
      event.preventDefault();
      finishFrameEdit(false);
      state.frameInput.blur();
    }
  });
  state.frameInput.addEventListener("blur", () => {
    finishFrameEdit(true, false);
  });
  state.timelineWrap.addEventListener("pointerenter", (event) => {
    updateHoverTip(event);
  });
  state.timelineWrap.addEventListener("pointermove", (event) => {
    updateHoverTip(event);
  });
  state.timelineWrap.addEventListener("pointerleave", () => {
    state.hoverClientX = null;
    state.hoverTip.hidden = true;
  });
  state.timeline.addEventListener("pointerdown", (event) => {
    event.stopPropagation();
    beginScrub();
    updateHoverTip(event);
  });
  state.timeline.addEventListener("input", () => {
    if (!state.scrubbing) beginScrub();
    const sides = videoSides();
    if (!sides.length) return;
    const frame = clamp(
      Number(state.timeline.value) || 0, 0, Math.max(0, barFrameCount(sides) - 1),
    );
    const { time } = seekBarFrame(frame);
    updatePlaybackUI(time);
  });
  state.timeline.addEventListener("change", finishScrub);
  state.timeline.addEventListener("pointerup", finishScrub);
  state.timeline.addEventListener("pointercancel", finishScrub);
  state.speedButton.addEventListener("click", (event) => {
    event.stopPropagation();
    const index = PLAYBACK_SPEEDS.indexOf(state.playback.speed);
    const next = PLAYBACK_SPEEDS[index < 0 ? 0 : (index + 1) % PLAYBACK_SPEEDS.length];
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

  // 播放条可用键盘操作（Tab 聚焦播放条后生效；按钮与输入框保留各自原生按键行为）。
  state.playbackBar.addEventListener("keydown", (event) => {
    const target = event.target;
    const tag = target?.tagName;
    if (tag === "BUTTON" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (tag === "INPUT") {
      if (target !== state.timeline) return;
      if (event.key === " " || event.key === "Spacebar") {
        event.preventDefault();
        event.stopPropagation();
        togglePlayback();
      }
      return;
    }
    handlePlaybackKey(event);
  });

  const toggleNotice = () => {
    if (state.noticeParts.length <= 1) return;
    state.noticeExpanded = !state.noticeExpanded;
    renderNoticeText();
  };
  state.notice.addEventListener("click", (event) => {
    if (state.noticeParts.length <= 1) return;
    event.stopPropagation();
    toggleNotice();
  });
  state.notice.addEventListener("keydown", (event) => {
    if (state.noticeParts.length <= 1) return;
    if (event.key !== "Enter" && event.key !== " " && event.key !== "Spacebar") return;
    event.preventDefault();
    event.stopPropagation();
    toggleNotice();
  });

  const restoreFromProperties = () => {
    const saved = node.properties?.[STATE_KEY] || {};
    if (MODES.includes(saved.mode)) state.mode = saved.mode;
    const savedSplit = Number(saved.split);
    if (Number.isFinite(savedSplit)) state.restingSplit = clamp(savedSplit, 0, 1);
    state.split = state.restingSplit;
    state.dragging = false;
    state.linked = saved.linked !== false;
    state.playback.masterSide = (saved.masterSide === "a" || saved.masterSide === "b")
      ? saved.masterSide
      : null;
    state.indexA = 0;
    state.indexB = 0;
    // 预览媒体（PNG / MP4）存放在 ComfyUI temp 目录，重启/清理后不可访问；因此预览只在当前会话有效，
    // 不随工作流持久化，打开旧工作流时清掉历史遗留的 payload 元数据。
    state.playback.playing = false;
    state.playback.loop = true;
    state.scrubbing = false;
    state.editingFrame = false;
    state.playback.wasPlaying = false;
    state.hoverClientX = null;
    state.hoverTip.hidden = true;
    showFrameHint("", 0);
    state.noticeExpanded = false;
    stopTicking();
    for (const side of ["a", "b"]) resetVideo(side);
    state.payload = normalizePayload(null);
    state.stale = { a: false, b: false };
    state.mediaError = { a: false, b: false };
    state.runFailed = false;
    if (node.properties && Object.prototype.hasOwnProperty.call(node.properties, PAYLOAD_KEY)) {
      delete node.properties[PAYLOAD_KEY];
    }
    hideNativeParamWidgets();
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
        const name = side === "a" ? config.inputNames.a : config.inputNames.b;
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

function ensureViewer(node, config) {
  const key = config.viewerKey;
  if (node[key]) return node[key];
  try {
    node[key] = createCompareViewer(node, config);
  } catch (error) {
    console.error(`[AdaptiveTile] ${config.nodeType} viewer init failed`, error);
  }
  return node[key];
}

function applySocketLabels(node, config) {
  const labels = {
    [config.inputNames.a]: "A",
    [config.inputNames.b]: "B",
  };
  for (const input of node.inputs || []) {
    if (labels[input.name]) input.label = labels[input.name];
  }
  for (const output of node.outputs || []) {
    if (labels[output.name]) output.label = labels[output.name];
  }
}

// 一个扩展同时服务 IMAGE / VIDEO 两个节点：beforeRegisterNodeDef 按节点名从配置表取对应配置，
// 共用同一套查看器与播放器实现；每个节点实例各自持有独立状态与持久化键。
app.registerExtension({
  name: "AdaptiveTile.CompareViewers",

  setup() {
    ensureLocaleWatcher();
    ensureExecutionWatcher();
  },

  async beforeRegisterNodeDef(nodeType, nodeData) {
    const config = COMPARE_NODE_CONFIGS[nodeData?.name];
    if (!config) return;
    const viewerKey = config.viewerKey;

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
      applySocketLabels(this, config);
      const width = Math.max(this.size?.[0] ?? DEFAULT_NODE_SIZE[0], MIN_NODE_WIDTH, DEFAULT_NODE_SIZE[0]);
      const height = Math.max(this.size?.[1] ?? DEFAULT_NODE_SIZE[1], MIN_NODE_HEIGHT, DEFAULT_NODE_SIZE[1]);
      this.setSize?.([width, height]);
      window.setTimeout(() => ensureViewer(this, config), 0);
      return result;
    };

    const configured = nodeType.prototype.onConfigure;
    nodeType.prototype.onConfigure = function (...args) {
      const result = configured?.apply(this, args);
      applySocketLabels(this, config);
      window.setTimeout(() => {
        const viewer = ensureViewer(this, config);
        viewer?.restoreFromProperties?.();
      }, 0);
      return result;
    };

    const connectionsChanged = nodeType.prototype.onConnectionsChange;
    nodeType.prototype.onConnectionsChange = function (...args) {
      const result = connectionsChanged?.apply(this, args);
      applySocketLabels(this, config);
      // 接线/断线后立即刷新“已连接/未连接”，无需先运行工作流。
      this[viewerKey]?.refreshConnections?.();
      return result;
    };

    const resized = nodeType.prototype.onResize;
    nodeType.prototype.onResize = function (...args) {
      this.size[0] = Math.max(this.size[0], MIN_NODE_WIDTH);
      this.size[1] = Math.max(this.size[1], MIN_NODE_HEIGHT);
      const result = resized?.apply(this, args);
      this[viewerKey]?.renderImages?.();
      return result;
    };

    const executed = nodeType.prototype.onExecuted;
    nodeType.prototype.onExecuted = function (message) {
      const result = executed?.apply(this, arguments);
      const raw = Array.isArray(message?.[config.uiKey])
        ? message[config.uiKey][0]
        : message?.[config.uiKey];
      if (raw && typeof raw === "object" && !raw.preserve) {
        const viewer = ensureViewer(this, config);
        viewer?.setPayload?.(raw, { resetIndex: false });
        if (viewer) viewer.runFailed = false;
      }
      return result;
    };

    const removed = nodeType.prototype.onRemoved;
    nodeType.prototype.onRemoved = function (...args) {
      const viewer = this[viewerKey];
      if (viewer) {
        STATES.delete(viewer);
        viewer.dispose?.();
        delete this[viewerKey];
      }
      return removed?.apply(this, args);
    };
  },
});
