"use strict";

// web/compare_logic.js 的 Node 行为测试（2.9.0 批次 B / B8）。
// 纯 assert + 自打印 "ok N - name"；失败输出 not ok 并置 process.exitCode = 1。
// 运行：node tests/test_compare_logic.js

const assert = require("assert");
const path = require("path");

const logic = require(path.join(__dirname, "..", "web", "compare_logic.js"));

let total = 0;

function test(name, fn) {
  total += 1;
  const number = total;
  try {
    fn();
    console.log(`ok ${number} - ${name}`);
  } catch (error) {
    console.error(`not ok ${number} - ${name}`);
    console.error(error && error.stack ? error.stack : String(error));
    process.exitCode = 1;
  }
}

const closeTo = (actual, expected, epsilon = 1e-12) => {
  assert.ok(
    Math.abs(actual - expected) <= epsilon,
    `expected ${actual} to be within ${epsilon} of ${expected}`,
  );
};

const { sequenceFrameIndex, loopWrapTime, sequenceEvictionKeys, pixelViewMetrics, clampPan } = logic;

// ---- 导出结构 ----
test("exports five pure functions", () => {
  for (const name of [
    "sequenceFrameIndex",
    "loopWrapTime",
    "sequenceEvictionKeys",
    "pixelViewMetrics",
    "clampPan",
  ]) {
    assert.strictEqual(typeof logic[name], "function", `${name} must be a function`);
  }
});

// ---- sequenceFrameIndex ----
test("frame index uses exact integer frame boundaries", () => {
  assert.strictEqual(sequenceFrameIndex(0, 12, 9), 0);
  assert.strictEqual(sequenceFrameIndex(1 / 12, 12, 9), 1);
  assert.strictEqual(sequenceFrameIndex(7 / 12, 12, 9), 7);
  assert.strictEqual(sequenceFrameIndex(8 / 12, 12, 9), 8);
  assert.strictEqual(sequenceFrameIndex(3 / 30, 30, 10), 3);
});

test("frame index tolerates floating point error via 1e-6 epsilon", () => {
  // 0.29 * 100 在 IEEE754 中为 28.999999999999996，靠 1e-6 容差才落在帧 29。
  assert.strictEqual(0.29 * 100 < 29, true);
  assert.strictEqual(sequenceFrameIndex(0.29, 100, 50), 29);
  assert.strictEqual(sequenceFrameIndex(3 * 0.1, 30, 10), 9);
  // 1e-6 容差只吸收舍入误差，不把明显落后于边界的时间提前取整。
  assert.strictEqual(sequenceFrameIndex(0.5 - 1e-5, 12, 9), 5);
});

test("frame index clamps negative and out-of-range times", () => {
  assert.strictEqual(sequenceFrameIndex(-5, 24, 5), 0);
  assert.strictEqual(sequenceFrameIndex(-1e-9, 24, 5), 0);
  assert.strictEqual(sequenceFrameIndex(100, 24, 5), 4);
  assert.strictEqual(sequenceFrameIndex(5 / 24, 24, 5), 4);
});

test("frame index handles count <= 0 and count === 1", () => {
  assert.strictEqual(sequenceFrameIndex(0.5, 24, 0), 0);
  assert.strictEqual(sequenceFrameIndex(0.5, 24, -3), 0);
  assert.strictEqual(sequenceFrameIndex(0, 24, 1), 0);
  assert.strictEqual(sequenceFrameIndex(100, 24, 1), 0);
});

test("frame index supports fractional source fps", () => {
  const fps = 24000 / 1001;
  assert.strictEqual(sequenceFrameIndex(0, fps, 8), 0);
  assert.strictEqual(sequenceFrameIndex(1001 / 24000, fps, 8), 1);
  assert.strictEqual(sequenceFrameIndex(7 * 1001 / 24000, fps, 8), 7);
});

// ---- loopWrapTime ----
test("loop wrap keeps time within the first loop unchanged", () => {
  closeTo(loopWrapTime(0, 12, 9), 0);
  closeTo(loopWrapTime(0.25, 12, 9), 0.25);
  closeTo(loopWrapTime(0.749, 12, 9), 0.749);
});

test("loop wrap wraps across periods", () => {
  const loopSeconds = 9 / 12;
  closeTo(loopWrapTime(loopSeconds + 0.1, 12, 9), 0.1);
  closeTo(loopWrapTime(2 * loopSeconds + 0.1, 12, 9), 0.1);
  closeTo(loopWrapTime(loopSeconds * 2, 12, 9), 0);
});

test("loop wrap supports negative time into [0, loopSeconds)", () => {
  const loopSeconds = 9 / 12;
  closeTo(loopWrapTime(-0.1, 12, 9), loopSeconds - 0.1);
  closeTo(loopWrapTime(-loopSeconds, 12, 9), 0);
  closeTo(loopWrapTime(-loopSeconds - 0.1, 12, 9), loopSeconds - 0.1);
});

test("loop wrap handles multiple loops under speed multipliers", () => {
  const fps = 24;
  const maxFrames = 7;
  const loopSeconds = maxFrames / fps;
  for (const speed of [0.25, 0.5, 1, 2, 4]) {
    const t = (37 + 0.37) * loopSeconds * speed;
    const wrapped = loopWrapTime(t, fps, maxFrames);
    const phase = ((37.37 * speed) % 1 + 1) % 1;
    assert.ok(wrapped >= 0 && wrapped < loopSeconds, `wrapped=${wrapped}`);
    closeTo(wrapped, phase * loopSeconds, 1e-9);
    assert.strictEqual(
      sequenceFrameIndex(wrapped, fps, maxFrames),
      Math.min(maxFrames - 1, Math.floor(phase * maxFrames + 1e-6)),
    );
  }
});

// ---- sequenceEvictionKeys ----
test("eviction returns empty when entries fit within limit or limit exceeds size", () => {
  const entries = [{ key: 0, lastUsed: 1 }, { key: 1, lastUsed: 2 }];
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [], 2), []);
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [], 10), []);
  assert.deepStrictEqual(sequenceEvictionKeys([], [], 0), []);
});

test("eviction returns oldest lastUsed keys first", () => {
  const entries = [
    { key: 0, lastUsed: 10 },
    { key: 1, lastUsed: 50 },
    { key: 2, lastUsed: 20 },
    { key: 3, lastUsed: 40 },
    { key: 4, lastUsed: 30 },
  ];
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [], 3), [0, 2]);
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [], 4), [0]);
});

test("eviction keeps input order for equal lastUsed", () => {
  const entries = [
    { key: "a", lastUsed: 5 },
    { key: "b", lastUsed: 5 },
    { key: "c", lastUsed: 5 },
  ];
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [], 1), ["a", "b"]);
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [], 2), ["a"]);
});

test("eviction never returns protected keys (array or Set)", () => {
  const entries = [
    { key: 0, lastUsed: 0 },
    { key: 1, lastUsed: 1 },
    { key: 2, lastUsed: 2 },
    { key: 3, lastUsed: 3 },
  ];
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [0, 1], 2), [2, 3]);
  assert.deepStrictEqual(sequenceEvictionKeys(entries, new Set([0, 1]), 2), [2, 3]);
  // 保护键不在缓存中 / 未提供保护键集合。
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [99], 3), [0]);
  assert.deepStrictEqual(sequenceEvictionKeys(entries, null, 3), [0]);
});

test("eviction handles limit boundaries 0 and 1", () => {
  const entries = [
    { key: 0, lastUsed: 3 },
    { key: 1, lastUsed: 0 },
    { key: 2, lastUsed: 2 },
    { key: 3, lastUsed: 1 },
  ];
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [], 1), [1, 3, 2]);
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [], 0), [1, 3, 2, 0]);
  // limit 0 时保护键仍不淘汰（调用方需自行保证最终一致性）。
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [1], 0), [3, 2, 0]);
});

test("eviction after caller switches shared displayed reference", () => {
  const entries = [
    { key: 0, lastUsed: 50 },
    { key: 2, lastUsed: 0 },
    { key: 4, lastUsed: 100 },
  ];
  // 旧显示帧 2 与目标 4 同受保护时，只能淘汰 0（非保护中最旧为 50 -> 0）。
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [4, 2], 2), [0]);
  // 调用方把显示切换到目标 4 后，旧显示键 2 不再受保护且最旧，可被淘汰。
  assert.deepStrictEqual(sequenceEvictionKeys(entries, [4], 2), [2]);
});

// ---- pixelViewMetrics ----
test("pixel metrics at 1:1 for typical 1024 / 4096 dimensions", () => {
  const metrics = pixelViewMetrics({ width: 1024, height: 1024 }, { width: 4096, height: 4096 }, 1, 900, 600);
  assert.strictEqual(metrics.extentX, 4096);
  assert.strictEqual(metrics.extentY, 4096);
  assert.strictEqual(metrics.vw, 900);
  assert.strictEqual(metrics.vh, 600);
  assert.strictEqual(metrics.rangeX, 1598);
  assert.strictEqual(metrics.rangeY, 1748);
});

test("pixel metrics use shared zoom for both sides", () => {
  const metrics = pixelViewMetrics({ width: 1024, height: 1024 }, { width: 4096, height: 4096 }, 0.5, 900, 600);
  assert.strictEqual(metrics.extentX, 2048);
  assert.strictEqual(metrics.extentY, 2048);
  assert.strictEqual(metrics.rangeX, 574);
  assert.strictEqual(metrics.rangeY, 724);
});

test("pixel metrics take per-axis max for mixed dimensions", () => {
  const metrics = pixelViewMetrics({ width: 256, height: 128 }, { width: 4096, height: 2048 }, 1, 900, 600);
  assert.strictEqual(metrics.extentX, 4096);
  assert.strictEqual(metrics.extentY, 2048);
  assert.strictEqual(metrics.rangeX, 1598);
  assert.strictEqual(metrics.rangeY, 724);
});

test("pixel metrics give zero range when image is smaller than viewport", () => {
  const metrics = pixelViewMetrics({ width: 100, height: 80 }, null, 1, 900, 600);
  assert.strictEqual(metrics.extentX, 100);
  assert.strictEqual(metrics.extentY, 80);
  assert.strictEqual(metrics.rangeX, 0);
  assert.strictEqual(metrics.rangeY, 0);
});

test("pixel metrics support single side and zoom > 1", () => {
  const metrics = pixelViewMetrics(null, { width: 640, height: 480 }, 2, 800, 600);
  assert.strictEqual(metrics.extentX, 1280);
  assert.strictEqual(metrics.extentY, 960);
  assert.strictEqual(metrics.rangeX, 240);
  assert.strictEqual(metrics.rangeY, 180);
});

test("pixel metrics return zeros for missing dimensions or viewport", () => {
  assert.deepStrictEqual(pixelViewMetrics(null, null, 1, 900, 600), {
    extentX: 0, extentY: 0, vw: 900, vh: 600, rangeX: 0, rangeY: 0,
  });
  assert.deepStrictEqual(pixelViewMetrics({ width: 100, height: 100 }, null, 1, 0, 600), {
    extentX: 0, extentY: 0, vw: 0, vh: 600, rangeX: 0, rangeY: 0,
  });
  assert.deepStrictEqual(pixelViewMetrics({ width: 0, height: 100 }, null, 1, 900, 600), {
    extentX: 0, extentY: 0, vw: 900, vh: 600, rangeX: 0, rangeY: 0,
  });
});

// ---- clampPan ----
test("clampPan keeps pan inside viewport range", () => {
  assert.strictEqual(clampPan(20, 1000, 600), 20);
  assert.strictEqual(clampPan(-20, 1000, 600), -20);
  assert.strictEqual(clampPan(500, 1000, 600), 200);
  assert.strictEqual(clampPan(-500, 1000, 600), -200);
});

test("clampPan collapses to zero when extent fits viewport", () => {
  assert.strictEqual(clampPan(50, 500, 600), 0);
  assert.strictEqual(clampPan(-50, 0, 600), 0);
  assert.strictEqual(clampPan(0, 4096, 4096), 0);
});

test("clampPan clamps pan produced by zoom anchor in 1:1 view", () => {
  const metrics = pixelViewMetrics({ width: 1024, height: 1024 }, { width: 4096, height: 4096 }, 2, 900, 600);
  assert.strictEqual(metrics.extentX, 8192);
  assert.strictEqual(metrics.rangeX, 3646);
  assert.strictEqual(metrics.rangeY, 3796);
  // zoomAt 锚点公式 pan' = center * (1 - ratio) + pan * ratio 在锚点远离中心时产生超界值。
  const inRange = 300 * (1 - 2) + 1500 * 2;
  assert.strictEqual(inRange, 2700);
  assert.strictEqual(clampPan(inRange, metrics.extentX, metrics.vw), 2700);
  const anchored = 1500 * (1 - 2) + 5000 * 2;
  assert.strictEqual(anchored, 8500);
  assert.strictEqual(clampPan(anchored, metrics.extentX, metrics.vw), metrics.rangeX);
  assert.strictEqual(clampPan(-anchored, metrics.extentY, metrics.vh), -metrics.rangeY);
});
