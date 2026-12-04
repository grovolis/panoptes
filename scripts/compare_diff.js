// The pixel comparison of `compare.py`, run in the browser. `diff`, `picture` and `paint` touch
// no page, so the unit tests run them under Node; the rest needs a canvas.
(() => {
  // Marks a differing pixel in the diff picture; red, apart from the magenta of the padding.
  const MARK = [255, 32, 0];
  const LONGEST = 32000;
  const LARGEST = 250_000_000;

  // A pixel differs unless both pictures reach it and every channel is within the tolerance.
  function diff(a, b, width, height, tolerance) {
    const out = new Uint8ClampedArray(width * height * 4);
    let differing = 0;
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const o = (y * width + x) * 4;
        const inA = x < a.width && y < a.height;
        const inB = x < b.width && y < b.height;
        let differs = !(inA && inB);
        if (!differs) {
          const i = (y * a.width + x) * 4;
          const j = (y * b.width + x) * 4;
          for (let c = 0; c < 4; c++) {
            if (Math.abs(a.data[i + c] - b.data[j + c]) > tolerance) {
              differs = true;
              break;
            }
          }
        }
        if (differs) {
          differing++;
          out[o] = MARK[0];
          out[o + 1] = MARK[1];
          out[o + 2] = MARK[2];
        } else {
          // What agrees is kept faint, so that the marks stand out against the page's outline.
          const i = (y * a.width + x) * 4;
          const lum = 0.299 * a.data[i] + 0.587 * a.data[i + 1] + 0.114 * a.data[i + 2];
          out[o] = out[o + 1] = out[o + 2] = Math.round(255 - (255 - lum) * 0.2);
        }
        out[o + 3] = 255;
      }
    }
    return { differing, width, height, data: out };
  }

  function picture(width, height, fill) {
    const data = new Uint8ClampedArray(width * height * 4);
    for (let o = 0; o < data.length; o += 4) data.set([...fill, 255], o);
    return { width, height, data };
  }

  function paint(img, x0, y0, w, h, colour) {
    for (let y = y0; y < y0 + h; y++)
      for (let x = x0; x < x0 + w; x++) img.data.set([...colour, 255], (y * img.width + x) * 4);
    return img;
  }

  async function decode(base64) {
    const blob = await (await fetch(`data:image/png;base64,${base64}`)).blob();
    // No colour conversion: both sides must reach the comparison exactly as they were encoded.
    const bitmap = await createImageBitmap(blob, {
      colorSpaceConversion: "none",
      premultiplyAlpha: "none",
    });
    const canvas = document.createElement("canvas");
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(bitmap, 0, 0);
    // ImageData's fields are accessors, which spreading it would lose.
    const { width, height, data } = ctx.getImageData(0, 0, bitmap.width, bitmap.height);
    return { canvas, width, height, data };
  }

  function encode(canvas) {
    return canvas.toDataURL("image/png").slice("data:image/png;base64,".length);
  }

  function canvasOf(img) {
    const canvas = document.createElement("canvas");
    canvas.width = img.width;
    canvas.height = img.height;
    canvas.getContext("2d").putImageData(new ImageData(img.data, img.width, img.height), 0, 0);
    return canvas;
  }

  // Held between `compare` and `compose`, so that the labels can carry the count.
  let held = null;

  async function compare(reference, app, width, height, tolerance) {
    const a = await decode(reference);
    const b = await decode(app);
    const d = diff(a, b, width, height, tolerance);
    held = { a, b, d: canvasOf(d), width, height };
    return { differing: d.differing, diff: encode(held.d) };
  }

  // Reference | app | diff, each under a label of two lines, the shorter picture padded flat.
  function compose(labels, pad, scale) {
    const { a, b, d, width, height } = held;
    const gap = 16 * scale;
    const head = 52 * scale;
    const full = { width: width * 3 + gap * 4, height: height + head + gap };
    // Chromium refuses a canvas past 32,767 pixels a side or 268 million in all; a page that
    // long is drawn smaller here, and stays at full size in its own three pictures.
    const fit = Math.min(1, LONGEST / full.height, Math.sqrt(LARGEST / (full.width * full.height)));
    const canvas = document.createElement("canvas");
    canvas.width = Math.floor(full.width * fit);
    canvas.height = Math.floor(full.height * fit);
    const ctx = canvas.getContext("2d");
    ctx.scale(fit, fit);
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, full.width, full.height);
    [a.canvas, b.canvas, d].forEach((picture, n) => {
      const left = gap + n * (width + gap);
      ctx.fillStyle = `rgb(${pad.join(",")})`;
      ctx.fillRect(left, head, width, height);
      ctx.drawImage(picture, left, head);
      ctx.fillStyle = "#111111";
      ctx.font = `600 ${18 * scale}px Helvetica, Arial, sans-serif`;
      ctx.fillText(labels[n][0], left, 22 * scale, width);
      ctx.fillStyle = "#555555";
      ctx.font = `400 ${13 * scale}px Helvetica, Arial, sans-serif`;
      ctx.fillText(labels[n][1], left, 42 * scale, width);
    });
    held = null;
    return encode(canvas);
  }

  globalThis.panoptesCompare = { MARK, diff, picture, paint, compare, compose };
})();
