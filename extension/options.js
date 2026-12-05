const $ = (id) => document.getElementById(id);
chrome.runtime.sendMessage({ type: "settings" }).then(async (s) => {
  $("serverUrl").value = (s && s.serverUrl) || "";
  $("apiKey").value = (s && s.apiKey) || "";
  if (s && s.serverUrl && s.apiKey) {
    const res = await chrome.runtime.sendMessage({ type: "ping" });
    $("status").textContent = res && res.ok
      ? (res.body.upwork_connected ? "✅ Connected. Upwork account linked." : "⚠️ Server reached, but the Upwork account is not linked yet.")
      : "❌ " + ((res && res.error) || "Could not connect");
  }
});
$("save").addEventListener("click", async () => {
  await chrome.storage.sync.set({
    serverUrl: $("serverUrl").value.trim().replace(/\/+$/, ""),
    apiKey: $("apiKey").value.trim(),
  });
  $("status").textContent = "Testing…";
  const res = await chrome.runtime.sendMessage({ type: "ping" });
  if (res && res.ok) {
    $("status").textContent = res.body.upwork_connected
      ? "✅ Connected. Upwork account linked."
      : "⚠️ Server reached, but the Upwork account is not linked yet.";
  } else {
    $("status").textContent = "❌ " + ((res && res.error) || "Could not connect");
  }
});
