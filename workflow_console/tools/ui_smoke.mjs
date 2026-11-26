import fs from "node:fs/promises";

const port = process.env.CDP_PORT || "9222";
const pageUrl = process.env.WORKBENCH_URL || "http://127.0.0.1:8898/";
const viewportWidth = Number(process.env.VIEWPORT_WIDTH || "1543");
const viewportHeight = Number(process.env.VIEWPORT_HEIGHT || "883");
const hideLogin = process.env.HIDE_LOGIN === "1";
const clickViewer = process.env.CLICK_VIEWER !== "0";
const forceReload = process.env.FORCE_RELOAD === "1";
const projectLabel = process.env.PROJECT_LABEL || "";
const previewRunId = process.env.PREVIEW_RUN_ID || "";
const previewImage = process.env.PREVIEW_IMAGE || "";
const screenshotPath =
  process.env.UI_SCREENSHOT || "D:/我的文件/AI模型工作区/workflow/workflow_platform/logs/ui_smoke.png";

const targets = await fetch(`http://127.0.0.1:${port}/json/list`).then((response) =>
  response.json()
);
const target =
  targets.find((item) => item.type === "page" && item.url.startsWith(pageUrl)) ||
  targets.find((item) => item.type === "page");
if (!target) {
  throw new Error(`No page target for ${pageUrl}`);
}

const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", reject, { once: true });
});

let nextId = 1;
const pending = new Map();
const events = [];
socket.addEventListener("message", (event) => {
  const message = JSON.parse(event.data);
  if (message.id) {
    const handler = pending.get(message.id);
    if (!handler) return;
    pending.delete(message.id);
    if (message.error) handler.reject(new Error(JSON.stringify(message.error)));
    else handler.resolve(message.result);
    return;
  }
  if (
    message.method === "Runtime.exceptionThrown" ||
    message.method === "Runtime.consoleAPICalled" ||
    message.method === "Log.entryAdded" ||
    message.method === "Network.loadingFailed"
  ) {
    events.push(message);
  }
});

function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = nextId++;
    pending.set(id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const result = await send("Runtime.evaluate", {
    expression,
    awaitPromise: true,
    returnByValue: true,
    userGesture: true,
  });
  if (result.exceptionDetails) {
    throw new Error(
      result.exceptionDetails.exception?.description ||
        result.exceptionDetails.text ||
        "Runtime evaluation failed"
    );
  }
  return result.result?.value;
}

await send("Runtime.enable");
await send("Page.enable");
await send("Network.enable");
await send("Log.enable");
await send("Emulation.setDeviceMetricsOverride", {
  width: viewportWidth,
  height: viewportHeight,
  deviceScaleFactor: 1,
  mobile: false,
});
const currentUrl = await evaluate("location.href");
if (!currentUrl.startsWith(pageUrl)) {
  await send("Page.navigate", { url: pageUrl });
  for (let attempt = 0; attempt < 30; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, 400));
    const state = await evaluate(
      `({ href: location.href, readyState: document.readyState })`
    );
    if (state.href.startsWith(pageUrl) && state.readyState === "complete") break;
  }
} else if (forceReload) {
  await send("Page.reload", { ignoreCache: true });
  await new Promise((resolve) => setTimeout(resolve, 1800));
}
await new Promise((resolve) => setTimeout(resolve, 1500));
if (hideLogin) {
  await evaluate(`(() => {
    document.getElementById("login-modal")?.classList.add("hidden");
    document.getElementById("account-modal")?.classList.add("hidden");
    document.querySelectorAll(".modal:not(.hidden)").forEach((element) => element.classList.add("hidden"));
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 250));
}
if (projectLabel) {
  await evaluate(
    `(() => {
      const title = document.getElementById("project-trigger-title");
      if (title) title.textContent = ${JSON.stringify(projectLabel)};
    })()`
  );
  await new Promise((resolve) => setTimeout(resolve, 150));
}
if (previewRunId && previewImage) {
  await evaluate(`(() => {
    state.runId = ${JSON.stringify(previewRunId)};
    state.assetPreviewSlides = [{
      key: "preview-test",
      scope: "asset_gen",
      item: { entity_type: "character", name: "预览测试", candidate_images: [] },
      relative: ${JSON.stringify(previewImage)},
      version: "预览测试"
    }];
    state.assetPreviewIndex = 0;
    document.getElementById("asset-quick-preview").classList.remove("hidden");
    renderAssetPreviewSlide();
    return true;
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 300));
}
let zoomTest = null;
if (previewRunId && previewImage && process.env.TEST_ZOOM === "1") {
  zoomTest = await evaluate(`new Promise((resolve) => {
    const canvas = document.getElementById("asset-preview-canvas");
    const rect = canvas.getBoundingClientRect();
    const before = state.assetPreviewZoom;
    canvas.dispatchEvent(new WheelEvent("wheel", {
      ctrlKey: true,
      deltaY: -240,
      deltaMode: 0,
      clientX: rect.left + rect.width * 0.7,
      clientY: rect.top + rect.height * 0.45,
      bubbles: true,
      cancelable: true
    }));
    requestAnimationFrame(() => {
      const after = state.assetPreviewZoom;
      canvas.dispatchEvent(new WheelEvent("wheel", {
        deltaY: -240,
        deltaMode: 0,
        clientX: rect.left + rect.width * 0.7,
        clientY: rect.top + rect.height * 0.45,
        bubbles: true,
        cancelable: true
      }));
      requestAnimationFrame(() => {
        resolve({
          before,
          after,
          afterPlainWheel: state.assetPreviewZoom,
          badge: document.getElementById("asset-preview-zoom").textContent,
          counter: document.getElementById("asset-preview-counter").textContent,
          transform: document.getElementById("asset-preview-image").style.transform
        });
      });
    });
  })`);
}

const before = await evaluate(`(() => {
  const readStorage = (key) => {
    try { return localStorage.getItem(key); }
    catch (error) { return "ERROR: " + error.message; }
  };
  const layout = document.getElementById("layout");
  const viewer = document.getElementById("viewer");
  return {
    readyState: document.readyState,
    title: document.title,
    href: location.href,
    bodyText: document.body?.innerText?.slice(0, 400) || "",
    layoutClass: layout?.className || "",
    viewerClass: viewer?.className || "",
    viewerDisplay: viewer ? getComputedStyle(viewer).display : null,
    viewerWidth: viewer ? getComputedStyle(viewer).width : null,
    toggleFound: Boolean(document.getElementById("toggle-viewer")),
    viewport: { width: innerWidth, height: innerHeight },
    bodyWidth: document.body.scrollWidth,
    topbar: (() => {
      const bar = document.querySelector(".topbar");
      const brand = document.querySelector(".workbench");
      const project = document.querySelector(".drama-center");
      const actions = document.querySelector(".top-actions");
      const rect = (element) => {
        if (!element) return null;
        const value = element.getBoundingClientRect();
        return {
          x: Math.round(value.x),
          y: Math.round(value.y),
          width: Math.round(value.width),
          right: Math.round(value.right),
        };
      };
      return {
        bar: rect(bar),
        brand: rect(brand),
        project: rect(project),
        actions: rect(actions),
        scrollWidth: bar?.scrollWidth,
        clientWidth: bar?.clientWidth,
      };
    })(),
    runId: typeof state !== "undefined" ? state.runId : null,
    viewerState: typeof state !== "undefined" ? state.viewer : null,
    localStorageViewerOpen: readStorage("viewer-open"),
    localStorageViewerCollapsed: readStorage("viewer-collapsed"),
    localStorageViewerScope: readStorage("viewer-scope"),
  };
})()`);

if (clickViewer) {
  await evaluate(`document.getElementById("toggle-viewer")?.click()`);
  await new Promise((resolve) => setTimeout(resolve, 1800));
} else {
  await evaluate(`(() => {
    const toggle = document.getElementById("toggle-viewer");
    if (toggle?.getAttribute("aria-pressed") === "true") toggle.click();
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 500));
}

const after = await evaluate(`(() => {
  const readStorage = (key) => {
    try { return localStorage.getItem(key); }
    catch (error) { return "ERROR: " + error.message; }
  };
  const layout = document.getElementById("layout");
  const viewer = document.getElementById("viewer");
  const list = document.getElementById("viewer-list");
  return {
    layoutClass: layout?.className || "",
    viewerClass: viewer?.className || "",
    viewerDisplay: viewer ? getComputedStyle(viewer).display : null,
    viewerWidth: viewer ? getComputedStyle(viewer).width : null,
    viewerOpen: typeof state !== "undefined" ? state.viewer.open : null,
    viewerCollapsed: typeof state !== "undefined" ? state.viewer.collapsed : null,
    viewerScope: typeof state !== "undefined" ? state.viewer.scope : null,
    itemCount: typeof state !== "undefined" ? state.viewer.items?.length : null,
    listText: list?.innerText?.slice(0, 500) || "",
    localStorageViewerOpen: readStorage("viewer-open"),
    localStorageViewerCollapsed: readStorage("viewer-collapsed"),
  };
})()`);

const screenshot = await send("Page.captureScreenshot", {
  format: "png",
  captureBeyondViewport: false,
});
await fs.writeFile(screenshotPath, Buffer.from(screenshot.data, "base64"));

const issues = events.map((event) => {
  if (event.method === "Runtime.exceptionThrown") {
    return {
      type: "exception",
      text:
        event.params.exceptionDetails?.exception?.description ||
        event.params.exceptionDetails?.text,
    };
  }
  if (event.method === "Runtime.consoleAPICalled") {
    return {
      type: `console:${event.params.type}`,
      text: (event.params.args || [])
        .map((item) => item.value ?? item.description ?? "")
        .join(" "),
    };
  }
  if (event.method === "Log.entryAdded") {
    return {
      type: `log:${event.params.entry?.level}`,
      text: event.params.entry?.text,
    };
  }
  return {
    type: "network-failed",
    text: event.params.errorText,
    url: event.params.requestId,
  };
});

console.log(
  JSON.stringify(
    {
      target: { title: target.title, url: target.url },
      before,
      after,
      issues,
      zoomTest,
      screenshotPath,
    },
    null,
    2
  )
);

socket.close();
