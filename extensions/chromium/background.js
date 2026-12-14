const DEFAULT_BASE_URL = "http://127.0.0.1:8452";

async function getConfig() {
  const data = await chrome.storage.local.get(["baseUrl", "token"]);
  return {
    baseUrl: (data.baseUrl || DEFAULT_BASE_URL).replace(/\/+$/, ""),
    token: (data.token || "").trim(),
  };
}

async function postCapture(payload) {
  const { baseUrl, token } = await getConfig();
  const headers = {
    "Content-Type": "application/json",
    "X-Broadsheet-Client": "extension",
  };
  if (token) headers["Authorization"] = `Bearer ${token}`;

  const resp = await fetch(`${baseUrl}/api/taste/capture`, {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
  });
  const json = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(json.error || `HTTP ${resp.status}`);
  }
  return json.saved;
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: "broadsheet-save-page",
    title: "Save page to Broadsheet Taste",
    contexts: ["page", "link"],
  });
  chrome.contextMenus.create({
    id: "broadsheet-save-image",
    title: "Save image to Broadsheet Taste",
    contexts: ["image"],
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  try {
    let screenshot = "";
    if (tab && tab.windowId !== undefined && info.menuItemId === "broadsheet-save-page") {
      try {
        screenshot = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "png" });
      } catch (_) {}
    }
    const url = info.srcUrl || info.linkUrl || info.pageUrl || (tab && tab.url) || "";
    const title = (tab && tab.title) || url;
    await postCapture({
      title,
      url,
      screenshot_data_url: screenshot,
      auto_screenshot: !screenshot,
    });
    chrome.notifications.create({
      type: "basic",
      iconUrl: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
      title: "Saved to Broadsheet Taste",
      message: title.slice(0, 120),
    });
  } catch (err) {
    chrome.notifications.create({
      type: "basic",
      iconUrl: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
      title: "Broadsheet capture failed",
      message: String(err.message || err),
    });
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === "capture_tab") {
    chrome.tabs
      .captureVisibleTab(msg.windowId, { format: "png" })
      .then((dataUrl) => sendResponse({ ok: true, dataUrl }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
  if (msg.type === "save_find") {
    postCapture(msg.payload)
      .then((saved) => sendResponse({ ok: true, saved }))
      .catch((err) => sendResponse({ ok: false, error: String(err.message || err) }));
    return true;
  }
  return false;
});
