// A page's fetch() that the webview cannot make itself, sent through the app and streamed back as it arrives. On the linked
// computer's pages: everything to their own origin, over the phone's pinned, signed connection (the plugin's `request`). On the
// phone's own page: what it asks under /ui/, answered by the daemon on this phone (the app's `node_fetch`). Any other address is
// fetched as the webview would.
(function () {
  const own_page = location.hostname === "tauri.localhost";
  if (!(own_page || location.hostname === "computer.localhost") || window.__poolhousePhoneFetch) return;
  window.__poolhousePhoneFetch = true;
  if (!own_page) window.poolhousePhone = { home: () => location.assign("http://tauri.localhost/") };
  const [ASK, CANCEL, LOST] = own_page
    ? ["node_fetch", "node_cancel", "Poolhouse on this phone did not answer."]
    : ["plugin:poolhouse-phone|request", "plugin:poolhouse-phone|cancel", "The computer could not be reached."];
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
    if (url.origin !== location.origin || (own_page && !url.pathname.startsWith("/ui/"))) return own(input, init);
    const tauri = window.__TAURI__.core, id = `f${++next}`;
    const cancel = () => tauri.invoke(CANCEL, { id }).catch(() => {});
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
      head = await tauri.invoke(ASK, { id, method: request.method, path: url.pathname + url.search, headers, body, channel });
    } catch (error) {
      throw new TypeError(String(error?.message || error || LOST));
    }
    const empty = request.method === "HEAD" || [101, 204, 205, 304].includes(head.status);
    return new Response(empty ? null : stream, { status: head.status, headers: head.headers });
  };
})();
