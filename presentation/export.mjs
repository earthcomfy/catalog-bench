// Render the self-contained SVG in an isolated offline browser.
import { readFile, writeFile } from "node:fs/promises";
import { chromium } from "playwright";
const directory = new URL("../results/primary/", import.meta.url);
const source = await readFile(new URL("share.svg", directory), "utf8");
const browser = await chromium.launch({ channel: "chrome" });
try {
  const page = await browser.newPage({ offline: true });
  const png = await page.evaluate(async (source) => {
    const image = new Image();
    image.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(source);
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    canvas.getContext("2d").drawImage(image, 0, 0);
    return canvas.toDataURL();
  }, source);
  await writeFile(new URL("share.png", directory), Buffer.from(png.split(",")[1], "base64"));
} finally {
  await browser.close();
}
