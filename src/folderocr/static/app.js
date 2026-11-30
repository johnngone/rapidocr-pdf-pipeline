const $ = (s) => document.querySelector(s);
let state,
  profileID,
  refreshing = false;
async function api(url, method = "GET", body) {
  const r = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) {
    let j = await r.json().catch(() => ({ detail: r.statusText }));
    throw Error(
      typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail),
    );
  }
  return r.json();
}
function notice(s) {
  $("#notice").textContent = s;
}
function el(tag, text, cls) {
  let n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
function options(select, values, current) {
  select.replaceChildren();
  for (const [v, t] of Object.entries(values)) {
    let o = el("option", t);
    o.value = v;
    select.append(o);
  }
  select.value = current;
}
const choices = {
  model: ["small", "medium"],
  detection_limit: ["min", "max"],
  existing_text: {
    replace: "Replace invisible OCR",
    skip: "Skip text-containing pages",
    rebuild: "Rebuild pages as images",
  },
  image_mode: {
    preserve: "Preserve images",
    lossless: "Lossless optimization",
    custom: "Custom",
  },
  color: {
    preserve: "Preserve color",
    rgb: "RGB",
    gray8: "8-bit grayscale",
    gray4: "16-shade grayscale",
    palette16: "16-color palette",
    palette256: "256-color palette",
    bilevel: "1-bit black-and-white",
  },
  codec: { auto: "Auto", flate: "Flate", jpeg: "JPEG", g4: "CCITT Group 4" },
  jpeg_subsampling: ["444", "422", "420"],
  deskew: {
    off: "Off",
    ocr: "OCR working image only",
    output: "OCR plus output page",
  },
  device: ["auto", "cpu", "gpu"],
};
const labels = {
  ocr_dpi: "OCR resolution (DPI)",
  detection_size: "Detection resolution (pixels)",
  recognition_max_side: "OCR working image maximum side",
  confidence: "Minimum confidence",
  orientation: "Classify line orientation",
  existing_text: "Existing text",
  image_mode: "Image processing",
  output_dpi: "Maximum output DPI (blank = unchanged)",
  jpeg_subsampling: "JPEG color subsampling",
  gray4: "16-shade grayscale",
  deskew_angle: "Manual angle, ±5° (blank = automatic)",
  cpu_threads: "CPU threads per worker",
  concurrency: "Concurrent documents",
  gpu_concurrency: "Concurrent GPU documents",
  gpu_device: "GPU device index",
  recognition_batch: "Recognition batch size",
  gpu_memory_mb: "ONNX arena budget (MiB)",
  stable_seconds: "File stability delay (seconds)",
  reconcile_seconds: "Folder reconciliation (seconds)",
  max_upload_mb: "Upload limit per file (MiB)",
  image_dpi: "Fallback image DPI",
  minimum_free_mb: "Minimum free disk space (MiB)",
};
function formFields(target, obj) {
  target.replaceChildren();
  for (const [key, val] of Object.entries(obj)) {
    if (key === "resources") continue;
    const label = el(
      "label",
      labels[key] ||
        key.replaceAll("_", " ").replace(/^./, (x) => x.toUpperCase()),
    );
    let input;
    if (choices[key]) {
      input = el("select");
      const c = choices[key];
      options(
        input,
        Array.isArray(c) ? Object.fromEntries(c.map((x) => [x, x])) : c,
        val,
      );
    } else {
      input = el("input");
      input.type =
        typeof val === "boolean"
          ? "checkbox"
          : typeof val === "number" ||
              ["output_dpi", "deskew_angle"].includes(key)
            ? "number"
            : "text";
      input.step = "any";
      if (input.type === "checkbox") input.checked = val;
      else input.value = val ?? "";
    }
    input.name = key;
    input.dataset.kind = val === null ? "nullable" : typeof val;
    label.append(input);
    target.append(label);
  }
}
function readFields(target, base) {
  const obj = { ...base };
  for (const i of target.querySelectorAll("[name]"))
    obj[i.name] =
      i.type === "checkbox"
        ? i.checked
        : i.dataset.kind === "number"
          ? Number(i.value)
          : i.dataset.kind === "nullable"
            ? i.value === ""
              ? null
              : Number(i.value)
            : i.value;
  return obj;
}
function profilesInto(select, current) {
  options(
    select,
    Object.fromEntries(
      Object.entries(state.profiles).map(([k, v]) => [k, v.name]),
    ),
    current || state.settings.default_profile,
  );
}
function compatibility() {
  let f = $("#profile-fields");
  let mode = f.querySelector("[name=image_mode]").value;
  for (const key of [
    "color",
    "codec",
    "output_dpi",
    "jpeg_quality",
    "jpeg_subsampling",
    "flate_level",
    "dither",
    "threshold",
  ])
    f.querySelector(`[name=${key}]`).disabled = mode !== "custom";
  let codec = f.querySelector("[name=codec]"),
    color = f.querySelector("[name=color]").value;
  for (const o of codec.options)
    o.disabled =
      (o.value === "jpeg" &&
        ["gray4", "palette16", "palette256", "bilevel"].includes(color)) ||
      (o.value === "g4" && color !== "bilevel");
  if (codec.selectedOptions[0].disabled) codec.value = "auto";
}
function loadProfile() {
  profileID = $("#profile-picker").value;
  formFields($("#profile-fields"), state.profiles[profileID]);
  $("#profile-fields").onchange = compatibility;
  compatibility();
}
function setupSettings() {
  formFields($("#settings-fields"), state.settings);
  let def = $("#settings-fields [name=default_profile]"),
    sel = el("select");
  sel.name = def.name;
  sel.dataset.kind = "string";
  def.replaceWith(sel);
  profilesInto(sel);
  formFields($("#resource-fields"), state.settings.resources);
  profilesInto($("#profile-picker"));
  loadProfile();
  $("#profile-picker").onchange = loadProfile;
  $("#settings-form").onsubmit = async (e) => {
    e.preventDefault();
    try {
      const v = readFields($("#settings-fields"), state.settings);
      v.resources = readFields($("#resource-fields"), state.settings.resources);
      state.settings = await api("/api/settings", "PUT", v);
      notice("Settings saved.");
    } catch (e) {
      notice(e.message);
    }
  };
  $("#profile-form").onsubmit = async (e) => {
    e.preventDefault();
    try {
      let p = readFields($("#profile-fields"), state.profiles[profileID]);
      if (p.image_mode !== "custom")
        Object.assign(p, {
          color: "preserve",
          codec: "auto",
          output_dpi: null,
        });
      await api("/api/profiles/" + profileID, "PUT", p);
      state.profiles[profileID] = p;
      notice("Profile saved.");
    } catch (e) {
      notice(e.message);
    }
  };
  $("#clone").onclick = async () => {
    const name = prompt("Name for the cloned profile");
    if (!name) return;
    const id = "profile-" + crypto.randomUUID().slice(0, 8);
    try {
      let p = readFields($("#profile-fields"), state.profiles[profileID]);
      p.name = name;
      if (p.image_mode !== "custom")
        Object.assign(p, {
          color: "preserve",
          codec: "auto",
          output_dpi: null,
        });
      await api("/api/profiles/" + id, "PUT", p);
      state.profiles[id] = p;
      profilesInto($("#profile-picker"), id);
      loadProfile();
      notice("Cloned profile saved.");
    } catch (e) {
      notice(e.message);
    }
  };
  $("#import").onchange = async (e) => {
    try {
      await api(
        "/api/config/import",
        "POST",
        JSON.parse(await e.target.files[0].text()),
      );
      location.reload();
    } catch (e) {
      notice(e.message);
    }
  };
}
function time(s) {
  return s >= 60
    ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`
    : `${Math.round(s)}s`;
}
function renderJobs(jobs) {
  let root = $("#jobs");
  root.replaceChildren();
  if (!jobs.length) {
    root.append(el("p", "No documents in this view.", "muted"));
    return;
  }
  for (const j of jobs) {
    let card = el("article", undefined, "job"),
      head = el("div", undefined, "job-head");
    head.append(el("h2", j.relative), el("span", j.state, "badge " + j.state));
    card.append(head);
    let elapsed = j.elapsed || 0;
    if (
      j.started &&
      !["completed", "failed", "cancelled", "superseded"].includes(j.state)
    )
      elapsed = Math.max(elapsed, Date.now() / 1000 - j.started);
    let rate =
      j.completed_pages && elapsed ? (j.completed_pages / elapsed) * 60 : 0;
    let eta =
      j.completed_pages >= 3 && rate && j.total_pages > j.completed_pages
        ? ` · ETA ${time(((j.total_pages - j.completed_pages) / rate) * 60)}`
        : "";
    card.append(
      el(
        "p",
        `${j.stage} · ${j.completed_pages}/${j.total_pages || "?"} pages · ${time(elapsed)}${rate ? ` · ${rate.toFixed(1)} pages/min` : ""}${eta}`,
      ),
    );
    let p = el("progress");
    p.max = j.total_pages || 1;
    p.value = j.completed_pages;
    card.append(
      p,
      el(
        "div",
        `${j.profile.name} · requested ${j.resources.device}, actual ${j.actual_device || "pending"} · ${j.resources.cpu_threads} CPU threads` + (j.runtime?.providers ? ` · ${[...new Set(j.runtime.providers.flat())].join(', ')}` : ''),
        "muted",
      ),
    );
    if (j.fallback_reason)
      card.append(el("div", "CPU fallback: " + j.fallback_reason, "warning"));
    for (const w of j.warnings || []) card.append(el("div", w, "warning"));
    if (j.error) card.append(el("div", j.error, "error"));
    let actions = el("div", undefined, "actions");
    function button(text, fn) {
      let b = el("button", text);
      b.onclick = async () => {
        b.disabled = true;
        try {
          await fn();
          await refresh();
        } catch (e) {
          notice(e.message);
        } finally {
          b.disabled = false;
        }
      };
      actions.append(b);
    }
    if (
      ![
        "completed",
        "failed",
        "cancelled",
        "superseded",
        "publishing",
        "archiving",
      ].includes(j.state)
    )
      button("Cancel", () => api(`/api/jobs/${j.id}/cancel`, "POST"));
    if (["failed", "cancelled"].includes(j.state))
      button("Retry", () => api(`/api/jobs/${j.id}/retry`, "POST"));
    if (j.state === "completed")
      button("Reprocess", () =>
        api(`/api/jobs/${j.id}/reprocess`, "POST", {
          profile: state.settings.default_profile,
        }),
      );
    if (j.completed_pages) {
      let a = el("a", "Review");
      a.href = "/review/" + j.id;
      actions.append(a);
    }
    if (j.state === "completed")
      for (const [kind, label] of Object.entries({
        pdf: "Searchable PDF",
        text: "Text",
        json: "Coordinates",
        original: "Original",
      })) {
        let a = el("a", label);
        a.href = `/api/jobs/${j.id}/download/${kind}`;
        actions.append(a);
      }
    button("Details", async () => {
      $("#detail-text").textContent = JSON.stringify(
        await api("/api/jobs/" + j.id),
        null,
        2,
      );
      $("#log-link").href = `/api/jobs/${j.id}/log`;
      $("#details").showModal();
    });
    card.append(actions);
    root.append(card);
  }
}
async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    let s = await api("/api/status");
    if (!state) state = s;
    else {
      state.settings = s.settings;
      state.health = s.health;
      state.metrics = s.metrics;
    }
    let m = s.metrics;
    $("#metrics").textContent =
      `Application CPU ${m.cpu_percent}% · RAM ${m.memory_mb} MiB · GPU: ${m.gpu_self_test.message}` +
      (m.gpu.devices || [])
        .map(
          (d) =>
            ` · device ${d.id}: ${d.utilization}%, ${d.memory_used_mb}/${d.memory_total_mb} MiB`,
        )
        .join("");
    if ($("#pause"))
      $("#pause").textContent = s.settings.paused
        ? "Resume queue"
        : "Pause queue";
    if ($("#health"))
      $("#health").textContent = JSON.stringify(
        { paths: s.paths, ...s.health },
        null,
        2,
      );
    if ($("#jobs"))
      renderJobs(
        await api(
          "/api/jobs?history=" + (document.body.dataset.view === "history"),
        ),
      );
  } catch (e) {
    notice(e.message);
  } finally {
    refreshing = false;
  }
}
async function boot() {
  await refresh();
  if (!state) return;
  if ($("#settings-form")) setupSettings();
  if ($("#pause"))
    $("#pause").onclick = async () => {
      try {
        await api("/api/settings", "PUT", {
          ...state.settings,
          paused: !state.settings.paused,
        });
        refresh();
      } catch (e) {
        notice(e.message);
      }
    };
  if ($("#upload")) {
    profilesInto($("#upload-profile"));
    $("#upload").onsubmit = (e) => {
      e.preventDefault();
      const data = new FormData();
      data.append("profile", $("#upload-profile").value);
      for (const f of $("#files").files) data.append("files", f);
      let x = new XMLHttpRequest();
      x.open("POST", "/api/upload");
      $("#upload button").disabled = true;
      $("#upload-progress").hidden = false;
      x.upload.onprogress = (e) => {
        if (e.lengthComputable)
          $("#upload-progress").value = (e.loaded / e.total) * 100;
        $("#upload-message").textContent = "Uploading…";
      };
      x.onload = () => {
        try {
          let r = JSON.parse(x.responseText);
          if (x.status !== 200) throw Error(JSON.stringify(r));
          $("#upload-message").textContent =
            `${r.jobs.length} queued` +
            (r.errors.length
              ? " · " + r.errors.map((x) => x.name + ": " + x.error).join("; ")
              : "");
          $("#files").value = "";
        } catch (e) {
          notice(e.message);
        }
        $("#upload button").disabled = false;
        refresh();
      };
      x.onerror = () => {
        notice("Upload interrupted. Retry the upload.");
        $("#upload button").disabled = false;
      };
      x.send(data);
    };
  }
  const events = new EventSource("/api/events");
  events.onopen = () => ($("#connection").textContent = "Live");
  events.onerror = () => ($("#connection").textContent = "Reconnecting…");
  events.addEventListener("refresh", refresh);
  setInterval(refresh, 5000);
}
boot();
