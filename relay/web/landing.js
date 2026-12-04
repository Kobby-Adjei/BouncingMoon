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
