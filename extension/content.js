// Upwork Draft Assistant: when a chat opens, put the prepared reply in the
// message box. It only ever types into an EMPTY box and never presses send.
(() => {
  const handledRooms = new Set(); // rooms already filled in this tab
  let currentRoom = null;
  let busy = false;

  function roomIdFromUrl() {
    const m = location.pathname.match(/\/rooms\/([^/?#]+)/);
    return m ? decodeURIComponent(m[1]) : null;
  }

  function visible(el) {
    const r = el.getBoundingClientRect();
    return r.width > 50 && r.height > 10 && getComputedStyle(el).visibility !== "hidden";
  }

  function findComposer() {
    const candidates = [...document.querySelectorAll('textarea, [contenteditable="true"], [role="textbox"]')]
      .filter((el) => visible(el) && !el.closest("header, nav, [role='search']"));
    if (!candidates.length) return null;
    const hint = (el) =>
      `${el.getAttribute("placeholder") || ""} ${el.getAttribute("aria-label") || ""} ${el.getAttribute("data-placeholder") || ""}`.toLowerCase();
    return candidates.find((el) => /message|reply|write|type/.test(hint(el))) || candidates[candidates.length - 1];
  }

  function isEmpty(el) {
    const v = el.tagName === "TEXTAREA" ? el.value : el.innerText;
    return !v || !v.trim();
  }

  function insert(el, text) {
    el.focus();
    if (el.tagName === "TEXTAREA") {
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
      setter.call(el, text);
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      // insertText goes through the editor's own input handling, so the page
      // treats it exactly like typed text.
      if (!document.execCommand("insertText", false, text)) {
        el.textContent = text;
        el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
      }
    }
  }

  function toast(text, isError) {
    const t = document.createElement("div");
    t.textContent = text;
    Object.assign(t.style, {
      position: "fixed", right: "20px", bottom: "90px", zIndex: 2147483647,
      background: isError ? "#b42318" : "#14a800", color: "#fff", padding: "10px 14px",
      borderRadius: "8px", font: "13px system-ui, sans-serif", boxShadow: "0 4px 14px rgba(0,0,0,.2)",
      maxWidth: "320px",
    });
    document.body.appendChild(t);
    setTimeout(() => t.remove(), isError ? 7000 : 4000);
  }

  async function waitForComposer(ms) {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      const el = findComposer();
      if (el) return el;
      await new Promise((r) => setTimeout(r, 400));
    }
    return null;
  }

  async function handleRoom(roomId) {
    if (busy || handledRooms.has(roomId)) return;
    busy = true;
    try {
      const composer = await waitForComposer(15000);
      if (!composer || roomIdFromUrl() !== roomId) return;
      if (!isEmpty(composer)) { handledRooms.add(roomId); return; } // never overwrite your typing

      const res = await chrome.runtime.sendMessage({ type: "draft", roomId });
      if (roomIdFromUrl() !== roomId) return; // user moved on
      if (!res || !res.ok) {
        if (res && res.status !== 404) toast(`Draft assistant: ${res.error || "error"}`, true);
        handledRooms.add(roomId);
        return;
      }
      const box = findComposer();
      if (!box || !isEmpty(box)) { handledRooms.add(roomId); return; }
      insert(box, res.body.draft_text);
      handledRooms.add(roomId);
      toast("AI draft added. Review it, then send it yourself.");
      chrome.runtime.sendMessage({ type: "inserted", id: res.body.id });
    } finally {
      busy = false;
    }
  }

  setInterval(() => {
    const roomId = roomIdFromUrl();
    if (roomId !== currentRoom) currentRoom = roomId;
    if (roomId) handleRoom(roomId);
  }, 1000);
})();
