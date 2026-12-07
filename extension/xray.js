// PyDM Link X-ray: hover a file link to see what's really behind it before clicking.
// File-like links (by extension or a download attribute) are checked automatically; any other
// link only while holding Alt, so hovering around a page never pokes random URLs.
// PyDM reads the first 4 KB of the file (never the local network) and answers.
(() => {
  const B = globalThis.browser ?? globalThis.chrome;
  if (window.__pydmXray) return;
  window.__pydmXray = true;
  let on = false, exts = new Set();
  try {
    B.runtime.sendMessage({ type: "settings" }, (r) => {
      on = !!(r && r.xray);
      exts = new Set(String(r?.exts || "").toLowerCase().split(/\s+/).filter(Boolean));
    });
  } catch { return; }

  const host = document.createElement("pydm-xray");
  host.style.cssText = "position:absolute;top:0;left:0;width:0;height:0;z-index:2147483647;";
  const root = host.attachShadow({ mode: "closed" });
  root.innerHTML = `<style>
  .card{position:absolute;width:300px;box-sizing:border-box;padding:12px 13px 11px;border-radius:14px;
    background:#11141c;color:#e7e9f0;border:1px solid #262b39;box-shadow:0 14px 40px rgba(0,0,0,.45);
    font:13px/1.35 -apple-system,"Segoe UI",Inter,Roboto,sans-serif;opacity:0;transform:translateY(4px);
    transition:opacity .14s,transform .14s;pointer-events:auto}
  .card.show{opacity:1;transform:none}
  .top{display:flex;align-items:center;gap:8px;margin-bottom:6px}
  .logo{width:18px;height:18px;border-radius:5px;background:linear-gradient(135deg,#7c6cff,#4f8cff);flex:none;
    display:grid;place-items:center;font:800 10px/1 sans-serif;color:#fff}
  .cap{font-size:10.5px;letter-spacing:.08em;font-weight:700;color:#8b91a5;flex:1}
  .badge{font-size:11px;font-weight:700;padding:3px 8px;border-radius:999px}
  .safe{background:#123524;color:#4ade80}.caution{background:#3a2c0e;color:#fbbf24}
  .danger{background:#3d1219;color:#fb7185}.info{background:#1c2536;color:#93c5fd}
  .name{font-weight:650;font-size:13.5px;word-break:break-all;margin:2px 0 4px}
  .meta{color:#a4aabb;font-size:12px;display:flex;flex-wrap:wrap;gap:4px 10px}
  .meta b{color:#e7e9f0;font-weight:600}
  .find{margin-top:7px;padding:7px 9px;border-radius:9px;font-size:12px;background:#1a1f2b}
  .find.danger{background:#2a1015;color:#fecdd3}.find.caution{background:#2a2110;color:#fde68a}
  .row{display:flex;gap:8px;margin-top:10px}
  button{flex:1;border:0;border-radius:9px;padding:7px 10px;font:650 12.5px/1 inherit;cursor:pointer;color:#fff;
    background:linear-gradient(90deg,#7c6cff,#4f8cff)}
  button.ghost{flex:none;background:#1c2130;color:#c3c8d6}
  button.sent{background:#22c55e}
  .muted{color:#8b91a5;font-size:12px}
  .spin{display:inline-block;width:11px;height:11px;border:2px solid #4f8cff;border-right-color:transparent;
    border-radius:50%;animation:s .7s linear infinite;vertical-align:-1px;margin-right:6px}@keyframes s{to{transform:rotate(360deg)}}
  </style><div class="card" id="c"></div>`;
  const card = root.getElementById("c");
  let current = null, timer = null, hideTimer = null, alt = false;

  const fileLike = (a) => {
    if (a.hasAttribute("download")) return true;
    try {
      const p = new URL(a.href).pathname.toLowerCase();
      const m = /\.([a-z0-9]{1,8})$/.exec(p);
      return !!(m && exts.has(m[1]));
    } catch { return false; }
  };
  const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function place(a) {
    if (!host.isConnected) document.documentElement.appendChild(host);
    const r = a.getBoundingClientRect();
    let top = r.bottom + scrollY + 8, left = Math.min(r.left + scrollX, scrollX + innerWidth - 316);
    if (r.bottom + 190 > innerHeight && r.top > 200) top = r.top + scrollY - card.offsetHeight - 8;
    card.style.top = `${Math.max(scrollY + 4, top)}px`;
    card.style.left = `${Math.max(scrollX + 4, left)}px`;
  }
  function render(a, html) {
    card.innerHTML = html;
    place(a);
    card.classList.add("show");
    requestAnimationFrame(() => place(a));
  }
  function hide() { card.classList.remove("show"); current = null; }

  function show(a) {
    current = a;
    const url = a.href;
    render(a, `<div class="top"><div class="logo">↓</div><div class="cap">PYDM X-RAY</div></div>
      <div class="muted"><span class="spin"></span>Checking what's behind this link…</div>`);
    B.runtime.sendMessage({ type: "xray", url }, (r) => {
      if (current !== a) return;
      if (!r || !r.ok) {
        const why = r?.offline ? "PyDM isn't running." : r?.unpaired ? "Pair the extension with PyDM first." :
          esc(r?.error || "Couldn't check this link.");
        render(a, `<div class="top"><div class="logo">↓</div><div class="cap">PYDM X-RAY</div></div><div class="muted">${why}</div>`);
        return;
      }
      if (r.page) {
        render(a, `<div class="top"><div class="logo">↓</div><div class="cap">PYDM X-RAY</div>
          <span class="badge info">Web page</span></div>
          <div class="muted">This link opens a web page, not a file${r.redirected ? " (after a redirect)" : ""}.</div>`);
        return;
      }
      const lvl = ["safe", "caution", "danger"].includes(r.level) ? r.level : "info";
      const real = r.real && !String(r.type).toLowerCase().includes(String(r.real).toLowerCase())
        ? `<span>really: <b>${esc(r.real)}</b></span>` : "";
      const finds = (r.findings || []).map((f) => `<div class="find ${lvl}">${esc(f)}</div>`).join("");
      render(a, `<div class="top"><div class="logo">↓</div><div class="cap">PYDM X-RAY</div>
        <span class="badge ${lvl}">${esc(r.verdict)}</span></div>
        <div class="name">${esc(r.name)}</div>
        <div class="meta"><span><b>${esc(r.size_text)}</b></span><span>${esc(r.type)}${r.ext ? " · ." + esc(r.ext) : ""}</span>${real}
          ${r.eta_text ? `<span>⏱ ${esc(r.eta_text)} with PyDM</span>` : ""}
          ${r.redirected ? `<span>from <b>${esc(r.host)}</b></span>` : ""}
          ${r.resumable ? "<span>resumable</span>" : ""}</div>
        ${finds}
        <div class="row"><button id="dl">${lvl === "danger" ? "Download anyway" : "Download with PyDM"}</button>
        <button class="ghost" id="x">✕</button></div>`);
      root.getElementById("x").onclick = (e) => { e.stopPropagation(); hide(); };
      const btn = root.getElementById("dl");
      btn.onclick = (e) => {
        e.stopPropagation();
        if (!e.isTrusted) return;            // only a real click — never the page's script
        try {
          if (!B.runtime?.id) throw new Error("extension reloaded");
          B.runtime.sendMessage({ type: "xray-download", url }, (res) => {
            const lost = B.runtime.lastError || res === undefined;
            btn.className = res && res.ok ? "sent" : "";
            btn.textContent = res && res.ok ? "Sent to PyDM ✓" : lost ? "Refresh the page and try again" : "Couldn't send";
            setTimeout(hide, lost ? 3000 : 1400);
          });
        } catch {
          btn.textContent = "PyDM updated — refresh this page";
          setTimeout(hide, 3000);
        }
      };
    });
  }

  document.addEventListener("mouseover", (e) => {
    if (!on) return;
    const a = e.target.closest?.("a[href]");
    if (!a || a === current || !/^https?:/i.test(a.href)) return;
    clearTimeout(timer);
    if (!(fileLike(a) || alt || e.altKey)) return;
    timer = setTimeout(() => { if (a.matches(":hover")) show(a); }, 450);
  }, true);
  document.addEventListener("mouseout", (e) => {
    const a = e.target.closest?.("a[href]");
    if (!a) return;
    clearTimeout(timer);
    if (a !== current) return;
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => { if (!card.matches(":hover") && !a.matches(":hover")) hide(); }, 500);
  }, true);
  card.addEventListener("mouseleave", () => {
    hideTimer = setTimeout(() => { if (current && !current.matches(":hover")) hide(); }, 400);
  });
  card.addEventListener("mouseenter", () => clearTimeout(hideTimer));
  addEventListener("keydown", (e) => {
    if (e.key === "Alt") alt = true;
    if (e.key === "Escape") hide();
    if (e.key === "Alt" && on) {
      const a = document.querySelectorAll("a[href]:hover");
      const last = a[a.length - 1];
      if (last && last !== current && /^https?:/i.test(last.href)) { clearTimeout(timer); timer = setTimeout(() => show(last), 120); }
    }
  }, true);
  addEventListener("keyup", (e) => { if (e.key === "Alt") alt = false; }, true);
  addEventListener("blur", () => { alt = false; });
  addEventListener("scroll", () => { if (current) place(current); }, { passive: true });
})();
