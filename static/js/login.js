const toggle = document.querySelector(".reveal-password");
const password = document.getElementById(toggle.getAttribute("aria-controls"));

toggle.hidden = false;
toggle.addEventListener("click", () => {
    const visible = password.type === "password";
    password.type = visible ? "text" : "password";
    toggle.setAttribute("aria-pressed", String(visible));
});
