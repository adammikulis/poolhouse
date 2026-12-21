// On the linked computer's pages only: their fetch() to their own origin goes through the phone's signed, pinned connection
// (the plugin's `request`), streamed back as it arrives. Any other address is fetched as the webview would.
(function () {
  if (location.hostname !== "computer.localhost" || window.__poolhousePhoneFetch) return;
  window.__poolhousePhoneFetch = true;
  window.poolhousePhone = { home: () => location.assign("http://tauri.localhost/") };
  const own = window.fetch.bind(window);
  const encode = (bytes) => {
    let text = "";
    for (let at = 0; at < bytes.length; at += 0x8000) text += String.fromCharCode.apply(null, bytes.subarray(at, at + 0x8000));
    return btoa(text);
  };
  const decode = (text) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
  let next = 0;
  window.fetch = async function (input, init) {
    const request = new Request(input, init);
    const url = new URL(request.url);
    if (url.origin !== location.origin) return own(input, init);
    const tauri = window.__TAURI__.core, id = `f${++next}`;
    const cancel = () => tauri.invoke("plugin:poolhouse-phone|cancel", { id }).catch(() => {});
    const body = request.method === "GET" || request.method === "HEAD" ? "" : encode(new Uint8Array(await request.arrayBuffer()));
    const headers = {};
    request.headers.forEach((value, name) => { headers[name] = value; });
    let sink;
    const stream = new ReadableStream({ start(controller) { sink = controller; }, cancel });
    const channel = new tauri.Channel();
    channel.onmessage = (part) => {
      try {
        if (part.data) sink.enqueue(decode(part.data));
        if (part.error) sink.error(new TypeError(part.error));
        else if (part.end) sink.close();
      } catch { /* the reader already went away */ }
    };
    const signal = init?.signal || (input instanceof Request ? input.signal : null);
    if (signal?.aborted) throw signal.reason;
    signal?.addEventListener("abort", () => { cancel(); try { sink.error(signal.reason); } catch { /* closed */ } }, { once: true });
    let head;
    try {
      head = await tauri.invoke("plugin:poolhouse-phone|request", { id, method: request.method, path: url.pathname + url.search, headers, body, channel });
    } catch (error) {
      throw new TypeError(String(error?.message || error || "The computer could not be reached."));
    }
    const empty = request.method === "HEAD" || [101, 204, 205, 304].includes(head.status);
    return new Response(empty ? null : stream, { status: head.status, headers: head.headers });
  };
})();
