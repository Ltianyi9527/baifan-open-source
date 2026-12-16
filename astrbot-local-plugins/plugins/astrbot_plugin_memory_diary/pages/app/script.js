(async function () {
  "use strict";

  const api = window.AstrBotPluginPage;
  if (api && typeof api.ready === "function") {
    await api.ready();
  }
  const state = {
    sessions: [],
    currentUmo: "",
    entries: [],
    sources: [],
    sourceSessions: [],
  };

  const el = {
    sessionList: document.getElementById("sessionList"),
    sessionFilter: document.getElementById("sessionFilter"),
    refreshBtn: document.getElementById("refreshBtn"),
    newUmo: document.getElementById("newUmo"),
    newName: document.getElementById("newName"),
    sessionSelect: document.getElementById("sessionSelect"),
    addBtn: document.getElementById("addBtn"),
    currentTitle: document.getElementById("currentTitle"),
    currentMeta: document.getElementById("currentMeta"),
    clearBtn: document.getElementById("clearBtn"),
    queryInput: document.getElementById("queryInput"),
    searchBtn: document.getElementById("searchBtn"),
    resetSearchBtn: document.getElementById("resetSearchBtn"),
    status: document.getElementById("status"),
    entries: document.getElementById("entries"),
    sourceList: document.getElementById("sourceList"),
    sourceStatus: document.getElementById("sourceStatus"),
    saveSourcesBtn: document.getElementById("saveSourcesBtn"),
    readLimitInput: document.getElementById("readLimitInput"),
    saveReadLimitBtn: document.getElementById("saveReadLimitBtn"),
    readLimitStatus: document.getElementById("readLimitStatus"),
  };

  function setStatus(message, isError) {
    el.status.textContent = message || "";
    el.status.classList.toggle("error", Boolean(isError));
  }

  async function request(kind, endpoint, payload) {
    if (!api) throw new Error("插件页面 API 未加载");
    if (kind === "get") return api.apiGet(endpoint, payload || {});
    return api.apiPost(endpoint, payload || {});
  }

  function sessionLabel(session) {
    return session.display_name || session.umo;
  }

  function renderSessions() {
    const term = el.sessionFilter.value.trim().toLowerCase();
    const sessions = state.sessions.filter((item) => {
      if (!term) return true;
      return (
        sessionLabel(item).toLowerCase().includes(term) ||
        item.umo.toLowerCase().includes(term)
      );
    });
    el.sessionList.replaceChildren();
    if (!sessions.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "没有找到会话";
      el.sessionList.append(empty);
      return;
    }
    for (const session of sessions) {
      const row = document.createElement("div");
      row.className = "session-item";
      if (session.umo === state.currentUmo) row.classList.add("active");
      row.dataset.umo = session.umo;

      const main = document.createElement("div");
      main.className = "session-main";
      const name = document.createElement("div");
      name.className = "session-name";
      name.textContent = sessionLabel(session);
      const sub = document.createElement("div");
      sub.className = "session-sub";
      const last = session.last_time ? ` · ${session.last_time}` : "";
      const pending = session.pending ? ` · 待整理 ${session.pending} 条` : "";
      const persona = session.persona_id ? ` · 人格 ${session.persona_id}` : "";
      sub.textContent = `${session.kind} · ${session.count} 篇日记${pending}${last}${persona}`;
      main.append(name, sub);

      const label = document.createElement("label");
      label.className = "switch";
      label.title = "是否存储这个会话的记忆";
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = Boolean(session.enabled);
      input.dataset.toggle = session.umo;
      const slider = document.createElement("span");
      slider.className = "slider";
      label.append(input, slider);
      label.addEventListener("click", (event) => event.stopPropagation());
      input.addEventListener("change", () => toggleSession(session, input));

      row.append(main, label);
      row.addEventListener("click", () => openSession(session.umo));
      el.sessionList.append(row);
    }
  }

  function populateUmoOptions() {
    const first = document.createElement("option");
    first.value = "";
    first.textContent = "从已有会话选择...";
    el.sessionSelect.replaceChildren(first);
    for (const session of state.sessions) {
      const option = document.createElement("option");
      option.value = session.umo;
      option.textContent = `${sessionLabel(session)} · ${session.umo}`;
      el.sessionSelect.append(option);
    }
  }

  async function loadSessions(preferredUmo) {
    setStatus("正在加载会话...");
    try {
      const data = await request("get", "sessions");
      state.sessions = Array.isArray(data?.sessions) ? data.sessions : [];
      renderSessions();
      populateUmoOptions();
      const target =
        preferredUmo ||
        state.currentUmo ||
        (state.sessions.find((item) => item.enabled) || state.sessions[0] || {}).umo;
      if (target) {
        await openSession(target);
      } else {
        setStatus("还没有已知会话；可以先在群里发一条消息，或手动添加 UMO。");
      }
    } catch (error) {
      setStatus(`加载失败：${error.message || error}`, true);
    }
  }

  async function toggleSession(session, input) {
    const next = input.checked;
    input.disabled = true;
    try {
      await request("post", "settings", {
        umo: session.umo,
        enabled: next,
        display_name: session.display_name || "",
      });
      session.enabled = next;
      setStatus(next ? `已开启「${sessionLabel(session)}」的日记，每天自动写一篇` : `已关闭「${sessionLabel(session)}」的日记`);
      renderSessions();
    } catch (error) {
      input.checked = !next;
      setStatus(`切换失败：${error.message || error}`, true);
    } finally {
      input.disabled = false;
    }
  }

  function renderSources() {
    el.sourceList.replaceChildren();
    if (!state.sourceSessions.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.style.padding = "20px";
      empty.textContent = "没有其他会话可以添加。";
      el.sourceList.append(empty);
      return;
    }
    for (const source of state.sourceSessions) {
      const label = document.createElement("label");
      label.className = "source-item";
      const check = document.createElement("input");
      check.type = "checkbox";
      check.checked = Boolean(source.selected);
      check.addEventListener("change", () => {
        source.selected = check.checked;
        if (source.selected) {
          if (!state.sources.includes(source.umo)) state.sources.push(source.umo);
        } else {
          state.sources = state.sources.filter((umo) => umo !== source.umo);
        }
      });
      const main = document.createElement("div");
      const name = document.createElement("div");
      name.className = "source-name";
      name.textContent = source.display_name || source.umo;
      const meta = document.createElement("div");
      meta.className = "source-meta";
      meta.textContent = `${source.kind} · ${source.umo}`;
      main.append(name, meta);
      label.append(check, main);
      el.sourceList.append(label);
    }
  }

  async function loadSources() {
    if (!state.currentUmo) return;
    el.sourceStatus.textContent = "正在读取可读取会话...";
    el.saveSourcesBtn.disabled = true;
    try {
      const data = await request("get", "sources", { umo: state.currentUmo });
      state.sources = Array.isArray(data?.selected) ? data.selected : [];
      state.sourceSessions = (Array.isArray(data?.sessions) ? data.sessions : []).map(
        (item) => ({ ...item, selected: state.sources.includes(item.umo) }),
      );
      renderSources();
      el.saveSourcesBtn.disabled = false;
      el.sourceStatus.textContent = state.sources.length
        ? `已允许读取 ${state.sources.length} 个其他会话的日记`
        : "目前只读取本会话的日记";
    } catch (error) {
      el.sourceStatus.textContent = `读取失败：${error.message || error}`;
    }
  }

  async function saveSources() {
    if (!state.currentUmo) return;
    el.saveSourcesBtn.disabled = true;
    el.sourceStatus.textContent = "正在保存...";
    try {
      const data = await request("post", "sources/save", {
        umo: state.currentUmo,
        sources: state.sources,
      });
      state.sources = Array.isArray(data?.sources) ? data.sources : state.sources;
      el.sourceStatus.textContent = state.sources.length
        ? `已保存：可读取 ${state.sources.length} 个其他会话的日记`
        : "已保存：只读取本会话的日记";
    } catch (error) {
      el.sourceStatus.textContent = `保存失败：${error.message || error}`;
    } finally {
      el.saveSourcesBtn.disabled = false;
    }
  }

  async function loadReadLimit() {
    if (!state.currentUmo) return;
    el.readLimitStatus.textContent = "";
    try {
      const data = await request("get", "read-limit", { umo: state.currentUmo });
      el.readLimitInput.value = data?.limit ?? 5;
      el.saveReadLimitBtn.disabled = false;
    } catch (error) {
      el.readLimitStatus.textContent = `读取失败：${error.message || error}`;
    }
  }

  async function saveReadLimit() {
    if (!state.currentUmo) return;
    el.saveReadLimitBtn.disabled = true;
    el.readLimitStatus.textContent = "正在保存...";
    try {
      const data = await request("post", "read-limit/save", {
        umo: state.currentUmo,
        limit: Number(el.readLimitInput.value) || 5,
      });
      el.readLimitInput.value = data?.limit ?? el.readLimitInput.value;
      el.readLimitStatus.textContent = "已保存";
    } catch (error) {
      el.readLimitStatus.textContent = `保存失败：${error.message || error}`;
    } finally {
      el.saveReadLimitBtn.disabled = false;
    }
  }

  async function openSession(umo) {
    const session = state.sessions.find((item) => item.umo === umo);
    if (!session) return;
    state.currentUmo = umo;
    renderSessions();
    el.currentTitle.textContent = sessionLabel(session);
    el.currentMeta.textContent = `${session.kind} · 人格 ${session.persona_id || "默认"} · ${session.umo} · ${session.enabled ? "日记已开启" : "日记已关闭"}`;
    el.clearBtn.disabled = false;
    el.queryInput.value = "";
    await loadEntries();
    await loadSources();
    await loadReadLimit();
  }

  function renderEntries(entries) {
    el.entries.replaceChildren();
    if (!entries.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "这个会话还没有日记。开启后每天会自动写一篇。";
      el.entries.append(empty);
      return;
    }
    let currentDay = "";
    let dayBox = null;
    for (const entry of entries) {
      const day = (entry.time || "").slice(0, 10) || "未知日期";
      if (day !== currentDay) {
        currentDay = day;
        dayBox = document.createElement("div");
        dayBox.className = "day";
        const title = document.createElement("div");
        title.className = "day-title";
        title.textContent = day;
        dayBox.append(title);
        el.entries.append(dayBox);
      }
      const card = document.createElement("div");
      card.className = "entry diary";
      const head = document.createElement("div");
      head.className = "entry-head";
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = "日记";
      const speaker = document.createElement("span");
      speaker.textContent = entry.speaker || "助手";
      const persona = document.createElement("span");
      persona.textContent = `人格：${entry.persona_id || "未记录"}`;
      const time = document.createElement("span");
      time.textContent = entry.message_count ? `素材 ${entry.message_count} 条` : "";
      head.append(badge, speaker, persona, time);
      const content = document.createElement("div");
      content.className = "entry-content";
      content.textContent = entry.content || "";
      card.append(head, content);
      dayBox.append(card);
    }
  }

  async function loadEntries() {
    if (!state.currentUmo) return;
    setStatus("正在读取日记...");
    try {
      const data = await request("get", "entries", {
        umo: state.currentUmo,
        limit: 300,
      });
      state.entries = Array.isArray(data?.entries) ? data.entries : [];
      renderEntries(state.entries);
      setStatus(`共 ${state.entries.length} 篇日记`);
    } catch (error) {
      setStatus(`读取失败：${error.message || error}`, true);
    }
  }

  async function searchEntries() {
    if (!state.currentUmo) return;
    const query = el.queryInput.value.trim();
    if (!query) {
      await loadEntries();
      return;
    }
    setStatus("正在搜索...");
    try {
      const data = await request("post", "search", {
        umo: state.currentUmo,
        query,
        limit: 100,
      });
      const entries = Array.isArray(data?.entries) ? data.entries : [];
      renderEntries(entries);
      setStatus(entries.length ? `找到 ${entries.length} 篇相关日记` : "没有找到相关日记");
    } catch (error) {
      setStatus(`搜索失败：${error.message || error}`, true);
    }
  }

  async function addSession() {
    const umo = el.newUmo.value.trim();
    const name = el.newName.value.trim();
    if (!umo) {
      setStatus("请填写 UMO，例如 snowluma:GroupMessage:514821538", true);
      return;
    }
    if (!umo.includes(":GroupMessage:") && !umo.includes(":FriendMessage:")) {
      setStatus("UMO 需要包含 :GroupMessage: 或 :FriendMessage:", true);
      return;
    }
    el.addBtn.disabled = true;
    try {
      await request("post", "settings", { umo, enabled: true, display_name: name });
      el.newUmo.value = "";
      el.newName.value = "";
      await loadSessions(umo);
      setStatus("已添加并开启日记");
    } catch (error) {
      setStatus(`添加失败：${error.message || error}`, true);
    } finally {
      el.addBtn.disabled = false;
    }
  }

  async function clearEntries() {
    if (!state.currentUmo) return;
    if (!window.confirm("确定清空这个会话的全部日记和待整理素材吗？此操作不可撤销。")) return;
    el.clearBtn.disabled = true;
    try {
      const data = await request("post", "clear", { umo: state.currentUmo });
      await loadEntries();
      setStatus(`已清空 ${data?.deleted ?? 0} 篇日记`);
    } catch (error) {
      setStatus(`清空失败：${error.message || error}`, true);
    } finally {
      el.clearBtn.disabled = false;
    }
  }

  el.refreshBtn.addEventListener("click", () => loadSessions(state.currentUmo));
  el.sessionFilter.addEventListener("input", renderSessions);
  el.addBtn.addEventListener("click", addSession);
  el.clearBtn.addEventListener("click", clearEntries);
  el.searchBtn.addEventListener("click", searchEntries);
  el.resetSearchBtn.addEventListener("click", () => {
    el.queryInput.value = "";
    loadEntries();
  });
  el.queryInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") searchEntries();
  });
  el.sessionSelect.addEventListener("change", () => {
    const umo = el.sessionSelect.value;
    if (!umo) return;
    const session = state.sessions.find((item) => item.umo === umo);
    el.newUmo.value = umo;
    el.newName.value = session?.display_name || "";
  });
  el.saveSourcesBtn.addEventListener("click", saveSources);
  el.saveReadLimitBtn.addEventListener("click", saveReadLimit);
  el.newUmo.addEventListener("change", () => {
    const session = state.sessions.find((item) => item.umo === el.newUmo.value.trim());
    if (session && !el.newName.value.trim()) {
      el.newName.value = session.display_name || "";
    }
  });

  loadSessions();
})();
