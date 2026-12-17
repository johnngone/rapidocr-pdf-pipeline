const $ = (s) => document.querySelector(s),
  id = document.body.dataset.job,
  ns = "http://www.w3.org/2000/svg";
let job,
  angle = 0,
  profiles,
  selected = 1,
  available = [];
const records = new Map(),
  pending = new Map();
async function api(path, body) {
  let r = await fetch(
    path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  let j = await r.json();
  if (!r.ok)
    throw Error(
      typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail),
    );
  return j;
}
function svgEl(tag, attrs = {}, text) {
  let n = document.createElementNS(ns, tag);
  for (let [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (text !== undefined) n.textContent = text;
  return n;
}
function canvas(size, pane) {
  let [w, h] = size,
    rot = angle % 180 !== 0;
  let s = svgEl("svg", {
    viewBox: `0 0 ${rot ? h : w} ${rot ? w : h}`,
    width: Math.max(200, pane.clientWidth - 2) * Number($("#zoom").value),
  });
  let t =
    angle === 90
      ? `translate(${h} 0) rotate(90)`
      : angle === 180
        ? `translate(${w} ${h}) rotate(180)`
        : angle === 270
          ? `translate(0 ${w}) rotate(270)`
          : "";
  let g = svgEl("g", { transform: t });
  s.append(g);
  pane.style.aspectRatio = "";
  pane.replaceChildren(s);
  return g;
}
function render(record, number) {
  let src = canvas(record.source_size_pt, $(`#source-page-${number}`)),
    out = canvas(record.size_pt, $(`#text-page-${number}`));
  const image = {
    href: `/api/jobs/${id}/pages/${number}/source.png`,
    width: record.source_size_pt[0],
    height: record.source_size_pt[1],
    preserveAspectRatio: "none",
  };
  src.append(svgEl("image", image));
  if ($("#overlay").checked) {
    let m = record.source_to_output;
    let g = svgEl("g", {
      opacity: 0.28,
      transform: `matrix(${m[0][0]} ${m[1][0]} ${m[0][1]} ${m[1][1]} ${m[0][2]} ${m[1][2]})`,
    });
    g.append(svgEl("image", image));
    out.append(g);
  }
  for (const line of record.lines) {
    let q = line.quad,
      top = Math.hypot(q[1][0] - q[0][0], q[1][1] - q[0][1]),
      height = Math.hypot(q[3][0] - q[0][0], q[3][1] - q[0][1]);
    if (top < 0.1 || height < 0.1) continue;
    let u = [(q[1][0] - q[0][0]) / top, (q[1][1] - q[0][1]) / top],
      v = [(q[3][0] - q[0][0]) / height, (q[3][1] - q[0][1]) / height];
    const unresolvedFlip = line.orientation_original?.flipped && !line.orientation_changed;
    const alternate = line.orientation_alternate;
    let text = svgEl(
      "text",
      {
        transform: `matrix(${u[0]} ${u[1]} ${v[0]} ${v[1]} ${q[0][0]} ${q[0][1]})`,
        x: 0,
        y: height * 0.82,
        "font-family": "sans-serif",
        "font-size": height,
        lengthAdjust: "spacingAndGlyphs",
        fill: line.origin === "native" ? "#124f75" : "#151a1e",
      },
      line.text,
    );
    out.append(text);
    let fittedWidth = top;
    const naturalWidth = unresolvedFlip ? text.getComputedTextLength() : 0;
    if (naturalWidth > 0) fittedWidth = Math.min(fittedWidth, naturalWidth * 2);
    if (line.warning && line.origin === "ocr") {
      fittedWidth = Math.min(fittedWidth, height * Math.max(line.text.trim().length, 1) * 1.2);
    }
    text.setAttribute("textLength", fittedWidth);
    const note = alternate
      ? ` · Possible orientation error. Alternate (${Math.round(alternate.confidence * 100)}%): ${alternate.text}`
      : fittedWidth < top && unresolvedFlip
        ? " · Uncertain orientation. Preview stretching limited."
        : "";
    text.append(
      svgEl(
        "title",
        {},
        `${line.origin} · ${line.confidence == null ? "native" : Math.round(line.confidence * 100) + "%"}${line.warning ? " - " + line.warning : ""}${note}`,
      ),
    );
    if ($("#boxes").checked) {
      out.append(
        svgEl("polygon", {
          points: q.map((p) => p.join(",")).join(" "),
          fill: "none",
          stroke: "#d04b35",
          "stroke-width": 0.5,
        }),
      );
      let sq = line.source_quad || q;
      src.append(
        svgEl("polygon", {
          points: sq.map((p) => p.join(",")).join(" "),
          fill: "none",
          stroke: "#d04b35",
          "stroke-width": 0.5,
        }),
      );
    }
  }
}
function select(number) {
  selected = number;
  $("#page").value = number;
  const record = records.get(number);
  $("#page-text").textContent = record
    ? record.lines.map((l) => l.text).join("\n")
    : "";
  $("#page-info").textContent = record
    ? `Page ${number} \u00b7 ${record.lines.length} lines \u00b7 ${record.deskew_angle.toFixed(2)}\u00b0 deskew`
    : `Page ${number}`;
}
function renderAll() {
  for (const [number, record] of records) render(record, number);
}
async function loadPage(number) {
  if (records.has(number)) return;
  if (pending.has(number)) return pending.get(number);
  const request = (async () => {
    try {
      const record = await api(`/api/jobs/${id}/pages/${number}`);
      records.set(number, record);
      render(record, number);
      if (number === selected) select(number);
    } catch (e) {
      $("#notice").textContent = `Page ${number}: ${e.message}`;
    }
  })();
  pending.set(number, request);
  await request;
  pending.delete(number);
}
async function jump() {
  const wanted = Number($("#page").value) || available[0];
  const number = available.reduce(
    (best, n) => (Math.abs(n - wanted) < Math.abs(best - wanted) ? n : best),
    available[0],
  );
  await loadPage(number);
  const side = $("#source-side").offsetWidth ? "source" : "text";
  $(`#${side}-page-${number}`).parentElement.scrollIntoView({ block: "start" });
  select(number);
}
function continuousPages() {
  for (const side of ["source", "text"]) {
    const pane = $(`#${side}-pane`);
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries)
          if (entry.isIntersecting) loadPage(Number(entry.target.dataset.page));
      },
      { rootMargin: "600px 0px" },
    );
    for (const number of available) {
      const page = document.createElement("div"),
        title = document.createElement("p"),
        content = document.createElement("div");
      page.className = "review-page";
      page.dataset.page = number;
      title.textContent = `Page ${number}`;
      content.id = `${side}-page-${number}`;
      const size = records.get(available[0])[
        side === "source" ? "source_size_pt" : "size_pt"
      ];
      content.style.aspectRatio = `${size[0]} / ${size[1]}`;
      page.append(title, content);
      pane.append(page);
      observer.observe(page);
    }
  }
}
async function boot() {
  job = await api("/api/jobs/" + id);
  profiles = await api("/api/profiles");
  $("#page").max = job.total_pages;
  $("#total").textContent = "/ " + job.total_pages;
  for (let [k, p] of Object.entries(profiles)) {
    let o = document.createElement("option");
    o.value = k;
    o.textContent = p.name;
    $("#preview-profile").append(o);
  }
  $("#preview-profile").value = job.profile_id;
  $("#page").onchange = jump;
  for (const s of ["zoom", "boxes", "overlay"]) $("#" + s).onchange = renderAll;
  $("#rotate").onclick = () => {
    angle = (angle + 90) % 360;
    renderAll();
  };
  window.addEventListener(
    "scroll",
    () => {
      const side = $("#source-side").offsetWidth ? "source" : "text";
      const pages = Array.from($(`#${side}-pane`).children);
      const current = pages.find(
        (page) => page.getBoundingClientRect().bottom > innerHeight / 2,
      );
      if (current) select(Number(current.dataset.page));
    },
    { passive: true },
  );
  for (const b of document.querySelectorAll("[data-pane]"))
    b.onclick = () => {
      for (const p of document.querySelectorAll(".review-side"))
        p.classList.toggle("selected", p.id === b.dataset.pane);
      renderAll();
    };
  window.addEventListener("resize", renderAll);
  $("#preview").onclick = async () => {
    let b = $("#preview");
    b.disabled = true;
    $("#preview-info").textContent = "Rendering selected page…";
    try {
      let p = await api(`/api/jobs/${id}/preview`, {
        page: Number($("#page").value),
        profile: profiles[$("#preview-profile").value],
      });
      $("#preview-info").textContent =
        `${p.angle.toFixed(2)}° · ${(p.bytes / 1024).toFixed(0)} KiB`;
      let root = $("#preview-images");
      root.replaceChildren();
      for (const [label, url] of [
        ["Before", p.before],
        ["After", p.after],
        ["OCR working image", p.working],
      ]) {
        if (!url) continue;
        let div = document.createElement("div"),
          title = document.createElement("p"),
          img = document.createElement("img");
        title.textContent = label;
        img.src = url;
        img.alt = label;
        div.append(title, img);
        root.append(div);
      }
      let a = document.createElement("a");
      a.href = p.pdf;
      a.textContent = "Download preview PDF";
      root.append(a);
    } catch (e) {
      $("#preview-info").textContent = e.message;
    } finally {
      b.disabled = false;
    }
  };
  if (!job.completed_pages) throw Error("No completed pages available yet.");
  available =
    job.completed_page_numbers ||
    Array.from({ length: job.completed_pages }, (_, i) => i + 1);
  selected = available[0];
  records.set(selected, await api(`/api/jobs/${id}/pages/${selected}`));
  continuousPages();
  renderAll();
  select(selected);
}
boot().catch((e) => ($("#notice").textContent = e.message));
