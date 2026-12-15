// Email tab: connected Gmail accounts and their inboxes (read only).
// Uses el() / api() / $() from app.js. Mail content is never inserted as HTML in
// this page: message bodies render inside a sandboxed iframe (no scripts).
window.Email = (() => {
  const st = { account: "", label: "INBOX", labelName: "Inbox", q: "", next: null, active: null, loaded: false };
  const LABELS = { INBOX: "Inbox", UNREAD: "Unread", STARRED: "Starred", IMPORTANT: "Important", SENT: "Sent", SPAM: "Spam" };
  const enc = encodeURIComponent;

  function error(box, msg) { box.replaceChildren(el("div", { class: "error" }, msg)); }

  function when(ms) {
    if (!ms) return "";
    const d = new Date(ms), now = new Date();
    if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    if (d.getFullYear() === now.getFullYear()) return d.toLocaleDateString([], { day: "2-digit", month: "short" });
    return d.toLocaleDateString([], { day: "2-digit", month: "short", year: "numeric" });
  }

  function size(b) { return b > 1048576 ? (b / 1048576).toFixed(1) + " MB" : b > 1024 ? Math.round(b / 1024) + " KB" : b + " B"; }

  async function loadAccounts() {
    const box = $("mail-accounts");
    let list;
    try { list = await api("/api/gmail/accounts"); } catch (e) { return error(box, e.message); }
    if (!list.length) {
      box.replaceChildren(el("div", { class: "empty" }, "No account connected yet. Use \"Connect email\"."));
      $("mail-messages").replaceChildren(el("div", { class: "empty" }, "Connect an email account to see its inbox."));
      return;
    }
    if (!list.some((a) => a.email === st.account)) st.account = (list.find((a) => a.export_mailbox) || list[0]).email;
    box.replaceChildren(...list.map((a) => el("button", {
        class: "nav-item" + (a.email === st.account ? " active" : ""),
        title: a.connected ? a.email : a.email + " (reconnect needed)",
        onclick: () => { st.account = a.email; st.label = "INBOX"; st.labelName = "Inbox"; st.q = ""; $("mail-q").value = ""; loadAccounts(); },
      },
      el("span", { class: "dot" + (a.connected ? "" : " off") }),
      el("span", { class: "email" }, a.email),
      a.export_mailbox ? el("span", { class: "tag", title: "Client exports arrive here" }, "exports") : null,
      el("span", { class: "remove", title: "Disconnect", onclick: (ev) => { ev.stopPropagation(); disconnect(a.email, a.export_mailbox); } }, "×"))));
    loadLabels();
    loadMessages(true);
  }

  async function disconnect(email, isExport) {
    const warn = isExport ? "\n\nThis is the export mailbox: client runs cannot read exports until it is connected again." : "";
    if (!confirm(`Disconnect ${email}? Its saved sign-in is deleted.${warn}`)) return;
    await fetch("/gmail/logout/" + enc(email), { method: "POST" });
    if (st.account === email) st.account = "";
    loadAccounts();
  }

  async function loadLabels() {
    const box = $("mail-labels");
    let data;
    try { data = await api("/api/gmail/labels?account=" + enc(st.account)); } catch (e) { return box.replaceChildren(); }
    const order = Object.keys(LABELS);
    const items = [
      ...data.system.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id)).map((l) => ({ id: l.id, name: LABELS[l.id] || l.name })),
      ...data.user.map((l) => ({ id: l.id, name: l.name })),
    ];
    box.replaceChildren(...items.map((l) => el("button", {
      class: "nav-item" + (l.id === st.label ? " active" : ""),
      onclick: () => { st.label = l.id; st.labelName = l.name; st.q = ""; loadLabels(); loadMessages(true); },
    }, el("span", { class: "email" }, l.name))));
  }

  async function loadMessages(reset) {
    const box = $("mail-messages");
    if (!st.account) return;
    if (reset) { st.next = null; box.replaceChildren(el("div", { class: "loading" }, "Loading messages...")); }
    $("mail-title").textContent = st.q ? `Search: ${st.q}` : st.labelName;
    const p = new URLSearchParams({ account: st.account, label: st.q ? "" : st.label, q: st.q });
    if (!reset && st.next) p.set("pageToken", st.next);
    let data;
    try { data = await api("/api/gmail/messages?" + p); }
    catch (e) {
      return error(box, e.code === "reconnect" ? e.message + " Use \"Connect email\" and sign in with it again." : "Could not load messages: " + e.message);
    }
    if (reset) box.replaceChildren();
    box.querySelector(".more")?.remove();
    if (reset && !data.messages.length) box.replaceChildren(el("div", { class: "empty" }, "No messages."));
    for (const m of data.messages) {
      box.append(el("button", { class: "msg" + (m.unread ? " unread" : "") + (m.id === st.active ? " active" : ""), "data-id": m.id, onclick: () => open_(m.id) },
        el("div", { class: "row1" }, el("span", { class: "from" }, m.fromName || m.fromEmail), el("span", { class: "when" }, when(m.internalDate))),
        el("div", { class: "subject" }, m.subject),
        el("div", { class: "snippet" }, m.snippet)));
    }
    st.next = data.nextPageToken;
    const shown = box.querySelectorAll(".msg").length;
    $("mail-count").textContent = shown ? `${shown}${st.next ? "+" : ""} messages` : "";
    if (st.next) box.append(el("button", { class: "btn more", onclick: () => loadMessages(false) }, "Load more"));
  }

  async function open_(id) {
    st.active = id;
    document.querySelectorAll(".msg").forEach((b) => b.classList.toggle("active", b.dataset.id === id));
    const reader = $("mail-reader");
    reader.replaceChildren(el("div", { class: "loading" }, "Opening message..."));
    let m;
    try { m = await api(`/api/gmail/message/${enc(id)}?account=${enc(st.account)}`); }
    catch (e) { return error(reader, "Could not open message: " + e.message); }
    const head = el("div", { class: "reader-head" },
      el("h2", {}, m.subject),
      el("div", { class: "meta" },
        el("div", {}, el("b", {}, m.fromName || m.fromEmail), m.fromName ? ` <${m.fromEmail}>` : ""),
        m.to ? el("div", {}, "To: " + m.to) : null,
        m.cc ? el("div", {}, "Cc: " + m.cc) : null,
        el("div", {}, m.date)));
    if (m.attachments.length) {
      head.append(el("div", { class: "attachments" },
        ...m.attachments.map((a) => el("span", { class: "chip", title: a.mimeType }, `${a.filename} (${size(a.size)})`))));
    }
    let body;
    if (m.html) {
      body = el("iframe", { sandbox: "allow-popups allow-popups-to-escape-sandbox", referrerpolicy: "no-referrer" });
      body.srcdoc = '<base target="_blank"><style>body{font-family:Segoe UI,Arial,sans-serif;font-size:14px;margin:18px 22px;}</style>' + m.html;
    } else {
      body = el("pre", {}, m.text || "(empty message)");
    }
    reader.replaceChildren(head, body);
  }

  $("mail-search").addEventListener("submit", (ev) => { ev.preventDefault(); st.q = $("mail-q").value.trim(); loadMessages(true); });
  $("mail-refresh").addEventListener("click", () => loadMessages(true));

  return {
    open() {
      const params = new URLSearchParams(location.search);
      const err = params.get("oauth_error");
      if (params.get("account")) st.account = params.get("account");
      if (err) {
        error($("mail-reader"), "Sign-in failed: " + err);
        params.delete("oauth_error");
        history.replaceState(null, "", "?" + params);
      }
      if (!st.loaded || params.get("account")) { st.loaded = true; loadAccounts(); }
    },
  };
})();
