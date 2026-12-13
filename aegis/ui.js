const el = id => document.getElementById(id);
const historyTurns = [];

async function post(path, payload) {
  const response = await fetch(path, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : "Check the fields and their lengths.");
  }
  return data;
}

function display(label, text) {
  const entry = document.createElement("div");
  entry.className = label === "You" ? "entry mine" : "entry";
  const name = document.createElement("b");
  name.textContent = label;
  entry.append(name, document.createTextNode(text));
  el("log").append(entry);
  el("log").scrollTop = el("log").scrollHeight;
  return entry;
}

function clearChat() {
  historyTurns.length = 0;
  el("log").replaceChildren();
  el("prompt").value = "";
  display("AEGIS", "How can I help? Ask for an explanation or a draft. Type /help for capabilities. Use Studio to read or create documents.");
}

for (const page of ["Chat", "Studio"]) {
  el("show" + page).onclick = () => {
    for (const name of ["Chat", "Studio"]) {
      el(name.toLowerCase()).hidden = name !== page;
      el("show" + name).classList.toggle("active", name === page);
      el("show" + name).setAttribute("aria-pressed", String(name === page));
    }
  };
}

el("clear").onclick = clearChat;
clearChat();
el("prompt").onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!el("clear").disabled) el("compose").requestSubmit();
  }
};
el("compose").onsubmit = async event => {
  event.preventDefault();
  const prompt = el("prompt").value.trim();
  if (!prompt || el("clear").disabled) return;
  const send = el("compose").querySelector("button");
  send.disabled = el("clear").disabled = true;
  el("prompt").value = "";
  display("You", prompt);
  const pending = display("AEGIS", "Waiting for a local reply…");
  try {
    const {kind, message} = await post("/chat", {prompt, history: historyTurns});
    display(kind === "model" ? "Local model · unverified text" : "Capabilities", message);
    historyTurns.push({prompt, message});
    if (historyTurns.length > 2) historyTurns.shift();
  } catch (error) {
    display("Unavailable", error.message);
  } finally {
    pending.remove();
    send.disabled = el("clear").disabled = false;
    el("prompt").focus();
  }
};

function studioForm(form, output, submit) {
  el(form).onsubmit = async event => {
    event.preventDefault();
    const button = el(form).querySelector("button");
    button.disabled = true;
    el(output).textContent = "Working locally…";
    try {
      el(output).textContent = await submit();
    } catch (error) {
      el(output).textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
}

studioForm("reader", "extracted", async () => {
  const result = await post("/studio/read", {filename: el("filename").value});
  return [result.notice, result.text].filter(Boolean).join("\n\n");
});
studioForm("writer", "saved", async () => {
  const source_id = el("source").value.trim(), quote = el("quote").value.trim();
  const result = await post("/studio/create", {
    title: el("title").value, body: el("body").value, format: el("format").value,
    evidence: source_id || quote ? {source_id, quote} : null
  });
  el("filename").value = result.filename.endsWith(".pdf") ? result.filename : el("filename").value;
  return "Saved in workspace: " + result.filename;
});
