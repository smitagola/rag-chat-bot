(function () {
  "use strict";

  const scriptEl = document.currentScript;
  const API_BASE =
    (scriptEl && scriptEl.getAttribute("data-api")) ||
    `${window.location.origin}/api/v1`;
  const BRAND = (scriptEl && scriptEl.getAttribute("data-brand")) || "FoodDesk";
  const SUPPORT_URL = (scriptEl && scriptEl.getAttribute("data-support-url")) || "";

  const SESSION_KEY = "fooddesk_widget_session_id";
  let sessionId = localStorage.getItem(SESSION_KEY);
  if (!sessionId) {
    sessionId = "w_" + Math.random().toString(36).slice(2, 11) + Date.now().toString(36);
    localStorage.setItem(SESSION_KEY, sessionId);
  }

  const host = document.createElement("div");
  host.id = "fooddesk-support-widget-root";
  document.body.appendChild(host);
  const shadow = host.attachShadow({ mode: "open" });

  shadow.innerHTML = `
    <style>
      :host { all: initial; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
      * { box-sizing: border-box; }
      .launcher {
        position: fixed; bottom: 20px; right: 20px; z-index: 999999;
        width: 56px; height: 56px; border-radius: 50%; border: none; cursor: pointer;
        background: linear-gradient(135deg, #059669, #10b981);
        color: #fff; box-shadow: 0 10px 25px rgba(5, 150, 105, 0.35);
        display: flex; align-items: center; justify-content: center; font-size: 24px;
        transition: transform 0.2s ease, box-shadow 0.2s ease;
      }
      .launcher:hover { transform: translateY(-2px) scale(1.04); box-shadow: 0 14px 30px rgba(5, 150, 105, 0.45); }
      .panel {
        position: fixed; bottom: 88px; right: 20px; z-index: 999999;
        width: min(390px, calc(100vw - 24px)); height: min(580px, calc(100vh - 110px));
        background: #ffffff; border: 1px solid #e2e8f0; border-radius: 16px;
        box-shadow: 0 24px 48px rgba(15, 23, 42, 0.18);
        display: none; flex-direction: column; overflow: hidden;
      }
      .panel.open { display: flex; }
      .header {
        background: linear-gradient(135deg, #064e3b, #059669); color: #fff;
        padding: 14px 16px; display: flex; align-items: center; justify-content: space-between;
      }
      .header-title { font-size: 15px; font-weight: 700; margin: 0; }
      .header-sub { font-size: 11px; opacity: 0.85; margin-top: 2px; }
      .header-actions { display: flex; gap: 6px; }
      .icon-btn {
        background: rgba(255,255,255,0.16); color: #fff; border: none; border-radius: 8px;
        padding: 5px 9px; font-size: 12px; cursor: pointer;
      }
      .icon-btn:hover { background: rgba(255,255,255,0.28); }
      .messages {
        flex: 1; overflow-y: auto; padding: 14px; background: #f8fafc;
        display: flex; flex-direction: column; gap: 10px;
      }
      .msg { max-width: 88%; padding: 10px 12px; border-radius: 12px; font-size: 13px; line-height: 1.5; word-wrap: break-word; }
      .msg.user { align-self: flex-end; background: #059669; color: #fff; border-bottom-right-radius: 4px; }
      .msg.bot { align-self: flex-start; background: #fff; color: #0f172a; border: 1px solid #e2e8f0; border-bottom-left-radius: 4px; }
      .msg.bot strong { color: #065f46; }
      .msg.bot ol, .msg.bot ul { margin: 6px 0 6px 18px; padding: 0; }
      .msg.bot li { margin-bottom: 4px; }
      .msg.bot p { margin: 0 0 6px; }
      .msg.bot p:last-child { margin-bottom: 0; }
      .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
      .chip {
        font-size: 11px; padding: 5px 9px; border-radius: 999px; border: 1px solid #bbf7d0;
        background: #ecfdf5; color: #065f46; cursor: pointer;
      }
      .chip:hover { background: #d1fae5; }
      .escalate-box {
        margin-top: 8px; padding: 8px 10px; border-radius: 8px; background: #fff7ed;
        border: 1px solid #fed7aa; font-size: 12px; color: #9a3412;
      }
      .escalate-link {
        display: inline-block; margin-top: 5px; background: #ea580c; color: #fff;
        text-decoration: none; padding: 5px 10px; border-radius: 6px; font-weight: 600; font-size: 11px;
      }
      .footer {
        padding: 10px; background: #fff; border-top: 1px solid #e2e8f0;
        display: flex; gap: 8px; align-items: flex-end;
      }
      textarea {
        flex: 1; resize: none; border: 1px solid #cbd5e1; border-radius: 10px;
        padding: 8px 10px; font-size: 13px; font-family: inherit; max-height: 90px; outline: none;
      }
      textarea:focus { border-color: #059669; }
      .send {
        background: #059669; color: #fff; border: none; border-radius: 10px;
        padding: 9px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
      }
      .send:disabled { opacity: 0.5; cursor: not-allowed; }
    </style>
    <button class="launcher" id="launcher" title="Support Chat">💬</button>
    <div class="panel" id="panel">
      <div class="header">
        <div>
          <div class="header-title">${BRAND} Support</div>
          <div class="header-sub">Instant answers & troubleshooting</div>
        </div>
        <div class="header-actions">
          <button class="icon-btn" id="resetBtn" title="New chat">New</button>
          <button class="icon-btn" id="closeBtn" title="Close">✕</button>
        </div>
      </div>
      <div class="messages" id="messages"></div>
      <div class="footer">
        <textarea id="input" rows="1" placeholder="Describe your issue or question..."></textarea>
        <button class="send" id="send">Send</button>
      </div>
    </div>
  `;

  const launcher = shadow.getElementById("launcher");
  const panel = shadow.getElementById("panel");
  const closeBtn = shadow.getElementById("closeBtn");
  const resetBtn = shadow.getElementById("resetBtn");
  const messagesEl = shadow.getElementById("messages");
  const inputEl = shadow.getElementById("input");
  const sendBtn = shadow.getElementById("send");

  let busy = false;

  function esc(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function renderMd(text) {
    const lines = esc(text).split(/\r?\n/);
    let html = "";
    let inUl = false;
    let inOl = false;
    const closeLists = () => {
      if (inUl) { html += "</ul>"; inUl = false; }
      if (inOl) { html += "</ol>"; inOl = false; }
    };
    const inline = (t) =>
      t
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/`([^`]+)`/g, "<code>$1</code>");

    for (const raw of lines) {
      const line = raw.trim();
      if (!line) {
        closeLists();
        continue;
      }
      if (/^[-*]\s+/.test(line)) {
        if (inOl) { html += "</ol>"; inOl = false; }
        if (!inUl) { html += "<ul>"; inUl = true; }
        html += `<li>${inline(line.replace(/^[-*]\s+/, ""))}</li>`;
      } else if (/^\d+\.\s+/.test(line)) {
        if (inUl) { html += "</ul>"; inUl = false; }
        if (!inOl) { html += "<ol>"; inOl = true; }
        html += `<li>${inline(line.replace(/^\d+\.\s+/, ""))}</li>`;
      } else {
        closeLists();
        html += `<p>${inline(line.replace(/^#{1,4}\s+/, ""))}</p>`;
      }
    }
    closeLists();
    return html || "<p>...</p>";
  }

  function showWelcome() {
    messagesEl.innerHTML = "";
    const bot = document.createElement("div");
    bot.className = "msg bot";
    bot.innerHTML = `
      <p>Hi! Welcome to <strong>${esc(BRAND)} Support</strong>. Ask anything about orders, billing, QR codes, menu setup, or troubleshooting.</p>
      <div class="chips">
        <button class="chip" data-q="How do I generate a bill and download PDF?">Generate bill & PDF</button>
        <button class="chip" data-q="Table QR code says Table Not Found">QR code error</button>
        <button class="chip" data-q="How do I add menu items or scan menu?">Add menu items</button>
      </div>`;
    bot.querySelectorAll(".chip").forEach((c) => {
      c.addEventListener("click", () => send(c.getAttribute("data-q")));
    });
    messagesEl.appendChild(bot);
  }

  async function send(prefill) {
    const query = (prefill ?? inputEl.value).trim();
    if (!query || busy) return;
    busy = true;
    sendBtn.disabled = true;
    if (!prefill) inputEl.value = "";

    const u = document.createElement("div");
    u.className = "msg user";
    u.textContent = query;
    messagesEl.appendChild(u);

    const b = document.createElement("div");
    b.className = "msg bot";
    b.textContent = "Thinking...";
    messagesEl.appendChild(b);
    messagesEl.scrollTop = messagesEl.scrollHeight;

    let acc = "";
    try {
      const resp = await fetch(`${API_BASE}/chat/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query, session_id: sessionId, top_k: 5 }),
      });
      if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let meta = {};

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const events = buf.split("\n\n");
        buf = events.pop() || "";

        for (const evt of events) {
          const lines = evt.split("\n");
          let eventType = "message";
          let dataStr = "";
          for (const l of lines) {
            if (l.startsWith("event:")) eventType = l.slice(6).trim();
            else if (l.startsWith("data:")) dataStr += l.slice(5).trim();
          }
          if (!dataStr) continue;
          const data = JSON.parse(dataStr);
          if (eventType === "meta") {
            meta = data;
          } else if (eventType === "token") {
            acc += data.token || "";
            b.innerHTML = renderMd(acc);
            messagesEl.scrollTop = messagesEl.scrollHeight;
          } else if (eventType === "done") {
            b.innerHTML = renderMd(data.answer || acc);
            if (data.escalated || meta.escalated) {
              const box = document.createElement("div");
              box.className = "escalate-box";
              box.innerHTML = `Need direct help? ${
                SUPPORT_URL
                  ? `<a class="escalate-link" href="${esc(SUPPORT_URL)}" target="_blank" rel="noopener">Contact Human Support</a>`
                  : `<strong>Click Human Support in your dashboard</strong>.`
              }`;
              b.appendChild(box);
            }
            if (Array.isArray(data.suggestions) && data.suggestions.length) {
              const chips = document.createElement("div");
              chips.className = "chips";
              data.suggestions.slice(0, 3).forEach((s) => {
                const btn = document.createElement("button");
                btn.className = "chip";
                btn.textContent = s;
                btn.addEventListener("click", () => send(s));
                chips.appendChild(btn);
              });
              b.appendChild(chips);
            }
          }
        }
      }
    } catch (err) {
      b.textContent = `Sorry, couldn't reach support service (${err.message}).`;
    } finally {
      busy = false;
      sendBtn.disabled = false;
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  }

  launcher.addEventListener("click", () => {
    panel.classList.toggle("open");
    if (panel.classList.contains("open") && !messagesEl.children.length) {
      showWelcome();
    }
  });
  closeBtn.addEventListener("click", () => panel.classList.remove("open"));
  resetBtn.addEventListener("click", async () => {
    try { await fetch(`${API_BASE}/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" }); } catch {}
    sessionId = "w_" + Math.random().toString(36).slice(2, 11) + Date.now().toString(36);
    localStorage.setItem(SESSION_KEY, sessionId);
    showWelcome();
  });
  sendBtn.addEventListener("click", () => send());
  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });
})();
