let currentTab = null;
let screenshotDataUrl = "";
let selectedCollection = "";

const shotEl = document.getElementById("shot");
const siteEl = document.getElementById("site");
const noteEl = document.getElementById("note");
const saveBtn = document.getElementById("save");
const statusEl = document.getElementById("status");
const settingsEl = document.getElementById("settings");
const baseUrlEl = document.getElementById("base-url");
const tokenEl = document.getElementById("token");

function renderCollections() {
  document.querySelectorAll(".col").forEach((btn) => {
    btn.classList.toggle("on", (btn.dataset.col || "") === selectedCollection);
  });
}

document.querySelectorAll(".col").forEach((btn) => {
  btn.addEventListener("click", () => {
    selectedCollection = btn.dataset.col || "";
    chrome.storage.local.set({ lastCollection: selectedCollection });
    renderCollections();
  });
});

document.getElementById("settings-toggle").addEventListener("click", () => {
  settingsEl.classList.toggle("open");
});

baseUrlEl.addEventListener("change", () => {
  chrome.storage.local.set({ baseUrl: baseUrlEl.value.trim() || "http://127.0.0.1:8452" });
});
tokenEl.addEventListener("change", () => {
  chrome.storage.local.set({ token: tokenEl.value.trim() });
});

(async () => {
  const stored = await chrome.storage.local.get(["baseUrl", "token", "lastCollection"]);
  baseUrlEl.value = stored.baseUrl || "http://127.0.0.1:8452";
  tokenEl.value = stored.token || "";
  selectedCollection = stored.lastCollection || "";
  renderCollections();

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  currentTab = tab || null;
  if (currentTab) {
    siteEl.textContent = currentTab.url || "";
    const cap = await chrome.runtime.sendMessage({ type: "capture_tab", windowId: currentTab.windowId });
    if (cap && cap.ok && cap.dataUrl) {
      screenshotDataUrl = cap.dataUrl;
      shotEl.src = screenshotDataUrl;
      shotEl.style.display = "block";
    }
  }
  noteEl.focus();
})();

async function submit() {
  if (!currentTab || saveBtn.disabled) return;
  saveBtn.disabled = true;
  statusEl.className = "";
  statusEl.textContent = "Saving…";
  const res = await chrome.runtime.sendMessage({
    type: "save_find",
    payload: {
      title: currentTab.title || currentTab.url,
      url: currentTab.url || "",
      note: noteEl.value.trim(),
      collection: selectedCollection,
      screenshot_data_url: screenshotDataUrl,
    },
  });
  if (res && res.ok) {
    statusEl.textContent = "Saved.";
    setTimeout(() => window.close(), 350);
  } else {
    saveBtn.disabled = false;
    statusEl.className = "err";
    statusEl.textContent = (res && res.error) || "Could not reach Broadsheet server.";
  }
}

saveBtn.addEventListener("click", submit);
noteEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    submit();
  }
});
