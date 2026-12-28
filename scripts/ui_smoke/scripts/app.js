// 无头 Chrome 界面冒烟测试用的最小 ComfyUI app 模拟。
// 只实现 web/compare_viewer.js 实际用到的接口：registerExtension / queuePrompt /
// ui.settings（Comfy.Locale）。
export const app = {
  extensions: [],
  queuePromptCalls: [],
  registerExtension(extension) {
    this.extensions.push(extension);
    window.__adaptiveExt = extension;
  },
  async queuePrompt(number = 0, batchCount = 1) {
    this.queuePromptCalls.push([number, batchCount]);
  },
  ui: {
    settings: {
      settingsLookup: {},
      getSettingValue(name) {
        return this.settingsLookup[name]?.value;
      },
    },
  },
};
window.app = app;
