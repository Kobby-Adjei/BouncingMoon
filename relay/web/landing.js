// The landing page's only script, loaded in <head> so the colour is right before anything paints.

// Day or night by the visitor's own clock: light from 7am to 7pm local time, dark the rest. Checked again every
// minute, so an open page turns at dusk. Without this script the page follows the device's own setting.
(() => {
  const set = () => {
    const h = new Date().getHours(), night = h < 7 || h >= 19, d = document.documentElement;
    d.dataset.theme = night ? "dark" : "light";
    for (const [name, value] of [["color-scheme", night ? "dark" : "light"], ["theme-color", night ? "#11100e" : "#f2efe8"]])
      for (const m of document.querySelectorAll(`meta[name="${name}"]`)) { m.content = value; m.removeAttribute("media"); }
  };
  set(); setInterval(set, 60000);
})();

document.addEventListener("DOMContentLoaded", () => {
  const account = document.querySelector("[data-landing-account]");
  if (account) {
    try {
      if (localStorage.getItem("relay_key") || sessionStorage.getItem("relay_key")) account.textContent = "Open your notebooks";
    } catch {}
  }
  // The Moon turns left to right on its axis, slowly: an orthographic globe drawn from NASA's Lunar Reconnaissance
  // Orbiter map (public domain), its far side first. A few frames a second is enough at this speed; it rests when the
  // page is hidden or out of view, and holds still under reduced motion.
  (() => {
    const imgs = document.querySelectorAll(".moon image.globe");
    if (!imgs.length) return;
    const map = new Image();
    map.onload = () => {
      const W = map.naturalWidth, H = map.naturalHeight, src = document.createElement("canvas");
      src.width = W; src.height = H;
      const sx = src.getContext("2d"); sx.drawImage(map, 0, 0);
      const px = sx.getImageData(0, 0, W, H).data, grey = new Uint8ClampedArray(W * H);
      for (let i = 0; i < W * H; i++) grey[i] = .3 * px[4 * i] + .59 * px[4 * i + 1] + .11 * px[4 * i + 2];
      const N = 512, R = N / 2, out = document.createElement("canvas"); out.width = out.height = N;
      const ox = out.getContext("2d"), frame = ox.createImageData(N, N), d = frame.data;
      const idx = [], row = [], col = [], shade = [];          // each pixel of the disc: where it reads the map, how lit
      for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) {
        const u = (x + .5 - R) / R, v = (y + .5 - R) / R, rr = u * u + v * v;
        if (rr > 1) continue;
        const z = Math.sqrt(1 - rr), lat = Math.asin(-v), lon = Math.atan2(u, z);
        idx.push(4 * (y * N + x)); row.push(Math.min(H - 1, Math.floor((.5 - lat / Math.PI) * H)) * W);
        col.push((lon / (2 * Math.PI)) * W); shade.push(.6 + .4 * z);
      }
      const still = matchMedia("(prefers-reduced-motion: reduce)").matches, turn = 240000;   // one turn in four minutes
      let url = null, busy = false, seen = true;
      const draw = (t) => {
        if (busy) return;
        busy = true;
        const at = -(still ? 0 : (t % turn) / turn * W);                // the map's edge (180°, the far side) first; the surface moves left to right
        for (let k = 0; k < idx.length; k++) {
          const c = ((Math.floor(col[k] + at) % W) + W) % W, g = grey[row[k] + c] * shade[k], i = idx[k];
          d[i] = d[i + 1] = d[i + 2] = g; d[i + 3] = 255;
        }
        ox.putImageData(frame, 0, 0);
        out.toBlob((b) => {
          busy = false;
          if (!b) return;
          const next = URL.createObjectURL(b);
          for (const im of imgs) im.setAttribute("href", next);
          if (url) setTimeout(((u) => () => URL.revokeObjectURL(u))(url), 1000);
          url = next;
        }, "image/jpeg", .88);
      };
      draw(performance.now());
      if (still) return;
      if (window.IntersectionObserver) new IntersectionObserver((es) => { seen = es.some((e) => e.isIntersecting); }).observe(imgs[0].closest("svg"));
      setInterval(() => { if (seen && !document.hidden) draw(performance.now()); }, 125);
    };
    map.src = "/static/landing-moon-map.jpg";
  })();

  // The page's one moment: while the first screen holds still, the Moon's far side fills in (the terminator sweeps
  // from the straight edge to the far limb), its dotted edge goes, and "Seen 1959" arrives. With reduced motion, or a
  // screen too short to pin, it is simply shown seen.
  (() => {
    const root = document.documentElement, stage = document.querySelector(".stage"), lit = document.getElementById("lit-moon"),
          edge = document.getElementById("edge-moon"), moon = document.querySelector(".moon");
    const path = (f) => { const k = 2 * f - 1, rx = Math.max(Math.abs(k) * 48, .001);
      return `M50 2A48 48 0 0 0 50 98A${rx.toFixed(3)} 48 0 0 ${k >= 0 ? 0 : 1} 50 2Z`; };
    const set = (p) => {                                  // p: 0 the half we have seen, 1 the whole far side
      lit.setAttribute("d", path(.5 + .5 * p));
      edge.style.opacity = Math.max(0, Math.min(1, (1 - p) * 6)).toFixed(3);
      moon.style.setProperty("--cap", Math.max(0, Math.min(1, (p - .82) / .16)).toFixed(3));
    };
    const still = matchMedia("(prefers-reduced-motion: reduce)");
    let queued = false;
    const draw = () => {
      queued = false;
      if (!root.classList.contains("pin")) return;
      const r = stage.getBoundingClientRect(), span = r.height - innerHeight;
      set(Math.max(0, Math.min(1, -r.top / (.85 * span))));
    };
    const ask = () => { if (!queued) { queued = true; requestAnimationFrame(draw); } };
    const hero = stage.querySelector(".hero");
    const mode = () => {
      // pinned only when the whole first screen fits; on a short phone it would push the headline off the top
      let pin = !still.matches && innerHeight >= 560;
      root.classList.toggle("pin", pin);
      if (pin && hero.firstElementChild.getBoundingClientRect().top < hero.getBoundingClientRect().top - .5) { pin = false; root.classList.remove("pin"); }
      if (pin) draw(); else set(1);
    };
    addEventListener("scroll", ask, { passive: true });
    addEventListener("resize", mode);
    still.addEventListener("change", mode);
    mode();
    document.fonts.ready.then(mode);              // the headline's real height is known once its font is in
  })();
});
