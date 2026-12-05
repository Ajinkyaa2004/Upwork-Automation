const $ = (id) => document.getElementById(id);
chrome.storage.sync.get(["serverUrl", "apiKey"]).then((s) => {
  $("serverUrl").value = s.serverUrl || "";
  $("apiKey").value = s.apiKey || "";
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
