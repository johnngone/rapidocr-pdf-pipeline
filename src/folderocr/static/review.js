const $ = (s) => document.querySelector(s),
  id = document.body.dataset.job,
  ns = "http://www.w3.org/2000/svg";
let job,
  record,
  angle = 0,
  profiles,
  loading = 0;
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
  pane.replaceChildren(s);
  return g;
}
function render() {
  if (!record) return;
  let src = canvas(record.source_size_pt, $("#source-pane")),
    out = canvas(record.size_pt, $("#text-pane"));
  const image = {
    href: `/api/jobs/${id}/pages/${$("#page").value}/source.png`,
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
    let text = svgEl(
      "text",
      {
        transform: `matrix(${u[0]} ${u[1]} ${v[0]} ${v[1]} ${q[0][0]} ${q[0][1]})`,
        x: 0,
        y: height * 0.82,
        "font-family": "Arial, sans-serif",
        "font-size": height,
        textLength: top,
        lengthAdjust: "spacingAndGlyphs",
        fill: line.origin === "native" ? "#124f75" : "#151a1e",
      },
      line.text,
    );
    text.append(
      svgEl(
        "title",
        {},
        `${line.origin} · ${line.confidence == null ? "native" : Math.round(line.confidence * 100) + "%"}`,
      ),
    );
    out.append(text);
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
  $("#page-text").textContent = record.lines.map((l) => l.text).join("\n");
  $("#page-info").textContent =
    `${record.lines.length} lines · ${record.deskew_angle.toFixed(2)}° deskew`;
}
async function load() {
  let token = ++loading;
  let n = Math.max(1, Math.min(job.total_pages, Number($("#page").value) || 1));
  $("#page").value = n;
  try {
    let r = await api(`/api/jobs/${id}/pages/${n}`);
    if (token !== loading) return;
    record = r;
    $("#notice").textContent = "";
    render();
    for (const p of document.querySelectorAll(".pane")) p.scrollTop = 0;
  } catch (e) {
    $("#notice").textContent = e.message;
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
  $("#previous").onclick = () => {
    $("#page").value = Number($("#page").value) - 1;
    load();
  };
  $("#next").onclick = () => {
    $("#page").value = Number($("#page").value) + 1;
    load();
  };
  $("#page").onchange = load;
  for (const s of ["zoom", "boxes", "overlay"]) $("#" + s).onchange = render;
  $("#rotate").onclick = () => {
    angle = (angle + 90) % 360;
    render();
  };
  let scrolling = false;
  for (const [from, to] of [
    ["source-pane", "text-pane"],
    ["text-pane", "source-pane"],
  ])
    $("#" + from).onscroll = () => {
      if (scrolling || !$("#sync").checked) return;
      scrolling = true;
      let a = $("#" + from),
        b = $("#" + to);
      b.scrollTop =
        (a.scrollTop / Math.max(1, a.scrollHeight - a.clientHeight)) *
        (b.scrollHeight - b.clientHeight);
      b.scrollLeft =
        (a.scrollLeft / Math.max(1, a.scrollWidth - a.clientWidth)) *
        (b.scrollWidth - b.clientWidth);
      requestAnimationFrame(() => (scrolling = false));
    };
  for (const b of document.querySelectorAll("[data-pane]"))
    b.onclick = () => {
      for (const p of document.querySelectorAll(".review-side"))
        p.classList.toggle("selected", p.id === b.dataset.pane);
      render();
    };
  window.addEventListener("resize", render);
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
        `${p.angle.toFixed(2)}° · ${(p.bytes / 1024).toFixed(0)} KiB · ${p.scope}`;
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
  load();
}
boot().catch((e) => ($("#notice").textContent = e.message));
