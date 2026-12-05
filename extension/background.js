// Talks to the agent server on behalf of the Upwork page, so requests don't
// depend on Upwork's own security settings.
async function settings() {
  const { serverUrl = "", apiKey = "" } = await chrome.storage.sync.get(["serverUrl", "apiKey"]);
  return { serverUrl: serverUrl.replace(/\/+$/, ""), apiKey };
}

async function call(method, path) {
  const { serverUrl, apiKey } = await settings();
  if (!serverUrl || !apiKey) return { ok: false, status: 0, error: "Extension not set up: open its settings." };
  try {
    const res = await fetch(serverUrl + path, { method, headers: { "X-Agent-Key": apiKey } });
    const body = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, body, error: body.error };
  } catch (e) {
    return { ok: false, status: 0, error: "Cannot reach the agent server." };
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  (async () => {
    if (msg.type === "draft") {
      reply(await call("POST", `/api/rooms/${encodeURIComponent(msg.roomId)}/draft`));
    } else if (msg.type === "inserted") {
      reply(await call("POST", `/api/drafts/${msg.id}/inserted`));
    } else if (msg.type === "ping") {
      reply(await call("GET", "/api/ping"));
    }
  })();
  return true; // async reply
});
