// Small enhancements. Every page also works without this file.
"use strict";

// Show progress and stop double clicks while a form is being sent.
document.addEventListener("submit", event => {
    const button = event.submitter;
    if (event.target.dataset.sent) { event.preventDefault(); return; }
    event.target.dataset.sent = "yes";
    if (!button) return;
    setTimeout(() => { button.disabled = true; });
    if (button.dataset.busy) {
        const busy = document.createElement("div");
        busy.className = "busy";
        busy.setAttribute("role", "status");
        busy.innerHTML = "<div><i></i><span></span></div>";
        busy.querySelector("span").textContent = button.dataset.busy;
        document.body.append(busy);
    }
});
// Coming back with the browser's Back button shows a page that can be used again.
addEventListener("pageshow", event => { if (event.persisted) location.reload(); });

// Check lists with one item per line before they are sent, so nothing typed is lost.
document.querySelectorAll("textarea[data-lines]").forEach(area => {
    const line = new RegExp(`^${area.dataset.lines}$`);
    const check = () => {
        const lines = area.value.split("\n").map(text => text.trim()).filter(Boolean);
        area.setCustomValidity(lines.length > 10 ? "Add up to 10." : lines.every(text => line.test(text)) ? "" : area.dataset.problem);
    };
    area.addEventListener("input", check);
    area.form.addEventListener("focusout", check);
});

// Keep half-finished setup answers if the page is refreshed. They leave the browser when the form is sent.
document.querySelectorAll("form.draft").forEach(form => {
    const key = "shutline-" + (form.querySelector("[data-email], [name=form]") ? "brokers" : "details");
    const inputs = [...form.querySelectorAll("input:not([type=hidden]):not([type=password]), select, textarea")];
    const id = input => input.id || input.name;
    try {
        const saved = JSON.parse(sessionStorage.getItem(key) || "{}");
        inputs.forEach(input => {
            if (!(id(input) in saved)) return;
            if (input.type === "checkbox") input.checked = saved[id(input)]; else input.value = saved[id(input)];
        });
        form.addEventListener("input", () => sessionStorage.setItem(key, JSON.stringify(
            Object.fromEntries(inputs.map(input => [id(input), input.type === "checkbox" ? input.checked : input.value])))));
        form.addEventListener("submit", () => sessionStorage.removeItem(key));
    } catch { /* Storage is turned off. */ }
});

// Keep the count next to the ticks correct.
const approval = document.querySelector("form.approval");
if (approval) {
    const update = () => {
        const count = document.querySelector("[data-count]");
        if (count) count.textContent = [...approval.querySelectorAll("[data-email]:checked")]
            .filter(tick => !tick.closest("[data-advert]") || approval.querySelector("[name=advertising]").checked).length;
    };
    approval.addEventListener("change", update);
    update();
}

// Filter the broker list while typing.
const search = document.getElementById("q");
if (search) {
    search.form.addEventListener("submit", event => { event.preventDefault(); delete search.form.dataset.sent; });
    search.addEventListener("input", () => {
        const wanted = search.value.trim().toLowerCase();
        let found = 0;
        document.querySelectorAll("#broker-list > li").forEach(item => {
            item.hidden = !item.dataset.search.includes(wanted);
            found += !item.hidden;
        });
        document.getElementById("no-match").hidden = found > 0;
    });
}

// Refresh Home when something happens in the background.
const live = document.body.dataset.live;
if (live) setInterval(async () => {
    if (document.hidden || document.querySelector(".busy")) return;
    try {
        const response = await fetch("./version", { cache: "no-store" });
        if (response.ok && await response.text() !== live) location.replace("./");
    } catch { /* Home Assistant is restarting. */ }
}, 15000);

// Open the section that a link points to.
const target = location.hash && document.getElementById(location.hash.slice(1));
if (target instanceof HTMLDetailsElement) target.open = true;

// Copy one detail for pasting into a form. Home Assistant often runs without HTTPS, where only the older method works.
const copyText = async text => {
    try {
        await navigator.clipboard.writeText(text);
        return true;
    } catch { /* Not allowed here. */ }
    const area = document.createElement("textarea");
    area.value = text;
    area.readOnly = true;
    area.className = "hidden";
    document.body.append(area);
    area.select();
    area.setSelectionRange(0, text.length);
    const copied = document.execCommand("copy");
    area.remove();
    return copied;
};
document.querySelectorAll("[data-copy]").forEach(button => {
    button.hidden = false;
    const label = button.querySelector("[data-label]");
    label.setAttribute("aria-live", "polite");
    button.addEventListener("click", async () => {
        const copied = await copyText(button.dataset.copy);
        button.focus();
        label.textContent = copied ? "Copied" : "Select it";
        setTimeout(() => { label.textContent = "Copy"; }, 2000);
    });
});
