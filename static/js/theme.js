(() => {
    const storageKey = "freelancekit.theme";
    const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
    let preference;
    let toggle;

    function readPreference() {
        try {
            const saved = localStorage.getItem(storageKey);
            preference = saved === "light" || saved === "dark" ? saved : null;
        } catch {
            // The switch still works on this page when storage is unavailable.
        }
    }

    function applyTheme() {
        const theme = preference ?? (systemTheme.matches ? "dark" : "light");
        document.documentElement.dataset.theme = theme;
        if (toggle) toggle.setAttribute("aria-checked", String(theme === "dark"));
    }

    function restoreTheme() {
        readPreference();
        applyTheme();
    }

    restoreTheme();
    systemTheme.addEventListener("change", applyTheme);
    window.addEventListener("storage", event => {
        if (event.key === storageKey || event.key === null) restoreTheme();
    });
    window.addEventListener("pageshow", event => {
        if (event.persisted) restoreTheme();
    });

    document.addEventListener("DOMContentLoaded", () => {
        toggle = document.querySelector(".theme-switch");
        applyTheme();
        toggle.hidden = false;
        toggle.addEventListener("click", () => {
            preference = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
            applyTheme();
            try {
                localStorage.setItem(storageKey, preference);
            } catch {
                // Keep the current selection in memory.
            }
        });
    });
})();
