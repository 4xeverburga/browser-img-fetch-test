// Fetches every image at once with fetch(), like the CMS loader, and records
// per-image timings, Resource Timing entries and main-thread cost.
// Called from Playwright: await page.evaluate(opts => runImages(opts), opts)

window.runImages = async ({ urls, render, timeoutMs }) => {
  // main-thread probes
  const longtasks = [];
  new PerformanceObserver((list) => {
    for (const e of list.getEntries()) longtasks.push({ start: e.startTime, dur: e.duration });
  }).observe({ type: "longtask" });
  const frameGaps = [];
  let lastFrame = performance.now(), probing = true;
  const tick = (t) => { frameGaps.push(t - lastFrame); lastFrame = t; if (probing) requestAnimationFrame(tick); };
  requestAnimationFrame(tick);

  performance.setResourceTimingBufferSize(10000);
  performance.clearResourceTimings();
  // one fixed slot per image, in request order, so where an image appears shows
  // which request finished (appending on arrival would always fill left to right)
  const grid = document.getElementById("grid");
  grid.replaceChildren(...urls.map(() => Object.assign(document.createElement("div"), { className: "slot" })));
  const slots = grid.children;
  const per = urls.map((url) => ({ url, ok: false }));
  const t0 = performance.now();

  const one = async (url, i) => {
    const r = per[i];
    r.start = performance.now() - t0;
    try {
      const res = await fetch(url, { mode: "cors", cache: "no-store" });
      r.status = res.status;
      const blob = await res.blob();
      r.bytes = blob.size;
      r.fetched = performance.now() - t0;
      if (render) {
        const img = new Image();
        img.src = URL.createObjectURL(blob);
        await img.decode().catch((e) => { r.decodeError = String(e); });
        slots[i].appendChild(img);
      }
      r.done = performance.now() - t0;
      r.ok = res.ok;
    } catch (e) {
      r.error = String(e);
    }
  };

  let timedOut = false;
  await Promise.race([
    Promise.all(urls.map(one)),
    new Promise((res) => setTimeout(() => { timedOut = true; res(); }, timeoutMs)),
  ]);
  // let the last frames paint so rendering cost is counted
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  probing = false;

  const rel = (x) => (x > 0 ? x - t0 : null);
  const timings = performance.getEntriesByType("resource")
    .filter((e) => urls.includes(e.name))
    .map((e) => ({
      url: e.name,
      proto: e.nextHopProtocol,
      startTime: rel(e.startTime),
      connectStart: rel(e.connectStart),
      secureConnectionStart: rel(e.secureConnectionStart),
      connectEnd: rel(e.connectEnd),
      requestStart: rel(e.requestStart),
      responseStart: rel(e.responseStart),
      responseEnd: rel(e.responseEnd),
      transferSize: e.transferSize,
      encodedBodySize: e.encodedBodySize,
    }));

  return {
    t0Epoch: performance.timeOrigin + t0,  // lets recordings line up frames with image timings
    timedOut,
    totalMs: Math.max(...per.map((p) => p.done ?? 0)),
    per,
    timings,
    longtasks,
    frameGaps: { count: frameGaps.length, max: Math.max(...frameGaps), over50: frameGaps.filter((g) => g > 50).length,
                 blockedMs: frameGaps.filter((g) => g > 50).reduce((a, g) => a + g - 16.7, 0) },
  };
};
