import { $, node } from "./api.js";

export function emptyView() {
  const root = node("div", "empty");
  root.append(node("h2", "", "从一个问题开始。"));
  return root;
}

// Create text nodes for message content, including text inside code fences.
export function renderContent(text) {
  const root = node("div", "message-body");
  let paragraph = [];
  let list = null;
  let fence = "";
  let code = [];
  function flushParagraph() {
    if (paragraph.length) root.append(node("p", "", paragraph.join("\n")));
    paragraph = [];
  }
  function finishCode(closed) {
    const pre = node("pre");
    pre.append(node("code", "", code.join("\n") + (closed && code.length ? "\n" : "")));
    root.append(pre);
    code = [];
    fence = "";
  }
  for (const line of text.replace(/\r\n?/g, "\n").split("\n")) {
    const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (fence) {
      if (marker && marker[1].startsWith(fence) && !marker[2].trim()) finishCode(true);
      else code.push(line);
      continue;
    }
    const opensFence = marker && (marker[1][0] !== "`" || !marker[2].includes("`"));
    const heading = /^ {0,3}(#{1,6})[ \t]+(.+)$/.exec(line);
    const item = /^([-*+]|\d{1,9}[.)])[ \t]+(.+)$/.exec(line);
    if (item) {
      flushParagraph();
      const start = parseInt(item[1], 10);
      const tag = Number.isNaN(start) ? "ul" : "ol";
      if (list?.localName !== tag) {
        list = node(tag);
        if (tag === "ol") list.start = start;
        root.append(list);
      }
      list.append(node("li", "", item[2]));
      continue;
    }
    if (list && !opensFence && !heading && /^ {2,}\S/.test(line)) {
      list.lastElementChild.append("\n" + line.trimStart());
      continue;
    }
    list = null;
    if (opensFence || heading || !line.trim()) flushParagraph();
    if (opensFence) fence = marker[1];
    else if (heading) {
      root.append(node("h" + Math.min(heading[1].length + 1, 6), "", heading[2]));
    } else if (line.trim()) {
      paragraph.push(line);
    }
  }
  if (fence) finishCode(false);
  flushParagraph();
  return root;
}
function renderMessage(message) {
  const article = node("article", `message ${message.role} ${message.status === "error" ? "error" : ""}`);
  const header = node("div", "message-head");
  header.append(node("span", "", message.role === "user" ? "YOU" : "PARALLAX"));
  const time = node("time", "", new Date(message.created_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }));
  time.dateTime = message.created_at;
  header.append(time);
  article.append(header);
  article.append(message.status === "running"
    ? node("p", "thinking", "分析进行中，完成后结果会显示在这里。")
    : renderContent(message.content));
  return article;
}
export function renderMessages(conversation, forceScroll = false) {
  const root = $("#messages");
  const nearBottom = root.scrollHeight - root.scrollTop - root.clientHeight < 90;
  const previousScroll = root.scrollTop;
  const fragment = document.createDocumentFragment();
  if (!conversation.messages.length) fragment.append(emptyView());
  for (const message of conversation.messages) fragment.append(renderMessage(message));
  $("#message-list").replaceChildren(fragment);
  $("#load-older").hidden = !conversation.older_messages_before;
  root.scrollTop = forceScroll || nearBottom ? root.scrollHeight : previousScroll;
}
export function prependMessages(page) {
  const list = $("#message-list");
  const anchor = list.firstElementChild;
  const top = anchor.getBoundingClientRect().top;
  list.prepend(...page.messages.map(renderMessage));
  $("#load-older").hidden = !page.older_messages_before;
  $("#messages").scrollTop += anchor.getBoundingClientRect().top - top;
}
export function renderContext(state, conversation) {
  const refs = conversation?.reference_ids || [];
  const referenceTitles = conversation?.reference_titles;
  $("#reference-count").textContent = refs.length;
  $("#references").replaceChildren(...(refs.length ? refs.map(id =>
    node("span", "", referenceTitles?.[id] || state.conversations.find(c => c.id === id)?.title || "参考对话"))
    : [node("p", "quiet", "新建对话时选择参考记录")]));
  const skills = (state.settings.skills || "").split(",").filter(Boolean);
  $("#skill-count").textContent = skills.length;
  $("#active-skills").replaceChildren(...(skills.length ? skills.map(name => node("span", "mono", name))
    : [node("p", "quiet", "尚未启用扩展")]));
  $("#memory-count").textContent = state.memories.length;
  $("#composer-model").textContent = state.settings.model || "先在设置中连接模型";
  $("#composer-model").title = state.settings.model || "未配置模型";
}
export function applyTheme(theme) {
  const chosen = ["afterglow", "dark", "light"].includes(theme) ? theme : "afterglow";
  document.documentElement.dataset.theme = chosen;
  return chosen;
}
