import { $, api, node, notify, RequestOwner } from "./api.js";
import { emptyView, renderMessages, prependMessages, renderContext, applyTheme } from "./ui.js";
import { modelKeyFor, setupSettings } from "./settings.js";

let state = { conversations: [], settings: {}, skills: [], agents: [], memories: [] };
let current = null;
let conversation = null;
let poll = null;
let historyRequest = null;
let submitting = null;
let loading = false;
let readFailed = false;
const drafts = new Map();
const owner = new RequestOwner();
const stateOwner = new RequestOwner();
const loadOlder = $("#load-older");
const retryRead = $("#retry-read");

const searchOwner = new RequestOwner();
const searchInput = $("#chat-search");
const searchMore = $("#search-more");
let searchTimer;
let searchResult = null;
let moreRequest = null;

function renderConversationList() {
  const searching = Boolean(searchInput.value.trim());
  const result = searching ? searchResult : null;
  const entries = searching ? (result?.conversations ?? []) : state.conversations;
  const pending = searching && !result;
  const count = String(entries.length).padStart(2, "0");
  $("#conversation-count").textContent = pending ? "…" : result?.failed ? "—"
    : count + (result?.has_more ? "+" : "");
  const root = $("#conversation-links");
  searchMore.hidden = !result?.next_cursor;
  searchMore.disabled = moreRequest !== null;
  root.replaceChildren();
  for (const [index, item] of entries.entries()) {
    const button = node("button", "chat-link" + (item.id === current ? " active" : ""));
    button.title = item.title;
    if (item.id === current) button.setAttribute("aria-current", "page");
    button.append(node("span", "chat-index", String(index + 1).padStart(2, "0")), node("span", "chat-name", item.title));
    button.onclick = () => openConversation(item.id).catch(error => notify(error.message));
    root.append(button);
  }
  if (result?.failed) {
    const retry = node("button", "chat-link", "重试搜索");
    retry.onclick = () => renderConversations();
    root.append(retry);
  } else if (!entries.length) {
    const text = pending ? "正在搜索…" : searching ? "没有匹配的对话" : "分析记录将保存在这里";
    root.append(node("p", "list-empty", text));
  }
}
function searchPage(query, cursor) {
  const params = new URLSearchParams({ q: query });
  if (cursor) params.set("before", cursor);
  return api(`/api/conversations?${params}`);
}
function appendUniqueConversations(first, second) {
  const included = new Set(first.map(item => item.id));
  return [...first, ...second.filter(item => !included.has(item.id))];
}
function renderConversations(event) {
  if (event?.isComposing) return;
  const owns = searchOwner.next();
  clearTimeout(searchTimer);
  const query = searchInput.value.trim();
  if (searchResult?.query !== query || searchResult?.failed) {
    searchResult = null;
    moreRequest = null;
  }
  renderConversationList();
  if (!query) return;
  searchTimer = setTimeout(async () => {
    try {
      const result = await searchPage(query);
      if (!owns()) return;
      if (searchResult?.expanded) {
        searchResult.conversations = appendUniqueConversations(
          result.conversations, searchResult.conversations
        );
      } else {
        searchResult = { ...result, query };
      }
    } catch (error) {
      if (!owns()) return;
      searchResult ??= { query, failed: true };
      notify(error.message);
    }
    renderConversationList();
  }, event ? 180 : 0);
}
searchMore.onclick = async event => {
  const cursor = searchResult?.next_cursor;
  if (!cursor || moreRequest) return;
  const request = Symbol();
  moreRequest = request;
  searchMore.disabled = true;
  try {
    const page = await searchPage(searchResult.query, cursor);
    if (moreRequest !== request || searchResult?.next_cursor !== cursor) return;
    const focusNext = event.detail === 0 &&
      (document.activeElement === document.body || document.activeElement === searchMore);
    const start = searchResult.conversations.length;
    searchResult = {
      ...searchResult,
      ...page,
      conversations: appendUniqueConversations(searchResult.conversations, page.conversations),
      expanded: true,
    };
    renderConversationList();
    if (focusNext) $("#conversation-links").children[start]?.focus();
  } catch (error) {
    if (moreRequest === request) notify(error.message);
  } finally {
    if (moreRequest === request) {
      moreRequest = null;
      searchMore.disabled = false;
    }
  }
};
searchInput.oncompositionend = renderConversations;
async function refreshState() {
  const owns = stateOwner.next();
  const result = await api("/api/state");
  if (!owns()) return;
  state = result;
  renderConversations();
  renderContext(state, conversation);
}
function updateControls() {
  const running = conversation?.messages.some(item => item.status === "running") || false;
  const last = conversation?.messages.at(-1);
  const failedReply = last?.role === "assistant" && last.status === "error";
  const busy = Boolean(submitting) || loading || readFailed || running;
  $("#send").disabled = busy;
  $("#attach-button").disabled = busy;
  loadOlder.disabled = historyRequest !== null;
  retryRead.hidden = !readFailed;
  retryRead.disabled = loading;
  let label = "就绪";
  if (loading) label = "正在读取对话";
  else if (readFailed) label = "读取中断";
  else if (submitting?.id === current) label = submitting.label;
  else if (running) label = "等待 AI 回复";
  else if (failedReply) label = "上次回复失败";
  const status = $("#run-state");
  if (status.textContent !== label) status.textContent = label;
  status.classList.toggle("running", label === "等待 AI 回复");
  status.classList.toggle("error", label === "读取中断" || label === "上次回复失败");
}
function messagesChanged(previous, next) {
  if (!previous || previous.messages.length !== next.messages.length ||
      previous.older_messages_before !== next.older_messages_before) return true;
  return next.messages.some((message, index) => {
    const before = previous.messages[index];
    return before !== message && (before.id !== message.id || before.status !== message.status ||
      before.content !== message.content);
  });
}
function keepOlderMessages(previous, latest) {
  const overlap = previous?.messages.findIndex(message => message.id === latest.messages[0]?.id) ?? -1;
  if (overlap <= 0) return latest;
  return {
    ...latest,
    messages: [...previous.messages.slice(0, overlap), ...latest.messages],
    older_messages_before: previous.older_messages_before,
  };
}
function closeMenu() {
  $(".shell").classList.remove("menu-open");
  $("#menu-toggle").setAttribute("aria-expanded", "false");
}
async function openConversation(id) {
  clearTimeout(poll);
  drafts.set(current, $("#message").value);
  const changed = current !== id;
  current = id;
  conversation = null;
  historyRequest = null;
  loading = true;
  readFailed = false;
  $("#message").value = drafts.get(id) || "";
  $("#chat-title").textContent = state.conversations.find(item => item.id === id)?.title || "读取中";
  loadOlder.hidden = true;
  $("#message-list").replaceChildren(node("p", "quiet", "正在读取对话…"));
  $("#attachments").replaceChildren();
  renderConversationList();
  updateControls();
  closeMenu();
  await fetchConversation(id, changed);
}
async function fetchConversation(id, forceScroll = false) {
  if (current !== id) return;
  const owns = owner.next();
  try {
    const result = await api(`/api/conversations/${id}`);
    if (!owns() || current !== id) return;
    if (!Array.isArray(result?.messages) || !Array.isArray(result.attachments)) {
      throw new Error("对话数据不完整，请重新读取。");
    }
    const previous = conversation;
    conversation = keepOlderMessages(previous, result);
    loading = false;
    readFailed = false;
    $("#chat-title").textContent = result.title;
    if (messagesChanged(previous, conversation)) renderMessages(conversation, forceScroll);
    $("#attachments").replaceChildren(...result.attachments.map(item => node("span", "attachment", item.name)));
    $("#attachment-count").textContent = result.attachments.length
      ? `${result.attachments.length} 个附件 · 单文件上限 64 MiB` : "单文件上限 64 MiB";
    renderContext(state, result);
    updateControls();
    clearTimeout(poll);
    if (result.messages.some(item => item.status === "running")) {
      poll = setTimeout(() => fetchConversation(id).catch(error => notify(error.message)), 1400);
    } else if (previous?.messages.some(item => item.status === "running")) {
      await refreshState().catch(error => { if (owns()) notify(error.message); });
    }
  } catch (error) {
    if (!owns() || current !== id) return;
    loading = false;
    readFailed = true;
    if (!conversation) $("#message-list").replaceChildren(node("p", "quiet", "暂时无法读取这段对话。"));
    updateControls();
    // A temporary disconnect must not strand an in-progress conversation.
    clearTimeout(poll);
    poll = setTimeout(() => fetchConversation(id).catch(() => {}), 4000);
    throw error;
  }
}
retryRead.onclick = () => {
  if (!current || !readFailed || loading) return;
  clearTimeout(poll);
  loading = true;
  updateControls();
  fetchConversation(current).catch(error => notify(error.message));
};
loadOlder.onclick = async () => {
  const cursor = conversation?.older_messages_before;
  if (!cursor || historyRequest) return;
  const request = Symbol();
  historyRequest = request;
  updateControls();
  try {
    const page = await api(`/api/conversations/${current}/messages?before=${cursor}`);
    if (historyRequest !== request || conversation?.older_messages_before !== cursor) return;
    conversation.messages = [...page.messages, ...conversation.messages];
    conversation.older_messages_before = page.older_messages_before;
    prependMessages(page);
  } catch (error) {
    if (historyRequest === request) notify(error.message);
  } finally {
    if (historyRequest === request) {
      historyRequest = null;
      updateControls();
    }
  }
};
const settings = setupSettings(() => state, refreshState);
$("#message-list").append(emptyView());
$("#chat-search").oninput = renderConversations;
$("#message").oninput = () => drafts.set(current, $("#message").value);
$("#message").onkeydown = event => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    if (!$("#send").disabled) $("#composer").requestSubmit();
  }
};
$("#menu-toggle").onclick = () => {
  const expanded = $(".shell").classList.toggle("menu-open");
  $("#menu-toggle").setAttribute("aria-expanded", String(expanded));
};
document.querySelectorAll("[data-close]").forEach(button => {
  button.onclick = () => document.getElementById(button.dataset.close).close();
});
$("#new-chat").onclick = async () => {
  try { await refreshState(); } catch (error) { notify(error.message); return; }
  $("#new-title").value = "";
  const root = $("#reference-options");
  root.replaceChildren();
  for (const item of state.conversations) {
    const label = node("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = item.id;
    label.append(input, node("span", "", item.title));
    root.append(label);
  }
  if (!state.conversations.length) root.append(node("p", "quiet", "还没有可参考的对话。"));
  $("#new-dialog").showModal();
};
$("#new-form").onsubmit = async event => {
  event.preventDefault();
  $("#new-confirm").disabled = true;
  try {
    const reference_ids = [...$("#reference-options").querySelectorAll("input:checked")].map(item => item.value);
    const result = await api("/api/conversations", { method: "POST", body: { title: $("#new-title").value.trim(), reference_ids } });
    $("#new-dialog").close();
    await refreshState();
    await openConversation(result.id);
    $("#message").focus();
  } catch (error) { notify(error.message); }
  finally { $("#new-confirm").disabled = false; }
};
$("#composer").onsubmit = async event => {
  event.preventDefault();
  if ($("#send").disabled) return;
  const draft = $("#message").value;
  const content = draft.trim();
  if (!content) return;
  if (!state.settings.model || !state.settings.base_url) {
    notify("请先连接模型。你的草稿已保留。");
    await settings.open();
    return;
  }
  submitting = { id: current, label: "正在发送" };
  updateControls();
  let target = current;
  const sourceDraft = current;
  try {
    if (!target) {
      const result = await api("/api/conversations", { method: "POST", body: { title: content.slice(0, 36), reference_ids: [] } });
      target = result.id;
      submitting.id = target;
      if (current === null) current = target;
    }
    await api(`/api/conversations/${target}/messages`, { method: "POST", body: {
      content, api_key: modelKeyFor(state.settings.base_url), base_url: state.settings.base_url,
      model: state.settings.model, skills: (state.settings.skills || "").split(",").filter(Boolean),
      agents: (state.settings.agents || "").split(",").filter(Boolean),
      multi_agent: state.settings.multi_agent === "true",
      max_agents: Number(state.settings.max_agents || 4),
    }});
    for (const id of [sourceDraft, target]) {
      if (drafts.get(id) === draft) drafts.delete(id);
    }
    if (current === target && $("#message").value === draft) $("#message").value = "";
    if (current === target) await fetchConversation(target, true);
    await refreshState();
  } catch (error) { notify(error.message); }
  finally { submitting = null; updateControls(); }
};
$("#attach-button").onclick = () => $("#file").click();
$("#file").onchange = async event => {
  const file = event.target.files[0];
  if (!file) return;
  if ($("#attach-button").disabled) { event.target.value = ""; return; }
  if (file.size < 1 || file.size > 64 * 1024 * 1024) {
    notify("请选择 1 字节至 64 MiB 的文件。");
    event.target.value = "";
    return;
  }
  submitting = { id: current, label: "正在上传" };
  updateControls();
  let target = current;
  try {
    if (!target) {
      const result = await api("/api/conversations", { method: "POST", body: { title: file.name, reference_ids: [] } });
      target = result.id;
      submitting.id = target;
      if (current === null) current = target;
    }
    await api(`/api/conversations/${target}/attachments?name=${encodeURIComponent(file.name)}`, { method: "POST", body: await file.arrayBuffer() });
    await refreshState();
    if (current === target) await fetchConversation(target);
    notify("样本已添加");
  } catch (error) { notify(error.message); }
  finally { submitting = null; event.target.value = ""; updateControls(); }
};
refreshState().then(() => {
  applyTheme(state.settings.theme || localStorage.theme);
}).catch(error => notify(error.message));
