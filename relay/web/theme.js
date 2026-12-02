// Before the first paint: the theme picked in View › Theme (light or dark), else the system's. No flash of the wrong one.
(function () { try { var t = localStorage.getItem("bm_theme"); if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t); } catch (e) {} })();
