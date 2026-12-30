const select = (s) => document.querySelector(s);
const all = (s) => document.querySelectorAll(s);
let task = "point";
let run = "0";

const tabs = select(".tabs");
const strip = select(".strip");
function showArrows() {
  const contentWidth =
    tabs.lastElementChild.getBoundingClientRect().right -
    tabs.getBoundingClientRect().left +
    tabs.scrollLeft;
  const more = contentWidth > strip.clientWidth + 1;
  select(".back").hidden = !more || tabs.scrollLeft <= 1;
  select(".next").hidden = !more || tabs.scrollLeft + tabs.clientWidth >= tabs.scrollWidth - 1;
}
for (const [selector, step] of [
  [".back", -1],
  [".next", 1],
]) {
  select(selector).addEventListener("click", () =>
    tabs.scrollBy(step * Math.round(strip.clientWidth * 0.7), 0),
  );
}
tabs.addEventListener("scroll", showArrows);
new ResizeObserver(showArrows).observe(tabs);
document.fonts.ready.then(showArrows);

function update() {
  for (const button of all("[data-task]"))
    button.setAttribute("aria-pressed", String(task === button.dataset.task));
  for (const button of all("[data-run]"))
    button.setAttribute("aria-pressed", String(run === button.dataset.run));
  for (const board of all(".board"))
    board.hidden = board.dataset.work !== task || board.dataset.mode !== run;
  for (const part of all("[data-set]"))
    part.hidden =
      (run !== "compare" && run !== part.dataset.set) ||
      (part.dataset.work && task !== part.dataset.work);
}

for (const button of all("[data-task]")) {
  button.addEventListener("click", () => {
    task = button.dataset.task;
    update();
    button.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
}
for (const button of all("[data-run]"))
  button.addEventListener("click", () => {
    run = button.dataset.run;
    update();
  });

function reveal(hash) {
  const panel = document.getElementById(hash.slice(1));
  if (panel instanceof HTMLDetailsElement) {
    panel.open = true;
    panel.scrollIntoView({ block: "start" });
  }
}
for (const link of all('a[href^="#"]')) link.addEventListener("click", () => reveal(link.hash));
window.addEventListener("hashchange", () => reveal(location.hash));
update();
reveal(location.hash);

// Local file links may navigate instead of downloading on opaque file origins.
for (const link of all(".menu a[download]")) {
  const figure = document.getElementById(link.download.split(".")[0]);
  link.href = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(figure.content.textContent);
}
const menu = select("#export");
document.addEventListener("click", (event) => {
  if (!menu.contains(event.target) || event.target.closest(".menu a")) menu.open = false;
});
document.addEventListener("keydown", (event) => {
  if (menu.open && event.key === "Escape") {
    menu.open = false;
    menu.querySelector("summary").focus();
  }
});

// Rasterize the same embedded vector art without fetching files over file://.
async function exportPNG(template, name) {
  const svg = template.content.textContent.replace("<!--type-->", select("#fonts").outerHTML);
  const image = new Image();
  image.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
  await image.decode();
  const canvas = document.createElement("canvas");
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  canvas.getContext("2d").drawImage(image, 0, 0);
  const link = document.createElement("a");
  link.href = canvas.toDataURL();
  link.download = name + ".png";
  link.click();
  menu.open = false;
}
select("#current").addEventListener("click", () =>
  exportPNG(
    select(".board:not([hidden]) template"),
    task + "-" + (run === "compare" ? run : "run-" + (Number(run) + 1)),
  ),
);
select("#social").addEventListener("click", () => exportPNG(select("#share"), "share"));
