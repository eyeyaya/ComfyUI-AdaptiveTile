/* AdaptiveTile 前端无状态纯逻辑模块（2.9.0 批次 B / B8）。
 *
 * UMD 单文件：浏览器（含 ComfyUI 静态服务 / ui_smoke harness）通过 import 加载后暴露
 * globalThis.ATCCompareLogic；Node 测试直接 require("../web/compare_logic.js")。
 * 不依赖 DOM / 全局状态；有状态逻辑（加载器、DOM、时钟锚点）仍在 compare_viewer.js。
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  root.ATCCompareLogic = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // 从时间换算窗口内帧索引：min(max(0, floor(t * fps + 1e-6)), count - 1)（2.8.0 冻结口径）。
  function sequenceFrameIndex(time, fps, count) {
    if (!(count > 0)) return 0;
    return Math.min(Math.max(0, Math.floor(time * fps + 1e-6)), count - 1);
  }

  // 循环回绕时间：t 对 loopSeconds（maxFrames / fps）取正模（负时间同样落入 [0, loopSeconds)）。
  function loopWrapTime(time, fps, maxFrames) {
    const loopSeconds = maxFrames / fps;
    return ((time % loopSeconds) + loopSeconds) % loopSeconds;
  }

  // 缓存淘汰键：entries 为 [{key, lastUsed}]（或任意带 key / lastUsed 的对象）。
  // 先排除 protectedKeys（targetIndex / displayedIndex 等），再按 lastUsed 从旧到新
  // （同值保持输入顺序）返回超出 limit 的应淘汰键；limit <= 0 时淘汰全部非保护键。
  // 共享引用的 Image 由调用方先切换显示后再传入受影响键（保持 2.8.0 规格语义）。
  function sequenceEvictionKeys(entries, protectedKeys, limit) {
    const list = Array.isArray(entries) ? entries : [];
    const maxCount = Number.isFinite(limit) ? Math.max(0, Math.floor(limit)) : 0;
    const overflow = list.length - maxCount;
    if (overflow <= 0) return [];
    const protectedSet = protectedKeys instanceof Set
      ? protectedKeys
      : new Set(protectedKeys || []);
    const candidates = [];
    list.forEach((entry, index) => {
      if (!entry || protectedSet.has(entry.key)) return;
      const lastUsed = Number(entry.lastUsed);
      candidates.push({
        key: entry.key,
        lastUsed: Number.isFinite(lastUsed) ? lastUsed : 0,
        index,
      });
    });
    candidates.sort((a, b) => (a.lastUsed - b.lastUsed) || (a.index - b.index));
    return candidates.slice(0, overflow).map((candidate) => candidate.key);
  }

  // 1:1 模式几何（2.8.0 规格 §7.8，按轴）：
  // extent_X = max_i(dimX_i * zoom)，extent_Y = max_i(dimY_i * zoom)；
  // V_X / V_Y 为视口宽 / 高（本地 CSS 像素）；range = max(0, (extent - V) / 2)。
  // dimsA / dimsB 为 {width, height} 或 null；返回 {extentX, extentY, vw, vh, rangeX, rangeY}。
  function pixelViewMetrics(dimsA, dimsB, zoom, viewportW, viewportH) {
    let extentX = 0;
    let extentY = 0;
    for (const dim of [dimsA, dimsB]) {
      if (dim && dim.width > 0 && dim.height > 0) {
        extentX = Math.max(extentX, dim.width * zoom);
        extentY = Math.max(extentY, dim.height * zoom);
      }
    }
    const vw = Number.isFinite(viewportW) && viewportW > 0 ? viewportW : 0;
    const vh = Number.isFinite(viewportH) && viewportH > 0 ? viewportH : 0;
    if (!(extentX > 0) || !(vw > 0) || !(vh > 0)) {
      return { extentX: 0, extentY: 0, vw, vh, rangeX: 0, rangeY: 0 };
    }
    return {
      extentX,
      extentY,
      vw,
      vh,
      rangeX: Math.max(0, (extentX - vw) / 2),
      rangeY: Math.max(0, (extentY - vh) / 2),
    };
  }

  // 单轴平移夹取：range = max(0, (extent - viewport) / 2)，返回 clamp(pan, -range, +range)。
  function clampPan(pan, extent, viewport) {
    const range = Math.max(0, (extent - viewport) / 2);
    const clamped = Math.min(range, Math.max(-range, pan));
    // 归一化 -0：range 为 0 且 pan 为负时 Math.max(-0, pan) 会得到 -0。
    return clamped === 0 ? 0 : clamped;
  }

  return {
    sequenceFrameIndex,
    loopWrapTime,
    sequenceEvictionKeys,
    pixelViewMetrics,
    clampPan,
  };
});
