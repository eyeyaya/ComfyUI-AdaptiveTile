// 无头 Chrome 界面冒烟测试用的最小 ComfyUI api 模拟。
// 只实现 web/compare_viewer.js 实际用到的接口：addEventListener / apiURL。
const listeners = new Map();

export const api = {
  addEventListener(type, handler) {
    if (!listeners.has(type)) listeners.set(type, []);
    listeners.get(type).push(handler);
  },
  dispatchEvent(type, detail) {
    for (const handler of listeners.get(type) || []) handler({ type, detail });
  },
  apiURL(path) {
    return path;
  },
};
window.api = api;
