(() => {
    const folder = document.querySelector(".folder");
    const motion = window.matchMedia("(prefers-reduced-motion: no-preference)");
    folder.addEventListener("pointermove", event => {
        if (!motion.matches || event.pointerType !== "mouse") return;
        const rect = folder.getBoundingClientRect();
        folder.style.setProperty("--tx", ((event.clientX - rect.left) / rect.width - .5) * 10 + "deg");
        folder.style.setProperty("--ty", (.5 - (event.clientY - rect.top) / rect.height) * 8 + "deg");
    });
    function reset() {
        folder.style.removeProperty("--tx");
        folder.style.removeProperty("--ty");
    }
    folder.addEventListener("pointerleave", reset);
    motion.addEventListener("change", reset);

    // The links still lead to the feature list and example invoice without JS.
    const intro = document.querySelector(".landing-intro");
    const toggle = intro.querySelector(".tour");
    const next = intro.querySelector(".button-link");
    const fields = [
        ".eyebrow", "#landing-title span:first-child", "#landing-title span:last-child",
        ".lead", ".landing-actions .button-link span", ".tour span",
        ".folder-paperhead span:first-child", ".folder-clientline span", ".folder-clientline b",
    ].map(selector => document.querySelector(selector));
    const steps = [
        fields.map(field => field.textContent),
        [
            "01 / 03", "Клиент", "и реквизиты.",
            "Заполните карточку один раз. Имя и реквизиты клиента попадут в договор и счёт.",
            "К договору", "Закрыть", "Клиент № 03", "Контакт", "Вера Юдина",
        ],
        [
            "02 / 03", "Договор", "с условиями.",
            "Укажите услугу, сроки и условия. После выпуска договор можно скачать в PDF и Word.",
            "К счёту", "Закрыть", "Договор № Д-19", "Услуга", "Дизайн каталога",
        ],
        [
            "03 / 03", "Счёт и срок", "оплаты.",
            "Выставьте счёт по договору. Срок появится в календаре. Когда деньги поступят, отметьте полную оплату.",
            "Открыть счёт", "Закрыть", "Счёт № 123", "Студия «Север»", "48 000 ₽",
        ],
    ];
    let step = 0;
    function show(index) {
        step = index;
        fields.forEach((field, i) => { field.textContent = steps[step][i]; });
        intro.classList.toggle("in-tour", step !== 0);
        if (motion.matches) {
            intro.animate([{ opacity: .4, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }], 230);
            folder.querySelector(".folder-paper").animate(
                [{ transform: "translateY(6%) rotate(18deg)" }, { transform: "rotate(15deg)" }], 380
            );
        }
    }
    toggle.addEventListener("click", event => {
        event.preventDefault();
        show(step ? 0 : 1);
    });
    next.addEventListener("click", event => {
        if (!step || step === steps.length - 1) return;
        event.preventDefault();
        show(step + 1);
    });
    document.addEventListener("keydown", event => {
        if (step && event.key === "Escape") {
            show(0);
            toggle.focus();
        }
    });
})();
