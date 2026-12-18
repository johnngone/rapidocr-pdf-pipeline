const $ = (s) => document.querySelector(s);
const pendingActions = new Set();
let state,
  profileID,
  deleteTimer,
  deleteDeadline = 0,
  settingsWrite = Promise.resolve(),
  refreshing = false;
let namingTimer,
  namingRequest = 0;
async function api(url, method = "GET", body) {
  const r = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) {
    let j = await r.json().catch(() => ({ detail: r.statusText }));
    throw Error(
      typeof j.detail === "string"
        ? j.detail
        : Array.isArray(j.detail)
          ? j.detail
              .map(
                (error) =>
                  `${error.loc.filter((part) => part !== "body").join(".")}: ${error.msg}`,
              )
              .join("\n")
          : JSON.stringify(j.detail),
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
    if (typeof t === "object") {
      const group = el("optgroup");
      group.label = v;
      options(group, t);
      select.append(group);
      continue;
    }
    let o = el("option", t);
    o.value = v;
    select.append(o);
  }
  if (current !== undefined) select.value = current;
}
const choices = {
  management: {auto: "Auto", manual: "Manual worker limits"},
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
    preserve: "Preserve original",
    Color: {
      rgb: "RGB - 16,777,216 colors",
      palette256: "Palette - 256 colors",
      palette128: "Palette - 128 colors",
      palette64: "Palette - 64 colors",
      palette32: "Palette - 32 colors",
      palette16: "Palette - 16 colors",
    },
    Grayscale: {
      gray8: "Grayscale - 256 shades (8-bit)",
      gray4: "Grayscale - 16 shades (4-bit)",
      bilevel: "Black and white - 2 shades (1-bit)",
    },
  },
  codec: {
    auto: "Auto",
    flate: "Flate (lossless)",
    jpeg: "JPEG",
    jpeg2000: "JPEG 2000 (lossy)",
    g4: "CCITT Group 4",
  },
  jpeg_subsampling: ["444", "422", "420"],
  deskew: {
    off: "Off",
    ocr: "OCR working image only",
    output: "OCR plus output page",
  },
  device: ["auto", "cpu", "gpu"],
};
const labels = {
  management: "Resource management",
  ram_reserve_mb: "Minimum RAM headroom (MiB)",
  gpu_reserve_mb: "Minimum GPU headroom (MiB)",
  resource_retries: "Automatic resource retries",
  retry_delay_seconds: "Initial retry delay (seconds)",
  ocr_dpi: "OCR resolution (DPI)",
  detection_size: "Detection resolution (pixels)",
  recognition_max_side: "OCR working image maximum side",
  confidence: "Minimum confidence",
  orientation: "Classify line orientation",
  existing_text: "Existing text",
  image_mode: "Image processing",
  output_dpi: "Maximum output DPI",
  jpeg_subsampling: "JPEG color subsampling",
  jpeg_quality: "JPEG quality",
  jpeg2000_ratio: "JPEG 2000 compression ratio",
  deskew_angle: "Deskew angle (°)",
  cpu_threads: "CPU threads per OCR worker",
  ocr_workers: "OCR page workers",
  compression_workers: "Image compression workers",
  concurrency: "Active documents (total)",
  gpu_concurrency: "Active GPU documents (within total)",
  gpu_device: "GPU device index",
  recognition_batch: "Recognition batch size",
  gpu_memory_mb: "ONNX arena budget - Manual (MiB)",
  stable_seconds: "File stability delay (seconds)",
  reconcile_seconds: "Folder reconciliation (seconds)",
  max_upload_mb: "Upload limit per file (MiB)",
  image_dpi: "Fallback image DPI",
  minimum_free_mb: "Minimum free disk space (MiB)",
};
const help = {
  management: "Auto chooses worker counts from available CPU, RAM, container limits, GPU memory, and observed model memory. Manual uses the entered worker counts as ceilings. Both enforce memory headroom and queue work until capacity is available. Profiles and image quality remain unchanged.",
  ram_reserve_mb: "RAM kept available for the system and dashboard. The larger of this value and 10% of usable RAM is reserved. Higher = more protection and less processing capacity. Container memory limits are included.",
  gpu_reserve_mb: "GPU memory kept free. The larger of this value and 10% of device VRAM is reserved. Higher = more protection and fewer simultaneous GPU workers. Loaded model copies are included in admission reservations.",
  resource_retries: "Number of automatic retries after resource failures. Parallelism and recognition batch size are reduced between attempts. Auto execution may switch to CPU. After this limit the document stays paused in the queue until Resume; completed page checkpoints are kept.",
  retry_delay_seconds: "Initial cooldown after resource pressure. Each retry doubles this delay, up to five minutes. Work starts only when memory headroom is available. Higher = less retry activity while resources recover.",
  concurrency: "Maximum active documents in total, including CPU and GPU jobs. Each document can process multiple pages using the shared OCR and compression worker limits. Higher = more simultaneous documents, CPU and memory use; does not increase page worker limits.",
  gpu_concurrency: "Maximum active GPU documents within the total active document limit. Total 2 and GPU 1 allows at most two documents, with at most one using GPU. Does not choose the number of OCR page workers or GPUs. Applies when GPU execution is available. More GPU documents can retain more model copies in VRAM, even while page workers are waiting.",
  device: "Auto uses GPU after a successful self-test and falls back to CPU if unavailable. CPU uses CPU only. GPU requires working GPU execution and reports failure if unavailable.",
  gpu_device: "Zero-based GPU index: 0 is the first GPU. Used for GPU OCR; does not select how many GPUs to use.",
  recognition_batch: "Text-line crops recognized together per OCR worker. Higher may improve throughput but uses more memory; it does not increase page workers.",
  gpu_memory_mb: "ONNX Runtime GPU memory-arena budget per inference session. Auto management uses at least 2048 MiB; Manual management uses this value. Higher allows a larger arena; this is not a hard limit on total GPU memory. Multiple workers and model sessions use additional memory.",
  stable_seconds: "Wait until a file has stopped changing for this many seconds before queuing it. Higher = longer wait, with more protection against ingesting unfinished copies.",
  reconcile_seconds: "Interval between full input-folder scans to catch missed filesystem events. File events still detect new files immediately. Lower = quicker recovery from missed events, with more filesystem activity.",
  max_upload_mb: "Maximum size of each dashboard upload in MiB. Does not limit files copied directly into the input folder.",
  minimum_free_mb: "Minimum free disk space required for processing. Larger temporary-space checks may also apply based on input size.",
  paused: "Pause ingestion and starting new documents. Active documents continue processing.",
  ocr_workers:
    "Maximum active OCR page workers across all documents, from 1 to 16. Each process loads its own models and takes the next available page. Higher = potentially faster single documents, with more CPU and RAM use. Queued jobs keep their resource snapshot; the lowest active job limit applies.",
  compression_workers:
    "Maximum concurrent image encoders across all documents, from 1 to 16. Compresses unique image objects alongside OCR; shared images stay shared. Higher can speed JPEG 2000 but increases CPU and RAM use.",
  cpu_threads:
    "CPU inference threads per OCR worker. Approximate inference workload = OCR workers multiplied by threads; compression workers use additional CPU. More threads do not guarantee more speed. GPU workers also use CPU for page preparation.",
  model:
    "OCR model size. Small is faster and uses less memory; Medium may recognize difficult text better but needs more time and memory.",
  ocr_dpi:
    "Resolution used to render pages for OCR. Higher = more detail, processing time and memory, up to the working-image limits. Does not change preserved output images.",
  image_dpi:
    "Assumed resolution for image uploads with missing or invalid DPI metadata. Higher = a smaller physical page size, not more image detail. Blank = use the global fallback.",
  detection_size:
    "Pixel size used by the text detector with Detection limit. Higher = potentially more detail, processing time and memory. Does not control output compression.",
  detection_limit:
    "Min enlarges the detector image if its shorter side is below Detection resolution. Max shrinks it if its longer side exceeds that resolution. Max is useful for limiting detector workload.",
  recognition_max_side:
    "Maximum side length of the OCR working image before detection and recognition. Higher = less reduction of large pages, potentially better small text, and more time and memory.",
  confidence:
    "Minimum OCR confidence from 0 to 1. Higher = fewer uncertain results, but more faint or difficult labels may be omitted. Not a guarantee of accuracy.",
  orientation:
    "Classify text-line direction to help recognize upside-down text. Can improve oriented labels, with extra processing time.",
  existing_text:
    "Replace removes old invisible OCR while retaining visible text and vectors. Skip leaves pages containing text untouched. Rebuild rasterizes pages, replacing native text and vectors with an image.",
  image_mode:
    "Preserve retains original image streams. Lossless optimizes without changing decoded pixels. Custom enables color conversion, downsampling and codec controls; these can change the image.",
  color:
    "Output image color and bit depth. RGB supports up to 16,777,216 colors; palettes limit the image to the selected number of colors. Grayscale offers 256 or 16 shades; black and white offers 2. Fewer colors do not guarantee smaller files. For scanned paper, JPEG can be smaller than palette + Flate. JPEG 2000 stores 16-shade grayscale as a true 4-bit channel. Standard JPEG uses an 8-bit grayscale channel. Reduced-color palettes expand to RGB with either JPEG codec, and lossy encoding can introduce additional colors. Color reduction changes pixels even with a lossless codec.",
  codec:
    "Image encoding. JPEG and JPEG 2000 are lossy; Flate is lossless; Group 4 is lossless for 1-bit black-and-white. Auto selects Group 4 for black-and-white and Flate otherwise. File size depends on the image.",
  output_dpi:
    "Maximum output image resolution. Lower = fewer pixels and usually smaller files, with less detail. Images are not upsampled. Blank = keep resolution. OCR always reads the original-quality source, independently of output compression.",
  jpeg_quality:
    "JPEG quality from 1 to 100. Lower = more compression and smaller files, but more visible artifacts. Higher = better quality and usually larger files. Only affects JPEG output. Try 60 for a starting point or 30 for stronger compression; inspect fine text in preview.",
  jpeg2000_ratio:
    "User-defined ratio from 1 to 200, including decimals. Higher = stronger compression, smaller images and less detail. 120 is a less aggressive reference; 200 gave the smallest tested color scans. The ratio is relative to uncompressed pixels at the selected bit depth. For a similar size target, use about half the 8-bit grayscale ratio with 4-bit grayscale. This is always lossy, even at 1. JPEG quality and subsampling do not apply. Preview faint text and thin lines before saving.",
  jpeg_subsampling:
    "JPEG color detail: 444 keeps full detail; 422 reduces it; 420 reduces it further. More reduction usually = smaller files, but colored text and lines may blur. No benefit for grayscale.",
  flate_level:
    "Lossless compression effort from 1 to 9. Higher = more compression effort and often smaller files, but slower encoding. Decoded pixels stay the same. Only affects Flate output. Flate can produce larger files than JPEG on noisy paper scans; reducing colors does not guarantee a smaller result.",
  dither:
    "Use a dot pattern to approximate missing shades during color reduction. Can improve gradients but add noise to drawings and increase file size. For black-and-white, dithering replaces the threshold setting.",
  threshold:
    "Black-and-white cutoff from 0 to 255 when dithering is off. Higher = more pixels turn black, making lines darker or thicker. Lower = more white, which can erase faint lines. Not a compression-strength control.",
  deskew:
    "RapidOCR already straightens detected text crops, so separate page deskew is optional. Leave Off for mixed drawings and text: intentional diagonal labels and drawing lines can confuse automatic angle estimation. For consistently crooked scans, try OCR working image only; text coordinates are mapped back to the original page. OCR plus output page also straightens the visible page and expands its canvas to avoid clipping. Extra deskew adds processing and resampling, with no guaranteed accuracy improvement.",
  deskew_angle:
    "Manual rotation in degrees, from -5 to +5; the sign chooses direction. Larger absolute values = more rotation. Blank = estimate a small correction automatically. Use preview to check alignment.",
};
function formFields(target, obj) {
  target.replaceChildren();
  for (const [key, val] of Object.entries(obj)) {
    if (key === "resources" || key === "files") continue;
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
              ["output_dpi", "deskew_angle", "image_dpi"].includes(key)
            ? "number"
            : "text";
      input.step = "any";
      if (input.type === "checkbox") input.checked = val;
      else input.value = val ?? "";
      if (key === "image_dpi") input.placeholder = state.settings.image_dpi;
      if (key === "deskew_angle") input.placeholder = "Automatic";
      if (key === "output_dpi") input.placeholder = "Unchanged";
    }
    const range = {
      ram_reserve_mb: [128, 1048576, 1],
      gpu_reserve_mb: [128, 131072, 1],
      resource_retries: [0, 10, 1],
      retry_delay_seconds: [1, 300, 1],
      concurrency: [1, 16, 1],
      gpu_concurrency: [1, 8, 1],
      gpu_memory_mb: [128, 131072, 1],
      recognition_batch: [1, 128, 1],
      cpu_threads: [1, 256, 1],
      ocr_workers: [1, 16, 1],
      compression_workers: [1, 16, 1],
      cpu_threads: [1, 256, 1],
      jpeg_quality: [1, 100, 1],
      jpeg2000_ratio: [1, 200, "any"],
      flate_level: [1, 9, 1],
      output_dpi: [72, 1200, 1],
      threshold: [0, 255, 1],
    }[key];
    if (range) [input.min, input.max, input.step] = range;
    input.name = key;
    if (help[key]) label.title = input.title = help[key];
    input.dataset.kind = ["image_dpi", "output_dpi", "deskew_angle"].includes(
      key,
    )
      ? "nullable"
      : typeof val;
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
    "jpeg2000_ratio",
    "jpeg_subsampling",
    "flate_level",
    "dither",
    "threshold",
  ])
    f.querySelector(`[name=${key}]`).disabled = mode !== "custom";
  let codec = f.querySelector("[name=codec]"),
    color = f.querySelector("[name=color]").value;
  for (const o of codec.options)
    o.disabled = o.value === "g4" && color !== "bilevel";
  if (codec.selectedOptions[0].disabled) codec.value = "auto";
  const actual =
    codec.value === "auto"
      ? color === "bilevel"
        ? "g4"
        : "flate"
      : codec.value;
  for (const [key, enabled] of Object.entries({
    jpeg_quality: actual === "jpeg",
    jpeg_subsampling:
      actual === "jpeg" && !color.startsWith("gray") && color !== "bilevel",
    jpeg2000_ratio: actual === "jpeg2000",
    flate_level: actual === "flate",
    dither: color.startsWith("palette") || ["gray4", "bilevel"].includes(color),
    threshold: color === "bilevel" && !f.querySelector("[name=dither]").checked,
  }))
    f.querySelector(`[name=${key}]`).disabled = mode !== "custom" || !enabled;
  f.querySelector("[name=deskew_angle]").disabled =
    f.querySelector("[name=deskew]").value === "off";
}
function loadProfile() {
  resetDelete();
  renameProfile(false);
  profileID = $("#profile-picker").value;
  $("#delete-profile").disabled = Object.keys(state.profiles).length < 2;
  const groups = {
    OCR: [
      "model",
      "ocr_dpi",
      "image_dpi",
      "detection_size",
      "detection_limit",
      "recognition_max_side",
      "confidence",
      "orientation",
      "existing_text",
    ],
    Images: [
      "image_mode",
      "color",
      "codec",
      "output_dpi",
      "jpeg_quality",
      "jpeg2000_ratio",
      "jpeg_subsampling",
      "flate_level",
      "dither",
      "threshold",
    ],
    Deskew: ["deskew", "deskew_angle"],
  };
  $("#profile-fields").replaceChildren();
  for (const [title, keys] of Object.entries(groups)) {
    const group = el("fieldset"),
      fields = el("div", undefined, "fields");
    group.append(el("legend", title), fields);
    formFields(
      fields,
      Object.fromEntries(
        keys.map((key) => [key, state.profiles[profileID][key]]),
      ),
    );
    $("#profile-fields").append(group);
  }
  renderFileRules(state.profiles[profileID].files, true);
  newProfile(false);
  compatibility();
  profileChanged();
}
function currentProfile() {
  const p = readFields($("#profile-fields"), state.profiles[profileID]);
  p.files = readFileRules(true);
  if (p.image_mode !== "custom")
    Object.assign(p, { color: "preserve", codec: "auto", output_dpi: null });
  return p;
}
function profileChanged() {
  const modified =
    JSON.stringify(currentProfile()) !==
    JSON.stringify(state.profiles[profileID]);
  const picker = $("#profile-picker");
  picker.classList.toggle("modified", modified);
  for (const option of picker.options)
    option.textContent =
      state.profiles[option.value].name +
      (modified && option.value === profileID ? " - modified" : "");
  $("#save-profile").disabled = !$("#new-profile-name").hidden || !modified;
  sessionStorage.setItem("retry-profile", JSON.stringify({profile: profileID, profile_options: currentProfile()}));
  $("#reset-profile").disabled = !modified;
  queueNamingPreview();
}
function newProfile(show) {
  for (const id of ["new-profile-name", "create-profile", "cancel-profile"])
    $("#" + id).hidden = !show;
  $("#save-new").hidden = show;
  $("#new-profile-name").required = show;
  $("#new-profile-name").value = "";
  if (show) $("#new-profile-name").focus();
  profileChanged();
}
function saveSettings(changes) {
  settingsWrite = settingsWrite
    .catch(() => {})
    .then(async () => {
      state.settings = await api("/api/settings", "PUT", {
        ...(await api("/api/settings")),
        ...changes,
      });
    });
  return settingsWrite;
}
function renameProfile(show) {
  $("#rename-profile").hidden = show;
  for (const id of ["rename-name", "rename-save", "rename-cancel"])
    $("#" + id).hidden = !show;
  $("#rename-name").disabled = !show;
  if (show) {
    newProfile(false);
    resetDelete();
    $("#rename-name").value = state.profiles[profileID].name;
    $("#rename-name").focus();
    $("#rename-name").select();
  }
}
function resetDelete() {
  clearInterval(deleteTimer);
  deleteDeadline = 0;
  $("#delete-profile").textContent = "Delete";
  $("#delete-profile").classList.remove("confirming");
}
function retryProfile() {
  if ($("#profile-picker")) return {profile: profileID, profile_options: currentProfile()};
  const selected = JSON.parse(sessionStorage.getItem("retry-profile") || "null");
  return selected && state.profiles[selected.profile] ? selected : {profile: state.settings.default_profile};
}
function setupProfiles() {
  profilesInto($("#profile-picker"));
  loadProfile();
  $("#profile-picker").onchange = async () => {
    loadProfile();
    try {
      await saveSettings({ default_profile: profileID });
    } catch (e) {
      notice(e.message);
    }
  };
  $("#profile-fields").oninput = () => {
    compatibility();
    profileChanged();
  };
  $("#save-new").onclick = () => {
    renameProfile(false);
    resetDelete();
    newProfile(true);
  };
  $("#cancel-profile").onclick = () => newProfile(false);
  $("#reset-profile").onclick = () => { renameProfile(false); resetDelete(); loadProfile(); };
  $("#save-profile").onclick = () => $("#profile-form").requestSubmit();
  $("#rename-profile").onclick = () => renameProfile(true);
  $("#rename-cancel").onclick = () => renameProfile(false);
  $("#rename-form").onsubmit = async (e) => {
    e.preventDefault();
    const name = $("#rename-name").value.trim();
    if (!name) return $("#rename-name").focus();
    $("#rename-save").disabled = true;
    $("#profile-picker").disabled = true;
    try {
      const p = await api("/api/profiles/" + profileID, "PUT", {
        ...state.profiles[profileID],
        name,
      });
      state.profiles[profileID] = p;
      profilesInto($("#profile-picker"), profileID);
      renameProfile(false);
      profileChanged();
    } catch (e) {
      notice(e.message);
    } finally {
      $("#rename-save").disabled = false;
      $("#profile-picker").disabled = false;
    }
  };
  $("#delete-profile").onclick = async () => {
    if (Date.now() >= deleteDeadline) {
      resetDelete();
      renameProfile(false);
      deleteDeadline = Date.now() + 2000;
      $("#delete-profile").classList.add("confirming");
      const countdown = () => {
        const seconds = Math.ceil((deleteDeadline - Date.now()) / 1000);
        if (seconds <= 0) return resetDelete();
        $("#delete-profile").textContent = `Confirm delete (${seconds}s)`;
      };
      countdown();
      deleteTimer = setInterval(countdown, 100);
      return;
    }
    resetDelete();
    $("#delete-profile").disabled = true;
    $("#profile-picker").disabled = true;
    try {
      await settingsWrite;
      const result = await api("/api/profiles/" + profileID, "DELETE");
      state.profiles = result.profiles;
      state.settings.default_profile = result.selected;
      profilesInto($("#profile-picker"), result.selected);
      loadProfile();
    } catch (e) {
      notice(e.message);
    } finally {
      $("#profile-picker").disabled = false;
      $("#delete-profile").disabled = Object.keys(state.profiles).length < 2;
    }
  };
  $("#profile-form").onsubmit = async (e) => {
    e.preventDefault();
    const creating = !$("#new-profile-name").hidden;
    const p = currentProfile();
    const id = creating
      ? "profile-" +
        Array.from(crypto.getRandomValues(new Uint8Array(8)), (n) =>
          n.toString(16).padStart(2, "0"),
        ).join("")
      : profileID;
    if (creating) {
      p.name = $("#new-profile-name").value.trim();
      if (!p.name) return $("#new-profile-name").focus();
    }
    try {
      await api("/api/profiles/" + id, "PUT", p);
      state.profiles[id] = p;
      if (creating) await saveSettings({ default_profile: id });
      profilesInto($("#profile-picker"), id);
      loadProfile();
      notice("Profile saved.");
    } catch (e) {
      notice(e.message);
    }
  };
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) location.reload();
  });
}
function setupSettings() {
  const { default_profile, folder_profile, image_dpi, ...global } = state.settings;
  formFields($("#settings-fields"), global);
  const folderProfile = $("#folder-profile");
  options(
    folderProfile,
    {
      "": "Match dashboard profile",
      ...Object.fromEntries(Object.entries(state.profiles).map(([id, profile]) => [id, profile.name])),
    },
    Object.hasOwn(state.profiles, folder_profile) ? folder_profile : "",
  );
  const resources = $("#resource-fields");
  resources.replaceChildren();
  for (const [title, keys] of Object.entries({
    "Resource management": ["management"],
    Documents: ["device", "concurrency", "gpu_concurrency"],
    "Page workers": ["ocr_workers", "cpu_threads", "compression_workers"],
    GPU: ["gpu_device", "recognition_batch", "gpu_memory_mb"],
    Protection: ["ram_reserve_mb", "gpu_reserve_mb", "resource_retries", "retry_delay_seconds"],
  })) {
    const group = el("fieldset"), fields = el("div", undefined, "fields");
    group.append(el("legend", title), fields);
    formFields(fields, Object.fromEntries(keys.map(key => [key, state.settings.resources[key]])));
    resources.append(group);
  }
  const resourceMode = () => {
    const automatic = resources.querySelector("[name=management]").value === "auto";
    for (const key of ["ocr_workers", "compression_workers", "gpu_memory_mb"])
      resources.querySelector(`[name=${key}]`).disabled = automatic;
  };
  resources.querySelector("[name=management]").onchange = resourceMode;
  resourceMode();
  resources.append(el("p", undefined, "resource-capacity"));
  renderFileRules(state.settings.files, false);
  queueNamingPreview();
  $("#settings-form").onsubmit = async (e) => {
    e.preventDefault();
    try {
      const v = readFields($("#settings-fields"), global);
      v.folder_profile = folderProfile.value || null;
      v.resources = readFields($("#resource-fields"), state.settings.resources);
      v.files = readFileRules(false);
      await saveSettings(v);
      notice("Settings saved.");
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
function renderFileRules(value, override) {
  const target = $("#file-rules");
  const toggle = $("#file-override");
  toggle.checked = override && Object.values(value).some(Boolean);
  $("#file-override-label").hidden = !override;
  $("#file-custom").hidden = override && !toggle.checked;
  target.replaceChildren();
  for (const [key, title] of [
    ["ocr", "OCR outputs"],
    ["originals", "Originals"],
  ]) {
    const group = el("fieldset"),
      fields = el("div", undefined, "fields");
    group.dataset.rule = key;
    group.append(el("legend", title));
    group.dataset.inherited = String(override && !value[key]);
    const effective = value[key] || state.settings.files[key];
    for (const [field, title, tip] of [
      [
        "destination",
        "Destination",
        "Choose a mounted folder. OCR outputs and originals may share it with different names.",
      ],
      [
        "subfolder",
        "Subfolder template",
        "Relative to the chosen mount. Use {relative_dir} to keep input folders, date tokens for dated folders, or leave blank for no subfolder.",
      ],
      [
        "filename",
        "Filename template",
        "Base name only; extensions are automatic. Example: original_{date}_{name}. See Template help for all tokens.",
      ],
    ]) {
      const label = el("label", title),
        input = el(field === "destination" ? "select" : "input");
      if (field === "destination")
        options(
          input,
          { output: "Output", originals: "Originals" },
          effective[field],
        );
      else input.value = effective[field];
      input.dataset.fileField = field;
      input.disabled = override && !toggle.checked;
      label.title = input.title = tip;
      label.append(input);
      fields.append(label);
    }
    if (key === "ocr") {
      for (const [field, title] of [
        ["save_text", "Save text (.txt)"],
        ["save_json", "Save coordinates and metadata (.json)"],
      ]) {
        const label = el("label", title),
          input = el("input");
        label.className = "sidecar-option";
        label.title =
          "Write this sidecar beside the searchable PDF. Disabling it does not affect PDF search or dashboard review.";
        input.type = "checkbox";
        input.dataset.fileField = field;
        input.checked = effective[field] ?? true;
        input.disabled = override && !toggle.checked;
        label.prepend(input);
        fields.append(label);
      }
    }
    if (key === "originals") {
      const label = el("label", "7z compress original"), input = el("input");
      label.className = "sidecar-option";
      label.title = "Losslessly archive the unmodified original as .pdf.7z (or its original extension plus .7z). Already compressed scans may shrink very little. Runs alongside OCR using one CPU thread.";
      input.type = "checkbox";
      input.dataset.fileField = "compress_7z";
      input.checked = effective.compress_7z || false;
      input.disabled = override && !toggle.checked;
      label.prepend(input);
      fields.append(label);
      const levelLabel = el("label", "7z compression level"), level = el("input");
      levelLabel.title = "0 = store without compression; 1 = fastest; 5 = normal; 9 = strongest compression, slower and more memory. Applies only when 7z archiving is enabled.";
      level.type = "number";
      level.min = 0;
      level.max = 9;
      level.step = 1;
      level.value = effective.compression_level ?? 5;
      level.dataset.fileField = "compression_level";
      level.disabled = override && !toggle.checked;
      levelLabel.append(level);
      fields.append(levelLabel);
    }
    group.append(fields);
    target.append(group);
  }
  target.oninput = target.onchange = (event) => {
    event.target.closest("[data-rule]").dataset.inherited = "false";
    if (override) profileChanged();
    else queueNamingPreview();
  };
  toggle.onchange = () => {
    $("#file-custom").hidden = !toggle.checked;
    for (const group of target.children) {
      group.dataset.inherited = String(!toggle.checked);
      for (const input of group.querySelectorAll("[data-file-field]")) {
        if (!toggle.checked)
          input[input.type === "checkbox" ? "checked" : "value"] =
            state.settings.files[group.dataset.rule][input.dataset.fileField];
        input.disabled = !toggle.checked;
      }
    }
    profileChanged();
  };
  $("#naming-sample").oninput = queueNamingPreview;
}
function readFileRules(override) {
  const result = {};
  for (const group of $("#file-rules").children) {
    result[group.dataset.rule] =
      override &&
      (!$("#file-override").checked || group.dataset.inherited === "true")
        ? null
        : Object.fromEntries(
            Array.from(group.querySelectorAll("[data-file-field]"), (input) => [
              input.dataset.fileField,
              input.type === "checkbox" ? input.checked : input.value,
            ]),
          );
  }
  return result;
}
function queueNamingPreview() {
  clearTimeout(namingTimer);
  const request = ++namingRequest;
  namingTimer = setTimeout(async () => {
    const profile = !!$("#profile-form"),
      output = $("#naming-preview");
    if (!output) return;
    try {
      const result = await api("/api/naming/preview", "POST", {
        rules: profile ? state.settings.files : readFileRules(false),
        overrides: profile ? readFileRules(true) : {},
        relative: $("#naming-sample").value,
        profile_name:
          state.profiles[profileID || state.settings.default_profile].name,
      });
      if (request !== namingRequest) return;
      output.textContent = Object.entries(result.paths)
        .map(([key, path]) => `${key}: ${path}`)
        .join("\n");
      output.classList.remove("error");
    } catch (error) {
      if (request !== namingRequest) return;
      output.textContent = error.message;
      output.classList.add("error");
    }
  }, 250);
}
function time(s) {
  return s >= 60
    ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`
    : `${Math.round(s)}s`;
}
function fileSize(bytes) {
  const units = ["B", "KiB", "MiB", "GiB"];
  let unit = 0;
  while (bytes >= 1024 && unit < units.length - 1) {
    bytes /= 1024;
    unit++;
  }
  return `${bytes.toLocaleString(undefined, { maximumFractionDigits: 1 })} ${units[unit]}`;
}
function renderJobs(jobs) {
  let root = $("#jobs");
  root.replaceChildren();
  if (!jobs.length) {
    root.append(el("p", "No documents in this view."));
    return;
  }
  for (const j of jobs) {
    const execution = j.execution || j.resources;
    let card = el("article", undefined, "job"),
      head = el("div", undefined, "job-head");
        const status = j.resource_paused ? "paused" : j.state === "queued" && (j.retry_at || j.stage.startsWith("Waiting")) ? "waiting" : j.state;
    head.append(el("h2", j.relative), el("span", status, status));
    card.append(head);
    let elapsed = j.elapsed || 0;
    if (
      j.active_tick &&
      [
        "staging",
        "processing",
        "verifying",
        "publishing",
        "archiving",
      ].includes(j.state)
    )
      elapsed += Math.max(0, Date.now() / 1000 - j.active_tick);
    const ocrRate = j.state === "processing" && j.ocr_started_at;
    const measuredPages = ocrRate
      ? Math.max(0, j.completed_pages - (j.ocr_initial_pages || 0))
      : j.completed_pages;
    const measuredSeconds = ocrRate
      ? Math.max(0, (j.ocr_finished_at || Date.now() / 1000) - j.ocr_started_at)
      : elapsed;
    let rate = measuredPages && measuredSeconds
      ? (measuredPages / measuredSeconds) * 60 : 0;
    let eta =
      measuredPages >= 3 && rate && j.total_pages > j.completed_pages
        ? ` · ETA ${time(((j.total_pages - j.completed_pages) / rate) * 60)}`
        : "";
    card.append(
      el(
        "p",
        `${j.stage} · ${j.completed_pages}/${j.total_pages || "?"} pages · ${time(elapsed)}${rate ? ` · ${rate.toFixed(1)} ${ocrRate ? "OCR " : ""}pages/min` : ""}${eta}`,
      ),
    );
    if (document.body.dataset.view === "history" && j.finished)
      card.append(el("p", `Finished: ${new Date(j.finished * 1000).toLocaleString()}`));
    if (document.body.dataset.view === "history" && j.state === "completed" && Number.isFinite(j.output_bytes))
      card.append(el("p", `PDF size: ${fileSize(j.output_bytes)}`));
    if (j.state === "processing" && j.compression_state)
      card.append(el("p", j.compression_state === "completed"
        ? "Compression complete"
        : `Compression: ${j.compressed_images || 0}/${j.total_images || "?"} images`));
    let p = el("progress");
    p.max = j.total_pages || 1;
    p.value = j.completed_pages;
    card.append(
      p,
      el(
        "div",
        `${j.profile.name}${Object.keys(j.profile_changes || {}).length ? " - modified" : ""} · requested ${j.resources.device}, actual ${j.actual_device || "pending"} · ${execution.ocr_workers} OCR workers, ${execution.cpu_threads} threads each, ${execution.compression_workers} compression workers` +
          (j.runtime?.providers
            ? ` · ${[...new Set(j.runtime.providers.flat())].join(", ")}`
            : ""),
      ),
    );
    if (j.execution)
      card.append(el("div", `Resources: ${j.resources.management}; actual batch ${execution.recognition_batch}, ONNX arena ${execution.gpu_memory_mb} MiB`));
    if (j.retry_at > Date.now() / 1000)
      card.append(el("div", `Resource retry at ${new Date(j.retry_at * 1000).toLocaleTimeString()}`));
    if (j.resource_events?.length) {
      const details = el("details"), list = el("ul");
      details.append(el("summary", `Resource adjustments: ${j.resource_events.length}`));
      for (const event of j.resource_events)
        list.append(el("li", `${new Date(event.time * 1000).toLocaleTimeString()}: ${event.reason}; next limits ${event.limits.ocr_workers} OCR workers, ${event.limits.compression_workers} compression workers, batch ${event.limits.recognition_batch}`));
      details.append(list);
      card.append(details);
    }
    if (Object.keys(j.profile_changes || {}).length) {
      const changes = el("details"), list = el("ul");
      changes.append(el("summary", "Profile modifications"));
      for (const [key, value] of Object.entries(j.profile_changes))
        list.append(el("li", `${key}: ${JSON.stringify(value.from)} -> ${JSON.stringify(value.to)}`));
      changes.append(list);
      card.append(changes);
    }
    if (j.fallback_reason)
      card.append(el("div", "CPU fallback: " + j.fallback_reason, "warning"));
    for (const w of j.warnings || []) card.append(el("div", w, "warning"));
    if (j.error) card.append(el("div", j.error, "error"));
    let actions = el("div", undefined, "actions");
    function button(text, fn) {
      let b = el("button", text);
      const key = `${j.id}:${text}`;
      b.dataset.jobAction = key;
      b.disabled = pendingActions.has(key);
      if (text === "Resume") b.title = "Resume from checkpoints using current global resource settings. The processing profile is retained.";
      if (["Retry", "Reprocess"].includes(text)) {
        const selected = retryProfile();
        b.title = `Use ${state.profiles[selected.profile]?.name || "the selected profile"}, including unsaved edits. Select or edit the profile on Home first.`;
      }
      b.onclick = async () => {
        if (pendingActions.has(key)) return;
        pendingActions.add(key);
        b.disabled = true;
        try {
          await fn();
        } catch (e) {
          notice(e.message);
        } finally {
          pendingActions.delete(key);
          for (const button of document.querySelectorAll("[data-job-action]"))
            if (button.dataset.jobAction === key) button.disabled = false;
          await refresh();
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
    if (j.state === "queued" && (j.resource_paused || j.stage.startsWith("Waiting") || j.retry_at > Date.now() / 1000))
      button("Resume", () => api(`/api/jobs/${j.id}/resume`, "POST"));
    if (["failed", "cancelled"].includes(j.state))
      button("Retry", () => api(`/api/jobs/${j.id}/retry`, "POST", retryProfile()));
    if (j.state === "completed")
      button("Reprocess", () =>
        api(`/api/jobs/${j.id}/reprocess`, "POST", {
          ...retryProfile(),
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
        "original-archive": "Original (.7z)",
      })) {
        if (kind === "original-archive") {
          if (!j.archive?.toLowerCase().endsWith(".7z")) continue;
        } else if (kind !== "original" && !j.outputs?.[kind]) continue;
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
      const filesChanged =
        JSON.stringify(state.settings.files) !==
        JSON.stringify(s.settings.files);
      state.settings = s.settings;
      state.health = s.health;
      state.metrics = s.metrics;
      if (
        filesChanged &&
        $("#profile-form") &&
        $("#file-rules").children.length
      ) {
        for (const group of $("#file-rules").children) {
          if (group.dataset.inherited !== "true") continue;
          for (const input of group.querySelectorAll("[data-file-field]"))
            input[input.type === "checkbox" ? "checked" : "value"] =
              state.settings.files[group.dataset.rule][input.dataset.fileField];
        }
        queueNamingPreview();
      }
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
    const detected = $(".resource-capacity");
    if (detected) detected.textContent = `Detected: ${s.capacity.cpu_cores} CPU cores; RAM available ${Math.floor(s.capacity.ram_available_mb)} / ${Math.floor(s.capacity.ram_total_mb)} MiB`;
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
function setupClear(button, history) {
  if (!button) return;
  const label = button.textContent;
  let timer, expires = 0;
  const reset = () => {
    clearInterval(timer);
    expires = 0;
    button.textContent = label;
    button.classList.remove("confirming");
  };
  button.onclick = async () => {
    if (Date.now() >= expires) {
      reset();
      expires = Date.now() + 2000;
      button.classList.add("confirming");
      const tick = () => {
        if (Date.now() >= expires) return reset();
        button.textContent = `Confirm delete (${Math.ceil((expires - Date.now()) / 1000)}s)`;
      };
      tick();
      timer = setInterval(tick, 100);
      return;
    }
    reset();
    button.disabled = true;
    try {
      const result = await api(`/api/jobs/clear?history=${history}`, "POST");
      notice(`${result.removed} jobs cleared.`);
      await refresh();
    } catch (error) {
      notice(error.message);
      await refresh();
    } finally {
      button.disabled = false;
    }
  };
}
async function boot() {
  await refresh();
  if (!state) return;
  setupClear($("#clear-queue"), false);
  setupClear($("#clear-history"), true);
  if ($("#settings-form")) setupSettings();
  if ($("#profile-form")) setupProfiles();
  if ($("#pause"))
    $("#pause").onclick = async () => {
      const button = $("#pause");
      if (button.disabled) return;
      button.disabled = true;
      try {
        const result = await api("/api/queue/pause", "POST", {paused: !state.settings.paused});
        state.settings.paused = result.paused;
        await refresh();
      } catch (e) {
        notice(e.message);
      } finally {
        button.disabled = false;
      }
    };
  if ($("#upload")) {
    const files = $("#files"),
      drop = $("#drop-zone"),
      submit = $("#upload-submit");
    files.onchange = () =>
      ($("#file-selection").textContent = Array.from(
        files.files,
        (f) => f.name,
      ).join(", "));
    for (const type of ["dragover", "dragleave", "drop"])
      drop.addEventListener(type, (e) => {
        e.preventDefault();
        drop.classList.toggle("dragging", type === "dragover");
        if (files.disabled) return;
        if (type === "drop" && e.dataTransfer.files.length) {
          files.files = e.dataTransfer.files;
          files.onchange();
        }
      });
    $("#upload").onsubmit = (e) => {
      e.preventDefault();
      if (submit.disabled) return;
      const data = new FormData();
      data.append("profile", profileID);
      data.append("profile_options", JSON.stringify(currentProfile()));
      for (const f of files.files) data.append("files", f);
      let x = new XMLHttpRequest();
      x.open("POST", "/api/upload");
      submit.disabled = files.disabled = true;
      $("#upload-progress").hidden = false;
      $("#upload-progress").value = 0;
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
          const failed = new Set(r.errors.map(error => error.name));
          const remaining = new DataTransfer();
          for (const file of files.files) if (failed.has(file.name)) remaining.items.add(file);
          files.files = remaining.files;
          files.onchange();
        } catch (e) {
          notice(e.message);
        }
        refresh();
      };
      x.onerror = x.onabort = () => notice("Upload interrupted. Check the queue before retrying.");
      x.onloadend = () => {
        submit.disabled = files.disabled = false;
        $("#upload-progress").hidden = true;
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
