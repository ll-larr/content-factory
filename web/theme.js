(() => {
  const key = "content-factory.theme";
  const root = document.documentElement;
  const tint = document.querySelector('meta[name="theme-color"]');
  const apply = (mode) => {
    root.dataset.theme = mode === "dark" ? "dark" : "light";
    tint.content = root.dataset.theme === "dark" ? "#1f1f1f" : "#ffffff";
  };
  try { apply(localStorage.getItem(key)); } catch {}
  window.cfTheme = {
    current: () => root.dataset.theme,
    set(mode) {
      apply(mode);
      try { localStorage.setItem(key, root.dataset.theme); } catch {}
    },
  };
})();
