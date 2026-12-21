// The phone's own page: link a computer (and open its pages), and the model on the phone. Everything is asked of the
// plugin `poolhouse-phone` (app/android/phone, PhonePlugin.kt).
(function () {
  const $ = (id) => document.getElementById(id);
  const core = () => window.__TAURI__.core;
  const ask = (command, args = {}) => core().invoke(`plugin:poolhouse-phone|${command}`, args);
  const say = (id, text, bad = false) => { $(id).textContent = text || ""; $(id).classList.toggle("bad", bad); };
  const COMPUTER = "http://computer.localhost/ui/";
  const size = (bytes) => `${(bytes / 1e9).toFixed(1)} GB`;

  async function refresh() {
    let state;
    try { state = await ask("state"); } catch (error) { say("computer-status", String(error), true); return; }
    $("linked").hidden = !state.linked;
    $("confirming").hidden = !state.pending;
    $("link-form").hidden = state.linked || !!state.pending;
    $("where").textContent = state.linked ? `Linked to ${state.computer}` : "This phone";
    if (state.linked) { $("linked-name").textContent = state.computer; $("linked-words").textContent = state.words; }
    if (state.pending) { $("confirm-name").textContent = state.pending.computer; $("confirm-words").textContent = state.pending.words; }
    if (state.offer) { $("address").value = state.offer.address || ""; $("code").value = state.offer.code || ""; }
    if (state.linked && !sessionStorage.getItem("opened") && !location.search.includes("stay")) {
      sessionStorage.setItem("opened", "1");
      location.assign(COMPUTER);
    }
  }

  $("link-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("link").disabled = true;
    say("computer-status", "Asking the computer…");
    try {
      const typed = $("address").value.trim();
      await ask("link", typed.startsWith("poolhouse://") ? { offer: typed } : { address: typed, code: $("code").value });
      say("computer-status", "");
    } catch (error) { say("computer-status", String(error), true); }
    $("link").disabled = false;
    refresh();
  });
  // The computer's code, read by the camera: a poolhouse://link address, which is linked like a typed one.
  let scanning = null;
  async function scan() {
    if (scanning) { scanning(); return; }
    if (!("BarcodeDetector" in window) || !navigator.mediaDevices?.getUserMedia) {
      say("computer-status", "This phone's browser engine cannot read codes. Type the address and code instead.", true);
      return;
    }
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } }); }
    catch { say("computer-status", "The camera was not allowed. Type the address and code instead, or allow the camera in Android's settings.", true); return; }
    const video = $("camera"), detector = new window.BarcodeDetector({ formats: ["qr_code"] });
    let open = true;
    scanning = () => { open = false; stream.getTracks().forEach((t) => t.stop()); video.hidden = true; $("scan").textContent = "Scan the code"; scanning = null; };
    video.srcObject = stream; video.hidden = false; $("scan").textContent = "Stop scanning";
    await video.play();
    say("computer-status", "Point the camera at the code the computer shows.");
    while (open) {
      const found = (await detector.detect(video).catch(() => [])).find((code) => code.rawValue.startsWith("poolhouse://link"));
      if (found) {
        scanning();
        $("address").value = found.rawValue;
        $("link-form").requestSubmit();
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
  }
  $("scan").onclick = scan;

  $("match").onclick = async () => { await ask("confirm", { keep: true }); say("computer-status", "Linked."); refresh(); };
  $("mismatch").onclick = async () => {
    await ask("confirm", { keep: false });
    say("computer-status", "Nothing was linked. Another device may have answered: show a new code on the computer.", true);
    refresh();
  };
  $("open").onclick = () => location.assign(COMPUTER);
  $("unlink").onclick = async () => {
    try { await ask("unlink"); say("computer-status", "Unlinked. The computer no longer accepts this phone."); }
    catch (error) { say("computer-status", String(error), true); }
    refresh();
  };

  let chosen = null, polling = null;
  async function models() {
    let list;
    try { list = await ask("models"); } catch (error) { $("room").textContent = String(error); return; }
    $("room").textContent = list.room;
    chosen = list.models.find((m) => m.chosen) || null;
    $("models").replaceChildren(...list.models.map((model) => {
      const row = document.createElement("div");
      row.className = "model";
      const title = document.createElement("strong");
      title.textContent = model.title + (model.chosen ? " · in use" : "");
      const about = document.createElement("p");
      about.className = "muted";
      about.textContent = `${model.about} ${size(model.bytes)}. ${model.verdict}`;
      row.append(title, about);
      if (model.download) {
        const track = document.createElement("div"), bar = document.createElement("span");
        track.className = "track"; bar.style.width = `${Math.round(100 * model.download.held / model.bytes)}%`;
        track.append(bar); row.append(track);
        if (model.download.failure) { const p = document.createElement("p"); p.className = "status bad"; p.textContent = model.download.failure; row.append(p); }
      }
      const actions = document.createElement("div");
      actions.className = "actions";
      const button = (text, command, primary) => {
        const b = document.createElement("button");
        b.type = "button"; b.textContent = text; if (primary) b.className = "primary";
        b.onclick = async () => { try { await ask(command, { id: model.id }); } catch (error) { about.textContent = String(error); } models(); };
        actions.append(b);
      };
      if (model.download?.running) button("Stop", "stop_download");
      else if (model.installed && !model.chosen) button("Use", "use_model", true);
      else if (!model.installed && model.downloadable) button(model.stored > 0 ? "Continue download" : `Download ${size(model.bytes)}`, "download", true);
      if (model.stored > 0 && !model.download?.running) button("Delete", "delete_model");
      row.append(actions);
      return row;
    }));
    $("chat").hidden = !chosen;
    if (chosen) $("chat-model").textContent = chosen.title;
    clearTimeout(polling);
    if (list.models.some((m) => m.download?.running)) polling = setTimeout(models, 1000);
  }

  const turns = [];
  function line(role, text) {
    const li = document.createElement("li");
    li.className = role; li.textContent = text;
    $("transcript").append(li);
    return li;
  }
  $("composer").addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = $("prompt").value.trim();
    if (!text || !chosen) return;
    $("prompt").value = "";
    turns.push({ role: "user", text });
    line("user", text);
    const reply = line("assistant", "");
    $("send").disabled = true; $("stop").hidden = false;
    say("chat-status", `Loading ${chosen.title}…`);
    const channel = new (core().Channel)();
    let written = "";
    channel.onmessage = (part) => {
      if (part.loaded) say("chat-status", `Answering on ${part.loaded}…`);
      if (part.text) { written += part.text; reply.textContent = written; }
    };
    try {
      const done = await ask("chat", { id: chosen.id, turns, channel });
      turns.push({ role: "assistant", text: written });
      const note = document.createElement("span"); note.className = "note"; note.textContent = done.note || "";
      reply.append(note);
      say("chat-status", "");
    } catch (error) {
      turns.pop(); reply.remove(); $("prompt").value = text;
      say("chat-status", String(error), true);
    }
    $("send").disabled = false; $("stop").hidden = true;
  });
  $("stop").onclick = () => ask("stop_chat").catch(() => {});

  document.addEventListener("visibilitychange", () => { if (!document.hidden) { refresh(); models(); } });
  refresh();
  models();
})();
