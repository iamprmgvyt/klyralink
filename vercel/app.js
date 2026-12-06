(function () {
  const SUPPORTED_LANGS = ["en", "vi", "zh", "es", "ja"];

  function getInitialLang() {
    const params = new URLSearchParams(window.location.search);
    const urlLang = (params.get("lang") || "").toLowerCase();
    if (SUPPORTED_LANGS.includes(urlLang)) return urlLang;
    const saved = (localStorage.getItem("klyralink_lang") || "").toLowerCase();
    if (SUPPORTED_LANGS.includes(saved)) return saved;
    return "en";
  }

  function applyLanguage(lang) {
    if (!window.KLYRA_I18N || !window.KLYRA_I18N[lang]) lang = "en";
    const dict = window.KLYRA_I18N[lang];
    document.documentElement.lang = lang;
    localStorage.setItem("klyralink_lang", lang);

    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const key = el.getAttribute("data-i18n");
      if (dict[key] !== undefined) {
        el.textContent = dict[key];
      }
    });

    document.querySelectorAll(".lang-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-lang") === lang);
    });
  }

  function initLangSwitcher() {
    document.querySelectorAll(".lang-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const lang = btn.getAttribute("data-lang");
        applyLanguage(lang);
      });
    });
    applyLanguage(getInitialLang());
  }

  function initTabs() {
    document.querySelectorAll(".tabs").forEach((group) => {
      const targetGroup = group.getAttribute("data-tab-group");
      group.querySelectorAll(".tab-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const id = btn.getAttribute("data-tab");
          group.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
          btn.classList.add("active");
          document
            .querySelectorAll(`.tab-pane[data-tab-group="${targetGroup}"]`)
            .forEach((pane) => {
              pane.classList.toggle("active", pane.getAttribute("data-tab") === id);
            });
        });
      });
    });
  }

  function initCopyButtons() {
    document.querySelectorAll(".copy-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const wrap = btn.closest(".code-wrap");
        const pre = wrap ? wrap.querySelector("pre") : null;
        if (!pre) return;
        try {
          await navigator.clipboard.writeText(pre.innerText);
          const prev = btn.textContent;
          btn.textContent = "COPIED";
          btn.classList.add("copied");
          setTimeout(() => {
            btn.textContent = prev;
            btn.classList.remove("copied");
          }, 1400);
        } catch (_) {
          btn.textContent = "ERR";
        }
      });
    });
  }

  function initSidebar() {
    const sidebar = document.getElementById("sidebar");
    const menuBtn = document.getElementById("menu-btn");
    if (menuBtn && sidebar) {
      menuBtn.addEventListener("click", () => sidebar.classList.toggle("open"));
      sidebar.querySelectorAll(".nav-link").forEach((lnk) => {
        lnk.addEventListener("click", () => sidebar.classList.remove("open"));
      });
    }

    const sections = Array.from(document.querySelectorAll("section[id]"));
    const links = Array.from(document.querySelectorAll(".nav-link"));
    function onScroll() {
      const y = window.scrollY + 110;
      let current = sections[0]?.id || "";
      for (const sec of sections) {
        if (sec.offsetTop <= y) current = sec.id;
      }
      links.forEach((lnk) => {
        lnk.classList.toggle("active", lnk.getAttribute("href") === `#${current}`);
      });
    }
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
  }

  function initProbe() {
    const btn = document.getElementById("probe-btn");
    const urlInput = document.getElementById("probe-url");
    const pwdInput = document.getElementById("probe-pwd");
    const out = document.getElementById("probe-out");
    if (!btn || !urlInput || !out) return;

    btn.addEventListener("click", async () => {
      const base = urlInput.value.trim().replace(/\/+$/, "");
      const pwd = (pwdInput?.value || "").trim() || "youshallnotpass";
      if (!base) return;
      out.textContent = `> Probing ${base}/version & /v4/stats ...`;
      try {
        // Use Vercel same-origin /api/probe to bypass Mixed Content (http://) and CORS restrictions
        const proxyRes = await fetch(`/api/probe?url=${encodeURIComponent(base)}`, {
          headers: { "x-node-auth": pwd },
        });
        const ct = proxyRes.headers.get("content-type") || "";
        if (ct.includes("application/json")) {
          const data = await proxyRes.json();
          if (proxyRes.ok && data.version !== undefined) {
            out.textContent = `HTTP ${data.status} (${data.latencyMs} ms) // version=${data.version}\nstats=${data.stats}`;
            return;
          }
          if (data.error) {
            out.textContent = `ERR: ${data.error}`;
            return;
          }
        }
        // Fallback to direct browser fetch when hosted outside Vercel
        const t0 = performance.now();
        const [verRes, statsRes] = await Promise.all([
          fetch(`${base}/version`),
          fetch(`${base}/v4/stats`, { headers: { Authorization: pwd } }),
        ]);
        const ms = Math.round(performance.now() - t0);
        const verTxt = await verRes.text();
        const statsTxt = await statsRes.text();
        out.textContent = `HTTP ${verRes.status} (${ms} ms) // version=${verTxt.trim()}\nstats=${statsTxt}`;
      } catch (err) {
        out.textContent =
          `ERR: ${err?.message || err}\n` +
          `Tip: Deploy /vercel to Vercel so /api/probe can reach http:// nodes without Mixed Content or CORS blocks.`;
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    initLangSwitcher();
    initTabs();
    initCopyButtons();
    initSidebar();
    initProbe();
  });
})();
